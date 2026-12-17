"""컴퓨터 파일 정리 프로그램 제작 및 실행 검증을 위한 E2E 통합 테스트"""
import ast
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from nexus.state import Store, Blocked
from nexus.business import inspect_quality, run_execution_test
from nexus.coordinator import Coordinator
from nexus.broker import Broker


class FileOrganizerE2ETests(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.store = Store(root / 'state')
        self.broker = Broker(root / 'work', self.store)
        self.work_dir = root / 'workspace'
        self.work_dir.mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def test_file_organizer_natural_language_workflow_and_execution(self):
        """자연어 요청 '컴퓨터 파일을 종류별로 정리해 주는 프로그램을 만들어 줘'에 대한 실측 E2E 검증."""

        organizer_code = '''import os
import sys
import shutil
from pathlib import Path

def organize_files(target_dir):
    path = Path(target_dir)
    if not path.exists() or not path.is_dir():
        print(f"Error: Directory not found: {target_dir}", file=sys.stderr)
        sys.exit(1)
        
    ext_mapping = {
        '.txt': 'texts',
        '.md': 'texts',
        '.py': 'scripts',
        '.js': 'scripts',
        '.jpg': 'images',
        '.png': 'images',
        '.json': 'data',
    }
    
    for item in path.iterdir():
        if item.is_file():
            ext = item.suffix.lower()
            folder_name = ext_mapping.get(ext, 'others')
            dest_dir = path / folder_name
            dest_dir.mkdir(exist_ok=True)
            shutil.move(str(item), str(dest_dir / item.name))
            print(f"Moved {item.name} -> {folder_name}/")

if __name__ == '__main__':
    if len(sys.argv) < 2:
        print("Usage: python file_organizer.py <directory>", file=sys.stderr)
        sys.exit(1)
    organize_files(sys.argv[1])
'''

        script_path = self.work_dir / 'file_organizer.py'
        script_path.write_text(organizer_code, encoding='utf-8')

        # 샘플 파일 생성
        sample_dir = self.work_dir / 'samples'
        sample_dir.mkdir(exist_ok=True)
        (sample_dir / 'note.txt').write_text('hello text', encoding='utf-8')
        (sample_dir / 'script.py').write_text('print("hi")', encoding='utf-8')
        (sample_dir / 'photo.jpg').write_text('fake image bytes', encoding='utf-8')
        (sample_dir / 'config.json').write_text('{"key": "val"}', encoding='utf-8')

        # 실행 검증: 실행 대상은 검증된 작업 루트 기준 상대 경로여야 한다.
        test_cmd = 'python file_organizer.py samples'
        exec_res = run_execution_test(
            self.store,
            project_id='p-org-1',
            task_id='t-org-1',
            test_command=test_cmd,
            workdir=self.work_dir,
            workspace_root=self.work_dir
        )
        self.assertTrue(exec_res['passed'], msg=f"실행 실패: {exec_res}")
        self.assertEqual(exec_res['exit_code'], 0)

        # 분류 결과 검증
        self.assertTrue((sample_dir / 'texts' / 'note.txt').exists())
        self.assertTrue((sample_dir / 'scripts' / 'script.py').exists())
        self.assertTrue((sample_dir / 'images' / 'photo.jpg').exists())
        self.assertTrue((sample_dir / 'data' / 'config.json').exists())

        # 잘못된 입력 검증: 존재하지 않는 상대 경로는 프로그램 실패(non-zero exit)로 이어진다.
        with self.assertRaises(Blocked):
            run_execution_test(
                self.store,
                project_id='p-org-1',
                task_id='t-org-2',
                test_command='python file_organizer.py does_not_exist',
                workdir=self.work_dir,
                workspace_root=self.work_dir
            )

        # 독립 QA 검수: 실제 산출물 존재 + 실제 구문 검증 근거를 함께 확인한다.
        ast.parse(script_path.read_text(encoding='utf-8'), filename=str(script_path))
        qa_res = inspect_quality(
            self.store,
            project_id='p-org-1',
            task_id='t-org-3',
            artifact_paths=['file_organizer.py'],
            criteria='파일 존재 및 파이썬 구문/기능 검증 완료',
            workspace_root=self.work_dir,
            evidence=[{'kind': 'python_syntax', 'path': 'file_organizer.py', 'passed': True}]
        )
        self.assertTrue(qa_res['passed'])

        # STOP 정책 유지 검증
        self.store.stop()
        with self.assertRaises(Blocked):
            run_execution_test(
                self.store,
                project_id='p-org-1',
                task_id='t-org-4',
                test_command=test_cmd,
                workdir=self.work_dir
            )


if __name__ == '__main__':
    unittest.main()
