import test from 'node:test';
import assert from 'node:assert/strict';
import {displayMetric,frameStats,usageView} from './office/metrics.mjs';
test('unknown usage is not fabricated zero and actual zero is retained',()=>{
  for(const v of [null,undefined,NaN,-1])assert.equal(displayMetric(v),'확인 불가');
  assert.equal(displayMetric(0),'0');
  assert.deepEqual(usageView({}),{localCalls:null,localTokens:null,cloudCalls:null,cloudTokens:null});
  assert.deepEqual(usageView({local:{calls:2,prompt_tokens:10,output_tokens:5},reserved_calls:0,reserved_tokens:0}),
    {localCalls:2,localTokens:15,cloudCalls:0,cloudTokens:0});
  assert.equal(usageView({local:{prompt_tokens:10}}).localTokens,null);
});
test('frame measurement derives from real sample intervals',()=>{
  assert.deepEqual(frameStats([]),{fps:null,frameMs:null});
  assert.deepEqual(frameStats([10]),{fps:null,frameMs:null});
  const measured=frameStats([0,20,40]);assert.equal(measured.frameMs,20);assert.equal(measured.fps,50);
});
