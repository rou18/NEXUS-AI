// Trusted human-invoked driver. It runs a real local Chrome against a real
// WordPress block editor. Fill never clicks Publish. Publish only runs after the
// Python layer has consumed a live human approval for the exact draft hash.
import {spawn} from 'node:child_process';
import {createHash} from 'node:crypto';
import {existsSync} from 'node:fs';
import {mkdir, mkdtemp, readFile, unlink, writeFile} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {setTimeout as delay} from 'node:timers/promises';

const digest = value => createHash('sha256').update(value).digest('hex');
const withTimeout = (promise, ms, label) => Promise.race([
  promise,
  delay(ms).then(() => { throw new Error('timeout: ' + label); }),
]);
const config = JSON.parse(await readFile(process.argv[2], 'utf8'));
const draft = JSON.parse(await readFile(process.argv[3], 'utf8'));
const timeoutMs = Math.min(Math.max(Number(config.timeout_ms) || 120000, 30000), 180000);
const deadline = Date.now() + timeoutMs;
const stage = value => process.stderr.write('NEXUS_EDITOR_STAGE ' + value + '\n');
// Use only NEXUS's own profile. The user's normal Chrome profile, cookies and
// saved passwords are never opened or copied.
const profile = config.profile_dir || await mkdtemp(join(tmpdir(), 'nexus-editor-'));
await mkdir(profile, {recursive: true, mode: 0o700});
// Never delete a lock that a live Chrome owns. A crashed run leaves a stale
// DevToolsActivePort; a running one answers on that port.
let liveOwner = false;
try {
  const recorded = Number((await readFile(join(profile, 'DevToolsActivePort'), 'utf8')).split('\n')[0]);
  if (recorded) {
    try {
      const probe = await withTimeout(fetch(`http://127.0.0.1:${recorded}/json/version`), 2000,
                                      'profile owner probe');
      liveOwner = probe.ok;
    } catch { liveOwner = false; }
  }
} catch {}
if (liveOwner) {
  throw new Error('The dedicated NEXUS Chrome profile is in use by a live browser');
}
for (const stale of ['DevToolsActivePort', 'SingletonLock', 'SingletonCookie', 'SingletonSocket']) {
  try { await unlink(join(profile, stale)); } catch {}
}
const chromeArgs = [
  '--disable-gpu', '--no-first-run', '--no-default-browser-check',
  '--disable-background-networking', '--disable-sync', '--disable-extensions',
  '--disable-component-update', '--disable-default-apps', '--disable-features=AutofillServerCommunication,PasswordManagerOnboarding',
  '--password-store=basic', '--no-default-browser-check',
  '--user-data-dir=' + profile, '--remote-debugging-port=0', '--window-size=1280,900',
  'about:blank',
];
if (config.headless !== false) chromeArgs.unshift('--headless=new');
const chrome = spawn(config.chrome, chromeArgs, {stdio: 'ignore'});
const result = {
  action: draft.action, editor_url: config.url, title: draft.title,
  content_sha256: draft.content_sha256, publish_clicked: false,
  modal_dismissed: 0, post: null, front: null, screenshots: {}, stages: [],
};
// Progress is written before every irreversible step so a killed process can
// still be classified as UNKNOWN instead of a safe failure.
const mark = async (name, extra) => {
  result.stages.push(name);
  stage(name);
  if (config.progress_path) {
    try {
      await writeFile(config.progress_path, JSON.stringify({...result, ...(extra || {})}), 'utf8');
    } catch {}
  }
};
let ws;
const killTree = () => {
  try { chrome.kill('SIGKILL'); } catch {}
  if (process.platform === 'win32' && chrome.pid) {
    try {
      spawn('taskkill', ['/PID', String(chrome.pid), '/T', '/F'], {stdio: 'ignore'});
    } catch {}
  }
};
try {
  let port;
  for (let i = 0; i < 400; i++) {
    if (chrome.exitCode !== null) throw new Error('Chrome exited during startup');
    try {
      port = Number((await readFile(join(profile, 'DevToolsActivePort'), 'utf8')).split('\n')[0]);
      break;
    } catch { await delay(50); }
  }
  if (!port) throw new Error('Chrome remote debugging port was not created');
  let tabs;
  for (let i = 0; i < 100; i++) {
    try { tabs = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json(); break; }
    catch { await delay(100); }
  }
  const page = tabs?.find(t => t.type === 'page');
  if (!page) throw new Error('Chrome page target missing');
  ws = new WebSocket(page.webSocketDebuggerUrl);
  await new Promise((resolve, reject) => { ws.onopen = resolve; ws.onerror = reject; });
  let seq = 0;
  const pending = new Map();
  const sessions = new Map();
  const send = (method, params = {}, sessionId) => new Promise((resolve, reject) => {
    const id = ++seq;
    pending.set(id, {resolve, reject});
    ws.send(JSON.stringify({id, method, params, ...(sessionId ? {sessionId} : {})}));
  });
  ws.onmessage = ({data}) => {
    const msg = JSON.parse(data);
    if (msg.id) {
      const job = pending.get(msg.id);
      pending.delete(msg.id);
      msg.error ? job.reject(Error(msg.error.message)) : job.resolve(msg.result);
      return;
    }
    if (msg.method === 'Target.attachedToTarget') {
      const info = msg.params.targetInfo;
      sessions.set(msg.params.sessionId, info);
      send('Runtime.enable', {}, msg.params.sessionId).catch(() => {});
      if (info.type === 'iframe') {
        send('Target.setAutoAttach', {autoAttach: true, waitForDebuggerOnStart: false, flatten: true},
             msg.params.sessionId).catch(() => {});
      }
    }
  };
  const evaluate = async (sessionId, expression) => {
    const response = await send('Runtime.evaluate',
      {expression, awaitPromise: true, returnByValue: true}, sessionId);
    if (response.exceptionDetails) {
      throw new Error(response.exceptionDetails.exception?.description ||
                      response.exceptionDetails.text || 'evaluation failed');
    }
    return response.result.value;
  };
  const editorSession = async () => {
    for (const [id, info] of sessions) {
      if (info.type !== 'iframe') continue;
      try {
        const tree = await send('Page.getFrameTree', {}, id);
        const url = tree.frameTree?.frame?.url || '';
        if (url.includes('/wp-admin/') && !url.includes('site-editor')) return {id, url};
      } catch {}
    }
    return null;
  };
  const waitFor = async (probe, label, limit = timeoutMs) => {
    const stop = Date.now() + limit;
    while (Date.now() < stop) {
      const value = await probe();
      if (value) return value;
      await delay(250);
    }
    throw new Error('Timed out waiting for ' + label);
  };

  await send('Page.enable');
  await send('Runtime.enable');
  await send('Target.setAutoAttach', {autoAttach: true, waitForDebuggerOnStart: false, flatten: true});
  stage('chrome-ready');
  await send('Page.navigate', {url: config.url});

  if (draft.action === 'verify') {
    await delay(2500);
    result.editor_url = config.url;
    result.editor_origin = new URL(config.url).origin;
    const allowed = Array.isArray(config.expected_hosts) ? config.expected_hosts : null;
    if (allowed && allowed.length && !allowed.includes(new URL(config.url).hostname)) {
      throw new Error('Verify target is outside the approved site');
    }
    result.front = await evaluate(undefined, `({
      url: location.href, title: document.title,
      post_id: ((document.body && document.body.className) || '').match(/\\bpostid-(\\d+)\\b/)?.[1] || null,
      status: document.body ? (document.body.className.includes('status-publish') ? 'publish' : '') : '',
      text: document.body ? document.body.innerText.slice(0, 6000) : ''
    })`);
    if (allowed && allowed.length && !allowed.includes(new URL(result.front.url).hostname)) {
      throw new Error('Verify navigation left the approved site');
    }
    try {
      const shot = await withTimeout(send('Page.captureScreenshot', {format: 'png'}), 20000,
                                    'verify screenshot');
      result.screenshots.filled_base64 = shot.data;
    } catch (error) {
      result.screenshots.verify_error = String(error).slice(0, 300);
    }
    result.ok = true;
    process.stdout.write('NEXUS_EDITOR_RESULT ' + JSON.stringify(result));
    try { ws?.close(); } catch {}
    killTree();
    process.exit(0);
  }

  const found = await waitFor(editorSession, 'the WordPress editor frame');
  const sid = found.id;
  result.editor_url = found.url;
  result.editor_origin = new URL(found.url).origin;
  stage('editor-frame');
  await waitFor(async () => evaluate(sid, 'typeof wp !== "undefined" && !!wp.data && !!wp.data.select("core/editor")'),
                 'the WordPress editor data store');
  stage('editor-store');

  // The first-run welcome tour is real editor UI; dismiss only its own buttons.
  for (let i = 0; i < 8; i++) {
    const clicked = await evaluate(sid, `(()=>{
      const buttons = Array.from(document.querySelectorAll('button'));
      const button = buttons.find(b => /^(Next|Get started|Skip|Continue|다음|시작하기|건너뛰기)$/i
        .test((b.innerText || '').trim()));
      if (!button) return '';
      button.click();
      return (button.innerText || '').trim();
    })()`);
    if (!clicked) break;
    result.modal_dismissed += 1;
    await delay(600);
  }
  await delay(800);

  const identity = await evaluate(sid, `(()=>{
    const core = wp.data.select('core');
    const site = core.getSite ? core.getSite() : null;
    const user = core.getCurrentUser ? core.getCurrentUser() : null;
    return {
      site: site ? {url: site.url || '', title: site.title || ''} : null,
      user: user ? {id: user.id, name: user.name || '', slug: user.slug || ''} : null,
    };
  })()`);
  result.site = identity?.site || null;
  result.user = identity?.user || null;
  result.pre_publish_post_id = await evaluate(sid,
    `(()=>{ const e = wp.data.select('core/editor'); return e ? e.getCurrentPostId() : null; })()`);

  // Verify the real target before any content is typed. A mismatched origin,
  // site, account or post ID must abort while the editor is still untouched.
  const expectFailures = [];
  const expectedOrigin = config.expected_origin;
  const playground = expectedOrigin === 'https://playground.wordpress.net';
  if (expectedOrigin && result.editor_origin !== expectedOrigin &&
      !(playground && result.editor_origin === 'https://wpsandbox.wordpress.net')) {
    expectFailures.push('editor origin mismatch');
  }
  if (config.expected_site_url) {
    try {
      if (new URL(result.site?.url || '').origin !== new URL(config.expected_site_url).origin) {
        expectFailures.push('site mismatch');
      }
    } catch { expectFailures.push('site mismatch'); }
  }
  if (config.expected_user) {
    const names = [result.user?.name, result.user?.slug, String(result.user?.id ?? '')];
    if (!names.includes(config.expected_user)) expectFailures.push('account mismatch');
  }
  if (config.expected_post_id != null &&
      String(result.pre_publish_post_id) !== String(config.expected_post_id)) {
    expectFailures.push('target post id mismatch');
  }
  if (expectFailures.length) {
    throw new Error('Approved editor target does not match: ' + expectFailures.join(', '));
  }
  await mark('target-verified');
  if (config.stop_file && existsSync(config.stop_file)) {
    throw new Error('STOP is active before the editor write');
  }
  if (config.fill_deadline_ms && Date.now() > Number(config.fill_deadline_ms)) {
    throw new Error('approval expired before the editor write');
  }
  // Durable marker: after this point content may be typed and autosaved.
  await mark('typing');

  const filled = await evaluate(sid, `(()=>{
    const editor = wp.data.select('core/editor');
    if (!editor || !wp.data.dispatch('core/editor')) return {error: 'editor store unavailable'};
    wp.data.dispatch('core/editor').editPost({
      title: ${JSON.stringify(draft.title)},
      excerpt: ${JSON.stringify(draft.excerpt || '')},
      content: ${JSON.stringify(draft.content_html)},
    });
    const current = wp.data.select('core/editor');
    return {
      title: current.getEditedPostAttribute('title'),
      content: current.getEditedPostContent(),
      dirty: current.isEditedPostDirty(),
      status: current.getEditedPostAttribute('status'),
      blocks: (current.getEditedPostContent().match(/<!-- wp:/g) || []).length,
    };
  })()`);
  if (!filled || filled.error) throw new Error(filled?.error || 'editor did not accept the draft');
  if (filled.title !== draft.title || filled.content !== draft.content_html) {
    throw new Error('Editor read-back mismatch after filling the draft');
  }
  await delay(1800);
  const publishButton = await evaluate(sid, `(()=>{
    const button = document.querySelector('.editor-post-publish-button__button');
    return button ? {found: true, disabled: button.disabled === true,
                     text: (button.innerText || '').trim()} :
                    {found: false, disabled: false, text: ''};
  })()`);
  const shotFilled = await withTimeout(send('Page.captureScreenshot', {format: 'png'}), 20000,
                                       'filled screenshot');
  result.screenshots.filled_base64 = shotFilled.data;
  result.screenshots.filled_sha256 = digest(Buffer.from(shotFilled.data, 'base64'));
  result.publish_button = publishButton;
  result.filled = filled;
  result.publish_clicked = false;
  await mark('filled');

  if (draft.action === 'publish') {
    if (!publishButton.found) throw new Error('Publish control was not found');
    if (config.stop_file && existsSync(config.stop_file)) {
      throw new Error('STOP is active before the publish click');
    }
    if (config.publish_deadline_ms && Date.now() > Number(config.publish_deadline_ms)) {
      throw new Error('approval expired before the publish click');
    }
    const guard = await evaluate(sid, `(()=>{
      const current = wp.data.select('core/editor');
      return current ? {origin: location.origin,
        title: current.getEditedPostAttribute('title'),
        content: current.getEditedPostContent(),
        post_id: current.getCurrentPostId()} : null;
    })()`);
    if (!guard || guard.origin !== result.editor_origin
        || guard.title !== draft.title || guard.content !== draft.content_html
        || (result.pre_publish_post_id != null && guard.post_id !== result.pre_publish_post_id)) {
      throw new Error('Editor target/title/content changed before the publish click');
    }
    const clicked = await evaluate(sid, `(()=>{
      const button = document.querySelector('.editor-post-publish-button__button');
      if (!button) return false;
      button.click();
      return true;
    })()`);
    if (!clicked) throw new Error('Publish panel did not open');
    // The Publish panel is open; from here a process kill is UNKNOWN, never a
    // safe failure. The target post ID is persisted before any confirmation.
    await mark('publish-panel-open', {pre_publish_post_id: result.pre_publish_post_id});
    await delay(1200);
    if (config.stop_file && existsSync(config.stop_file)) {
      throw new Error('STOP is active before the publish confirmation');
    }
    if (config.publish_deadline_ms && Date.now() > Number(config.publish_deadline_ms)) {
      throw new Error('approval expired before the publish confirmation');
    }
    const confirmed = await evaluate(sid, `(()=>{
      const button = document.querySelector(
        '.editor-post-publish-panel .editor-post-publish-button');
      if (!button) return false;
      button.click();
      return true;
    })()`);
    if (!confirmed) throw new Error('Publish confirmation control was not found');
    result.publish_clicked = true;
    await mark('publish-clicked');
    const post = await waitFor(async () => evaluate(sid, `(()=>{
      const current = wp.data.select('core/editor');
      if (!current) return null;
      const post = current.getCurrentPost();
      if (!post || post.status !== 'publish') return null;
      const title = current.getEditedPostAttribute('title') ||
        (post.title && (post.title.raw || post.title.rendered)) ||
        (document.querySelector('[aria-label="Add title"]')?.textContent || '');
      return {status: post.status, link: post.link || '', id: post.id, title};
    })()`), 'the published post', 45000);
    result.post = post;
    if (config.progress_path) {
      await writeFile(config.progress_path, JSON.stringify(result), 'utf8');
    }
    stage('published');
    try {
      const shotPublished = await withTimeout(send('Page.captureScreenshot', {format: 'png'}), 20000,
                                              'published screenshot');
      result.screenshots.published_base64 = shotPublished.data;
      result.screenshots.published_sha256 = digest(Buffer.from(shotPublished.data, 'base64'));
    } catch (error) {
      result.screenshots.published_error = String(error).slice(0, 300);
    }
    if (post.link) {
      try {
        await withTimeout(send('Page.navigate', {url: post.link}), 20000, 'front navigation');
        await delay(2000);
        result.front = await withTimeout(evaluate(undefined, `({
          url: location.href, title: document.title,
          text: document.body ? document.body.innerText.slice(0, 2000) : ''
        })`), 15000, 'front read');
      } catch (error) {
        result.front = {error: String(error).slice(0, 300)};
      }
      try {
        const shotFront = await withTimeout(send('Page.captureScreenshot', {format: 'png'}), 20000,
                                            'front screenshot');
        result.screenshots.front_base64 = shotFront.data;
        result.screenshots.front_sha256 = digest(Buffer.from(shotFront.data, 'base64'));
      } catch (error) {
        result.screenshots.front_error = String(error).slice(0, 300);
      }
    }
  }
  result.ok = true;
  process.stdout.write('NEXUS_EDITOR_RESULT ' + JSON.stringify(result));
} catch (error) {
  result.ok = false;
  result.error = String(error).slice(0, 1200);
  process.stderr.write('NEXUS_EDITOR_FAILURE ' + String(error).slice(0, 1200));
  process.stdout.write('NEXUS_EDITOR_RESULT ' + JSON.stringify(result));
  process.exitCode = 1;
} finally {
  try { ws?.close(); } catch {}
  killTree();
}
