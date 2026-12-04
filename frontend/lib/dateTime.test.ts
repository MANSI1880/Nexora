import { test } from 'node:test';
import assert from 'node:assert/strict';
import { formatIstDateTime, formatIstTodayLabel, parseUtcTimestamp } from './dateTime.ts';

test('parseUtcTimestamp appends Z to naive backend ISO strings', () => {
  const naive = parseUtcTimestamp('2026-12-04T11:00:00');
  const explicit = parseUtcTimestamp('2026-12-04T11:00:00Z');
  assert.equal(naive.getTime(), explicit.getTime());
});

test('parseUtcTimestamp preserves explicit timezone offsets', () => {
  const ist = parseUtcTimestamp('2026-12-04T16:30:00+05:30');
  const utc = parseUtcTimestamp('2026-12-04T11:00:00Z');
  assert.equal(ist.getTime(), utc.getTime());
});

test('formatIstDateTime converts UTC timestamps to exact Delhi Asia/Kolkata time', () => {
  assert.equal(formatIstDateTime('2026-12-04T11:04:00'), 'Dec 4, 04:34 PM');
  assert.equal(formatIstDateTime('2026-12-04T11:04:00Z', { includeYear: true }), 'Dec 4, 2026, 04:34 PM');
});

test('formatIstTodayLabel uses Asia/Kolkata date boundary', () => {
  // 2026-12-04 20:00:00 UTC is already Dec 5 01:30 AM in Delhi IST
  assert.equal(formatIstTodayLabel(new Date('2026-12-04T20:00:00Z')), 'Sat, Dec 5, 2026');
});
