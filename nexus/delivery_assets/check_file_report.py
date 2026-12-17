"""Trusted acceptance check for the NEXUS file analyzer CLI.

Builds a fixture folder, runs the generated CLI twice, validates the JSON and
CSV reports from the outside and verifies the tool never modified its input.
"""
import csv
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

PREFIX = 'NEXUS_ACCEPTANCE:'
PROJECT = Path(os.environ.get('NEXUS_PROJECT_DIR', '')).resolve()


def run(args, cwd, timeout=90):
    try:
        proc = subprocess.run([sys.executable, str(PROJECT / 'analyzer.py'), *args],
                              cwd=str(cwd), capture_output=True, text=True,
                              encoding='utf-8', errors='replace', timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        return -1, '', type(exc).__name__
    return proc.returncode, proc.stdout or '', proc.stderr or ''


def snapshot(root):
    rows = []
    for path in sorted(root.rglob('*')):
        if path.is_file():
            stat = path.stat()
            rows.append((path.relative_to(root).as_posix(), stat.st_size,
                         stat.st_mtime_ns))
    return rows


def fixture(root):
    (root / 'sub').mkdir()
    (root / 'a.py').write_text('print("a")\n' * 12, encoding='utf-8')
    (root / 'c.py').write_text('x = 1\n' * 6, encoding='utf-8')
    (root / 'b.txt').write_text('hello nexus\n', encoding='utf-8')
    (root / 'sub/d.md').write_text('# doc\n', encoding='utf-8')


def normalize(extension):
    return str(extension).strip().lower().lstrip('.')


def extension_map(report):
    by_extension = report.get('by_extension')
    if not isinstance(by_extension, dict) or len(by_extension) != 3:
        return None
    result = {}
    for key, value in by_extension.items():
        if not isinstance(value, dict):
            continue
        count = value.get('count')
        size = value.get('bytes') or value.get('size') or 0
        if type(count) is not int:
            continue
        result[normalize(key)] = count
    return result if len(result) == 3 else None


def manual_ok(text):
    return bool(re.search(r'\bpython(?:3)?\s+analyzer\.py\s+\S+', text)
                and re.search(r'\bpython(?:3)?\s+-m unittest discover -s tests\b', text)
                and not re.search(r'\bpython(?:3)?\s+-m folder_stats\b', text))


def main():
    checks = []

    def check(name, ok, detail=''):
        checks.append({'name': name, 'ok': bool(ok), 'detail': str(detail)[:300]})
        return bool(ok)

    def finish(reason=''):
        failed = [row for row in checks if not row['ok']]
        if not reason and failed:
            reason = failed[0]['name'] + ': ' + failed[0]['detail']
        print(PREFIX + json.dumps({'passed': not failed and bool(checks),
                                   'checks': checks, 'reason': reason},
                                  ensure_ascii=False))
        return 0

    if not PROJECT.is_dir() or not (PROJECT / 'analyzer.py').is_file():
        check('analyzer_file', False, 'analyzer.py가 없습니다')
        return finish('analyzer.py가 없습니다')

    with tempfile.TemporaryDirectory(prefix='nexus-cli-fixture-') as temp:
        work = Path(temp)
        scanned = work / 'scanned'
        scanned.mkdir()
        fixture(scanned)
        before = snapshot(scanned)

        code, out, err = run([str(scanned), '--format', 'json'], work)
        try:
            report = json.loads(out)
        except ValueError:
            report = None
        counts = extension_map(report) if isinstance(report, dict) else None
        check('json_exit_and_schema', code == 0 and isinstance(report, dict),
              'code=%s err=%s' % (code, err[-200:]))
        check('json_total', isinstance(report, dict) and report.get('total_files') == 4,
              report.get('total_files') if isinstance(report, dict) else None)
        check('json_extension_counts', counts == {'py': 2, 'txt': 1, 'md': 1},
              counts)
        check('json_total_bytes', isinstance(report, dict)
              and type(report.get('total_bytes')) is int
              and report.get('total_bytes') > 0,
              report.get('total_bytes') if isinstance(report, dict) else None)
        largest = report.get('largest') if isinstance(report, dict) else None
        check('json_largest', isinstance(largest, dict)
              and str(largest.get('path', '')).endswith('a.py')
              and largest.get('bytes', 0) > 0, largest)

        code, out, err = run([str(scanned), '--format', 'csv'], work)
        rows = []
        try:
            rows = list(csv.reader(io.StringIO(out)))
        except csv.Error:
            rows = []
        aggregates = None
        if rows and len(rows[0]) >= 2:
            header = [normalize(cell) for cell in rows[0]]
            if 'extension' in header and 'count' in header:
                position = header.index('extension')
                number = header.index('count')
                aggregates = {}
                for row in rows[1:]:
                    if len(row) <= max(position, number):
                        continue
                    try:
                        aggregates[normalize(row[position])] = int(row[number])
                    except ValueError:
                        pass
        check('csv_exit', code == 0, 'code=%s err=%s' % (code, err[-200:]))
        check('csv_extension_counts', aggregates == {'py': 2, 'txt': 1, 'md': 1},
              aggregates)

        after = snapshot(scanned)
        check('input_unchanged', before == after, 'scanned folder changed')
        check('no_output_in_input',
              sorted(p.name for p in scanned.iterdir())
              == ['a.py', 'b.txt', 'c.py', 'sub'],
              sorted(p.name for p in scanned.iterdir()))

        log_path = work / 'report.log'
        code, _out, _err = run([str(scanned), '--format', 'json',
                                '--log', str(log_path)], work)
        check('log_file', code == 0 and log_path.is_file()
              and log_path.stat().st_size > 0, 'log written')

        missing = work / 'missing-folder'
        code, out, err = run([str(missing), '--format', 'json'], work)
        check('invalid_path', code != 0 and bool((err or '').strip()),
              'code=%s err=%s' % (code, err[-200:]))

        code, out, err = run([str(scanned), '--format', 'xml'], work)
        check('invalid_format', code != 0, 'code=%s' % code)

        # Verify the original read-only and link requirements independently.
        (scanned / 'linked.py').symlink_to(scanned / 'a.py')
        code, out, err = run([str(scanned)], work)
        try:
            linked = json.loads(out)
        except ValueError:
            linked = None
        check('skip_links', code == 0 and isinstance(linked, dict)
              and linked.get('total_files') == 4, 'Ignore symlink files as well as directories')
        inside = scanned / 'report.log'
        code, _, _ = run([str(scanned), '--log', str(inside)], work)
        check('refuse_input_log', not inside.exists() and code == 2,
              'Reject --log inside the input tree before writing, exit 2')
        check('csv_header', bool(rows) and rows[0] == ['extension','count','bytes'],
              'CSV must start with extension,count,bytes')
        # Different spellings of the same folder must not bypass read-only mode.
        code, _, _ = run([str(scanned), '--log', 'scanned/relative.log'], work)
        check('relative_log', code == 2 and not (scanned/'relative.log').exists(),
              'Resolve both paths and reject any log inside PATH (including relative paths)')
        sibling = work / 'scanned-report.log'
        code, _, _ = run([str(scanned), '--log', str(sibling)], work)
        check('sibling_log', code == 0 and sibling.is_file(),
              'A sibling with a common name prefix is outside PATH. Use pathlib resolve and is_relative_to, not commonprefix.')
        expected = {}
        for path, size, _ in before:
            ext = Path(path).suffix
            expected[ext] = expected.get(ext, 0) + size
        check('json_sizes', isinstance(report, dict)
              and report.get('total_bytes') == sum(expected.values())
              and isinstance(largest, dict) and largest.get('bytes') == max(r[1] for r in before)
              and isinstance(report.get('by_extension'), dict)
              and all(isinstance(report['by_extension'].get(k), dict)
                      and report['by_extension'][k].get('bytes') == v for k,v in expected.items()),
              'Exact file sizes in bytes by extension, total, and largest file')
        check('csv_sizes', [r[::2] for r in rows[1:]] == [[k, str(expected[k])] for k in sorted(expected)],
              'CSV sorted by extension with exact byte counts')
        manual = PROJECT / 'README.md'
        check('readme_commands', manual.is_file() and manual_ok(manual.read_text(encoding='utf8')),
              'Document python analyzer.py PATH --format json and python -m unittest discover -s tests')
        suite = subprocess.run([sys.executable, '-m','unittest','discover','-s','tests'],
                               cwd=PROJECT, capture_output=True, text=True, timeout=60)
        output = suite.stdout + suite.stderr
        ran = re.search(r'Ran (\d+) tests?', output)
        check('unittest_suite', suite.returncode == 0 and ran and int(ran[1]) >= 2,
              output[-300:])
        return finish()


if __name__ == '__main__':
    sys.exit(main())
