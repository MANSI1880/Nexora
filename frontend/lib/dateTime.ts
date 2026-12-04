export const IST_TIMEZONE = 'Asia/Kolkata';

const NAIVE_ISO_REGEX = /^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?$/;

/**
 * Normalizes backend ISO timestamps so naive strings (without Z or offset)
 * are explicitly parsed as UTC rather than local browser/server time.
 */
export function parseUtcTimestamp(raw: string | Date): Date {
  if (raw instanceof Date) return raw;
  const trimmed = (raw || '').trim();
  if (!trimmed) return new Date(NaN);
  const normalized = NAIVE_ISO_REGEX.test(trimmed)
    ? `${trimmed.replace(' ', 'T')}Z`
    : trimmed;
  return new Date(normalized);
}

/**
 * Formats an ISO timestamp or Date into Delhi / IST (Asia/Kolkata) date + clock time.
 */
export function formatIstDateTime(
  raw: string | Date,
  options?: { includeYear?: boolean; fallback?: string }
): string {
  const date = parseUtcTimestamp(raw);
  if (Number.isNaN(date.getTime())) {
    return options?.fallback ?? '—';
  }
  return new Intl.DateTimeFormat('en-US', {
    timeZone: IST_TIMEZONE,
    month: 'short',
    day: 'numeric',
    ...(options?.includeYear ? { year: 'numeric' } : {}),
    hour: '2-digit',
    minute: '2-digit',
    hour12: true,
  }).format(date);
}

/**
 * Formats today's header date deterministically in Delhi / IST (Asia/Kolkata).
 */
export function formatIstTodayLabel(date: Date = new Date()): string {
  return new Intl.DateTimeFormat('en-US', {
    timeZone: IST_TIMEZONE,
    weekday: 'short',
    month: 'short',
    day: 'numeric',
    year: 'numeric',
  }).format(date);
}
