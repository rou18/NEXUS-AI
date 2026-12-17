// Trusted driver for a server-rendered app. Runs only inside the pinned,
// network-disabled browser container that shares the app server's network
// namespace; the host never opens the app and never sees CDP.
//
// The page may reload itself after a write (many real apps do), so the DOM
// helper is installed with Page.addScriptToEvaluateOnNewDocument and re-applied
// before every interaction instead of living only in the first document.
import {spawn} from 'node:child_process';
import {createHash} from 'node:crypto';
import {mkdir, readFile, writeFile} from 'node:fs/promises';
import {setTimeout as delay} from 'node:timers/promises';

const PORT = Number(process.argv[2] || 0);
const OUT = process.argv[3] || '/out';
const BASE = `http://127.0.0.1:${PORT}`;
const HELPER = `window.__nexus = {
  input(){const v=el=>{const r=el.getBoundingClientRect();return r.width>0&&r.height>0};
    return [...document.querySelectorAll('input,textarea')].find(el=>v(el)&&
      !['hidden','checkbox','radio','submit','button'].includes((el.type||'').toLowerCase()))},
  submit(){const v=el=>{const r=el.getBoundingClientRect();return r.width>0&&r.height>0};
    const form=document.querySelector('form');
    const inner=form?[...form.querySelectorAll('button,input[type=submit]')].filter(v):[];
    if(inner.length)return inner[0];
    const buttons=[...document.querySelectorAll('button')].filter(v);
    return buttons.find(b=>/추가|등록|저장|만들기|add|create|save/i.test(b.textContent||''))||buttons[0]},
  set(text){const el=this.input();
    const proto=el instanceof HTMLTextAreaElement?HTMLTextAreaElement.prototype:HTMLInputElement.prototype;
    Object.getOwnPropertyDescriptor(proto,'value').set.call(el,text);
    el.dispatchEvent(new Event('input',{bubbles:true}));
    el.dispatchEvent(new Event('change',{bubbles:true}));return el.value},
  row(text){const all=[...document.querySelectorAll('li,tr,article,div,section,td')];
    return all.filter(el=>el.textContent.includes(text))
      .sort((a,b)=>a.textContent.length-b.textContent.length)[0]||null},
  click(text,pattern){const row=this.row(text);if(!row)return 'no-row';
    const el=[...row.querySelectorAll('button,a')].find(b=>new RegExp(pattern).test(b.textContent||''));
    if(!el)return 'no-button';el.click();return 'clicked'}
};`;
const report = {schema: 1, base: BASE, title: '', http: [], console_errors: [],
  exceptions: [], interactions: [], screenshots: [], passed: false, reason: ''};
const failures = [];
const startedAt = Date.now();
report.timings = [];
let stage = 'server_ready', stageAt = startedAt;
function enter(name) {
  report.timings.push({stage, milliseconds: Date.now() - stageAt});
  stage = name; stageAt = Date.now(); report.stage = name;
}
const remaining = () => Math.max(1, 240000 - (Date.now() - startedAt));

const check = (ok, name, detail = '') => {
  report.interactions.push({name, ok: !!ok, detail: String(detail).slice(0, 800)});
  if (!ok) failures.push(name + (detail ? ': ' + String(detail).slice(0, 500) : ''));
  return !!ok;
};

async function writeLog() {
  report.passed = failures.length === 0;
  report.reason = failures.join(' | ').slice(0, 3000);
  try {
    await mkdir(OUT, {recursive: true});
    await writeFile(`${OUT}/browser-log.json`, JSON.stringify(report, null, 2));
  } catch (error) { report.log_error = String(error); }
}

async function api(path, options = {}) {
  if (Date.now() - startedAt >= 240000) throw Error(stage + ': browser budget exhausted');
  try {
    const response = await fetch(BASE + path, {...options, signal: AbortSignal.timeout(Math.min(4000, remaining()))});
    const text = await response.text();
    report.http.push({path, method: options.method || 'GET', status: response.status});
    return {status: response.status, text};
  } catch (error) {
    report.http.push({path, method: options.method || 'GET', error: String(error).slice(0, 200)});
    return {status: 0, text: '', error};
  }
}
const parse = text => { try { return JSON.parse(text); } catch { return null; } };

async function withPage(inspect) {
  enter('chromium_start');
  // CDP pipes are private to the trusted driver. The generated server shares
  // loopback but must not be able to control Chromium or write its evidence.
  const chrome = spawn('/usr/bin/chromium-browser', [
    '--headless', '--no-sandbox', '--disable-gpu', '--disable-dev-shm-usage',
    '--disable-background-networking', '--no-first-run', '--no-default-browser-check',
    '--user-data-dir=/tmp/nexus-app-browser', '--remote-debugging-pipe', 'about:blank'
  ], {stdio: ['ignore', 'ignore', 'ignore', 'pipe', 'pipe']});
  const pending = new Map();
  let seq = 0, sessionId, buffer = '';
  const failPending = error => {
    for (const entry of pending.values()) entry.reject(error);
    pending.clear();
  };
  chrome.on('error', error => failPending(error));
  chrome.on('exit', () => failPending(Error(`${stage}: Chromium exited`)));
  chrome.stdio[3].on('error', error => failPending(error));
  chrome.stdio[4].on('error', error => failPending(error));
  chrome.stdio[4].on('data', chunk => {
    buffer += chunk.toString('utf8');
    if (buffer.length > 16 * 1024 * 1024) {
      failPending(Error('CDP response exceeds 16 MiB')); chrome.kill('SIGKILL'); return;
    }
    let boundary;
    while ((boundary = buffer.indexOf('\0')) >= 0) {
      const raw = buffer.slice(0, boundary); buffer = buffer.slice(boundary + 1);
      if (!raw) continue;
      let message;
      try { message = JSON.parse(raw); } catch { failPending(Error('Invalid CDP response')); continue; }
      if (message.id) {
        const entry = pending.get(message.id); pending.delete(message.id);
        if (entry) message.error ? entry.reject(Error(message.error.message)) : entry.resolve(message.result);
      }
      if (message.method === 'Runtime.exceptionThrown') {
        const detail = message.params.exceptionDetails;
        report.exceptions.push((detail.exception?.description || detail.text || '').slice(0, 500));
      }
      if (message.method === 'Runtime.consoleAPICalled' && message.params.type === 'error') {
        report.console_errors.push(message.params.args.map(arg => arg.description || arg.value || '').join(' ').slice(0, 400));
      }
      if (message.method === 'Page.javascriptDialogOpening') {
        report.exceptions.push('Unexpected browser dialog');
        send('Page.handleJavaScriptDialog', {accept: false}).catch(() => {});
      }
    }
  });
  const send = (method, params = {}, targetSession = sessionId) => new Promise((resolve, reject) => {
    if (Date.now() - startedAt >= 240000) return reject(Error(`${stage}: browser budget exhausted`));
    if (chrome.exitCode !== null) return reject(Error(`${stage}: Chromium exited`));
    const id = ++seq;
    const timer = setTimeout(() => {
      pending.delete(id); reject(Error(`${stage}: CDP timeout ${method}`));
    }, Math.min(stage === 'chromium_start' ? 28000 : 10000, remaining()));
    pending.set(id, {
      resolve: value => {clearTimeout(timer); resolve(value)},
      reject: error => {clearTimeout(timer); reject(error)}
    });
    chrome.stdio[3].write(JSON.stringify({id, method, params, ...(targetSession ? {sessionId: targetSession} : {})}) + '\0');
  });
  try {
    const {targetId} = await send('Target.createTarget', {url: 'about:blank'});
    const attached = await send('Target.attachToTarget', {targetId, flatten: true});
    sessionId = attached.sessionId;
    const evaluate = async expression => {
      const result = await send('Runtime.evaluate', {expression, awaitPromise: true, returnByValue: true});
      if (result.exceptionDetails) throw Error(result.exceptionDetails.exception?.description || result.exceptionDetails.text);
      return result.result.value;
    };
    const install = async () => {
      await evaluate(HELPER);
      return evaluate('typeof window.__nexus === "object"');
    };
    await send('Runtime.enable');
    await send('Page.enable');
    await send('Page.addScriptToEvaluateOnNewDocument', {source: HELPER});
    return await inspect({send, evaluate, install});
  } finally {
    const cleanupAt = Date.now();
    failPending(Error('Browser closing'));
    chrome.kill('SIGKILL');
    await Promise.race([new Promise(resolve => {
      if (chrome.exitCode !== null || chrome.signalCode !== null) resolve();
      else chrome.once('exit', resolve);
    }), delay(1000)]);
    chrome.stdio[3].destroy(); chrome.stdio[4].destroy();
    report.timings.push({stage: 'chromium_cleanup', milliseconds: Date.now() - cleanupAt});
  }
}

try {
  let up = false;
  const deadline = Date.now() + 45000;
  while (Date.now() < deadline) {
    const row = await api('/api/tasks');
    if (row.status === 200) { up = true; break; }
    await delay(300);
  }
  check(up, 'server ready', up ? '' : 'GET /api/tasks did not answer 200 within 45s');
  if (up) {
    await withPage(async ({send, evaluate, install}) => {
      const shot = async name => {
        const captureStart = Date.now();
        const captured = await send('Page.captureScreenshot', {format: 'png'});
        report.timings.push({stage: 'evidence_' + name, milliseconds: Date.now() - captureStart});
        const raw = Buffer.from(captured.data, 'base64');
        await writeFile(`${OUT}/${name}.png`, raw);
        report.screenshots.push({name, bytes: raw.length,
          sha256: createHash('sha256').update(raw).digest('hex')});
      };
      const ready = async () => {
        for (let i = 0; i < 100; i++) {
          if (await evaluate('document.readyState') === 'complete') break;
          await delay(100);
        }
        await delay(500);
        return install();
      };
      enter('page_navigation');
      await send('Page.navigate', {url: BASE + '/'});
      const installed = await ready();
      const page = await evaluate(`({title: document.title, text: document.body.innerText.slice(0, 4000)})`);
      report.title = page.title;
      check(page.text.trim().length > 0, 'page renders text', page.text.slice(0, 120));
      check(installed, 'interaction helper installed');
      check(await evaluate('!!window.__nexus.input()'), 'task input is visible');
      check(await evaluate('!!window.__nexus.submit()'), 'submit control is visible');
      await shot('loaded');
      enter('browser_interaction');
      let title = 'NEXUS-BROWSER-' + Math.random().toString(36).slice(2, 8);
      const typed = await evaluate(`(()=>{const input=window.__nexus.input();
        if(!input)return 'no-input';
        window.__nexus.set(${JSON.stringify(title)});
        const submit=window.__nexus.submit();
        if(!submit)return 'no-submit';
        submit.click();return 'clicked'})()`);
      check(typed === 'clicked', 'create control submits the title', typed);
      let listed = null;
      for (let i = 0; i < 40; i++) {
        listed = parse((await api('/api/tasks')).text);
        if (Array.isArray(listed) && listed.some(row => row && row.title === title)) break;
        await delay(250);
      }
      const created = Array.isArray(listed) ? listed.find(row => row && row.title === title) : null;
      check(created && created.done === false, 'create through the form', JSON.stringify(listed || '').slice(0, 200));
      await ready();
      let visible = false;
      for (let i = 0; i < 20; i++) {
        visible = await evaluate(`document.body.innerText.includes(${JSON.stringify(title)})`);
        if (visible) break;
        await delay(200);
      }
      check(visible, 'created task is rendered', title);
      await shot('created');
      const xss = '<img src=x onerror="window.__nexusXss=1">';
      await install();
      const xssTyped = await evaluate(`(()=>{const input=window.__nexus.input();
        if(!input)return 'no-input';
        window.__nexus.set(${JSON.stringify(xss)});
        const submit=window.__nexus.submit();
        if(!submit)return 'no-submit';
        submit.click();return 'clicked'})()`);
      check(xssTyped === 'clicked', 'stored markup was submitted', xssTyped);
      await delay(900);
      await ready();
      const stored = parse((await api('/api/tasks')).text);
      check(Array.isArray(stored) && stored.some(row => row.title === xss), 'stored markup persisted');
      check(await evaluate(`document.body.innerText.includes(${JSON.stringify(xss)})`), 'stored markup rendered as text');
      check((await evaluate('window.__nexusXss')) === undefined, 'stored markup does not execute');
      check((await evaluate('document.querySelectorAll(\'img[src="x"]\').length')) === 0, 'stored markup stays text');
      if (created && process.argv[4] === 'full') {
        const selector = `[data-task-id="${created.id}"]`;
        const edited = title + '-edited';
        const changed = await evaluate(`(()=>{
          const row=document.querySelector(${JSON.stringify(selector)});
          const input=row?.querySelector('input[data-field="title"]');
          const save=[...(row?.querySelectorAll('button')||[])].find(b=>b.textContent.includes('수정'));
          if(!input||!save)return false;
          input.value=${JSON.stringify(edited)};input.dispatchEvent(new Event('input',{bubbles:true}));save.click();return true;
        })()`);
        await delay(400); await ready();
        let rows = parse((await api('/api/tasks')).text);
        check(changed && rows?.some(row=>String(row.id)===String(created.id)&&row.title===edited), 'edit title through the page');
        title = edited;
        const priorityChanged = await evaluate(`(()=>{
          const input=document.querySelector(${JSON.stringify(selector)})?.querySelector('select[data-field="priority"]');
          if(!input)return false;input.value='5';input.dispatchEvent(new Event('change',{bubbles:true}));return true;
        })()`);
        await delay(400); await ready();
        rows = parse((await api('/api/tasks')).text);
        check(priorityChanged && rows?.some(row=>String(row.id)===String(created.id)&&row.priority===5), 'change priority through the page');
        const search = async value => evaluate(`(()=>{const input=document.getElementById('search');
          if(!input)return false; input.value=${JSON.stringify(value)};input.dispatchEvent(new Event('input',{bubbles:true}));return true})()`);
        const searched = await search('NEXUS-NO-MATCH-89643');
        await delay(600);
        check(searched && !(await evaluate(`!!document.querySelector(${JSON.stringify(selector)})`)), 'search excludes unmatched tasks');
        await search(title); await delay(600);
        check(await evaluate(`!!document.querySelector(${JSON.stringify(selector)})`), 'search finds matching task');
        await search(''); await delay(400); await ready();
      }
      if (created) {
        await install();
        const done = await evaluate(`window.__nexus.click(${JSON.stringify(title)}, '완료')`);
        let state = null;
        for (let i = 0; i < 40; i++) {
          const rows = parse((await api('/api/tasks')).text);
          state = Array.isArray(rows) ? rows.find(row => row && String(row.id) === String(created.id)) : null;
          if (state && state.done === true) break;
          await delay(250);
        }
        check(done === 'clicked' && state && state.done === true, 'complete through the page', done);
        await ready();
        await shot('completed');
        await install();
        const removed = await evaluate(`window.__nexus.click(${JSON.stringify(title)}, '삭제')`);
        let gone = false;
        for (let i = 0; i < 40; i++) {
          const rows = parse((await api('/api/tasks')).text);
          gone = Array.isArray(rows) && !rows.some(row => row && row.title === title);
          if (gone) break;
          await delay(250);
        }
        let domGone = false;
        for (let i = 0; i < 25; i++) {
          domGone = !(await evaluate(`document.body.innerText.includes(${JSON.stringify(title)})`));
          if (domGone) break;
          await delay(200);
        }
        check(removed === 'clicked' && gone && domGone, 'delete through the page',
          removed + '/' + gone + '/' + domGone);
      }
      check(report.exceptions.length === 0, 'no uncaught browser exception', report.exceptions.join(' | '));
      check(report.console_errors.length === 0, 'no browser console error', report.console_errors.join(' | '));
    });
  }
} catch (error) {
  report.error = `${stage}: ${error}`.slice(0, 1500);
  failures.push('browser run: ' + String(error).slice(0, 500));
}
enter('evidence_collection');
await writeLog();
if (report.passed) {
  process.stdout.write('NEXUS_BROWSER_APP_RESULT ' + JSON.stringify({
    passed: true, interactions: report.interactions.length,
    screenshots: report.screenshots.length}) + '\n');
} else {
  process.stderr.write('NEXUS_TEST_FAILURE ' + JSON.stringify({
    name: 'server web application',
    message: report.reason || report.error || 'browser interaction failed'}) + '\n');
  process.exitCode = 1;
}
