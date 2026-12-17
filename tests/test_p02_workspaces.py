"""SPRINT 18-C2 P0-1: 프로젝트별 독립 작업 공간.

- 계획 확인 단계에서는 디스크를 바꾸지 않는다(폴더도 만들지 않는다).
- 각 프로젝트는 sandbox/projects/<key>/ 안에서만 쓰고, 다른 프로젝트 파일과 섞이지 않는다.
- 기존 sandbox 루트의 사용자 파일은 이동·삭제되지 않는다.
- 작업 폴더를 projects/ 밖으로 바꾼 작업은 재개할 수 없다.
"""
import copy
import tempfile
import unittest
from pathlib import Path

from nexus.broker import Broker
from nexus.coordinator import Coordinator
from nexus.models import MockModel
from nexus.state import Blocked, Store
from nexus.workspaces import project_key


SPEC = {'project_id': 'nexus-ai', 'chapter': None, 'title': 'TEST',
        'purpose': '테스트', 'requirements': [],
        'sources': [{'path': 'dummy.md', 'sha256': 'a' * 64, 'excerpt': 'x'}],
        'source_fingerprint': 'a' * 64}


def proposal(*paths):
    paths = paths or ('first.txt', 'second.txt')
    requirements, steps = [], []
    for index, path in enumerate(paths, 1):
        requirements.append({'id': f'r{index}', 'text': f'{path} 작성'})
        steps.append({'id': f's{index}', 'title': path, 'goal': f'{path}에 내용 작성',
                      'paths': [path],
                      'checks': [{'kind': 'text_nonempty', 'path': path}],
                      'requirement_ids': [f'r{index}']})
    return {'summary': '독립 신규 파일 작성', 'requirements': requirements, 'steps': steps}


class Model(MockModel):
    config = {'mode': 'local'}

    def planner(self, goal, project, history, task):
        return copy.deepcopy(proposal())

    def worker(self, goal, task):
        path = 'first.txt' if 'first.txt' in goal else 'second.txt'
        return {'summary': goal,
                'actions': [{'kind': 'write', 'path': path, 'text': '내용\n'}],
                'checks': [{'kind': 'text_nonempty', 'path': path}]}


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.store = Store(root / 'state')
        self.addCleanup(self.store.close)
        self.broker = Broker(root / 'work', self.store)

    def _coord(self, auto_plan=False):
        return Coordinator(self.store, self.broker, Model(), auto_plan=auto_plan)

    def test_plan_review_creates_nothing_on_disk(self):
        coord = self._coord()
        task = coord.run('프로젝트: 두 파일을 만들어줘')
        self.assertEqual(task['status'], 'PLAN_REVIEW')
        self.assertEqual(list(self.broker.root.iterdir()), [])
        self.assertTrue(task['workspace'].startswith(str(self.broker.root / 'projects')))

    def test_each_project_writes_in_its_own_folder(self):
        coord = self._coord()
        folders = {}
        for goal in ('프로젝트: 알파 두 파일을 만들어', '프로젝트: 베타 두 파일을 만들어'):
            task = coord.run(goal)
            coord.accept_plan(task['id'], task['plan_hash'])
            done = coord.resume(task['id'])
            self.assertEqual(done['status'], 'REVIEW_REQUIRED', msg=done['next_action'])
            folders[goal] = Path(done['workspace'])
            self.assertTrue((folders[goal] / 'first.txt').is_file())
        self.assertNotEqual(folders['프로젝트: 알파 두 파일을 만들어'],
                            folders['프로젝트: 베타 두 파일을 만들어'])
        for folder in folders.values():
            self.assertEqual(folder.parent, self.broker.root / 'projects')
            # Each folder holds only its own project's files.
            self.assertEqual(sorted(p.name for p in folder.iterdir()),
                             ['first.txt', 'second.txt'])

    def test_second_project_is_not_blocked_by_the_first_projects_files(self):
        coord = self._coord(auto_plan=True)
        first = coord.run('프로젝트: 알파 두 파일을 만들어')
        self.assertEqual(first['status'], 'REVIEW_REQUIRED')
        second = coord.run('프로젝트: 베타 두 파일을 만들어')
        # A new project folder is empty, so ordinary new-file work still starts.
        self.assertEqual(second['status'], 'REVIEW_REQUIRED', msg=second['next_action'])
        self.assertNotEqual(first['workspace'], second['workspace'])

    def test_existing_sandbox_files_are_kept_and_readable(self):
        legacy = self.broker.root / 'old_note.txt'
        legacy.write_text('이전 사용자 파일\n', encoding='utf-8')
        coord = self._coord()
        task = coord.run('프로젝트: 두 파일을 만들어줘')
        self.assertEqual(legacy.read_text(encoding='utf-8'), '이전 사용자 파일\n')
        self.assertEqual(self.broker.read('old_note.txt'), '이전 사용자 파일\n')
        self.assertTrue(task['workspace'].startswith(str(self.broker.root / 'projects')))

    def test_resume_keeps_the_same_project_folder(self):
        coord = self._coord()
        task = coord.run('프로젝트: 두 파일을 만들어줘')
        coord.accept_plan(task['id'], task['plan_hash'])
        coord.resume(task['id'])
        restarted = Coordinator(self.store, self.broker, Model())
        again = restarted.resume(task['id'])
        self.assertEqual(again['workspace'], task['workspace'])
        self.assertTrue((Path(again['workspace']) / 'first.txt').is_file())

    def test_a_task_workspace_outside_projects_is_refused(self):
        coord = self._coord()
        task = coord.run('프로젝트: 두 파일을 만들어줘')
        outside = self.broker.root.parent / 'elsewhere'
        task['workspace'] = str(outside)
        self.store.save(task)
        with self.assertRaises(Blocked):
            coord.broker_for(self.store.task(task['id']))
        with self.assertRaises(Blocked):
            coord.resume(task['id'])

    def test_project_key_is_stable_and_path_safe(self):
        self.assertEqual(project_key('프로젝트: 알파'), project_key('프로젝트:  알파 '))
        self.assertNotEqual(project_key('프로젝트: 알파'), project_key('프로젝트: 베타'))
        for goal in ('../../etc/passwd', '프로젝트: C:\\Windows', 'a/b/c', ''):
            key = project_key(goal)
            self.assertNotIn('/', key)
            self.assertNotIn('\\', key)
            self.assertNotIn('..', key)
            self.assertTrue(0 < len(key) <= 64)

    def test_workspace_folders_stay_inside_the_sandbox(self):
        coord = self._coord()
        workspaces = coord.workspaces
        with self.assertRaises(Blocked):
            workspaces.folder('../escape')
        folder = workspaces.folder('alpha-1234abcd')
        self.assertEqual(workspaces.name(folder), 'alpha-1234abcd')
        self.assertEqual(workspaces.name(self.broker.root), '')


if __name__ == '__main__':
    unittest.main()
