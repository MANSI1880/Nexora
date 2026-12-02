import { test } from 'node:test';
import assert from 'node:assert/strict';
import { describeOutcome } from './chatOutcome.ts';

test('clarification and no-match offer an explicit Create Ticket action', () => {
  for (const status of ['needs_clarification', 'no_match', 'resolved']) {
    assert.equal(describeOutcome(status).canCreateTicket, true, status);
  }
  assert.equal(describeOutcome('needs_clarification').label, 'Needs more detail');
  assert.equal(describeOutcome('no_match').label, 'No matching article');
});

test('outcomes that already created a ticket never offer another one', () => {
  assert.equal(describeOutcome('escalated').canCreateTicket, false);
  assert.equal(describeOutcome('pending_approval').canCreateTicket, false);
});

test('pending approval explains that nothing changes until approved', () => {
  const outcome = describeOutcome('pending_approval');
  assert.equal(outcome.color, 'purple');
  assert.match(outcome.ticketNote ?? '', /must approve/);
});

test('answered replies are green (the old badge was always red)', () => {
  assert.equal(describeOutcome('resolved').color, 'green');
});

test('unknown statuses are shown neutrally without a ticket action', () => {
  assert.deepEqual(describeOutcome('something_new'), { label: 'something_new', color: 'gray', canCreateTicket: false });
});
