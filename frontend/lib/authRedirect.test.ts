import { test } from 'node:test';
import assert from 'node:assert/strict';
import { shouldRedirectOnUnauthorized } from './authRedirect.ts';

test('wrong password on login does not trigger the session-expired redirect', () => {
  assert.equal(shouldRedirectOnUnauthorized(401, '/api/auth/login'), false);
  assert.equal(shouldRedirectOnUnauthorized(401, 'http://localhost:8000/api/auth/login'), false);
});

test('401 on registration does not redirect', () => {
  assert.equal(shouldRedirectOnUnauthorized(401, '/api/auth/register'), false);
});

test('401 on an authenticated endpoint redirects to login', () => {
  assert.equal(shouldRedirectOnUnauthorized(401, '/api/tickets'), true);
  assert.equal(shouldRedirectOnUnauthorized(401, '/api/chat'), true);
  assert.equal(shouldRedirectOnUnauthorized(401, '/api/tickets?login=/api/auth/login'), true);
});

test('non-401 errors never redirect', () => {
  assert.equal(shouldRedirectOnUnauthorized(403, '/api/tickets'), false);
  assert.equal(shouldRedirectOnUnauthorized(503, '/api/chat'), false);
  assert.equal(shouldRedirectOnUnauthorized(undefined, undefined), false);
});
