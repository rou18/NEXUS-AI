"""Trusted acceptance check for the NEXUS Paper 1.21 plugin build.

There is no Paper server on this machine, so this check verifies the built
JAR only and records that server-run verification is unavailable. It never
reports build verification as if the plugin had been loaded by a server.
"""
import json
import os
import sys
import zipfile
from pathlib import Path

PREFIX = 'NEXUS_ACCEPTANCE:'
PROJECT = Path(os.environ.get('NEXUS_PROJECT_DIR', '')).resolve()
SERVER_RUN_AVAILABLE = False


def parse_plugin_yml(text):
    result = {}
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith('#') or ':' not in line:
            continue
        key, _, value = line.partition(':')
        if line[:1].isspace():
            continue
        result[key.strip()] = value.strip().strip("'\"")
    return result


def main():
    checks = []

    def check(name, ok, detail=''):
        checks.append({'name': name, 'ok': bool(ok), 'detail': str(detail)[:300]})
        return bool(ok)

    def finish(reason=''):
        failed = [row for row in checks if not row['ok']]
        if not reason and failed:
            reason = failed[0]['name'] + ': ' + failed[0]['detail']
        result = {'passed': not failed and bool(checks), 'checks': checks,
                  'reason': reason, 'server_run_verified': SERVER_RUN_AVAILABLE,
                  'scope_note': 'Paper 서버 실행 환경이 없어 빌드 산출물만 검증합니다. '
                                '실제 서버 로드 검증은 미수행입니다.'}
        print(PREFIX + json.dumps(result, ensure_ascii=False))
        return 0

    if not PROJECT.is_dir():
        check('project_dir', False, '프로젝트 폴더가 없습니다')
        return finish('프로젝트 폴더가 없습니다')
    jars = [path for path in sorted((PROJECT / 'target').glob('*.jar'))
            if not path.name.endswith(('-sources.jar', '-javadoc.jar'))]
    if not jars:
        check('jar_exists', False, 'target/*.jar 빌드 산출물이 없습니다')
        return finish('JAR 빌드 산출물이 없습니다')
    jar = jars[0]
    check('jar_exists', jar.stat().st_size > 0, jar.name)

    try:
        with zipfile.ZipFile(jar) as bundle:
            names = bundle.namelist()
            if 'plugin.yml' not in names:
                check('plugin_yml_present', False, 'plugin.yml 없음')
                return finish('plugin.yml이 없습니다')
            text = bundle.read('plugin.yml').decode('utf-8', 'replace')
            entries = parse_plugin_yml(text)
            check('plugin_yml_metadata',
                  entries.get('name') == 'NexusPlugin'
                  and bool(entries.get('main')) and bool(entries.get('version'))
                  and entries.get('api-version', '').startswith('1.21'),
                  entries)
            main = entries.get('main', '')
            class_file = main.replace('.', '/') + '.class'
            check('main_class_compiled', class_file in names, class_file)
            classes = [name for name in names if name.endswith('.class')]
            check('classes_present', len(classes) >= 1, len(classes))
            check('no_source_path_leak', not any('..' in name for name in names),
                  'unsafe jar entry')
    except zipfile.BadZipFile:
        check('jar_valid_zip', False, '손상된 JAR')
        return finish('손상된 JAR')
    return finish()


if __name__ == '__main__':
    sys.exit(main())
