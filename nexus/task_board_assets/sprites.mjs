import {CATALOG} from './characters/catalog.mjs';
export const characterArt=id=>CATALOG[id]||null;
export function spriteFrame(id,direction='front',action='idle',step=0){
  const art=characterArt(id);if(!art)return null;
  const di=Math.max(0,art.directions.indexOf(direction)),ai=Math.max(0,art.actions.indexOf(action));
  return {src:art.sheet,x:(Math.floor(step)%4)*art.frameWidth,y:(di*art.actions.length+ai)*art.frameHeight};
}
export function paintSprite(node,id,direction='front',action='idle',step=0){
  const f=spriteFrame(id,direction,action,step);if(!f)return;
  const key=`${id}:${direction}:${action}:${Math.floor(step)%4}`;
  if(node.dataset.paintKey===key)return;
  node.dataset.paintKey=key;
  if(!node.style.backgroundImage.includes(f.src)) node.style.backgroundImage=`url("./${f.src}")`;
  const art=characterArt(id),scale=32/art.frameWidth;
  node.style.width='32px';node.style.height=`${art.frameHeight*scale}px`;
  node.style.backgroundSize=`${art.steps*32}px ${art.directions.length*art.actions.length*art.frameHeight*scale}px`;
  node.style.backgroundPosition=`-${f.x*scale}px -${f.y*scale}px`;
  if(node.closest?.('.staff-portrait,.portrait-crop')){
    node.style.backgroundImage=`url("./characters/${id}/front-idle-0.png")`;
    node.style.backgroundSize=`32px ${art.frameHeight*scale}px`;
    node.style.backgroundPosition='0px 0px';
  }
  node.dataset.direction=direction;node.dataset.action=action;node.dataset.frame=String(Math.floor(step)%4);
}
export function spriteMarkup(id){
  const art=characterArt(id);if(!art)return '';
  return `<span class="png-sprite" role="img" aria-label="${art.name}" data-sprite-id="${id}"></span>`;
}
