"""Human launchers; prompts are Python input, never shell interpolation."""
import http.client
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from .state import Blocked
from .installation import defaults


def start():
    from .local import HOST, PORT
    state = Path(defaults()['state'])
    marker = state / 'local-server.json'
    def ready():
        conn = http.client.HTTPConnection(HOST, PORT, timeout=1)
        try:
            conn.request('GET', '/api/version')
            response = conn.getresponse()
            return response.status == 200 and bool(json.loads(response.read(4096)).get('version'))
        except (OSError, ValueError, http.client.HTTPException):
            return False
        finally:
            conn.close()
    if ready():
        try: owned = json.loads(marker.read_text(encoding='utf-8'))
        except (OSError, ValueError): owned = {}
        if owned.get('host') != f'{HOST}:{PORT}' or owned.get('cloud_disabled') is not True:
            raise Blocked('11435 포트에 다른 서비스가 있습니다. 확인 전 로컬 AI 재사용 차단')
        return {'local_service': 'ready', 'port': PORT}
    exe = Path(os.environ.get('LOCALAPPDATA', '')) / 'Programs/Ollama/ollama.exe'
    if not exe.is_file():
        raise Blocked('Ollama 설치가 필요합니다: https://ollama.com/download/windows')
    env = os.environ.copy()
    env.update(OLLAMA_HOST=f'{HOST}:{PORT}', OLLAMA_NO_CLOUD='1', OLLAMA_CONTEXT_LENGTH='16384',
               OLLAMA_NUM_PARALLEL='2')
    state.mkdir(parents=True, exist_ok=True)
    with (state / 'ollama-server.log').open('ab') as log:
        child = subprocess.Popen([str(exe), 'serve'], env=env, stdin=subprocess.DEVNULL,
            stdout=log, stderr=log, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    for _ in range(50):
        if child.poll() is None and ready():
            marker.write_text(json.dumps({'pid': child.pid, 'host': f'{HOST}:{PORT}',
                                         'cloud_disabled': True, 'parallel_requests': 2}), encoding='utf-8')
            return {'local_service': 'started', 'port': PORT, 'pid': child.pid, 'cloud_disabled': True}
        if child.poll() is not None: break
        time.sleep(.2)
    if child.poll() is None: child.terminate()
    raise Blocked('로컬 AI 시작 실패: .nexus/ollama-server.log 확인')


STATUS_LABELS = {
    'CHAT': '대화',
    'NEEDS_INPUT': '추가 설명 필요', 'PLANNED': '계획 준비',
    'PLAN_REVIEW': '계획 확인 필요', 'PLAN_APPROVAL_REQUIRED': '계획 승인 필요',
    'AWAITING_APPROVAL': '승인 대기', 'APPROVAL_REQUIRED': '승인 필요',
    'READY': '실행 준비', 'RUNNING': '진행 중', 'REVIEW_REQUIRED': '검토 필요',
    'COMPLETED': '완료', 'BLOCKED': '진행 불가', 'STOPPED': '중단',
    'CANCELLED': '취소됨', 'FAILED': '실패',
}


def conversation():
    from .broker import Broker
    from .coordinator import Coordinator
    from .models import Router
    from .state import Store

    paths = defaults()
    config_path = Path(__file__).resolve().parent.parent / 'config/desktop.example.json'
    config = json.loads(config_path.read_text(encoding='utf-8-sig'))
    store = Store(paths['state'])
    try:
        broker = Broker(paths['workspace'], store)
        # SPRINT 18-B2: the office decides and starts ordinary new-file work;
        # existing files and high-risk requests still need a human approval.
        coordinator = Coordinator(store, broker, Router(store, config, allow_cloud=False),
                                  auto_plan=True)
        print('NEXUS AI — 로컬 AI와 한국어로 작업을 이어갑니다.')
        print('프로젝트와 단계(파트)를 알려 주세요. 문서와 작업 기록을 바탕으로 계획을 제안합니다.')
        print('편하게 질문하거나 작업을 요청하세요. 예: 지금 어디까지 했어? / 하던 것 마저 해줘 (계속)')
        print('팀 사무실: Run-Team-Office.cmd를 열면 개발·테스트 담당자의 실시간 작업이 보입니다.')
        print('계획 검토·승인: 계획만 보여줘 → 이 계획을 승인할게 → 계속. 긴급 중단: 멈춰. 창 닫기: 종료')
        print('새 파일만 만드는 일반 작업은 총괄이 계획을 확인하고 자동 실행합니다. '
              '기존 파일 수정·게시·결제·권한 작업은 계획 승인과 작업 완료 확인이 필요합니다.')
        print(f'작업 폴더: {broker.root}')
        print(f'상세 기록: {store.root / "events.jsonl"}')
        print('종료는 대화창만 닫습니다. 작업 중 Ctrl+C는 중단 상태를 기록합니다.\n')
        session_id = None
        while True:
            try:
                text = input('나 > ').strip()
            except (EOFError, KeyboardInterrupt):
                print('\n대화를 종료합니다. 저장된 작업은 다음 실행에서 확인할 수 있습니다.')
                return 0
            if text == '종료':
                print('대화를 종료합니다. 저장된 작업은 다음 실행에서 확인할 수 있습니다.')
                return 0
            if not text:
                continue
            try:
                result = coordinator.message(text, session_id=session_id,
                                             progress=lambda message: print(f'  {message}', flush=True))
            except KeyboardInterrupt:
                store.stop()
                print('\n중단 상태를 기록했습니다. 진행 상황은 다음 실행에서 상태 명령으로 확인하세요.')
                return 130
            except (Blocked, OSError) as exc:
                reason = str(exc) if isinstance(exc, Blocked) else '파일 또는 로컬 서비스에 접근할 수 없습니다.'
                print(f'\nNEXUS > 진행 불가: {reason}\n상태를 확인하거나 요청을 수정해 주세요.\n')
                continue
            session_id = result.get('session_id', session_id)
            print(f'\nNEXUS > {result["message"]}')
            status = result.get('status', '')
            print(f'상태: {STATUS_LABELS.get(status, "상태 확인 필요")}')
            if result.get('files'):
                print('변경 파일 (작업 폴더 기준):')
                for name in result['files']:
                    print(f'  - {name}')
            if result.get('task_id'):
                print(f'작업 ID: {result["task_id"]}')
            print()
    finally:
        store.close()


def main():
    if hasattr(sys.stdout, 'reconfigure'): sys.stdout.reconfigure(encoding='utf-8')
    mode = sys.argv[1] if len(sys.argv) > 1 else 'run'
    if mode == 'start':
        print(json.dumps(start(), ensure_ascii=False))
        return 0
    if mode == 'run':
        start()
        return conversation()
    from .__main__ import main as cli
    if mode == 'nvidia':
        args = ['--config', 'config/local.json', '--allow-cloud']
    elif mode == 'codex':
        result, code = cli(['--allow-codex', 'ask-codex', input('Question: ')])
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return code
    else:
        raise Blocked('알 수 없는 실행 모드')
    result, code = cli(args + ['run', input('Task: ')])
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return code


if __name__ == '__main__':
    try: raise SystemExit(main())
    except (EOFError, KeyboardInterrupt):
        print('\nNEXUS 대화를 종료합니다.')
        raise SystemExit(130)
    except (Blocked, OSError) as exc:
        print('NEXUS를 시작할 수 없습니다: ' + (str(exc) if isinstance(exc, Blocked) else '로컬 파일 또는 서비스 접근 실패'))
        raise SystemExit(2)
