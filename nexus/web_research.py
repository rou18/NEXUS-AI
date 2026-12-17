"""NEXUS 2.0: real public-web research (search + original source retrieval).

Only credential-free public http(s) URLs are fetched. Loopback, private,
link-local, reserved and DNS-rebinding targets are rejected before connecting
and again after every redirect. No cookies, no auth headers, no request bodies
other than the search query.
"""
import html as html_mod
import http.client
import ipaddress
import json
import re
import socket
import ssl
import threading
import urllib.parse

from .state import Blocked

USER_AGENT = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) NEXUS-Research/1.0'
SEARCH_URL = 'https://html.duckduckgo.com/html/'
MAX_PAGE_BYTES = 2_000_000
MAX_SOURCE_CHARS = 12_000
ALLOWED_TYPES = ('text/html', 'application/xhtml+xml', 'text/plain',
                 'application/rss+xml', 'application/atom+xml', 'application/xml', 'text/xml')

_ANCHOR = re.compile(r'<a\b([^>]*)>(.*?)</a>', re.S | re.I)
_ATTR = re.compile(r'([a-zA-Z_:][-a-zA-Z0-9_:.]*)\s*=\s*"([^"]*)"')
_TAG = re.compile(r'<[^>]+>', re.S)
_DROP_BLOCKS = re.compile(r'(?is)<(script|style|noscript|svg|template|nav|footer)\b.*?</\1>')
_TITLE = re.compile(r'(?is)<title[^>]*>(.*?)</title>')
_OG_TITLE = re.compile(r'(?is)<meta[^>]+property\s*=\s*"og:title"[^>]+content\s*=\s*"([^"]*)"')
_META_CHARSET = re.compile(rb'(?i)<meta[^>]+charset\s*=\s*["\']?([a-zA-Z0-9_-]+)')
_PUBLISHED = (
    re.compile(r'(?is)<meta[^>]+(?:property|name)\s*=\s*"(?:article:published_time|date|publishdate|pubdate)"[^>]+content\s*=\s*"([^"]{4,40})"'),
    re.compile(r'(?is)"datePublished"\s*:\s*"([^"]{4,40})"'),
)
_SPACE = re.compile(r'\s+')


def _resolve_public(host, port):
    """Resolve once and return only public addresses. Empty list means fail closed."""
    host = host.strip('[]').lower()
    try:
        addresses = [str(ipaddress.ip_address(host))]
    except ValueError:
        try:
            infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except (socket.gaierror, UnicodeError, OSError):
            return []
        addresses = []
        for info in infos:
            try:
                address = info[4][0].split('%')[0]
                ipaddress.ip_address(address)
            except (ValueError, IndexError):
                return []
            addresses.append(address)
    seen = []
    for address in addresses:
        try:
            ip = ipaddress.ip_address(address)
        except ValueError:
            return []
        if not _ip_is_public(ip):
            return []
        if address not in seen:
            seen.append(address)
    return seen


def _host_is_public(host):
    if not isinstance(host, str) or not host:
        return False
    return bool(_resolve_public(host, None))


def _ip_is_public(ip):
    return not (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved
                or ip.is_multicast or ip.is_unspecified or getattr(ip, 'is_site_local', False))


def validate_public_url(url):
    """Return a normalized public http(s) URL or raise Blocked."""
    if not isinstance(url, str) or not 8 <= len(url) <= 2000:
        raise Blocked('출처 URL 형식이 올바르지 않습니다')
    try:
        parts = urllib.parse.urlsplit(url.strip())
    except ValueError as exc:
        raise Blocked('출처 URL을 해석할 수 없습니다') from exc
    if parts.scheme not in ('http', 'https') or not parts.netloc:
        raise Blocked('공개 http(s) URL만 사용할 수 있습니다: ' + url)
    if parts.username or parts.password:
        raise Blocked('자격증명이 포함된 URL은 사용할 수 없습니다')
    host = (parts.hostname or '')
    if not host or any(ord(ch) > 127 for ch in host):
        raise Blocked('공개 도메인 이름이 아닙니다: ' + url)
    if host.lower() in ('localhost', 'localhost.localdomain') or host.lower().endswith('.local'):
        raise Blocked('내부/로컬 주소는 출처로 사용할 수 없습니다: ' + url)
    if not _host_is_public(host):
        raise Blocked('내부/사설 주소로 해석되는 URL은 차단합니다: ' + url)
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path or '/',
                                    parts.query, ''))


class _SocketWatch:
    """Expose a fetch's live socket so STOP can abort a blocked read.

    A socket read cannot be interrupted from Python itself, so the fetch runs in
    a worker thread and the owning thread polls the STOP source. When STOP
    arrives the socket is shut down, which unblocks the worker immediately
    instead of waiting for the 20-25s socket timeout.
    """

    def __init__(self):
        self.done = threading.Event()
        self._lock = threading.Lock()
        self._sock = None
        self._aborted = False

    def watch(self, sock):
        with self._lock:
            self._sock = sock
            aborted = self._aborted
        if aborted:
            self.abort()

    def abort(self):
        with self._lock:
            self._aborted = True
            sock, self._sock = self._sock, None
        if sock is None:
            return
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            sock.close()
        except OSError:
            pass


class _PinnedHTTPConnection(http.client.HTTPConnection):
    """Connect to the already-validated IP, never to a second DNS answer."""

    def __init__(self, host, port, *, pinned, timeout, watch=None):
        super().__init__(host, port, timeout=timeout)
        self._pinned = pinned
        self._watch = watch

    def connect(self):
        self.sock = socket.create_connection((self._pinned, self.port), self.timeout)
        if self._watch is not None:
            self._watch.watch(self.sock)


def _ssl_context():
    """Prefer certifi's CA bundle when the interpreter lacks a usable system store."""
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except (ImportError, OSError, ssl.SSLError):
        return ssl.create_default_context()


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """TLS still verifies the original hostname even though the socket is pinned."""

    def __init__(self, host, port, *, pinned, timeout, watch=None):
        super().__init__(host, port, timeout=timeout, context=_ssl_context())
        self._pinned = pinned
        self._watch = watch

    def connect(self):
        sock = socket.create_connection((self._pinned, self.port), self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)
        if self._watch is not None:
            self._watch.watch(self.sock)


def _decode(raw, content_type):
    charset = None
    match = re.search(r'(?i)charset\s*=\s*"?([a-zA-Z0-9_-]+)', content_type or '')
    if match:
        charset = match.group(1)
    if not charset:
        sniff = _META_CHARSET.search(raw[:4096])
        if sniff:
            charset = sniff.group(1).decode('ascii', 'ignore')
    for codec in (charset, 'utf-8', 'cp949'):
        if not codec:
            continue
        try:
            return raw.decode(codec)
        except (LookupError, UnicodeDecodeError):
            continue
    return raw.decode('utf-8', 'replace')


def _open_pinned(safe, timeout, watch=None):
    parts = urllib.parse.urlsplit(safe)
    host = parts.hostname or ''
    port = parts.port or (443 if parts.scheme == 'https' else 80)
    addresses = _resolve_public(host, port)
    if not addresses:
        raise Blocked('내부/사설 주소로 해석되는 URL은 차단합니다: ' + safe)
    target = parts.path or '/'
    if parts.query:
        target += '?' + parts.query
    conn = (_PinnedHTTPSConnection if parts.scheme == 'https' else _PinnedHTTPConnection)(
        host, port, pinned=addresses[0], timeout=timeout, watch=watch)
    try:
        conn.request('GET', target, headers={
            'User-Agent': USER_AGENT,
            'Accept': 'text/html,application/xhtml+xml,text/plain;q=0.9',
            'Accept-Language': 'ko,en;q=0.8',
            'Accept-Encoding': 'identity',
            'Connection': 'close',
        })
        return conn, conn.getresponse()
    except Exception:
        conn.close()
        raise


def http_get(url, *, timeout=20, allow_json=False, max_redirects=5,
             can_cancel=None, poll=0.1):
    """Fetch one public page with a hard size cap.

    The hostname is resolved exactly once per hop and the socket connects to that
    validated address. A second DNS answer can never redirect the connection to a
    private target (the previous DNS-rebinding gap). TLS SNI/certificate checks
    still use the real hostname.

    ``can_cancel`` is polled every ``poll`` seconds while the request blocks; if
    it raises (the STOP check), the live socket is shut down and the fetch is
    abandoned immediately instead of waiting out the socket timeout.
    """
    if can_cancel is None:
        return _http_get(url, timeout=timeout, allow_json=allow_json,
                         max_redirects=max_redirects)
    watch = _SocketWatch()
    box = {}

    def worker():
        try:
            box['page'] = _http_get(url, timeout=timeout, allow_json=allow_json,
                                    max_redirects=max_redirects, watch=watch)
        except BaseException as exc:  # handed back to the owning thread.
            box['error'] = exc
        finally:
            watch.done.set()

    thread = threading.Thread(target=worker, name='nexus-web-fetch', daemon=True)
    thread.start()
    try:
        while not watch.done.wait(poll):
            can_cancel()
    except BaseException:
        # STOP: closing the socket unblocks the worker's read at once.
        watch.abort()
        raise
    if 'error' in box:
        raise box['error']
    return box['page']


def _http_get(url, *, timeout=20, allow_json=False, max_redirects=5, watch=None):
    current = validate_public_url(url)
    for _hop in range(max_redirects + 1):
        validation = validate_public_url(current)
        conn = response = None
        try:
            conn, response = _open_pinned(validation, timeout, watch)
            status = response.status
            if status in (301, 302, 303, 307, 308):
                location = response.getheader('Location')
                if not location:
                    raise Blocked('원문 리다이렉트에 목적지가 없습니다')
                current = urllib.parse.urljoin(validation, location)
                validate_public_url(current)
                continue
            if status != 200:
                raise Blocked(f'원문 응답 상태 {status}: {validation}')
            content_type = response.getheader('Content-Type', '')
            base = (content_type.split(';')[0] or '').strip().lower()
            allowed = ALLOWED_TYPES + (('application/json',) if allow_json else ())
            if base and base not in allowed:
                raise Blocked('원문이 웹 문서가 아닙니다: ' + base)
            raw = response.read(MAX_PAGE_BYTES + 1)
        except (OSError, http.client.HTTPException, ValueError) as exc:
            raise Blocked(f'원문 요청 실패: {type(exc).__name__}') from exc
        finally:
            if response is not None:
                response.close()
            if conn is not None:
                conn.close()
        if len(raw) > MAX_PAGE_BYTES:
            raise Blocked('원문 크기 제한 초과: ' + validation)
        return {'url': validation, 'content_type': base or 'text/html',
                'text': _decode(raw, content_type), 'bytes': len(raw)}
    raise Blocked('원문 리다이렉트 횟수 초과: ' + url)


def _attrs(attrs):
    return {name.lower(): html_mod.unescape(value) for name, value in _ATTR.findall(attrs)}


def _clean_fragment(value):
    value = _TAG.sub(' ', value)
    value = html_mod.unescape(value)
    value = value.replace('\u200b', '').replace('\xa0', ' ')
    return _SPACE.sub(' ', value).strip()


def _result_url(href):
    href = href.strip()
    if href.startswith('//'):
        href = 'https:' + href
    parts = urllib.parse.urlsplit(href)
    if parts.netloc.endswith('duckduckgo.com') and parts.path.startswith('/l/'):
        target = urllib.parse.parse_qs(parts.query).get('uddg')
        if target:
            href = target[0]
    return href


def parse_search_results(page):
    """Parse real DuckDuckGo HTML results into {title,url,snippet} rows."""
    anchors = [(a, b) for a, b in _ANCHOR.findall(page)]
    titles, snippets = [], []
    for raw_attrs, inner in anchors:
        attrs = _attrs(raw_attrs)
        classes = attrs.get('class', '').split()
        href = attrs.get('href', '')
        if 'result__a' in classes and href:
            titles.append((_clean_fragment(inner), href))
        elif 'result__snippet' in classes:
            snippets.append(_clean_fragment(inner))
    rows = []
    for index, (title, href) in enumerate(titles):
        snippet = snippets[index] if index < len(snippets) else ''
        if not title or 'duckduckgo.com/y.js' in href:
            continue
        rows.append({'title': title, 'url': _result_url(href), 'snippet': snippet})
    return rows


def _rss_items(text):
    """Return (title, link, description, published_at) rows from an RSS/Atom feed."""
    rows = []
    for block in re.findall(r'(?is)<item\b[^>]*>(.*?)</item>', text):
        def field(name):
            found = re.search(r'(?is)<' + name + r'\b[^>]*>(.*?)</' + name + r'>', block)
            return _clean_fragment(found.group(1)) if found else ''
        rows.append((field('title'), field('link'), field('description'), field('pubDate')))
    return rows


def _unwrap_bing_news(link):
    parts = urllib.parse.urlsplit(link)
    if parts.hostname and parts.hostname.endswith('bing.com') and 'apiclick' in parts.path:
        target = urllib.parse.parse_qs(parts.query).get('url')
        return target[0] if target else ''
    return link


def _news_search(engine, query, limit, timeout, can_cancel=None):
    if engine == 'google-news':
        params = urllib.parse.urlencode({'q': query, 'hl': 'ko', 'gl': 'KR', 'ceid': 'KR:ko'})
        url = 'https://news.google.com/rss/search?' + params
    else:
        params = urllib.parse.urlencode({'q': query, 'format': 'rss'})
        url = 'https://www.bing.com/news/search?' + params
    text = http_get(url, timeout=timeout, can_cancel=can_cancel)['text']
    rows = []
    for title, link, description, published in _rss_items(text):
        link = _unwrap_bing_news(link)
        if not title or not link:
            continue
        rows.append({'title': title, 'url': link,
                     'snippet': description[:600],
                     **({'published_at': published[:40]} if published else {})})
        if len(rows) >= limit:
            break
    return rows


def _wikipedia_search(query, limit, can_cancel=None):
    params = urllib.parse.urlencode({'action': 'query', 'list': 'search', 'srsearch': query,
                                     'format': 'json', 'srlimit': min(limit, 5),
                                     'utf8': 1})
    url = 'https://ko.wikipedia.org/w/api.php?' + params
    payload = json.loads(http_get(url, allow_json=True, can_cancel=can_cancel)['text'])
    rows = []
    for item in (payload.get('query') or {}).get('search') or []:
        title = str(item.get('title') or '').strip()
        if not title:
            continue
        rows.append({'title': title[:200],
                     'url': 'https://ko.wikipedia.org/wiki/' + urllib.parse.quote(title.replace(' ', '_')),
                     'snippet': _clean_fragment(str(item.get('snippet') or ''))[:600]})
    return rows


def _engine_search(engine, query, limit, timeout, can_cancel=None):
    if engine == 'duckduckgo':
        params = urllib.parse.urlencode({'q': query, 'kl': 'kr-kr'})
        return parse_search_results(http_get(SEARCH_URL + '?' + params, timeout=timeout,
                                             can_cancel=can_cancel)['text'])
    if engine == 'wikipedia':
        return _wikipedia_search(query, limit, can_cancel=can_cancel)
    raise Blocked('알 수 없는 검색 엔진: ' + str(engine))


def search_public_web(query, *, limit=5, timeout=20, can_cancel=None):
    """Run a real public web search (Bing -> DuckDuckGo -> Wikipedia) and return validated links."""
    if not isinstance(query, str) or not 2 <= len(query.strip()) <= 200:
        raise Blocked('검색어는 2~200자여야 합니다')
    query = query.strip()
    problems, rows = [], []
    for engine in ('bing-news', 'duckduckgo', 'wikipedia'):
        try:
            if engine in ('google-news', 'bing-news'):
                found = _news_search(engine, query, limit, timeout, can_cancel=can_cancel)
            else:
                found = _engine_search(engine, query, limit, timeout, can_cancel=can_cancel)
        except (Blocked, ValueError) as exc:
            # STOP must escape, not be masked as an engine failure.
            if can_cancel is not None:
                can_cancel()
            problems.append(f'{engine}: {str(exc)[:120]}')
            continue
        rows = []
        seen = set()
        for row in found:
            try:
                safe = validate_public_url(row['url'])
            except Blocked:
                continue
            key = safe.rstrip('/')
            if key in seen:
                continue
            seen.add(key)
            rows.append({'title': row['title'][:200], 'url': safe,
                         'snippet': row['snippet'][:600], 'engine': engine})
            if len(rows) >= limit:
                break
        if rows:
            return rows
        problems.append(engine + ': 결과 없음')
    raise Blocked('실제 웹 검색 결과를 얻지 못했습니다: ' + query +
                  ' (' + '; '.join(problems)[:300] + ')')


def extract_page(page_html):
    """Return (title, published_at, body_text) from an HTML page."""
    head = _DROP_BLOCKS.sub(' ', page_html)
    title = ''
    match = _TITLE.search(head) or _OG_TITLE.search(head)
    if match:
        title = _clean_fragment(match.group(1))
    published = ''
    for pattern in _PUBLISHED:
        found = pattern.search(page_html)
        if found:
            published = _clean_fragment(found.group(1))[:40]
            break
    text = _TAG.sub(' ', head)
    text = html_mod.unescape(text)
    text = text.replace('\u200b', '').replace('\xa0', ' ')
    text = _SPACE.sub(' ', text).strip()
    return title, published, text


def fetch_source(url, *, timeout=25, max_chars=MAX_SOURCE_CHARS, can_cancel=None):
    """Fetch and extract readable text from one real public source."""
    import hashlib
    import time

    page = http_get(url, timeout=timeout, can_cancel=can_cancel)
    title, published, text = extract_page(page['text'])
    if len(text) < 200:
        raise Blocked('원문 본문이 너무 짧습니다(자바스크립트 전용 페이지일 수 있음): ' + page['url'])
    host = urllib.parse.urlsplit(page['url']).hostname or ''
    row = {
        'title': (title or host)[:200],
        'url': page['url'],
        'content': text[:max_chars],
        'content_chars': len(text),
        'content_sha256': hashlib.sha256(text.encode('utf-8')).hexdigest(),
        'content_type': page['content_type'],
        'fetched_at': time.time(),
    }
    if published:
        row['published_at'] = published
    return row


def summarize_queries(queries):
    return json.dumps(list(queries), ensure_ascii=False)
