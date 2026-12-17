import { test } from 'node:test';
import assert from 'node:assert/strict';

import {
  PRIORITIES, STATUSES, TEAMS, escapeHtml, filterTasks, formatTime,
  priorityTone, sortTasks, statusTone, summarize, teamBoard, teamState, validateDraft
} from './board.mjs';

const task = (overrides) => ({
  id: 1, title: '업무', detail: '', team: 'dev', status: '대기',
  priority: '보통', created_at: 1, updated_at: 1, ...overrides
});

test('status and priority tones cover the declared values', () => {
  for (const status of STATUSES) assert.match(statusTone(status), /^(idle|plan|work|review|rework|done|blocked)$/);
  for (const priority of PRIORITIES) assert.match(priorityTone(priority), /^(high|mid|low)$/);
  assert.equal(statusTone('없는 상태'), 'idle');
  assert.equal(priorityTone('없는 우선순위'), 'low');
});

test('escapeHtml neutralizes stored markup and quotes', () => {
  assert.equal(escapeHtml('<script>alert("x")</script>'),
    '&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt;');
  assert.equal(escapeHtml("'&'"), '&#39;&amp;&#39;');
  assert.equal(escapeHtml(null), '');
});

test('validateDraft rejects empty, oversized and unknown values', () => {
  assert.equal(validateDraft({ title: '  ', detail: '', team: 'dev', status: '대기', priority: '보통' }).ok, false);
  assert.equal(validateDraft({ title: 'x'.repeat(121), team: 'dev', status: '대기', priority: '보통' }).ok, false);
  assert.equal(validateDraft({ title: 'x', detail: 'y'.repeat(2001), team: 'dev', status: '대기', priority: '보통' }).ok, false);
  assert.equal(validateDraft({ title: 'x', team: 'nowhere', status: '대기', priority: '보통' }).ok, false);
  assert.equal(validateDraft({ title: 'x', team: 'dev', status: '하는중', priority: '보통' }).ok, false);
  assert.equal(validateDraft({ title: 'x', team: 'dev', status: '대기', priority: '긴급' }).ok, false);
  const invalid = validateDraft({ title: '', team: 'dev', status: '대기', priority: '보통' });
  assert.equal(invalid.errors.title, '업무 제목을 입력하세요');
});

test('validateDraft trims a complete valid draft', () => {
  const result = validateDraft({ title: '  초안 검수  ', detail: '  확인  ', team: 'blog', status: '검토중', priority: '높음' });
  assert.equal(result.ok, true);
  assert.deepEqual(result.value, { title: '초안 검수', detail: '확인', team: 'blog', status: '검토중', priority: '높음' });
});

test('summarize counts every status and high priority work', () => {
  const summary = summarize([
    task({ status: '작업중', priority: '높음' }),
    task({ status: '계획중', priority: '낮음' }),
    task({ status: '완료', priority: '높음' }),
    task({ status: '차단', priority: '보통' })
  ]);
  assert.equal(summary.total, 4);
  assert.equal(summary.active, 2);
  assert.equal(summary.done, 1);
  assert.equal(summary.blocked, 1);
  assert.equal(summary.high, 2);
  assert.equal(summary.counts['작업중'], 1);
});

test('teamState reports the most urgent status present', () => {
  assert.equal(teamState([]), '대기');
  assert.equal(teamState([task({ status: '대기' }), task({ status: '완료' })]), '대기');
  assert.equal(teamState([task({ status: '작업중' }), task({ status: '차단' })]), '차단');
  assert.equal(teamState([task({ status: '완료' })]), '완료');
});

test('teamBoard groups real work per room and keeps the newest title', () => {
  const rooms = teamBoard([
    task({ team: 'dev', status: '작업중', title: '옛 업무', updated_at: 10 }),
    task({ team: 'dev', status: '수정중', title: '새 업무', updated_at: 20 }),
    task({ team: 'qa', status: '차단', title: '재현 실패' })
  ]);
  assert.equal(rooms.length, TEAMS.length);
  const dev = rooms.find((room) => room.id === 'dev');
  assert.equal(dev.total, 2);
  assert.equal(dev.active, 1);
  assert.equal(dev.review, 1);
  assert.equal(dev.state, '수정중');
  assert.equal(dev.latest, '새 업무');
  const qa = rooms.find((room) => room.id === 'qa');
  assert.equal(qa.blocked, 1);
  assert.equal(qa.state, '차단');
  assert.equal(rooms.find((room) => room.id === 'blog').total, 0);
  assert.equal(rooms.find((room) => room.id === 'blog').latest, null);
});

test('sortTasks keeps high priority first and finished work last', () => {
  const ordered = sortTasks([
    task({ id: 1, status: '완료', priority: '높음', updated_at: 99 }),
    task({ id: 2, status: '대기', priority: '낮음', updated_at: 5 }),
    task({ id: 3, status: '작업중', priority: '높음', updated_at: 1 }),
    task({ id: 4, status: '작업중', priority: '보통', updated_at: 2 })
  ]);
  assert.deepEqual(ordered.map((row) => row.id), [3, 4, 2, 1]);
});

test('filterTasks narrows by room and status group', () => {
  const rows = [
    task({ id: 1, team: 'dev', status: '작업중' }),
    task({ id: 2, team: 'dev', status: '완료' }),
    task({ id: 3, team: 'qa', status: '수정중' }),
    task({ id: 4, team: 'qa', status: '차단' })
  ];
  assert.deepEqual(filterTasks(rows, { team: 'dev' }).map((row) => row.id), [1, 2]);
  assert.deepEqual(filterTasks(rows, { status: 'active' }).map((row) => row.id), [1]);
  assert.deepEqual(filterTasks(rows, { status: 'review' }).map((row) => row.id), [3]);
  assert.deepEqual(filterTasks(rows, { team: 'qa', status: 'blocked' }).map((row) => row.id), [4]);
  assert.equal(filterTasks(rows, {}).length, 4);
  assert.equal(filterTasks(rows, { team: 'blog' }).length, 0);
});

test('formatTime prints a padded local timestamp and handles missing values', () => {
  assert.match(formatTime(1764859200), /^\d{2}\/\d{2} \d{2}:\d{2}$/);
  assert.equal(formatTime(0), '기록 없음');
  assert.equal(formatTime(undefined), '기록 없음');
});
