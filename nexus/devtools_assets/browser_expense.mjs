// Trusted driver for the delivered expense-tracker app. Runs only inside the
// pinned, network-disabled browser container that shares the app server's
// network namespace; the host never opens the app and never sees CDP.
//
// The page reloads itself after a write (the contract asks for it), so the DOM
// helper is installed with Page.addScriptToEvaluateOnNewDocument and re-applied
// before every interaction instead of living only in the first document.
import {spawn} from 'node:child_process';
import {createHash} from 'node:crypto';
import {mkdir, writeFile} from 'node:fs/promises';
import {setTimeout as delay} from 'node:timers/promises';

const PORT = Number(process.argv[2] || 0);
const OUT = process.argv[3] || '/out';
const BASE = `http://127.0.0.1:${PORT}`;
const HELPER = `window.__nexus = {
  input(){const v=el=>{const r=el.getBoundingClientRect();return r.width>0&&r.height>0};
    return [...document.querySelectorAll('input,textarea')].find(el=>v(el)&&
      !['hidden','checkbox','radio','submit','button'].includes((el.type||'').toLowerCase()))},
  byId(id){return document.getElementById(id)},
  set(el,text){const proto=el instanceof HTMLTextAreaElement?HTMLTextAreaElement.prototype:HTMLInputElement.prototype;
    Object.getOwnPropertyDescriptor(proto,'value').set.call(el,text);
    el.dispatchEvent(new Event('input',{bubbles:true}));
    el.dispatchEvent(new Event('change',{bubbles:true}));return el.value},
  row(id){return document.querySelector('[data-expense-id="'+id+'"]')},
  button(row,pattern){return [...(row?row.querySelectorAll('button,a'):[])]
    .find(b=>new RegExp(pattern).test(b.textContent||''))||null},
  total(){const el=document.getElementById('monthly-total');
    if(!el)return null;return Number(((el.textContent||'').replace(/[^0-9]/g,''))||'0')}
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
  const chrome = spawn('/usr/bin/chromium-browser', [
    '--headless', '--no-sandbox', '--disable-gpu', '--disable-dev-shm-usage',
    '--disable-background-networking', '--no-first-run', '--no-default-browser-check',
    '--user-data-dir=/tmp/nexus-expense-browser', '--remote-debugging-pipe', 'about:blank'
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
    const row = await api('/api/expenses');
    if (row.status === 200) { up = true; break; }
    await delay(300);
  }
  check(up, 'server ready', up ? '' : 'GET /api/expenses did not answer 200 within 45s');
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
      const list = async () => {
        const parsed = parse((await api('/api/expenses')).text);
        return Array.isArray(parsed) ? parsed : [];
      };
      const waitFor = async (predicate, tries = 40) => {
        let value = null;
        for (let i = 0; i < tries; i++) {
          value = await predicate();
          if (value) return value;
          await delay(250);
        }
        return value;
      };
      enter('page_navigation');
      await send('Page.navigate', {url: BASE + '/'});
      const installed = await ready();
      const page = await evaluate(`({title: document.title, text: document.body.innerText.slice(0, 4000)})`);
      report.title = page.title;
      check(page.text.trim().length > 0, 'page renders text', page.text.slice(0, 120));
      check(installed, 'interaction helper installed');
      check(await evaluate('!!window.__nexus.byId("date")'), 'date input is visible');
      check(await evaluate('!!window.__nexus.byId("amount")'), 'amount input is visible');
      check(await evaluate('!!window.__nexus.byId("category")'), 'category control is visible');
      check(await evaluate('!!window.__nexus.byId("create")'), 'create button is visible');
      await shot('loaded');

      enter('browser_interaction');
      const memoA = 'NEXUS-BROWSER-' + Math.random().toString(36).slice(2, 8);
      const created = await evaluate(`(()=>{
        const amount=window.__nexus.byId('amount');
        const memo=window.__nexus.byId('memo');
        const button=window.__nexus.byId('create')||window.__nexus.submit();
        if(!amount||!memo||!button)return 'missing-control';
        window.__nexus.set(amount,'15000');
        window.__nexus.set(memo,${JSON.stringify(memoA)});
        button.click();return 'clicked'})()`);
      check(created === 'clicked', 'create control submits the expense', created);
      const rowA = await waitFor(async () => (await list()).find(row => row && row.memo === memoA));
      check(rowA && rowA.amount === 15000, 'expense created through the form', JSON.stringify(rowA || ''));
      await ready();
      let visibleA = false;
      for (let i = 0; i < 25; i++) {
        visibleA = await evaluate(`document.body.innerText.includes(${JSON.stringify(memoA)})`);
        if (visibleA) break;
        await delay(200);
      }
      check(visibleA, 'created expense is rendered', memoA);
      const totalA = await waitFor(async () => {
        const value = await evaluate('window.__nexus.total()');
        return value === 15000 ? value : null;
      }, 20);
      check(totalA === 15000, 'monthly total shows the new expense', String(totalA));
      await shot('created');

      const xss = '<img src=x onerror="window.__nexusXss=1">';
      const createdB = await evaluate(`(()=>{
        const amount=window.__nexus.byId('amount');
        const memo=window.__nexus.byId('memo');
        const button=window.__nexus.byId('create')||window.__nexus.submit();
        if(!amount||!memo||!button)return 'missing-control';
        window.__nexus.set(amount,'5000');
        window.__nexus.set(memo,${JSON.stringify(xss)});
        button.click();return 'clicked'})()`);
      check(createdB === 'clicked', 'markup memo was submitted', createdB);
      const rowB = await waitFor(async () => (await list()).find(row => row && row.memo === xss));
      check(!!rowB, 'markup memo persisted as text');
      await ready();
      check(await evaluate(`document.body.innerText.includes(${JSON.stringify(xss)})`),
        'stored markup rendered as text');
      check((await evaluate('window.__nexusXss')) === undefined, 'stored markup does not execute');
      check((await evaluate(`document.querySelectorAll('img[src="x"]').length`)) === 0,
        'stored markup stays text');

      if (rowA) {
        const edited = await evaluate(`(()=>{
          const row=window.__nexus.row('${rowA.id}');
          const input=row?.querySelector('input[data-field="amount"]');
          const button=window.__nexus.button(row,'수정');
          if(!input||!button)return 'no-control';
          window.__nexus.set(input,'25000');
          button.click();return 'clicked'})()`);
        check(edited === 'clicked', 'edit control is wired', edited);
        const changed = await waitFor(async () => {
          const row = (await list()).find(entry => entry && String(entry.id) === String(rowA.id));
          return row && row.amount === 25000 ? row : null;
        });
        check(!!changed, 'amount edited through the page', JSON.stringify(changed || ''));
        await ready();
        const totalEdit = await waitFor(async () => {
          const value = await evaluate('window.__nexus.total()');
          return value === 30000 ? value : null;
        }, 20);
        check(totalEdit === 30000, 'monthly total includes the edited amount', String(totalEdit));
        await shot('edited');
      }
      if (rowB) {
        const removed = await evaluate(`(()=>{
          const row=window.__nexus.row('${rowB.id}');
          const button=window.__nexus.button(row,'삭제');
          if(!button)return 'no-control';
          button.click();return 'clicked'})()`);
        check(removed === 'clicked', 'delete control is wired', removed);
        const gone = await waitFor(async () =>
          !(await list()).some(row => row && String(row.id) === String(rowB.id)));
        check(!!gone, 'expense deleted through the page');
        await ready();
        const totalAfter = await waitFor(async () => {
          const value = await evaluate('window.__nexus.total()');
          return value === 25000 ? value : null;
        }, 20);
        check(totalAfter === 25000, 'monthly total after delete', String(totalAfter));
        await shot('deleted');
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
    name: 'expense web application',
    message: report.reason || report.error || 'browser interaction failed'}) + '\n');
  process.exitCode = 1;
}
