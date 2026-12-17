// Fixed, display-only personalities. No storage writes, engine hooks or model calls.
const TRAITS={
 'HQ-0':['다정한 조율가','차분한 존댓말'],
 'T1-L':['든든한 리더','호쾌한 존댓말'],'T1-1':['호기심쟁이','질문이 많은 말투'],'T1-2':['몽상가','부드러운 말투'],'T1-3':['수줍은 장인','짧은 존댓말'],'T1-4':['장난꾸러기','능청스러운 말투'],'T1-5':['모험가','씩씩한 말투'],
 'T2-L':['침착한 설계자','간결한 존댓말'],'T2-1':['메모 수집가','신중한 말투'],'T2-2':['반항적인 천재','무심한 존댓말'],'T2-3':['명랑한 창작자','밝은 말투'],'T2-4':['장난꾸러기','능청스러운 말투'],'T2-5':['느긋한 해결사','여유로운 존댓말'],
 'T3-L':['따뜻한 편집장','다정한 존댓말'],'T3-1':['호기심쟁이','경쾌한 말투'],'T3-2':['숲속 사색가','조용한 말투'],'T3-3':['낭만적인 작가','상냥한 말투'],'T3-4':['완벽주의자','정중한 말투'],'T3-5':['기록 수호자','차분한 말투'],
 'T4-L':['공정한 심판','명료한 존댓말'],'T4-1':['반항적인 탐정','단호한 말투'],'T4-2':['다정한 관찰자','부드러운 말투'],'T4-3':['장난꾸러기','능청스러운 말투'],'T4-4':['조용한 파수꾼','짧은 말투'],'T4-5':['꼼꼼한 수집가','신중한 말투'],
 'T5-L':['지혜로운 연구자','차분한 존댓말'],'T5-1':['대담한 실험가','씩씩한 말투'],'T5-2':['호기심쟁이','질문이 많은 말투'],'T5-3':['장난꾸러기','장난스러운 말투'],'T5-4':['반항적인 발명가','솔직한 말투'],'T5-5':['느긋한 탐험가','여유로운 말투'],
 'T6-L':['신중한 전략가','정중한 존댓말'],'T6-1':['낙천적인 분석가','밝은 말투'],'T6-2':['조용한 계산가','간결한 말투'],'T6-3':['모험적인 관측자','경쾌한 말투'],'T6-4':['냉정한 체스광','무심한 말투'],'T6-5':['든든한 수호자','차분한 존댓말']
};
function hash(text){let n=0;for(const c of text)n=(n*31+c.charCodeAt(0))>>>0;return n;}
export function personalityFor(id,primary='꼼꼼함'){
 const n=hash(id),[secondary,speech]=TRAITS[id]||['차분한 동료','정중한 말투'];
 const rebel=secondary.includes('반항'),prank=secondary==='장난꾸러기';
 const p={id,primary,secondary,speech,social:25+n%71,activity:25+(n*7)%71,patience:20+(n*11)%76,playfulness:prank?95:15+(n*13)%70,
  resistance:rebel?.9:prank?.75:.15+(n%5)*.1,maxHoldMs:rebel?4200:5000+(n%4)*700,resistAfterMs:rebel?1800:2200+(n%3)*300,cooldownMs:2800};
 p.dialogues=Object.freeze(Object.fromEntries(['click','talk','grab','drop','warn','escape','rest','complete'].map(event=>[event,Object.freeze([dialogueFor(p,event,0),dialogueFor(p,event,1)])])));
 return Object.freeze(p);
}
export function dialogueFor(p,event,turn=0){
 const style=p.secondary.includes('반항')?'놓으시죠?':p.playfulness>=90?'킄... 방심했군.':p.activity>65?'우와! 날고 있어요!':'살살 들어 주세요!';
 const lines={
  click:[`${p.secondary}, 여기 있어요.`, '무슨 일이세요?'],talk:['잠깐 이야기할까요?','오늘도 차근차근 해 봐요.'],
  grab:[style,'발밑이 간질간질해요!'],drop:['착지 완료!','다시 바닥이네요.'],
  warn:['이제 내려갈게요!','곧 빠져나갑니다!'],escape:[p.playfulness>=90?'탈출 성공! 헤헤.':'자유다! 잠깐 쉬어요.','이번엔 제가 이겼네요.'],
  rest:['잠깐 숨을 돌려요.','이 자리가 편하네요.'],complete:['완료 기록이 도착했어요!','한 건 마무리됐네요.']
 };
 const pool=lines[event]||lines.talk;return pool[Math.abs(turn)%pool.length];
}
export function holdPhase(p,elapsed,roll){
 if(elapsed>=p.maxHoldMs)return 'release';
 if(roll<p.resistance&&elapsed>=p.resistAfterMs+650)return 'escape';
 if(roll<p.resistance&&elapsed>=p.resistAfterMs)return 'warn';
 return 'hold';
}
export function safeLanding(plan,point,origin,blocked=[]){
 const cells=[...plan.walkable].map(k=>{const [x,y]=k.split(',').map(Number);return {x,y};});
 if(!cells.length)return {...origin};
 const distance=(a,b)=>Math.abs(a.x-b.x)+Math.abs(a.y-b.y);
 const start=cells.reduce((a,b)=>distance(a,origin)<=distance(b,origin)?a:b);
 const reached=new Set([`${start.x},${start.y}`]),queue=[start];
 for(let i=0;i<queue.length;i++)for(const [dx,dy] of [[0,1],[1,0],[0,-1],[-1,0]]){
  const cell={x:queue[i].x+dx,y:queue[i].y+dy},key=`${cell.x},${cell.y}`;
  if(plan.walkable.has(key)&&!reached.has(key)){reached.add(key);queue.push(cell);}
 }
 const occupied=new Set(blocked.map(p=>`${Math.round(p.x)},${Math.round(p.y)}`));
 const free=queue.filter(p=>!occupied.has(`${p.x},${p.y}`));
 return {...(free.length?free:[start]).reduce((a,b)=>distance(a,point)<=distance(b,point)?a:b)};
}
