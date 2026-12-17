"""One long-running NEXUS process for a real host (Windows or Ubuntu).

The board, the engine bridge and the control API already exist; this module
only gives them a single entry point with a predictable start and a graceful
stop, so a service manager can operate them:

* start refuses a second instance (port probe plus an OS file lock),
* SIGTERM/SIGINT stop the HTTP listener first, then the bridge, and only close
  the board database when no delivery is still writing to it,
* work that was claimed when the process stopped keeps its row; the bridge
  reconciles it on the next start (that is the existing lease design, not a new
  recovery system),
* `stop` writes one marker file the running loop polls, so stopping never
  depends on guessing a process id.

Nothing here installs a scheduler or a service unit: the exact command for the
infrastructure owner is documented in docs/INFRA_HANDOFF_SPRINT37.md.
"""
from __future__ import annotations

import argparse
import json
import threading
import time
from pathlib import Path

from .installation import ROOT, defaults
from .platform_support import (atomic_write_json, file_lock,
                               install_stop_signals, load_json)
from .state import Blocked

STOP_MARKER = 'service-stop'
STATUS_FILE = 'service.json'


class Service:
    def __init__(self, *, root=ROOT, state=None, board_db=None, port=8770,
                 workspace=None, config=None, run_engine=True, assets=None,
                 clock=time.time):
        self.root = Path(root).resolve()
        self.state_dir = Path(state) if state is not None else self.root / defaults()['state']
        self.state_dir = self.state_dir.resolve()
        self.board_db = (Path(board_db) if board_db is not None
                         else self.root / '.nexus' / 'task-board' / 'board.db')
        self.workspace = (Path(workspace) if workspace is not None
                          else self.root / defaults()['workspace']).resolve()
        self.port = int(port)
        self.config = config
        self.run_engine = bool(run_engine)
        self.assets = assets
        self._clock = clock
        self.server = None
        self.bridge = None
        self.thread = None
        # `shutdown()` waits for a serve_forever loop to exit. Calling it when
        # the thread was never started (a failure between make_server and the
        # thread start) blocks forever, so the state is tracked explicitly.
        self._serving = False
        self.started_at = None
        self.stopped_at = None
        self.stop_reason = None
        self._lock = None
        self._lock_path = self.state_dir / 'service.lock'
        self._status_path = self.state_dir / STATUS_FILE
        self._stop_path = self.state_dir / STOP_MARKER

    # -- lifecycle -------------------------------------------------------
    def start(self):
        if self.server is not None:
            return self.status()
        from .task_board import PortInUse, make_server
        self.state_dir.mkdir(parents=True, exist_ok=True)
        # One service per state root even when the port check is bypassed.
        from .platform_support import file_lock as _lock
        self._lock = _lock(self._lock_path, message='같은 상태 폴더에서 서비스가 이미 실행 중입니다')
        self._lock.__enter__()
        try:
            self._stop_path.unlink(missing_ok=True)
            try:
                self.server = make_server(self.board_db, self.port,
                                          assets=self.assets,
                                          state_dir=self.state_dir)
            except PortInUse as exc:
                if exc.same_board:
                    raise Blocked(f'이미 실행 중입니다: http://127.0.0.1:{exc.port}/')
                raise Blocked(f'{exc.port} 포트를 다른 프로그램이 사용 중입니다')
            if self.run_engine:
                from .board_engine import Bridge, default_config
                config, problem = self.config, None
                if config is None:
                    try:
                        config = default_config()
                    except Blocked as exc:
                        config, problem = None, str(exc)
                self.bridge = Bridge(self.server.board, self.state_dir,
                                     self.workspace, config, problem=problem)
                self.server.bridge = self.bridge
                self.bridge.start()
            self.thread = threading.Thread(
                target=self.server.serve_forever,
                name='nexus-service-http', daemon=True)
            self._serving = True
            self.thread.start()
            self.started_at = self._clock()
            atomic_write_json(self._status_path, {
                'schema': 1, 'pid': __import__('os').getpid(),
                'port': self.server.server_port,
                'board_db': str(self.board_db),
                'state_dir': str(self.state_dir),
                'engine': bool(self.bridge),
                'started_at': self.started_at,
            })
        except BaseException:
            # A half-started service must not leave the listening socket open
            # or the state lock held: the next start would then fail too.
            if self.server is not None:
                board = getattr(self.server, 'board', None)
                if board is not None:
                    # The board opened its database inside make_server; a
                    # failed start must not keep that handle or its lock.
                    try:
                        board.close()
                    except Exception:
                        pass
                try:
                    self.server.server_close()
                except Exception:
                    pass
                self.server = None
            self._serving = False
            self._unlock()
            raise
        return self.status()

    def stop(self, reason='정상 종료', *, grace=30.0):
        """Stop in the order that keeps a run's state in the database."""
        if self.server is None and self.bridge is None:
            return {'stopped': False, 'reason': '실행 중이 아닙니다'}
        self.stop_reason = reason
        closed = True
        try:
            if self.server is not None:
                if self._serving:
                    self.server.shutdown()
                self.server.server_close()
                self._serving = False
            if self.bridge is not None:
                self.bridge.close()
            deadline = time.monotonic() + max(0.0, float(grace))
            while (self.bridge is not None and self.bridge.busy
                   and time.monotonic() < deadline):
                time.sleep(0.1)
            if self.bridge is not None and self.bridge.busy:
                # A delivery is still executing. Closing the database under it
                # would corrupt the record; the lease expires and the next
                # start reconciles the row, so the database handle is left to
                # the OS instead.
                closed = False
            if self.server is not None and closed:
                self.server.board.close()
        finally:
            self.stopped_at = self._clock()
            self._status_path.unlink(missing_ok=True)
            self.server = None
            self.bridge = None
            self.thread = None
            self._unlock()
        return {'stopped': True, 'reason': reason, 'board_closed': closed,
                'at': self.stopped_at}

    def _unlock(self):
        if self._lock is not None:
            try:
                self._lock.__exit__(None, None, None)
            except Exception:
                pass
            self._lock = None

    def run(self, *, stop_file=None, poll=0.5):
        """Serve until SIGTERM/SIGINT or the operator's stop marker."""
        self.start()
        marker = Path(stop_file) if stop_file else self._stop_path
        event = threading.Event()
        installed = install_stop_signals(lambda signum: event.set())
        try:
            while not event.is_set():
                if marker.exists():
                    event.set()
                    self.stop_reason = '중지 표시 파일'
                    break
                event.wait(poll)
        except KeyboardInterrupt:
            event.set()
        finally:
            result = self.stop(self.stop_reason or '신호 종료')
            result['signals'] = installed
        return result

    def status(self):
        value = load_json(self._status_path, None)
        recorded_alive = None
        if isinstance(value, dict):
            # A file left by a killed process is not a running service. The
            # lock is the authority: if this process can take it, nobody is
            # serving. No pid is signalled, so a reused pid cannot be hit.
            recorded_alive = self._record_is_live()
        return {'running': self.server is not None,
                'port': getattr(self.server, 'server_port', self.port),
                'board_db': str(self.board_db),
                'engine': self.bridge is not None,
                'recorded': value,
                'recorded_alive': recorded_alive,
                'recorded_stale': bool(isinstance(value, dict)
                                       and recorded_alive is False),
                'busy': bool(self.bridge is not None and self.bridge.busy)}

    def _record_is_live(self):
        if not self._lock_path.exists():
            return False
        try:
            with file_lock(self._lock_path):
                return False
        except Blocked:
            return True


def request_stop(*, root=ROOT, state=None):
    """Human stop command: one marker file, no pid lookup, no signal guess."""
    state_dir = Path(state) if state is not None else Path(root) / defaults()['state']
    marker = state_dir.resolve() / STOP_MARKER
    state_dir.mkdir(parents=True, exist_ok=True)
    marker.write_text(json.dumps({'requested_at': time.time(),
                                  'by': 'nexus-service stop'}),
                      encoding='utf-8')
    return {'stop_requested': True, 'marker': str(marker),
            'note': '실행 중인 서비스가 다음 확인 주기에 정상 종료합니다'}


def main(argv=None):
    parser = argparse.ArgumentParser(description='NEXUS 상시 실행 서비스')
    parser.add_argument('--state', default=None)
    parser.add_argument('--workspace', default=None)
    parser.add_argument('--db', default=None)
    parser.add_argument('--port', type=int, default=8770)
    parser.add_argument('--no-engine', action='store_true',
                        help='업무 보드만 열고 실행 엔진은 시작하지 않습니다')
    parser.add_argument('--status', action='store_true')
    parser.add_argument('--stop', action='store_true')
    parser.add_argument('--grace', type=float, default=30.0,
                        help='종료 시 진행 중 업무를 기다리는 최대 초')
    args = parser.parse_args(argv)
    state = Path(args.state) if args.state else ROOT / defaults()['state']
    if args.status:
        service = Service(state=state, board_db=args.db, port=args.port)
        print(json.dumps(service.status(), ensure_ascii=False))
        return 0
    if args.stop:
        print(json.dumps(request_stop(state=state), ensure_ascii=False))
        return 0
    service = Service(state=state, board_db=args.db, port=args.port,
                      workspace=args.workspace,
                      run_engine=not args.no_engine)
    print(json.dumps({'starting': service.status()['board_db'],
                      'port': service.port}, ensure_ascii=False), flush=True)
    result = service.run()
    print(json.dumps(result, ensure_ascii=False), flush=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
