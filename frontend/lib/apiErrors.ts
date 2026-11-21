// Turns API errors (axios-style) into one readable message. Pure, so it is unit-tested without a browser.

export type ApiErrorKind =
  | 'validation'
  | 'rate_limited'
  | 'quota'
  | 'ai_unavailable'
  | 'too_large'
  | 'conflict'
  | 'auth'
  | 'network'
  | 'unknown';

export interface DescribedError {
  kind: ApiErrorKind;
  message: string;
  retryAfterSeconds?: number;
}

interface ErrorLike {
  response?: { status?: number; data?: { detail?: unknown } };
}

interface StructuredDetail {
  code?: unknown;
  message?: unknown;
  retry_after_seconds?: unknown;
}

function isStructured(detail: unknown): detail is StructuredDetail {
  return typeof detail === 'object' && detail !== null && !Array.isArray(detail);
}

function fieldName(loc: unknown): string | null {
  if (!Array.isArray(loc) || loc.length === 0) return null;
  const last = loc[loc.length - 1];
  return typeof last === 'string' && !['body', 'query'].includes(last) ? last : null;
}

// Pydantic prefixes custom validator messages with "Value error, ".
function cleanMessage(msg: string): string {
  return msg.replace(/^Value error, /, '');
}

export function formatValidationErrors(detail: unknown): string {
  if (!Array.isArray(detail)) return 'Please check the information you entered.';
  const messages = detail
    .filter((item): item is { loc?: unknown; msg: string } => typeof item?.msg === 'string')
    .map((item) => {
      const field = fieldName(item.loc);
      const msg = cleanMessage(item.msg);
      return field ? `${field.replace(/_/g, ' ')}: ${msg}` : msg;
    });
  return messages.length > 0 ? messages.slice(0, 3).join(' · ') : 'Please check the information you entered.';
}

export function formatRetryAfter(seconds: number): string {
  if (seconds < 60) return `${seconds} second${seconds === 1 ? '' : 's'}`;
  const minutes = Math.ceil(seconds / 60);
  if (minutes < 60) return `${minutes} minute${minutes === 1 ? '' : 's'}`;
  const hours = Math.ceil(minutes / 60);
  return `${hours} hour${hours === 1 ? '' : 's'}`;
}

export function describeApiError(error: unknown, fallback = 'Something went wrong. Please try again.'): DescribedError {
  const response = (error as ErrorLike | null)?.response;
  if (!response) {
    return { kind: 'network', message: 'Unable to reach Nexora. Check your connection and try again.' };
  }
  const status = response.status ?? 0;
  const detail = response.data?.detail;

  if (status === 422) {
    return { kind: 'validation', message: formatValidationErrors(detail) };
  }

  const structured = isStructured(detail) ? detail : null;
  const serverMessage =
    typeof detail === 'string' ? detail : typeof structured?.message === 'string' ? structured.message : null;

  if (status === 429) {
    const retry = typeof structured?.retry_after_seconds === 'number' ? structured.retry_after_seconds : undefined;
    const base = serverMessage ?? 'Too many requests. Please wait and try again.';
    return {
      kind: structured?.code === 'AI_QUOTA_EXCEEDED' ? 'quota' : 'rate_limited',
      message: retry !== undefined ? `${base} You can try again in about ${formatRetryAfter(retry)}.` : base,
      retryAfterSeconds: retry,
    };
  }
  if (status === 503) {
    return {
      kind: structured?.code === 'AI_UNAVAILABLE' ? 'ai_unavailable' : 'unknown',
      message: serverMessage ?? 'The service is temporarily unavailable. Please try again shortly.',
    };
  }
  if (status === 413) {
    return { kind: 'too_large', message: 'That message is too long. Please shorten it and try again.' };
  }
  if (status === 409) {
    return { kind: 'conflict', message: serverMessage ?? fallback };
  }
  if (status === 401 || status === 403) {
    return { kind: 'auth', message: serverMessage ?? fallback };
  }
  return { kind: 'unknown', message: serverMessage ?? fallback };
}
