import type { BadgeColor } from '../components/ui/Badge';

export const STAFF_STATUS_TRANSITIONS: Record<string, string[]> = {
  OPEN: ['IN_PROGRESS', 'RESOLVED', 'CLOSED'],
  IN_PROGRESS: ['OPEN', 'RESOLVED', 'CLOSED'],
  APPROVED: ['IN_PROGRESS', 'RESOLVED', 'CLOSED'],
  REJECTED: ['CLOSED'],
  RESOLVED: ['OPEN', 'CLOSED'],
  CLOSED: [],
  PENDING_APPROVAL: [],
};

export function getTicketStatusColor(status: string): BadgeColor {
  switch (status.toUpperCase()) {
    case 'OPEN':
      return 'blue';
    case 'IN_PROGRESS':
      return 'yellow';
    case 'PENDING_APPROVAL':
      return 'purple';
    case 'APPROVED':
    case 'RESOLVED':
      return 'emerald';
    case 'REJECTED':
      return 'red';
    case 'CLOSED':
    default:
      return 'gray';
  }
}

export function getTicketStatusDotClass(status: string): string {
  switch (status.toUpperCase()) {
    case 'OPEN':
      return 'bg-blue-600';
    case 'IN_PROGRESS':
      return 'bg-amber-500';
    case 'PENDING_APPROVAL':
      return 'bg-violet-600';
    case 'APPROVED':
    case 'RESOLVED':
      return 'bg-emerald-600';
    case 'REJECTED':
      return 'bg-red-600';
    case 'CLOSED':
    default:
      return 'bg-slate-400';
  }
}

export function formatTicketStatus(status: string, isEmployee: boolean = false): string {
  switch (status.toUpperCase()) {
    case 'PENDING_APPROVAL':
      return isEmployee ? 'Pending Admin Approval' : 'Pending Approval';
    case 'IN_PROGRESS':
      return 'In Progress';
    case 'OPEN':
      return 'Open';
    case 'APPROVED':
      return 'Approved';
    case 'REJECTED':
      return 'Rejected';
    case 'RESOLVED':
      return 'Resolved';
    case 'CLOSED':
      return 'Closed';
    default:
      return status;
  }
}

export function getTicketPriorityColor(priority: string): BadgeColor {
  switch (priority.toUpperCase()) {
    case 'HIGH':
    case 'CRITICAL':
      return 'red';
    case 'MEDIUM':
      return 'yellow';
    case 'LOW':
      return 'blue';
    default:
      return 'gray';
  }
}

export function formatTicketPriority(priority: string): string {
  const lower = (priority || '').trim().toLowerCase();
  if (!lower) return 'Medium';
  return lower.charAt(0).toUpperCase() + lower.slice(1);
}

function humanizeToken(raw: string): string {
  return raw
    .trim()
    .replace(/[_-]+/g, ' ')
    .replace(/\s+/g, ' ')
    .replace(/\b\w/g, (c) => c.toUpperCase());
}

function capitalizeSentence(raw: string): string {
  const trimmed = raw.trim();
  if (!trimmed) return '';
  return trimmed.charAt(0).toUpperCase() + trimmed.slice(1);
}

const KNOWN_ACTION_LABELS: Record<string, string> = {
  software_access: 'Software Access',
  application_access: 'Application Access',
  hardware_request: 'Hardware Request',
  account_unlock: 'Account Unlock',
  ticket_creation: 'Support Request',
  vpn_troubleshooting: 'VPN Troubleshooting',
  password_reset: 'Password Reset',
  email_issue: 'Email Support',
  general_it_support: 'IT Support',
};

export function formatIntentLabel(intent: string): string {
  const key = intent.trim().toLowerCase();
  return KNOWN_ACTION_LABELS[key] || humanizeToken(intent);
}

export function formatTicketTitle(rawTitle: string): string {
  const trimmed = (rawTitle || '').trim();
  if (!trimmed) return 'Untitled Ticket';

  const aiPrefixMatch = trimmed.match(/^(Approval request|Support request)\s*\(([^)]+)\):\s*(.+)$/i);
  if (aiPrefixMatch) {
    const intentLabel = formatIntentLabel(aiPrefixMatch[2]);
    const subject = capitalizeSentence(aiPrefixMatch[3]);
    return subject ? `${intentLabel} — ${subject}` : intentLabel;
  }

  const escalatedMatch = trimmed.match(/^Escalated:\s*(.+)$/i);
  if (escalatedMatch) {
    return capitalizeSentence(escalatedMatch[1]) || 'Escalated Support Request';
  }

  return capitalizeSentence(trimmed);
}

export interface ParsedTicketDescription {
  isStructured: boolean;
  originalMessage: string;
  requestedAction?: string;
  extractedTargets: { label: string; value: string }[];
  aiAssessment?: string;
  rawFallback: string;
}

export function parseTicketDescription(rawDesc: string): ParsedTicketDescription {
  const text = (rawDesc || '').trim();
  if (!text) {
    return {
      isStructured: false,
      originalMessage: '',
      extractedTargets: [],
      rawFallback: '',
    };
  }

  const hasMarkers =
    /^Employee message:/m.test(text) ||
    /^Requested action:/m.test(text) ||
    /^Extracted details:/m.test(text) ||
    /^Assistant response:/m.test(text);

  if (!hasMarkers) {
    return {
      isStructured: false,
      originalMessage: '',
      extractedTargets: [],
      rawFallback: text,
    };
  }

  const empMatch = text.match(
    /Employee message:\s*\n([\s\S]*?)(?=\n\n(?:Requested action:|Extracted details:|Assistant response:)|$)/
  );
  const actionMatch = text.match(/^Requested action:\s*(.+)$/m);
  const detailsMatch = text.match(/^Extracted details:\s*(.+)$/m);
  const assistantMatch = text.match(/Assistant response:\s*\n([\s\S]*)$/);

  const extractedTargets: { label: string; value: string }[] = [];
  if (detailsMatch && detailsMatch[1]) {
    for (const pair of detailsMatch[1].split(',')) {
      const idx = pair.indexOf(':');
      if (idx > 0) {
        const key = pair.slice(0, idx).trim();
        const val = pair.slice(idx + 1).trim();
        if (key && val) {
          extractedTargets.push({ label: humanizeToken(key), value: val });
        }
      }
    }
  }

  return {
    isStructured: true,
    originalMessage: empMatch ? empMatch[1].trim() : '',
    requestedAction: actionMatch ? formatIntentLabel(actionMatch[1].trim()) : undefined,
    extractedTargets,
    aiAssessment: assistantMatch ? assistantMatch[1].trim() : undefined,
    rawFallback: text,
  };
}
