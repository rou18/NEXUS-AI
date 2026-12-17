// Trusted driver runs only in the network-disabled container. CDP remains on loopback.
import {spawn} from 'node:child_process';
import {readFile} from 'node:fs/promises';
import {setTimeout as delay} from 'node:timers/promises';

export async function withPage(path, inspect) {
  const chrome=spawn('/usr/bin/chromium-browser',[
    '--headless','--no-sandbox','--disable-gpu','--disable-dev-shm-usage',
    '--disable-background-networking','--no-first-run','--no-default-browser-check',
    '--user-data-dir=/tmp/nexus-browser','--allow-file-access-from-files',
    '--remote-debugging-address=127.0.0.1','--remote-debugging-port=0','about:blank'
  ],{stdio:'ignore'});
  let ws,browserReady=false;
  chrome.on('error',error=>{process.stderr.write('NEXUS_BROWSER_UNAVAILABLE '+String(error));process.exit(1)});
  const timer=setTimeout(()=>{
    if(!browserReady)process.stderr.write('NEXUS_BROWSER_UNAVAILABLE Chromium initialization timeout');
    chrome.kill('SIGKILL');process.exit(1);
  },28000);
  try {
    let port;
    for(let i=0;i<200;i++) {
      try {port=Number((await readFile('/tmp/nexus-browser/DevToolsActivePort','utf8')).split('\n')[0]);break}
      catch {if(chrome.exitCode!==null)throw Error('Chromium exited');await delay(50)}
    }
    if(!port)throw Error('Chromium startup timeout');
    const tabs=await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
    ws=new WebSocket(tabs.find(t=>t.type==='page').webSocketDebuggerUrl);
    await new Promise((resolve,reject)=>{ws.onopen=resolve;ws.onerror=reject});
    let seq=0;const pending=new Map(),errors=[];
    ws.onmessage=({data})=>{
      const msg=JSON.parse(data);
      if(msg.id){const p=pending.get(msg.id);pending.delete(msg.id);if(p)msg.error?p.reject(Error(msg.error.message)):p.resolve(msg.result)}
      if(msg.method==='Runtime.exceptionThrown'){
        const d=msg.params.exceptionDetails;errors.push(d.exception?.description||d.text);
      }
    };
    const send=(method,params={})=>new Promise((resolve,reject)=>{
      const id=++seq;pending.set(id,{resolve,reject});ws.send(JSON.stringify({id,method,params}));
    });
    const evaluate=async expression=>{
      const result=await send('Runtime.evaluate',{expression,awaitPromise:true,returnByValue:true});
      if(result.exceptionDetails)throw Error(result.exceptionDetails.exception?.description||result.exceptionDetails.text);
      return result.result.value;
    };
    await send('Runtime.enable');await send('Page.enable');
    browserReady=true;
    await inspect?.({send,evaluate,before:true});
    await send('Page.navigate',{url:'file:///project/'+path});
    await delay(1500);
    if(errors.length)throw Error(errors.join('\n').slice(0,1700));
    await inspect?.({send,evaluate,before:false});
    if(errors.length)throw Error(errors.join('\n').slice(0,1700));
    return await evaluate('document.documentElement.outerHTML');
  } catch(error){if(!browserReady)error.code='NEXUS_BROWSER_UNAVAILABLE';throw error}
  finally {clearTimeout(timer);ws?.close();chrome.kill('SIGKILL')}
}

if(process.argv[1]==='/tools/browser.mjs') {
  try {process.stdout.write(await withPage(process.argv[2]))}
  catch(error){process.stderr.write((error.code==='NEXUS_BROWSER_UNAVAILABLE'?'NEXUS_BROWSER_UNAVAILABLE ':'')+String(error));process.exitCode=1}
}
