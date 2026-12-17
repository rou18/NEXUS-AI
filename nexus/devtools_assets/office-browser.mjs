// Independent browser interaction fixture. Never connects to the user's live API.
import assert from 'node:assert/strict';
import {setTimeout as delay} from 'node:timers/promises';
import {withPage} from './browser.mjs';
const setup=`globalThis.__nexusFixture={requests:[],frames:[],clock:[],clockFrames:[],denied:false};
const nativeFrame=globalThis.requestAnimationFrame.bind(globalThis);
const nativeNow=performance.now.bind(performance);let metricFrame=0;
performance.now=()=>{
  const value=nativeNow();
  if((new Error().stack||'').includes('/metrics.mjs')){
    __nexusFixture.clock.push(value);__nexusFixture.clockFrames.push(metricFrame);
  }
  return value;
};
globalThis.requestAnimationFrame=callback=>{
  const metricsCall=(new Error().stack||'').includes('/metrics.mjs');
  return nativeFrame(timestamp=>{
    if(metricsCall){__nexusFixture.frames.push(timestamp);metricFrame=__nexusFixture.frames.length}
    try{callback(timestamp)}finally{metricFrame=0}
  });
};
globalThis.fetch=async (path,options={})=>{
  const s=globalThis.__nexusFixture;s.requests.push({path,method:options.method||'GET',body:options.body});
  if(s.denied)return {ok:false,status:401,json:async()=>({error:'fixture denied'})};
  const data=path==='/v1/agents'?{agents:[{id:'worker',role:'worker',status:'idle'},{id:'critic',role:'critic',status:'active'}]}:
    path==='/v1/status'?{stopped:false,tasks:{},jobs:[]}:
    path==='/v1/usage'?(s.usageUnknown?{}:{local:{calls:2,prompt_tokens:10,output_tokens:5},reserved_calls:0,reserved_tokens:0}):
    path==='/v1/approvals'?{approvals:[{id:'fixture-approval',hash:'a'.repeat(64),action:{kind:'write',path:'fixture.txt'}}]}:
    path.startsWith('/v1/events?')?{events:[{seq:1,type:'TASK_FAILED',data:{message:'fixture failure'}}],next_cursor:1,has_more:false}:
    {task_id:'fixture-task',status:'accepted'};
  return {ok:true,status:200,json:async()=>data};
};`;
try {
  const html=await withPage(process.argv[2],async({send,evaluate,before})=>{
    if(before){await send('Page.addScriptToEvaluateOnNewDocument',{source:setup});return}
    const failures=[];
    const check=(ok,message)=>{if(!ok)failures.push(message)};
    const required=['officeCanvas','connectButton','agentList','agentDetails','taskGoal','taskId','approvalId','approvalHash',
      'createButton','stopButton','resumeButton','approveButton','priorityButton','reassignButton'];
    const missing=await evaluate(`(${JSON.stringify(required)}).filter(id=>!document.getElementById(id))`);
    assert.deepEqual(missing,[],'Missing approved scene controls');
    check(await evaluate(`['create','stop','resume','approve','priority','reassign'].every(n=>document.getElementById(n+'Button').disabled)`),'Controls must start disabled');
    await evaluate(`document.getElementById('connectButton').click()`);await delay(120);
    const labels=await evaluate(`Array.from(document.querySelectorAll('#agentList button')).map(b=>b.textContent)`);
    check(labels.some(t=>t.includes('worker')) && labels.some(t=>t.includes('critic')),'Connect must parse response.json().agents and render real ID buttons');
    if(labels.length){
      await evaluate(`document.querySelector('#agentList button').focus();document.querySelector('#agentList button').click()`);
      check(/worker/.test(await evaluate(`document.getElementById('agentDetails').textContent`)),'Selected agent details must update');
      await evaluate(`(()=>{const c=document.getElementById('officeCanvas'),r=c.getBoundingClientRect();c.dispatchEvent(new MouseEvent('click',{clientX:r.left+210*r.width/c.width,clientY:r.top+80*r.height/c.height,bubbles:true}));})()`);
      check(/critic/.test(await evaluate(`document.getElementById('agentDetails').textContent`)),'Canvas hit selection must update details for critic at layout coordinate (210,80)');
    }
    await evaluate(`document.getElementById('taskGoal').value='fixture task';document.getElementById('taskId').value='task1';document.getElementById('approvalId').value='approval1';document.getElementById('approvalHash').value='a'.repeat(64);`);
    for(const name of ['create','stop','resume','approve']) {await evaluate(`document.getElementById('${name}Button').click()`);await delay(80)}
    const posts=await evaluate(`__nexusFixture.requests.filter(r=>r.method==='POST')`);
    for(const path of ['/v1/tasks','/v1/stop','/v1/tasks/task1/resume','/v1/approvals/approval1'])check(posts.some(r=>r.path===path),'Control not wired: '+path+'; use action names create/stop/resume/approve, not button IDs; approve reads approvalId');
    const created=posts.find(r=>r.path==='/v1/tasks');if(created)check(JSON.parse(created.body).goal==='fixture task','Create must send the entered goal');
    check(await evaluate(`document.getElementById('priorityButton').disabled && document.getElementById('reassignButton').disabled`),'Unsupported controls must remain disabled');
    await evaluate(`__nexusFixture.denied=true;document.getElementById('connectButton').click()`);await delay(120);
    check(await evaluate(`['create','stop','resume','approve'].every(n=>document.getElementById(n+'Button').disabled)`),'401 must revoke connected control state');
    if(process.argv[3]==='metrics'){
      const ids=['metricsRefresh','usageLocalCalls','usageLocalTokens','usageCloudCalls','usageCloudTokens','approvalHistory','errorHistory','frameMetrics'];
      const absent=await evaluate(`(${JSON.stringify(ids)}).filter(id=>!document.getElementById(id))`);
      check(absent.length===0,'Missing metrics UI: '+absent.join(', '));
      if(!absent.length){
        await evaluate(`__nexusFixture.denied=false;document.getElementById('metricsRefresh').click()`);await delay(150);
        const values=await evaluate(`['usageLocalCalls','usageLocalTokens','usageCloudCalls','usageCloudTokens'].map(id=>document.getElementById(id).textContent.trim())`);
        check(JSON.stringify(values)===JSON.stringify(['2','15','0','0']),'Metrics refresh must render actual usage values including zero; got '+JSON.stringify(values));
        check((await evaluate(`document.getElementById('approvalHistory').textContent`)).includes('fixture-approval'),'Approval history must render returned IDs');
        check((await evaluate(`document.getElementById('errorHistory').textContent`)).includes('fixture failure'),'Error history must render returned event data');
        await evaluate(`__nexusFixture.usageUnknown=true;document.getElementById('metricsRefresh').click()`);await delay(120);
        check(await evaluate(`['usageLocalCalls','usageLocalTokens','usageCloudCalls','usageCloudTokens'].every(id=>document.getElementById(id).textContent.trim()==='확인 불가')`),'Missing usage must display unknown, never fabricated zero');
        await evaluate(`__nexusFixture.usageUnknown=false;document.getElementById('metricsRefresh').click()`);await delay(120);
        check(await evaluate(`document.getElementById('usageLocalCalls').textContent.trim()==='2' && document.getElementById('usageLocalTokens').textContent.trim()==='15'`),'Successful refresh must restore known usage before the failure test');
        await evaluate(`__nexusFixture.denied=true;document.getElementById('metricsRefresh').click()`);await delay(120);
        check(await evaluate(`['usageLocalCalls','usageLocalTokens','usageCloudCalls','usageCloudTokens'].every(id=>document.getElementById(id).textContent.trim()==='확인 불가')`),'401 metrics response must display unknown');
        for(let i=0;i<30;i++) {if(await evaluate(`Number(document.getElementById('frameMetrics').dataset.samples)>=60`))break;await delay(100)}
        const frame=await evaluate(`({samples:Number(document.getElementById('frameMetrics').dataset.samples),ms:Number(document.getElementById('frameMetrics').dataset.frameMs),text:document.getElementById('frameMetrics').textContent})`);
        check(frame.samples===60 && Number.isFinite(frame.ms) && frame.ms>0 && frame.text.includes('60'),'Frame measurement must display 60 real timestamp samples');
        const actual=await evaluate(`({frames:__nexusFixture.frames,clock:__nexusFixture.clock,clockFrames:__nexusFixture.clockFrames})`);
        const matches=values=>values.length===60 && values.every((v,i)=>Number.isFinite(v) && (!i || v>values[i-1])) && Math.abs(frame.ms-(values.at(-1)-values[0])/59)<0.000001;
        const correlated=actual.clockFrames.every((v,i)=>v===i) || actual.clockFrames.every((v,i)=>v===i+1);
        const clockMatch=actual.frames.length>=59 && actual.frames.length<=60 && correlated && matches(actual.clock);
        check(matches(actual.frames) || clockMatch,'Displayed frame time must match 60 independently observed timestamps sampled across animation frames');
        const visible=(frame.text.match(/\d+(?:\.\d+)?/g)||[]).map(Number);
        check(/fps/i.test(frame.text) && /ms|밀리초/.test(frame.text) &&
          visible.some(v=>Math.abs(v-frame.ms)<=0.05) && visible.some(v=>Math.abs(v-1000/frame.ms)<=0.05),
          'Visible FPS and frame time must match the independently verified measurement, allowing rounding');
        await delay(200);
        check(await evaluate(`__nexusFixture.frames.length===${actual.frames.length} && __nexusFixture.clock.length===${actual.clock.length}`),'Metrics sampling must stop during the follow-up observation');
      }
    }
    assert.deepEqual(failures,[],'Scene interaction failures');
  });
  process.stdout.write(html);
} catch(error){
  process.stderr.write(error.code==='NEXUS_BROWSER_UNAVAILABLE'?'NEXUS_BROWSER_UNAVAILABLE '+String(error):
    'NEXUS_TEST_FAILURE '+JSON.stringify({name:'office browser interaction',message:String(error).slice(0,1600)})+'\n');
  process.exitCode=1;
}
