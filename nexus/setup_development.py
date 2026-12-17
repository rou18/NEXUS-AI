"""Human-invoked development prerequisites; never a model tool."""
import json
from pathlib import Path
import re
import subprocess
from .devtools import NODE_IMAGE
from .installation import ROOT
from .state import Blocked


def main():
    docker = Path('C:/Program Files/Docker/Docker/resources/bin/docker.exe')
    if not docker.is_file(): raise Blocked('Docker Desktop 설치가 필요합니다')
    assets = ROOT / 'nexus/devtools_assets'
    commands = [[str(docker), 'pull', NODE_IMAGE],
                [str(docker), 'build', '--tag', 'nexus-browser:phase1', '--file', str(assets / 'Dockerfile.browser'), str(assets)]]
    for command in commands:
        if subprocess.run(command, timeout=900).returncode: raise Blocked('개발 환경 준비 실패')
    result = subprocess.run([str(docker), 'image', 'inspect', 'nexus-browser:phase1', '--format', '{{.Id}}'],
                            capture_output=True, text=True, timeout=30, check=True)
    image = result.stdout.strip()
    if not re.fullmatch('sha256:[0-9a-f]{64}', image): raise Blocked('이미지 식별자 확인 실패')
    (ROOT / 'config/browser.local.json').write_text(json.dumps({'image': image}), encoding='utf-8')
    print('개발 환경 준비 완료; 네트워크 없는 작업별 컨테이너만 실행합니다.')


if __name__ == '__main__': main()
