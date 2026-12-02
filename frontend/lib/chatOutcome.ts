import type { BadgeColor } from '../components/ui/Badge';
import type { ChatStatus } from '../types/api';

export interface ChatOutcome {
  label: string;
  color: BadgeColor;
  // Show the explicit "Create Ticket" action (only when no ticket was created for this reply).
  canCreateTicket: boolean;
  ticketNote?: string;
}

const OUTCOMES: Record<ChatStatus, ChatOutcome> = {
  resolved: { label: 'Answered', color: 'green', canCreateTicket: true },
  needs_clarification: { label: 'Needs more detail', color: 'yellow', canCreateTicket: true },
  no_match: { label: 'No matching article', color: 'gray', canCreateTicket: true },
  escalated: { label: 'Ticket opened', color: 'blue', canCreateTicket: false, ticketNote: 'IT support will follow up.' },
  pending_approval: {
    label: 'Awaiting approval',
    color: 'purple',
    canCreateTicket: false,
    ticketNote: 'An IT administrator must approve this before anything is changed.',
  },
};

export function describeOutcome(status: string): ChatOutcome {
  return OUTCOMES[status as ChatStatus] ?? { label: status, color: 'gray', canCreateTicket: false };
}
