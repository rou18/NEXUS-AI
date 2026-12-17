import test from 'node:test';
import assert from 'node:assert/strict';
import {OFFLINE_ROSTER} from './roster.mjs';
import {spriteFrame, characterArt, paintSprite} from './sprites.mjs';
// Public alpha: character sprite PNGs are excluded because redistribution rights
// were not confirmed. Catalog metadata and CSS placement remain verified here.
test('each organization ID has catalog metadata and 4-direction actions',()=>{
  const hashes=new Set();
  for(const p of OFFLINE_ROSTER){
    const art=characterArt(p.id);assert.ok(art,p.id);hashes.add(art.sha256);
    for(const dir of art.directions)for(const action of art.actions){
      const values=[];
      for(let step=0;step<4;step++)values.push(spriteFrame(p.id,dir,action,step));
      assert.equal(new Set(values.map(f=>`${f.x},${f.y}`)).size,4);
    }
  }
  assert.equal(hashes.size,37);assert.equal(characterArt('../evil'),null);
});

test('static inventory and directory portraits load one frame instead of a complete animation atlas',()=>{
  const node={dataset:{},style:{backgroundImage:''},closest:()=>true};
  paintSprite(node,'HQ-0');
  assert.ok(node.style.backgroundImage.endsWith('characters/HQ-0/front-idle-0.png")'));
  assert.equal(node.style.backgroundSize,'32px 40px');
  assert.equal(node.style.backgroundPosition,'0px 0px');
});

test('high resolution catalog metadata keeps the existing logical map footprint',()=>{
  for(const p of OFFLINE_ROSTER){
    const art=characterArt(p.id);
    assert.equal(art.frameWidth,128,p.id);
    assert.equal(art.frameHeight,160,p.id);
    const node={dataset:{},style:{backgroundImage:''}};
    paintSprite(node,p.id,'right','walk',2);
    assert.equal(node.style.width,'32px');assert.equal(node.style.height,'40px');
    assert.equal(node.style.backgroundSize,'128px 1120px');
    assert.equal(node.style.backgroundPosition,'-64px -880px');
  }
});
