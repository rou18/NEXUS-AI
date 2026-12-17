import test from 'node:test';
import assert from 'node:assert/strict';
import { initialState, updateStatus, updateTask, updateDetails, updateTimeline } from './state.mjs';

test('initialState should have correct initial values', () => {
  assert.deepStrictEqual(initialState, {
    status: 'connecting',
    team: 'NEXUS AI 팀',
    task: '확인 불가',
    details: '미확인',
    timeline: '미확인'
  });
});

test('updateStatus should update the status correctly', () => {
  const newState = updateStatus('connected');
  assert.deepStrictEqual(newState, {
    status: 'connected',
    team: 'NEXUS AI 팀',
    task: '확인 불가',
    details: '미확인',
    timeline: '미확인'
  });
});

test('updateTask should update the task correctly', () => {
  const newState = updateTask('업무 확인 중');
  assert.deepStrictEqual(newState, {
    status: 'connecting',
    team: 'NEXUS AI 팀',
    task: '업무 확인 중',
    details: '미확인',
    timeline: '미확인'
  });
});

test('updateDetails should update the details correctly', () => {
  const newState = updateDetails('상세 정보 확인 중');
  assert.deepStrictEqual(newState, {
    status: 'connecting',
    team: 'NEXUS AI 팀',
    task: '확인 불가',
    details: '상세 정보 확인 중',
    timeline: '미확인'
  });
});

test('updateTimeline should update the timeline correctly', () => {
  const newState = updateTimeline('타임라인 확인 중');
  assert.deepStrictEqual(newState, {
    status: 'connecting',
    team: 'NEXUS AI 팀',
    task: '확인 불가',
    details: '미확인',
    timeline: '타임라인 확인 중'
  });
});