import {characterArt,paintSprite,spriteMarkup} from './sprites.mjs';

// Display-only component. Deliberately has no fetch/API/state-store dependency.
export function createEncyclopedia({people,details,onLocate}) {
  const dialog=document.createElement('dialog');dialog.className='character-dialog';
  dialog.setAttribute('aria-labelledby','characterTitle');
  dialog.innerHTML=`<header><div><p class="eyebrow">NEXUS · 캐릭터 도감</p><h2 id="characterTitle"></h2></div><button type="button" data-close aria-label="캐릭터 도감 닫기">닫기 ✕</button></header>
    <div class="character-preview-layout"><section class="character-preview"><div class="portrait-stage" id="largePortrait"></div><p id="characterDesign"></p>
    <label>보는 방향 <select id="previewDirection"><option value="front">정면</option><option value="back">후면</option><option value="left">좌측</option><option value="right">우측</option></select></label>
    <label>동작 미리보기 <select id="previewAction"><option value="idle">대기</option><option value="walk">걷기</option><option value="sit">앉기</option><option value="work">작업</option><option value="deliver">자료 전달</option><option value="meeting">회의</option><option value="rest">휴식</option></select></label>
    <button type="button" id="previewPause" aria-pressed="false">미리보기 정지</button><p class="muted">미리보기는 실제 업무 상태와 기록을 변경하지 않습니다.</p>
    <details><summary>외형 참고용 64×64 UV 스킨 PNG</summary><img id="skinPreview" width="192" height="192" alt="이전 64×64 UV 스킨 · 현재 캐릭터는 128×160 스프라이트"><a id="skinDownload" download>참고용 PNG 저장</a></details></section>
    <section><dl class="agent-detail" id="characterDetails"></dl><button type="button" id="locateCharacter" class="pixel-button">직원이 있는 층으로 이동 · 위치 강조</button></section></div>`;
  document.body.append(dialog);
  let current=null,timer=null,step=0,paused=false;
  const $=id=>dialog.querySelector('#'+id);
  function paint(){if(current)paintSprite($('largePortrait').firstElementChild,current.id,$('previewDirection').value,$('previewAction').value,paused?step:step++);}
  function close(){dialog.close();}
  dialog.querySelector('[data-close]').addEventListener('click',close);
  dialog.addEventListener('close',()=>{clearInterval(timer);timer=null;current=null;});
  $('previewDirection').addEventListener('change',paint);$('previewAction').addEventListener('change',()=>{step=0;paint();});
  $('previewPause').addEventListener('click',()=>{paused=!paused;$('previewPause').textContent=paused?'미리보기 재생':'미리보기 정지';$('previewPause').setAttribute('aria-pressed',String(paused));});
  $('locateCharacter').addEventListener('click',()=>{const id=current?.id;close();if(id)onLocate(id);});
  return {open(id){
    current=people().find(p=>p.id===id);const art=characterArt(id);if(!current||!art)return;
    $('characterTitle').textContent=`${current.name} · ${current.rank}`;
    $('characterDesign').textContent=art.name;$('largePortrait').innerHTML=spriteMarkup(id);
    $('skinPreview').src=`./${art.skin}`;$('skinDownload').href=`./${art.skin}`;
    $('characterDetails').replaceChildren();
    for(const [label,value,known] of details(current)){
      const dt=document.createElement('dt'),dd=document.createElement('dd');dt.textContent=label;dd.textContent=value;if(!known)dd.className='muted';$('characterDetails').append(dt,dd);
    }
    step=0;paused=false;$('previewPause').textContent='미리보기 정지';$('previewPause').setAttribute('aria-pressed','false');
    paint();clearInterval(timer);timer=setInterval(()=>{if(!paused)paint();},180);if(!dialog.open)dialog.showModal();
  }};
}

export function matchingPeople(rows,query,team){
  const needle=query.trim().toLocaleLowerCase();
  return rows.filter(p=>(!team||p.teamId===team)&&[p.id,p.name,p.role,p.personality,characterArt(p.id)?.name].join(' ').toLocaleLowerCase().includes(needle));
}
