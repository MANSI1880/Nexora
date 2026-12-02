import { test } from 'node:test';
import assert from 'node:assert/strict';
import { formatTicketTitle, parseTicketDescription } from './ticketStatus.ts';

test('formatTicketTitle turns machine approval prefix into readable title', () => {
  assert.equal(formatTicketTitle('Approval request (software_access): jira'), 'Software Access — Jira');
  assert.equal(
    formatTicketTitle('Approval request (hardware_request): need a new monitor'),
    'Hardware Request — Need a new monitor'
  );
});

test('formatTicketTitle cleans Escalated prefix into capitalized subject', () => {
  assert.equal(
    formatTicketTitle('Escalated: i have problem connecting to vpn'),
    'I have problem connecting to vpn'
  );
});

test('parseTicketDescription parses structured backend ticket description', () => {
  const raw = [
    'Employee message:\nI need access to Jira for sprint planning.',
    'Requested action: software_access',
    'Extracted details: software_name: Jira',
    "Assistant response:\nI've opened an approval request for Jira.",
  ].join('\n\n');

  const parsed = parseTicketDescription(raw);
  assert.equal(parsed.isStructured, true);
  assert.equal(parsed.originalMessage, 'I need access to Jira for sprint planning.');
  assert.equal(parsed.requestedAction, 'Software Access');
  assert.deepEqual(parsed.extractedTargets, [{ label: 'Software Name', value: 'Jira' }]);
  assert.equal(parsed.aiAssessment, "I've opened an approval request for Jira.");
});

test('parseTicketDescription falls back cleanly for plain user-written descriptions', () => {
  const parsed = parseTicketDescription('Paper tray 2 is jammed on 3rd floor printer.');
  assert.equal(parsed.isStructured, false);
  assert.equal(parsed.rawFallback, 'Paper tray 2 is jammed on 3rd floor printer.');
});
