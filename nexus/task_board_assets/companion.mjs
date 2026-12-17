import {paintSprite} from './sprites.mjs';
export function greeting({hour=12,running=0,away=false,last=''}={}){
 const primary=away?'오랜만이에요! 기다리고 있었어요.':running>0?'진행 중인 업무를 확인하시겠어요?':hour<11?'좋은 아침이에요! 오늘은 어떤 업무부터 시작할까요?':hour<14?'식사는 하셨나요?':hour<19?'잠시 쉬어가는 건 어떨까요?':'오늘도 고생 많으셨어요.';
 return primary===last?'오늘 기분은 어떠세요?':primary;
}
export function replyFor(text){
 if(/업무|진행|확인/.test(text))return '업무 관리에서 실제 진행 상태를 확인할 수 있어요.';
 if(/좋|괜찮|고마/.test(text))return '좋아요! 오늘도 차근차근 함께해요.';
 if(/힘|피곤|휴식|쉬/.test(text))return '잠깐 쉬어가도 괜찮아요. 저는 여기 있을게요.';
 if(/밥|식사|먹/.test(text))return '든든하게 챙기고 천천히 시작해요.';
 return '말해줘서 고마워요. 업무 요청은 업무 관리에서 등록해 주세요.';
}
export const shouldPrompt=({dnd,hidden,now,last,interval})=>!dnd&&!hidden&&now-last>=interval;
export function createCompanion(host,getSummary){
 let settings={dnd:false,minutes:10};try{settings={...settings,...JSON.parse(localStorage.getItem('nexus-companion')||'{}')};}catch{}
 host.innerHTML=`<button type="button" class="assistant-avatar" aria-label="NEXUS 비서와 대화" aria-expanded="false"><span class="png-sprite" aria-hidden="true"></span></button><div class="assistant-copy"><strong>NEXUS 비서</strong><p id="assistantMessage" aria-live="polite"></p><button type="button" id="assistantTalk">짧게 대화하기</button></div>
 <div id="assistantConversation" hidden><form id="assistantReply"><label for="assistantInput">비서에게 답하기</label><div><input id="assistantInput" maxlength="160" autocomplete="off" placeholder="오늘 기분은 어떠세요?"><button type="submit">답하기</button></div></form><p class="assistant-note">로컬 인사 · 실제 업무를 등록하지 않아요.</p></div>
 <details class="assistant-settings"><summary>비서 알림 설정</summary><label><input id="assistantDnd" type="checkbox">방해 금지</label><label>인사 간격 <select id="assistantFrequency"><option value="5">5분</option><option value="10">10분</option><option value="30">30분</option><option value="60">60분</option></select></label></details>`;
 const $=id=>host.querySelector('#'+id),sprite=host.querySelector('.png-sprite'),avatar=host.querySelector('.assistant-avatar');
 let lastMessage='',lastPrompt=Date.now(),lastActivity=Date.now(),emotion='idle',emotionUntil=0,frame=0;
 const save=()=>{try{localStorage.setItem('nexus-companion',JSON.stringify(settings));}catch{}};
 const say=text=>{if(text===lastMessage)return;lastMessage=text;$('assistantMessage').textContent=text;lastPrompt=Date.now();};
 $('assistantDnd').checked=Boolean(settings.dnd);$('assistantFrequency').value=String(settings.minutes);
 $('assistantDnd').addEventListener('change',()=>{settings.dnd=$('assistantDnd').checked;save();});
 $('assistantFrequency').addEventListener('change',()=>{settings.minutes=Number($('assistantFrequency').value);lastPrompt=Date.now();save();});
 function talk(){
   $('assistantConversation').hidden=!$('assistantConversation').hidden;avatar.setAttribute('aria-expanded',String(!$('assistantConversation').hidden));
   host.classList.toggle('is-open',!$('assistantConversation').hidden);
   emotion='meeting';emotionUntil=Date.now()+2200;
   if(!$('assistantConversation').hidden){say('오늘 기분은 어떠세요?');$('assistantInput').focus();}
 }
 avatar.addEventListener('click',talk);$('assistantTalk').addEventListener('click',talk);
 $('assistantReply').addEventListener('submit',event=>{event.preventDefault();const value=$('assistantInput').value.trim();if(!value)return;say(replyFor(value));$('assistantInput').value='';emotion='meeting';emotionUntil=Date.now()+2400;});
 const activity=()=>{const away=Date.now()-lastActivity>30*60*1000;lastActivity=Date.now();if(away&&!settings.dnd)say(greeting({away:true,last:lastMessage}));};
 window.addEventListener('pointerdown',activity,{passive:true});window.addEventListener('keydown',activity);
 say(settings.dnd?'방해 금지 중 · 클릭하면 대화할 수 있어요.':greeting({hour:new Date().getHours(),running:getSummary().running}));
 paintSprite(sprite,'HQ-0');
 const animation=setInterval(()=>{if(document.hidden)return;const reduced=matchMedia('(prefers-reduced-motion: reduce)').matches;paintSprite(sprite,'HQ-0','front',Date.now()<emotionUntil?emotion:'idle',reduced?0:frame++);},220);
 const prompts=setInterval(()=>{
   if(shouldPrompt({dnd:settings.dnd,hidden:document.hidden,now:Date.now(),last:lastPrompt,interval:settings.minutes*60000}))say(greeting({hour:new Date().getHours(),running:getSummary().running,last:lastMessage}));
 },10000);
 return {destroy(){clearInterval(animation);clearInterval(prompts);window.removeEventListener('pointerdown',activity);window.removeEventListener('keydown',activity);}};
}
