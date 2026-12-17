// Original 2F garden workshop. One cell = 16 source pixels. No live state.
export function developmentMap() {
  const props=[];
  const add=(id,art,x,y,w,h,label,extra={})=>props.push({id,kind:art,art,x,y,w,h,label,solid:true,room:'office',...extra});
  for(let x=0;x<28;x++) add(`wall-${x}`,'wall',x,0,1,1,'이끼 돌벽',{artW:16,artH:40});
  for(let y=1;y<15;y++) for(const x of [0,27]) add(`edge-${x}-${y}`,'stone',x,y,1,1,'돌 경계',{artW:16,artH:16});
  for(let x=1;x<27;x++) add(`south-${x}`,'stone',x,14,1,1,'돌 경계',{artW:16,artH:16});
  for(const x of [1,9,18,26]) add(`pillar-${x}`,'pillar',x,0,1,1,'원목 기둥',{artW:16,artH:48});
  for(const x of [3,12,21]) add(`window-${x}`,'window',x,0,3,1,'숲이 보이는 창문',{artW:48,artH:40});
  for(const x of [7,17,25]) add(`lantern-${x}`,'lantern',x,0,1,1,'벽걸이 랜턴',{artW:16,artH:24});
  for(const [i,[x,y]] of [[2,2],[7,2],[12,2],[2,6],[7,6],[12,6]].entries())
    add(`desk-${i}`,'desk',x,y,3,2,`${i+1}번 듀얼 모니터 작업대`,{artW:48,artH:48,desk:i});
  add('server-a','rack',16,2,2,2,'로컬 서버 랙',{artW:32,artH:56});
  add('server-b','rack',19,2,2,2,'개발 서버 랙',{artW:32,artH:56});
  add('review','board',16,6,3,2,'코드 검토 게시판',{artW:48,artH:48});
  add('books','shelf',22,2,2,2,'개발 자료 책장',{artW:32,artH:48});
  add('chest','chest',23,8,2,1,'부품 보관 상자',{artW:32,artH:24});
  add('sofa','sofa',21,5,3,1,'정원 휴식 벤치',{artW:48,artH:32});
  add('coffee','coffee',25,2,2,1,'커피 머신',{artW:32,artH:40});
  add('meetingTable','table',20,10,3,2,'개발 회의 테이블',{artW:48,artH:40});
  add('chairA','chair',19,11,1,1,'회의 의자',{artW:16,artH:24,solid:false});
  add('chairB','chair',23,11,1,1,'회의 의자',{artW:16,artH:24,solid:false});
  add('elevator','elevator',25,11,2,3,'엘리베이터',{artW:48,artH:64,solid:false});
  for(const [i,[x,y]] of [[1,9],[6,1],[15,1],[25,6],[18,10]].entries())
    add(`plant-${i}`,'plant',x,y,1,1,'작은 화분',{artW:16,artH:32});
  for(const [i,[x,y]] of [[2,11],[4,10],[12,10],[15,12],[24,6],[7,13],[17,13]].entries())
    add(`flowers-${i}`,'flowers',x,y,1,1,'정원 꽃',{artW:16,artH:20,solid:false});
  const tiles=Array.from({length:15},(_,y)=>Array.from({length:28},(_,x)=> {
    if(x===0||x===27||y===0||y===14)return 'stone';
    if([5,9,12].includes(y)||[5,10,15,19,24].includes(x))return 'path';
    if(x>=20&&y>=9)return 'planks';
    return `grass${(x*7+y*11)%4}`;
  }));
  const walkable=new Set();
  for(let y=1;y<14;y++)for(let x=1;x<27;x++)walkable.add(`${x},${y}`);
  for(const p of props.filter(p=>p.solid))for(let y=p.y;y<p.y+p.h;y++)for(let x=p.x;x<p.x+p.w;x++)walkable.delete(`${x},${y}`);
  return {pixelArt:true,tiles,props,walkable,
    rooms:[
      {id:'office',kind:'office',name:'개발 작업장',x:1,y:1,w:18,h:9},
      {id:'rest',kind:'rest',name:'정원 라운지',x:20,y:1,w:7,h:8},
      {id:'meeting',kind:'meeting',name:'코드 회의',x:19,y:9,w:6,h:5},
      {id:'corridor',kind:'corridor',name:'흙길',x:1,y:10,w:18,h:4}],
    waypoints:{coffee:{x:25,y:3},rest:{x:22,y:6},plant:{x:24,y:6},meeting:{x:19,y:11},corridor:{x:9,y:12},chat:{x:22,y:7},elevator:{x:26,y:12},board:{x:17,y:8}}};
}

export const FLOOR_DESKS = {
  F1:[[2,7],[6,7],[10,7],[2,10],[6,10],[10,10]],
  F2:[[2,2],[7,2],[12,2],[2,6],[7,6],[12,6]],
  F3:[[3,3],[8,3],[13,3],[3,8],[8,8],[13,8]],
  F4:[[2,2],[8,2],[14,2],[2,8],[8,8],[14,8]],
  F5:[[2,3],[7,3],[12,3],[2,9],[7,9],[12,9]],
  F6:[[2,2],[6,2],[10,2],[2,7],[6,7],[10,7]],
  F7:[[12,3]]
};
const ART_SIZE={desk:[48,48],writing:[48,48],rack:[32,56],board:[48,48],shelf:[32,48],chest:[32,24],plant:[16,32],flowers:[16,20],sofa:[48,32],table:[48,40],chair:[16,24],coffee:[32,40],elevator:[48,64],camera:[32,48],light:[16,48],backdrop:[80,64],mic:[32,48],testbed:[48,40],scope:[48,48],market:[64,48],dashboard:[80,48],ceodesk:[80,48]};

export function pixelFloor(floorId) {
  if(floorId==='F2')return developmentMap();
  const plan=developmentMap();
  plan.props=plan.props.filter(p=>/^(wall|edge|south|pillar|window|lantern)-/.test(p.id));
  for(const p of plan.props)if(p.kind==='wall')p.label=`${floorId} 돌벽`;
  const add=(art,x,y,w,h,label,extra={})=>{
    const [artW,artH]=ART_SIZE[art];
    plan.props.push({id:`${art}-${plan.props.length}`,kind:art,art,x,y,w,h,label,artW,artH,solid:true,room:'office',...extra});
  };
  FLOOR_DESKS[floorId].forEach(([x,y],i)=>add(floorId==='F3'?'writing':'desk',x,y,3,2,`${i+1}번 작업대`,{desk:i}));
  const layouts={
    F1:[['backdrop',2,2,5,3,'촬영 배경과 소품'],['camera',9,3,2,2,'촬영 카메라·삼각대'],['light',8,2,1,2,'스튜디오 조명'],['light',12,2,1,2,'보조 조명'],['mic',16,2,2,2,'방음 녹음 부스'],['board',20,3,3,2,'촬영 콘티'],['chest',16,8,2,1,'촬영 소품함'],['sofa',20,7,3,1,'출연자 대기석']],
    F3:[['shelf',2,1,2,1,'문학 서가'],['shelf',6,1,2,1,'자료 서가'],['shelf',10,1,2,1,'키워드 자료'],['shelf',14,1,2,1,'출판 서가'],['shelf',18,4,2,2,'자료 조사 서가'],['shelf',18,8,2,2,'기록 보관'],['sofa',22,3,3,1,'독서 소파'],['writing',22,7,3,2,'자료 조사 책상'],['plant',25,5,1,1,'독서실 화분']],
    F4:[['board',4,5,3,2,'오류 재현 게시판'],['board',11,5,3,2,'인수 기준 게시판'],['dashboard',20,2,5,2,'테스트 결과 모니터'],['testbed',20,6,3,2,'결과물 검사대'],['chest',24,8,2,1,'검수 완료 보관함'],['rack',17,5,2,2,'검증 장비']],
    F5:[['scope',3,6,3,2,'성능 계측기'],['scope',9,6,3,2,'자원 측정기'],['testbed',19,2,3,2,'통합 테스트 베드'],['testbed',23,5,3,2,'기능 실행 테스트 베드'],['rack',16,3,2,2,'실험 서버'],['dashboard',18,8,5,2,'성능 측정 모니터']],
    F6:[['market',15,2,4,2,'시장 분석 월'],['market',21,2,4,2,'온체인·시장 분석'],['market',16,6,4,2,'모의 거래 관제 · 거래 기능 없음'],['table',20,9,3,2,'전략 검토 회의'],['chair',19,10,1,1,'전략 회의석'],['chair',23,10,1,1,'전략 회의석'],['shelf',24,7,2,2,'리스크 자료']],
    F7:[['ceodesk',2,2,5,2,'대표 원목 책상'],['dashboard',11,1,5,1,'전사 현황 모니터'],['sofa',3,7,3,1,'응접 소파'],['sofa',3,10,3,1,'방문객 소파'],['table',7,8,3,2,'응접 테이블'],['table',17,7,3,2,'총괄 회의 테이블'],['chair',16,8,1,1,'회의석'],['chair',20,8,1,1,'회의석'],['chair',8,5,1,1,'실제 승인 요청 대기석'],['chair',9,5,1,1,'승인 대기석'],['shelf',22,2,2,2,'전사 기록'],['plant',17,4,1,1,'대표실 화분']]
  };
  for(const item of layouts[floorId])add(...item,{solid:item[0]!=='chair'});
  add('coffee',25,1,2,1,'커피 머신');add('plant',25,9,1,1,'화분');
  add('elevator',25,11,2,3,'엘리베이터',{solid:false});
  const f=Number(floorId.slice(1));
  plan.rooms=[{id:'office',kind:'office',name:'작업 공간',x:1,y:1,w:16+f,h:10},
    {id:'rest',kind:'rest',name:'휴게 공간',x:20,y:1,w:7,h:2+f},
    {id:'meeting',kind:'meeting',name:'협업 공간',x:19,y:4+f,w:8,h:10-f},
    {id:'corridor',kind:'corridor',name:'이동 통로',x:1,y:12,w:26,h:2}];
  plan.tiles=Array.from({length:15},(_,y)=>Array.from({length:28},(_,x)=>{
    if(x===0||x===27||y===0||y===14)return 'stone';
    if(f===1)return y<6&&x<19?'studio':y===6||x===18?'path':'planks';
    if(f===3)return x>=20?'rug':y===6||x===17?'path':'planks';
    if(f===4)return y===7||x===18?'path':x<18?'lab':'planks';
    if(f===5)return x>=18||y===8?'lab':'stone';
    if(f===6)return x>=15?'rug':y===6||y===11?'path':'planks';
    return x<11?'darkwood':x>20?'rug':'planks';
  }));
  plan.walkable=new Set();
  for(let y=1;y<14;y++)for(let x=1;x<27;x++)plan.walkable.add(`${x},${y}`);
  for(const p of plan.props.filter(p=>p.solid))for(let y=p.y;y<p.y+p.h;y++)for(let x=p.x;x<p.x+p.w;x++)plan.walkable.delete(`${x},${y}`);
  plan.waypoints={coffee:{x:25,y:2},rest:{x:24,y:10},plant:{x:24,y:9},meeting:{x:23,y:12},corridor:{x:9,y:12},chat:{x:24,y:12},elevator:{x:26,y:12},board:{x:18,y:12}};
  return plan;
}

export function renderPixelMap(plate,plan) {
  const canvas=document.createElement('canvas');
  canvas.width=448;canvas.height=240;canvas.className='pixel-terrain';
  canvas.setAttribute('aria-label','잔디와 흙길로 이어진 개발팀 정원 사무실');
  plate.append(canvas);
  const context=canvas.getContext('2d');context.imageSmoothingEnabled=false;
  for(const name of new Set(plan.tiles.flat())) {
    const image=new Image();image.src=`./pixel-world/${name}.png`;
    image.onload=()=>plan.tiles.forEach((row,y)=>row.forEach((tile,x)=>{if(tile===name)context.drawImage(image,x*16,y*16)}));
  }
  for(const p of plan.props) {
    const image=document.createElement('img');
    image.src=`./pixel-world/${p.art}.png`;image.alt=p.label;image.title=p.label;
    image.className='pixel-object';image.dataset.prop=p.id;
    const depth=(p.y+p.h)*16;
    image.style.cssText=`left:${p.x*16}px;top:${depth-p.artH}px;width:${p.artW}px;height:${p.artH}px;z-index:${Math.round(depth*10)};`;
    plate.append(image);
    if(Number.isInteger(p.desk)){
      const personal=image.cloneNode();personal.src=`./pixel-world/personal-${plan.floorId}-${p.desk}.png`;
      personal.alt=`${p.desk+1}번 직원 개인 소품`;personal.dataset.prop=`personal-${p.desk}`;
      personal.style.zIndex=String(Math.round(depth*10)+1);plate.append(personal);
    }
  }
  for(let i=0;i<14;i++){
    const leaves=document.createElement('img');leaves.src=`./pixel-world/canopy${i%3}.png`;leaves.alt='';leaves.className='pixel-object wall-canopy';
    leaves.style.cssText=`left:${i*32}px;top:-33px;width:32px;height:48px;z-index:200;`;plate.append(leaves);
  }
}
