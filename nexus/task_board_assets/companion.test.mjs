import test from 'node:test';
import assert from 'node:assert/strict';
import {greeting,replyFor,shouldPrompt} from './companion.mjs';
test('assistant uses local time, real summary and nonrepeating templates',()=>{
 assert.match(greeting({hour:8}),/아침/);assert.match(greeting({hour:20}),/고생/);
 assert.match(greeting({hour:14,running:2}),/진행 중/);
 assert.notEqual(greeting({hour:8,last:'좋은 아침이에요! 오늘은 어떤 업무부터 시작할까요?'}),'좋은 아침이에요! 오늘은 어떤 업무부터 시작할까요?');
 assert.match(replyFor('기분 좋아'),/좋/);assert.match(replyFor('업무'),/업무/);
 assert.equal(shouldPrompt({dnd:true,hidden:false,now:1000,last:0,interval:10}),false);
 assert.equal(shouldPrompt({dnd:false,hidden:true,now:1000,last:0,interval:10}),false);
 assert.equal(shouldPrompt({dnd:false,hidden:false,now:1000,last:0,interval:100}),true);
});
