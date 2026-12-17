"""Deterministic pass/fail rules for the Chrome DevTools MCP browser trial.

The MCP driver records what a real browser saw; this module only turns that
record into checks. It launches nothing and touches no network, so the rules
are unit-tested without Chrome and the same rules are used by the live driver.
A page passes only when nobody has to explain away a failure.
"""
import re
from pathlib import PurePosixPath
from urllib.parse import urlparse

# The delivered app has no /favicon.ico route. Browsers request it
# automatically, so that one 404 is recorded but is not a page failure.
FAVICON_PATH = '/favicon.ico'
EXPENSE_FIELDS = {'date', 'category', 'amount', 'memo'}


def page_id(listing, base):
    """Return the page just opened for `base`, never a stale blank tab.

    The MCP server lists every open page and the first line is not always the
    new one. Capturing a background about:blank page hangs until the protocol
    timeout and can take the server down with it.
    """
    wanted = urlparse(base).netloc
    rows = [(int(number), line) for number, line in
            re.findall(r'(?m)^\s*(\d+):\s*(.*)$', listing or '')]
    matching = [(number, line) for number, line in rows if wanted in line]
    if matching:
        return max(matching)[0]
    return rows[-1][0] if rows else 1


def screenshot_name(base, title):
    """A Windows-safe evidence name: a port colon is an illegal path character."""
    clean_title = re.sub(r'[^0-9A-Za-z가-힣_-]+', '-', str(title or 'app'))[:24]
    # Path(...).name keeps the port only when the URL has no trailing slash.
    host = PurePosixPath(str(base).rstrip('/')).name
    host = re.sub(r'[^0-9A-Za-z._-]+', '-', host)
    return 'mcp-%s-%s.png' % (host, clean_title)


def console_errors(raw):
    """Only real console errors/assertions, not log or info lines."""
    rows = []
    for line in str(raw or '').splitlines():
        match = re.search(r'msgid=(\d+)\s+\[(\w+)\]\s+(.*)', line)
        if match and match.group(2).lower() in ('error', 'assert'):
            rows.append({'id': int(match.group(1)), 'text': match.group(3)})
    return rows


def http_errors(raw):
    """Network responses with status >= 400."""
    rows = []
    for line in str(raw or '').splitlines():
        match = re.search(r'reqid=(\d+)\s+\w+\s+(\S+)\s+\[(\d{3})\]', line)
        if not match:
            continue
        code = int(match.group(3))
        if code >= 400:
            rows.append({'id': int(match.group(1)), 'url': match.group(2), 'status': code})
    return rows


def evaluate(result):
    """Return the recorded evidence with checks, pass flag and ignored favicon."""
    dom = result.get('dom') or {}
    errors = console_errors(result.get('console'))
    http = http_errors(result.get('network'))
    page_http = [row for row in http if not row['url'].endswith(FAVICON_PATH)]
    favicon = [row for row in http if row['url'].endswith(FAVICON_PATH)]
    real_errors = [row for row in errors
                   if not (row['text'].startswith('Failed to load resource')
                           and favicon)]
    checks = [
        {'name': 'navigation',
         'ok': 'Successfully navigated' in str(result.get('navigation') or '')},
        {'name': 'dom_expense_form',
         'ok': bool(dom.get('hasExpenseForm'))
         and EXPENSE_FIELDS.issubset(set(dom.get('fields') or []))},
        {'name': 'dom_filter_form', 'ok': bool(dom.get('hasFilterForm'))},
        {'name': 'dom_month_input', 'ok': dom.get('monthInput', 0) >= 1},
        {'name': 'no_page_console_errors', 'ok': not real_errors,
         'detail': [row['text'][:200] for row in real_errors]},
        {'name': 'no_page_http_errors', 'ok': not page_http, 'detail': page_http},
        {'name': 'screenshot_saved',
         'ok': bool(result.get('screenshot_png'))
         and int(result.get('screenshot_bytes') or 0) > 0},
    ]
    if result.get('interaction') is not None:
        checks.append({'name': 'ui_registers_expense',
                       'ok': bool(result['interaction'].get('ok')),
                       'detail': result['interaction']})
    result['checks'] = checks
    result['favicon_404_ignored'] = bool(favicon)
    result['passed'] = all(row['ok'] for row in checks)
    return result
