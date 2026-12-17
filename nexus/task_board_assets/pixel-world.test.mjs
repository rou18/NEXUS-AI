import test from 'node:test';
import assert from 'node:assert/strict';
import {floorPlan, buildCharacters, pathBetween} from './tower.mjs';
import {OFFLINE_ROSTER} from './roster.mjs';
import {existsSync, readFileSync} from 'node:fs';

test('all seven floors have PNG maps and independently placed workstations', () => {
  const signatures=[];
  for(let f=1;f<=7;f++) {
    const plan=floorPlan(`F${f}`);assert.equal(plan.pixelArt,true,`F${f}`);
    signatures.push(JSON.stringify(plan.props.filter(p=>p.desk!==undefined).map(p=>[p.x,p.y])));
    for(const p of plan.props) assert.ok(existsSync(new URL(`./pixel-world/${p.art}.png`,import.meta.url)),p.art);
  }
  assert.equal(new Set(signatures).size,7);
});

test('2F uses original PNG terrain and solid furniture with reachable stations', () => {
  const plan = floorPlan('F2');
  assert.equal(plan.pixelArt, true);
  assert.equal(plan.tiles.length, 15);
  assert.ok(plan.tiles.every(row => row.length === 28));
  for (const tile of new Set(plan.tiles.flat())) {
    const path = new URL(`./pixel-world/${tile}.png`, import.meta.url);
    assert.ok(existsSync(path), tile);
    const png = readFileSync(path);
    assert.equal(png.readUInt32BE(16), 16);
    assert.equal(png.readUInt32BE(20), 16);
  }
  for (const prop of plan.props) assert.ok(existsSync(new URL(`./pixel-world/${prop.art}.png`, import.meta.url)), prop.id);
  for (let x=0;x<28;x++) for(const y of [0,14]) assert.ok(!plan.walkable.has(`${x},${y}`));
  for (const person of buildCharacters(OFFLINE_ROSTER).filter(p=>p.floorId==='F2')) {
    for (const [name,point] of Object.entries(plan.waypoints)) {
      const path = pathBetween(plan,person.seat,point);
      assert.ok(path?.length, `${person.id} -> ${name}`);
      assert.ok(path.every(p=>plan.walkable.has(`${p.x},${p.y}`)));
    }
  }
});
