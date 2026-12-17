import test from 'node:test';
import assert from 'node:assert/strict';
import {matchingPeople} from './encyclopedia.mjs';
import {buildCharacters} from './tower.mjs';
import {OFFLINE_ROSTER} from './roster.mjs';
test('offline encyclopedia searches identity, profession, personality and original design',()=>{
 const rows=buildCharacters(OFFLINE_ROSTER),before=structuredClone(rows);
 assert.equal(matchingPeople(rows,'','T2').length,6);
 assert.equal(matchingPeople(rows,'HQ-0','')[0].id,'HQ-0');
 assert.equal(matchingPeople(rows,'가면','')[0].id,'HQ-0');
 assert.ok(matchingPeople(rows,'백엔드','T2').length);
 assert.equal(matchingPeople(rows,'unknown employee','').length,0);
 assert.deepEqual(rows,before);
});
