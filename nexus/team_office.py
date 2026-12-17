"""Read the team's Windows office display directly from its persisted activity."""
import argparse
import json
import sqlite3
import sys
import time
from contextlib import closing
from datetime import datetime
from pathlib import Path

from .installation import ROOT, defaults
from .state import Blocked
from .team import SPECIALTIES


def read_teams(state_dir):
    """Return the 12 most recently reported runs, newest first."""
    uri = (Path(state_dir).resolve() / 'state.db').as_uri() + '?mode=ro'
    runs = {}
    with closing(sqlite3.connect(uri, uri=True, timeout=0.2)) as db:
        rows = db.execute("""
            WITH recent AS (
                SELECT json_extract(data, '$.run_id') AS run_id, MAX(seq) AS updated
                FROM events WHERE kind = 'team_activity' GROUP BY run_id
                ORDER BY updated DESC LIMIT 12
            )
            SELECT events.at, events.task, events.data
            FROM events JOIN recent ON json_extract(events.data, '$.run_id') = recent.run_id
            WHERE events.kind = 'team_activity'
            ORDER BY recent.updated DESC, events.seq ASC
        """)
        for at, task, raw in rows:
            event = json.loads(raw)
            if not all(isinstance(event.get(k), str) and event[k]
                       for k in ('run_id', 'agent_id', 'role', 'status')):
                raise ValueError('팀 활동 기록의 필수 항목이 누락되었습니다.')
            event.update(at=at, task=task)
            agents = runs.setdefault(event['run_id'], {})
            agents.setdefault(event['agent_id'], []).append(event)
    return runs


ROLES = {'lead': '팀장', 'leader': '팀장', 'developer': '개발', 'tester': '테스트',
         'reviewer': '검토', 'test': '테스트', 'team_dispatch': '팀장 · 업무 배정',
         'team_lead': '팀장 · 결과 통합', 'api_engineer':'API 개발', 'ui_designer':'화면 설계',
         'integration':'연동', 'analyst':'분석', 'documentation':'문서', 'data_engineer':'데이터 개발',
         'security_reviewer':'보안 검토', 'accessibility':'접근성', 'operations':'운영', **SPECIALTIES}
LEAD_ROLES = {'lead', 'leader', 'team_dispatch', 'team_lead'}
STATES = {'assigned': '배정', 'queued': '실행 대기', 'running': '작업 중', 'completed': '완료',
          'succeeded': '성공', 'failed': '실패', 'blocked': '중단', 'merging': '결과 통합',
          'planning': '계획 중', 'cancelled': '취소', 'stopped': '중단',
          'working': '작업 중', 'ready': '준비', 'done': '완료', 'unconfirmed':'현재 상태 미확인'}


def label(names, value):
    return names.get(value.lower(), value)


def local_time(ts):
    return datetime.fromtimestamp(ts).strftime('%m/%d %H:%M:%S')


def role_title(event):
    title = event.get('role_label')
    return title if isinstance(title, str) and title.strip() else label(ROLES, event['role'])


def roster_states(agents, now):
    latest = {agent: history[-1] for agent, history in agents.items()}
    terminal = {'failed','blocked','completed','succeeded','cancelled','stopped','done'}
    closed = any(e['role'] in ('lead','leader','team_lead') and e['status'] in terminal
                 for e in latest.values())
    states = {}
    for agent, event in latest.items():
        state = event['status']
        # Logs can outlive their process. After a local call's 180s deadline,
        # an open event alone is not evidence that the assignment is still live.
        if state in ('queued','running','working','merging','planning','assigned') and (
                closed or now - event['at'] > 180):
            state = 'unconfirmed'
        states[agent] = state
    return states


def desk_positions(width, count):
    if not count:
        return []
    columns = max(1, min(count, width // 150))
    return [(round((index % columns + 0.5) * width / columns), index // columns * 175)
            for index in range(count)]


def agent_title(agent, event):
    short_id = agent.removeprefix(event['run_id'] + ':')
    return f"{role_title(event)} · {short_id}"


class Office:
    def __init__(self, root, state_dir):
        import tkinter as tk
        from tkinter import ttk

        self.root, self.state_dir = root, state_dir
        self.runs = {}
        self.states = {}
        self.selected = None
        self.error = None
        root.title('NEXUS AI · 팀 사무실')
        root.geometry('960x670')
        root.minsize(580, 490)
        frame = ttk.Frame(root, padding=16)
        frame.pack(fill='both', expand=True)
        header = ttk.Frame(frame)
        header.pack(fill='x')
        ttk.Label(header, text='팀 사무실', font=('Malgun Gothic', 20, 'bold')).pack(side='left')
        self.connection = ttk.Label(header)
        self.connection.pack(side='right')
        bar = ttk.Frame(frame)
        bar.pack(fill='x', pady=8)
        ttk.Label(bar, text='팀 실행').pack(side='left', padx=(0, 10))
        self.run = ttk.Combobox(bar, state='readonly')
        self.run.pack(side='left', fill='x', expand=True)
        self.run.bind('<<ComboboxSelected>>', lambda _: self.show_run())
        self.team_size = ttk.Label(frame)
        self.team_size.pack(anchor='w', pady=(0, 2))
        # Real operations line: STOP, approvals, running tasks, growth, local calls.
        self.ops = ttk.Label(frame, foreground='#35535f')
        self.ops.pack(anchor='w', pady=(0, 4))
        map_frame = ttk.Frame(frame)
        map_frame.pack(fill='x')
        self.canvas = tk.Canvas(map_frame, height=175, background='#1e3039',
                                highlightthickness=0, takefocus=False)
        map_scroll = ttk.Scrollbar(map_frame, orient='vertical', command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=map_scroll.set, yscrollincrement=20)
        map_scroll.pack(side='right', fill='y')
        self.canvas.pack(side='left', fill='x', expand=True)
        self.canvas.bind('<MouseWheel>', lambda event: self.canvas.yview_scroll(-1 if event.delta > 0 else 1, 'units'))
        self.canvas.bind('<Configure>', lambda _: self.draw_office())
        roster = ttk.Frame(frame)
        roster.pack(fill='x', pady=(8, 4))
        self.people = ttk.Treeview(roster, columns=('agent', 'state', 'model', 'at'),
                                   show='headings', selectmode='browse', height=4)
        for column, title, width in [('agent', '담당자', 210), ('state', '최근 상태', 100),
                                     ('model', '모델', 165), ('at', '보고 시각', 145)]:
            self.people.heading(column, text=title)
            self.people.column(column, width=width, minwidth=60)
        people_scroll = ttk.Scrollbar(roster, orient='vertical', command=self.people.yview)
        self.people.configure(yscrollcommand=people_scroll.set)
        people_scroll.pack(side='right', fill='y')
        self.people.pack(side='left', fill='x', expand=True)
        self.people.bind('<<TreeviewSelect>>', self.select_agent)
        ttk.Label(frame, text='담당 업무와 활동 기록', font=('Malgun Gothic', 11, 'bold')).pack(anchor='w', pady=(4, 2))
        detail = ttk.Frame(frame)
        detail.pack(fill='both', expand=True)
        self.detail = tk.Text(detail, wrap='word', height=7, state='disabled',
                              padx=8, pady=6, font=('Malgun Gothic', 10))
        scroll = ttk.Scrollbar(detail, orient='vertical', command=self.detail.yview)
        self.detail.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right', fill='y')
        self.detail.pack(fill='both', expand=True)
        self.poll()

    def poll(self):
        try:
            runs = read_teams(self.state_dir)
            error = None
        except (OSError, sqlite3.Error, ValueError) as exc:
            runs = {}
            error = str(exc)
        try:
            from .office_data import ReadOnlyState, ops_line
            state = ReadOnlyState(self.state_dir)
            try:
                self.ops.configure(text=ops_line(state))
            finally:
                state.close()
        except (OSError, sqlite3.Error, ValueError, ImportError):
            self.ops.configure(text='운영 기록 확인 불가')
        if runs != self.runs or error != self.error or not self.connection['text']:
            previous = next(iter(self.runs), '')
            self.runs, self.error = runs, error
            self.connection.configure(text='연결 확인 불가' if error else '실행 기록 연결됨 · 1초마다 갱신')
            self.run.configure(values=tuple(runs))
            if self.run.get() not in runs or self.run.get() == previous:
                self.run.set(next(iter(runs), ''))
            self.show_run()
        elif roster_states(runs.get(self.run.get(), {}), time.time()) != self.states:
            self.show_run()
        self.root.after(1000, self.poll)

    def show_run(self):
        agents = self.runs.get(self.run.get(), {})
        self.states = roster_states(agents, time.time())
        workers = [self.states[agent] for agent, history in agents.items()
                   if history[-1]['role'] not in LEAD_ROLES]
        if agents:
            working = sum(s in ('running','working') for s in workers)
            self.team_size.configure(text=f'팀 {len(agents)}명 (팀장 포함)  ·  담당자 작업 중 {working}명  ·  실행 대기 {workers.count("queued")}명')
        else:
            self.team_size.configure(text='')
        self.people.delete(*self.people.get_children())
        for agent, history in agents.items():
            item = history[-1]
            self.people.insert('', 'end', iid=agent, values=(
                agent_title(agent, item), label(STATES, self.states[agent]), item.get('model') or '—', local_time(item['at'])))
        if self.selected not in agents:
            self.selected = next(iter(agents), None)
        if self.selected:
            self.people.selection_set(self.selected)
        self.show_detail()
        self.draw_office()

    def select_agent(self, _):
        selection = self.people.selection()
        if selection:
            self.selected = selection[0]
            self.show_detail()
            self.draw_office()

    def show_detail(self):
        history = self.runs.get(self.run.get(), {}).get(self.selected)
        if history:
            latest = history[-1]
            lines = [f"작업 ID  {latest['task']}", f"에이전트 ID  {latest['agent_id']}",
                     f"역할  {role_title(latest)}", f"담당  {latest.get('assignment') or '기록 없음'}", '']
            if self.states[self.selected] == 'unconfirmed':
                lines += ['현재 상태 미확인 · 팀장 종료 또는 180초 동안 새 보고 없음', '']
            for event in reversed(history):
                lines.append(f"{local_time(event['at'])}  {label(STATES, event['status'])}  {event.get('detail') or ''}")
        elif self.error:
            lines = ['기록 연결 확인 불가', self.error]
        else:
            lines = ['아직 등록된 팀 실행 기록이 없습니다.']
        self.detail.configure(state='normal')
        self.detail.delete('1.0', 'end')
        self.detail.insert('end', '\n'.join(lines))
        self.detail.configure(state='disabled')

    def draw_office(self):
        canvas = self.canvas
        canvas.delete('all')
        agents = self.runs.get(self.run.get(), {})
        width = max(canvas.winfo_width(), 2)
        positions = desk_positions(width, len(agents))
        canvas.configure(scrollregion=(0, 0, width, (positions[-1][1] if positions else 0) + 175))
        if not agents:
            canvas.create_text(width / 2, 86, fill='#eaf3f1',
                               text='연결 확인 불가' if self.error else '팀 실행을 기다리는 중')
            return
        for index, (agent, history) in enumerate(agents.items()):
            current = history[-1]
            x, y = positions[index]
            tag = f'desk{index}'
            accent = '#ffcd79' if current['role'].lower() in LEAD_ROLES else '#84d4c2'
            def box(left, top, right, bottom, color):
                canvas.create_rectangle(x + left, y + top, x + right, y + bottom, fill=color, outline='', tags=tag)
            box(-12, 41, 12, 63, '#dcb593')
            box(-13, 36, 12, 44, '#283b51')
            box(-19, 64, 19, 89, accent)
            box(-43, 89, 43, 98, '#c58e66')
            box(-39, 98, -33, 111, '#9e6f52')
            box(33, 98, 39, 111, '#9e6f52')
            box(-22, 68, 22, 87, '#435968')
            box(-18, 72, 18, 84, '#a9d4e0')
            if agent == self.selected:
                box(-36, 116, 36, 118, accent)
            title = role_title(current)
            canvas.create_text(x, y + 133, text=title if len(title) <= 12 else title[:11] + '…', fill='#f8f3df',
                               font=('Malgun Gothic', 11, 'bold'), tags=tag)
            canvas.create_text(x, y + 153, text=label(STATES, self.states[agent]), fill=accent, tags=tag)
            canvas.tag_bind(tag, '<Button-1>', lambda _, who=agent: self.people.selection_set(who))


def main(argv=None):
    options = argparse.ArgumentParser()
    options.add_argument('--state-dir', type=Path)
    mode = options.add_mutually_exclusive_group()
    mode.add_argument('--smoke', action='store_true')
    mode.add_argument('--smoke-ui', action='store_true')
    args = options.parse_args(argv)
    try:
        state_dir = args.state_dir or ROOT / defaults()['state']
        if args.smoke:
            runs = read_teams(state_dir)
            print(json.dumps({'runs': list(runs), 'displayed_agents': {
                run: list(agents) for run, agents in runs.items()}}, ensure_ascii=False))
            return 0
        import tkinter as tk
        root = tk.Tk()
        if args.smoke_ui:
            root.withdraw()
        office = Office(root, state_dir)
        if args.smoke_ui:
            root.update_idletasks()
            print(json.dumps({'displayed_run': office.run.get(), 'agents': list(office.people.get_children()),
                              'connection_error': office.error}, ensure_ascii=False))
            root.destroy()
            return int(bool(office.error))
        root.mainloop()
        return 0
    except (OSError, ValueError, sqlite3.Error, Blocked, ImportError) as exc:
        print(f'팀 사무실을 열 수 없습니다. {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
