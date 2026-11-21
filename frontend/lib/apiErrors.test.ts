import { test } from 'node:test';
import assert from 'node:assert/strict';
import { describeApiError, formatRetryAfter, formatValidationErrors } from './apiErrors.ts';

const fail = (status: number, detail: unknown) => ({ response: { status, data: { detail } } });

test('422 lists field errors without pydantic prefixes', () => {
  const result = describeApiError(fail(422, [
    { loc: ['body', 'password'], msg: 'Value error, Password must be at least 12 characters', type: 'value_error' },
    { loc: ['body', 'username'], msg: 'Value error, Username must be 3-50 characters', type: 'value_error' },
  ]));
  assert.equal(result.kind, 'validation');
  assert.equal(result.message, 'password: Password must be at least 12 characters · username: Username must be 3-50 characters');
});

test('422 with an unexpected shape still gives a message', () => {
  assert.equal(formatValidationErrors('nope'), 'Please check the information you entered.');
  assert.equal(formatValidationErrors([]), 'Please check the information you entered.');
});

test('429 shows the server message and when to retry', () => {
  const result = describeApiError(fail(429, {
    code: 'RATE_LIMITED', limit: 'login_ip', message: 'Too many sign-in attempts. Please wait and try again.', retry_after_seconds: 125,
  }));
  assert.equal(result.kind, 'rate_limited');
  assert.equal(result.retryAfterSeconds, 125);
  assert.match(result.message, /^Too many sign-in attempts\..* about 3 minutes\.$/);
});

test('429 AI quota is distinguished from rate limiting', () => {
  const result = describeApiError(fail(429, { code: 'AI_QUOTA_EXCEEDED', message: 'Daily limit reached.', retry_after_seconds: 30 }));
  assert.equal(result.kind, 'quota');
  assert.match(result.message, /30 seconds/);
});

test('503 AI unavailable shows the structured message', () => {
  const result = describeApiError(fail(503, { code: 'AI_UNAVAILABLE', reason: 'llm_error', message: 'The AI assistant is temporarily unavailable.' }));
  assert.equal(result.kind, 'ai_unavailable');
  assert.equal(result.message, 'The AI assistant is temporarily unavailable.');
});

test('413, 401/403, 409 and string details', () => {
  assert.equal(describeApiError(fail(413, { code: 'REQUEST_TOO_LARGE', message: 'x' })).kind, 'too_large');
  assert.deepEqual(describeApiError(fail(401, 'Incorrect username or password')), { kind: 'auth', message: 'Incorrect username or password' });
  assert.equal(describeApiError(fail(403, 'Account is disabled')).message, 'Account is disabled');
  assert.equal(describeApiError(fail(409, 'Registration could not be completed with these details.')).kind, 'conflict');
});

test('network errors and unknown errors fall back gracefully', () => {
  assert.equal(describeApiError(new Error('Network Error')).kind, 'network');
  assert.equal(describeApiError(fail(500, undefined), 'Fallback text').message, 'Fallback text');
});

test('retry-after formatting', () => {
  assert.equal(formatRetryAfter(1), '1 second');
  assert.equal(formatRetryAfter(59), '59 seconds');
  assert.equal(formatRetryAfter(60), '1 minute');
  assert.equal(formatRetryAfter(3601), '2 hours');
});
