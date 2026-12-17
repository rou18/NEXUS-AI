import {pathBetween} from './tower.mjs';
// Separate visual agents. Never enter blockedFor(), mission records or org roster.
export function createMascots(layer,plan){
  const kinds=['cat','dog','fox','rabbit'],pets=[];
  let visible=true;
  for(let i=0;i<2;i++){
    const kind=kinds[(Number(plan.floorId.slice(1))+i)%4],node=document.createElement('span');
    node.className='office-mascot';node.setAttribute('role','img');node.setAttribute('aria-label',`사무실 ${kind} · 시각 연출`);
    node.style.backgroundImage=`url('./pets/${kind}.png')`;layer.append(node);
    pets.push({node,tile:{...plan.waypoints.rest},path:[],next:0,turn:i,action:0});
  }
  return {setVisible(value){visible=value;for(const p of pets)p.node.hidden=!value;},tick(now,dt,actors,lowSpec){
    if(!visible)return;
    for(const p of pets){
      if(p.path.length){
        const n=p.path[0],dx=n.x-p.tile.x,dy=n.y-p.tile.y,dist=Math.hypot(dx,dy),travel=dt*1.35;
        if(dist<=travel){p.tile={...n};p.path.shift();}else{p.tile.x+=dx/dist*travel;p.tile.y+=dy/dist*travel;}
        p.action=p.path.length?1:actors.some(a=>Math.hypot(a.tile.x-p.tile.x,a.tile.y-p.tile.y)<1.8)?3:0;
      }else if(now>p.next){
        p.turn++;p.next=now+5000+(p.turn%3)*1000;p.action=p.turn%3===0?2:0;
        if(p.action!==2){
          const person=actors[p.turn%Math.max(1,actors.length)];
          const candidates=person?[{x:Math.round(person.tile.x)+1,y:Math.round(person.tile.y)},{x:Math.round(person.tile.x)-1,y:Math.round(person.tile.y)}]:[];
          candidates.push(plan.waypoints[p.turn%2?'rest':'plant']);
          for(const goal of candidates){const path=pathBetween(plan,p.tile,goal);if(path?.length){p.path=path;break;}}
        }
      }
      p.node.style.left=`${Math.round((p.tile.x+.5)*16)}px`;p.node.style.top=`${Math.round((p.tile.y+1)*16)}px`;
      p.node.style.zIndex=String(Math.round((p.tile.y+1)*160));
      p.node.style.backgroundPosition=`-${(lowSpec?0:Math.floor(now/240)%4)*16}px -${p.action*16}px`;
      p.node.dataset.action=['idle','walk','sleep','greet'][p.action];
    }
  }};
}
