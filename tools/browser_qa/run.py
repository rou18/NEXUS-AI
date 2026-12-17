"""Drive Chrome DevTools MCP (pinned) against one containerized local app.

The browser is a separate, isolated Chrome (own user-data-dir, headless) that
the MCP server only connects to via --browserUrl. The app under test runs in
its own local server or container; the browser only navigates to the loopback
target it was given and never opens a personal profile or an external site.

Usage (see docs/BROWSER_QA.md for the full procedure):
    python tools/browser_qa/run.py --base http://127.0.0.1:8899 --name normal \
        --interact --allowed 'http://127.0.0.1:8899/*'
"""
import argparse
import json
import os
import re
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from mcp_client import Client  # noqa: E402
from nexus.browser_qa import evaluate, page_id, screenshot_name  # noqa: E402


def text(result):
    return '\n'.join(str(item.get('text') or '') for item in result.get('content') or []
                     if isinstance(item, dict))


def json_block(value):
    match = re.search(r'```json\s*(.*?)```', value, re.S)
    if not match:
        return None
    try:
        return json.loads(match.group(1))
    except ValueError:
        return None


def chrome_version(url):
    with urllib.request.urlopen(url.rstrip('/') + '/json/version', timeout=5) as response:
        return json.load(response)


def snapshot_uid(snapshot, label):
    for line in snapshot.splitlines():
        if 'uid=' in line and label in line:
            return line.split('uid=')[1].split()[0]
    return None


def inspect(client, page, base, evidence):
    result = {'target': base}
    result['navigation'] = text(client.call(
        'navigate_page', {'pageId': page, 'url': base + '/'}))
    result['snapshot'] = text(client.call('take_snapshot', {'pageId': page}))
    dom = text(client.call('evaluate_script', {'pageId': page, 'function': '''() => {
        const form = document.querySelector('#expense-form');
        const names = form ? Array.from(form.elements).map(e => e.name).filter(Boolean) : [];
        return {
          title: document.title,
          forms: document.querySelectorAll('form').length,
          hasExpenseForm: Boolean(form),
          fields: names,
          hasFilterForm: Boolean(document.querySelector('#filter-date')),
          monthInput: document.querySelectorAll('input[type=month]').length,
          rows: document.querySelectorAll('[data-expense-id]').length,
        };
    }'''}))
    result['dom'] = json_block(dom) or {'raw': dom}
    result['console'] = text(client.call(
        'list_console_messages', {'pageId': page, 'pageSize': 100}))
    result['network'] = text(client.call(
        'list_network_requests', {'pageId': page, 'pageSize': 100}))
    shot = evidence / screenshot_name(base, result['dom'].get('title'))
    result['screenshot_path'] = str(shot)
    client.call('take_screenshot', {'pageId': page, 'filePath': str(shot),
                                    'format': 'png'})
    result['screenshot_bytes'] = shot.stat().st_size if shot.is_file() else 0
    result['screenshot_png'] = (shot.read_bytes()[:8] == b'\x89PNG\r\n\x1a\n'
                                if shot.is_file() else False)
    return result


def interact(client, page, snapshot, amount='12345'):
    """Register one expense through the real form, then read the row back."""
    amount_uid = snapshot_uid(snapshot, 'spinbutton "금액:"')
    memo_uid = snapshot_uid(snapshot, 'textbox "메모:"')
    button_uid = snapshot_uid(snapshot, 'button "등록"')
    if not (amount_uid and memo_uid and button_uid):
        return {'ok': False, 'reason': '등록 폼 요소를 찾지 못했습니다'}
    client.call('fill', {'pageId': page, 'uid': amount_uid, 'value': amount})
    client.call('fill', {'pageId': page, 'uid': memo_uid, 'value': 'MCP QA 시험 지출'})
    client.call('click', {'pageId': page, 'uid': button_uid})
    time.sleep(1.5)
    after = json_block(text(client.call('evaluate_script', {'pageId': page, 'function': '''() => ({
        rows: document.querySelectorAll('[data-expense-id]').length,
        text: document.body.innerText,
        amounts: Array.from(document.querySelectorAll('[data-field="amount"]'))
            .map(input => input.value),
    })'''}))) or {}
    # The amount lives in an <input value>, which innerText never contains.
    registered = amount in after.get('amounts', []) or amount in after.get('text', '')
    return {'ok': after.get('rows', 0) >= 1 and registered,
            'rows': after.get('rows', 0), 'amounts': after.get('amounts', [])}


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument('--base', required=True)
    parser.add_argument('--name', required=True)
    parser.add_argument('--interact', action='store_true')
    parser.add_argument('--allowed', default=None)
    parser.add_argument('--browser-url', default='http://127.0.0.1:9222')
    parser.add_argument('--mcp-bin', default=os.environ.get('CHROME_DEVTOOLS_MCP_BIN'))
    parser.add_argument('--evidence', default=str(ROOT / '.nexus-temp' / 'browser-qa'))
    parser.add_argument('--mcp-version', default='1.16.0')
    args = parser.parse_args(argv)
    if not args.mcp_bin:
        parser.error('--mcp-bin or CHROME_DEVTOOLS_MCP_BIN is required')
    evidence = Path(args.evidence).resolve()
    evidence.mkdir(parents=True, exist_ok=True)
    # Node resolves a relative script path against the child's cwd, not ours.
    command = ['node', str(Path(args.mcp_bin).resolve()), '--browserUrl', args.browser_url,
               '--no-usage-statistics', '--no-performance-crux',
               '--workspace', str(evidence).replace('\\', '/')]
    if args.allowed:
        command += ['--allowedUrlPattern', args.allowed]
    client = Client(command, cwd=str(evidence))
    report = {'name': args.name, 'base': args.base, 'mcp_version': args.mcp_version,
              'chrome': chrome_version(args.browser_url), 'tool_count': None}
    try:
        info = client.initialize()
        tools = client.tools()
        report['mcp_server'] = info.get('serverInfo')
        report['tool_count'] = len(tools)
        report['tools'] = sorted(tool['name'] for tool in tools)
        page = text(client.call('new_page', {'url': args.base + '/', 'background': False}))
        pid = page_id(page, args.base)
        report['page_id'] = pid
        result = inspect(client, pid, args.base, evidence)
        if args.interact:
            result['interaction'] = interact(client, pid, result['snapshot'])
        report['result'] = evaluate(result)
        client.call('close_page', {'pageId': pid})
    finally:
        report['mcp_exit'] = client.close()
    path = evidence / ('mcp-%s.json' % args.name)
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    result = report['result']
    print(json.dumps({'name': args.name, 'passed': result['passed'],
                      'checks': [(row['name'], row['ok']) for row in result['checks']],
                      'favicon_404_ignored': result['favicon_404_ignored'],
                      'screenshot': result['screenshot_path'],
                      'screenshot_bytes': result['screenshot_bytes'],
                      'mcp_exit': report['mcp_exit']}, ensure_ascii=False))
    return 0 if result['passed'] else 1


if __name__ == '__main__':
    sys.exit(main())
