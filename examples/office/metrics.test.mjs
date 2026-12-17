// office/metrics.test.mjs

import test from 'node:test';
import assert from 'node:assert/strict';
import { displayMetric, frameStats, usageView } from './metrics.mjs';

// Test cases for displayMetric function

test('missing_values', () => {
  assert.strictEqual(displayMetric(null), '확인 불가');
  assert.strictEqual(displayMetric(undefined), '확인 불가');
  assert.strictEqual(displayMetric(NaN), '확인 불가');
  assert.strictEqual(displayMetric(-1), '확인 불가');
});

test('zero_values', () => {
  assert.strictEqual(displayMetric(0), '0');
  assert.strictEqual(displayMetric(0.0), '0');
});

test('positive_values', () => {
  assert.strictEqual(displayMetric(1), '1');
  assert.strictEqual(displayMetric(123.456), '123.456');
});

// Test cases for frameStats function

test('fewer_than_two_timestamps', () => {
  const timestamps = [0];
  const result = frameStats(timestamps);
  assert.strictEqual(result.fps, null);
  assert.strictEqual(result.frameMs, null);
});

test('known_frame_intervals', () => {
  const timestamps = [0, 20, 40];
  const result = frameStats(timestamps);
  assert.strictEqual(result.frameMs, 20);
  assert.strictEqual(result.fps, 50);
});

// Test cases for usageView function

test('partial_data', () => {
  const data = {
    local: {
      calls: 10,
      prompt_tokens: null,
      output_tokens: 20
    },
    reserved_calls: 30,
    reserved_tokens: null
  };
  const result = usageView(data);
  assert.strictEqual(result.localCalls, 10);
  assert.strictEqual(result.localTokens, null);
  assert.strictEqual(result.cloudCalls, 30);
  assert.strictEqual(result.cloudTokens, null);
});

test('complete_data', () => {
  const data = {
    local: {
      calls: 10,
      prompt_tokens: 20,
      output_tokens: 30
    },
    reserved_calls: 40,
    reserved_tokens: 50
  };
  const result = usageView(data);
  assert.strictEqual(result.localCalls, 10);
  assert.strictEqual(result.localTokens, 50);
  assert.strictEqual(result.cloudCalls, 40);
  assert.strictEqual(result.cloudTokens, 50);
});
