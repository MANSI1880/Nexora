'use client';

import React, { useEffect, useRef, useState, useSyncExternalStore } from 'react';
import Link from 'next/link';
import axios from 'axios';
import { kbApi, KbSearchMatch, KbSuggestFixResponse } from '@/lib/kb';
import { ticketsApi } from '@/lib/tickets';
import { getUserSession, isKnownSelfRaisedTicket, recordSelfRaisedTicket, UserSession } from '@/lib/auth';
import { describeApiError } from '@/lib/apiErrors';
import {
  formatTicketPriority,
  formatTicketStatus,
  formatTicketTitle,
  getTicketStatusDotClass,
  parseTicketDescription,
  STAFF_STATUS_TRANSITIONS,
} from '@/lib/ticketStatus';
import { TicketResponse } from '@/types/api';
import { Button } from '@/components/ui/Button';
import { Card } from '@/components/ui/Card';
import { LoadingSpinner } from '@/components/ui/LoadingSpinner';

const emptySubscribe = () => () => {};
const SERVER_SESSION: UserSession = { username: '', role: 'user' };

interface GovernanceDecisionEntry {
  decision: string;
  actor: string;
  reason: string;
}

const GOVERNANCE_LINE_REGEX =
  /^\[Governance Decision\s*[—-]\s*(Approved|Rejected)\s+by\s+([^\]]+?)\]:\s*(.+)$/i;

function extractGovernanceDecisions(rawDescription: string): {
  cleanDescription: string;
  decisions: GovernanceDecisionEntry[];
} {
  const lines = (rawDescription || '').split(/\r?\n/);
  const cleanLines: string[] = [];
  const decisions: GovernanceDecisionEntry[] = [];

  for (const line of lines) {
    const match = line.trim().match(GOVERNANCE_LINE_REGEX);
    if (match) {
      decisions.push({
        decision: match[1],
        actor: match[2].trim(),
        reason: match[3].trim(),
      });
    } else {
      cleanLines.push(line);
    }
  }

  return {
    cleanDescription: cleanLines.join('\n').trim(),
    decisions,
  };
}

export default function TicketDetailPage({ params }: { params: Promise<{ id: string }> }) {
  const session = useSyncExternalStore(
    emptySubscribe,
    () => getUserSession(),
    () => SERVER_SESSION
  );
  const isAdmin = session.role === 'admin';
  const isStaff = session.role === 'admin' || session.role === 'it_support';

  const [ticket, setTicket] = useState<TicketResponse | null>(null);
  const [isLoading, setIsLoading] = useState(true);
  const [error, setError] = useState('');
  const [selfRaisedOverride, setSelfRaisedOverride] = useState(false);
  const [decisionNote, setDecisionNote] = useState('');
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [isUpdatingStatus, setIsUpdatingStatus] = useState(false);
  const [actionFeedback, setActionFeedback] = useState<{ type: 'success' | 'error'; message: string } | null>(null);
  const [copiedId, setCopiedId] = useState(false);
  const [copiedSteps, setCopiedSteps] = useState(false);
  const copyTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const copyStepsTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  const [kbMatches, setKbMatches] = useState<KbSearchMatch[]>([]);
  const [isSearchingKb, setIsSearchingKb] = useState(true);
  const [suggestedFix, setSuggestedFix] = useState<KbSuggestFixResponse | null>(null);
  const [isSuggestingFix, setIsSuggestingFix] = useState(false);
  const [suggestFixError, setSuggestFixError] = useState('');

  const [requesterHistory, setRequesterHistory] = useState<TicketResponse[]>([]);
  const [isLoadingHistory, setIsLoadingHistory] = useState(true);

  const unwrappedParams = React.use(params);
  const ticketId = unwrappedParams.id;

  useEffect(() => {
    return () => {
      if (copyTimerRef.current) clearTimeout(copyTimerRef.current);
      if (copyStepsTimerRef.current) clearTimeout(copyStepsTimerRef.current);
    };
  }, []);

  useEffect(() => {
    let active = true;

    const ticketPromise = ticketsApi.getById(ticketId);
    const allTicketsPromise = ticketsApi.getAll();

    ticketPromise
      .then((data) => {
        if (!active) return;
        setTicket(data);
        setDecisionNote('');
        setSuggestedFix(null);
        setSuggestFixError('');
        setCopiedId(false);
        setCopiedSteps(false);
        setKbMatches([]);
        setIsSearchingKb(true);

        const parsed = parseTicketDescription(data.description);
        const searchQuery = [
          formatTicketTitle(data.title),
          parsed.requestedAction,
          parsed.originalMessage || data.description,
        ]
          .filter(Boolean)
          .join(' ')
          .slice(0, 400);

        kbApi
          .search(searchQuery, 2)
          .then((res) => {
            if (active) setKbMatches(res.matches || []);
          })
          .catch(() => {
            if (active) setKbMatches([]);
          })
          .finally(() => {
            if (active) setIsSearchingKb(false);
          });
      })
      .catch((err: unknown) => {
        if (!active) return;
        setError('Unable to load ticket details. Please try again.');
        setIsSearchingKb(false);
        console.error(err);
      })
      .finally(() => {
        if (active) setIsLoading(false);
      });

    Promise.allSettled([ticketPromise, allTicketsPromise]).then(([ticketRes, allRes]) => {
      if (!active) return;
      if (ticketRes.status === 'fulfilled' && allRes.status === 'fulfilled') {
        const current = ticketRes.value;
        const related = allRes.value
          .filter((t) => t.user_id === current.user_id && t.id !== current.id)
          .sort((a, b) => new Date(b.created_at).getTime() - new Date(a.created_at).getTime())
          .slice(0, 3);
        setRequesterHistory(related);
      } else {
        setRequesterHistory([]);
      }
      setIsLoadingHistory(false);
    });

    return () => {
      active = false;
    };
  }, [ticketId]);

  const handleDecision = async (decision: 'approve' | 'reject') => {
    if (!ticket || isSubmitting) return;
    setIsSubmitting(true);
    setActionFeedback(null);

    try {
      const trimmedNote = decisionNote.trim();
      const updatedTicket =
        decision === 'approve'
          ? await ticketsApi.approve(ticket.id, trimmedNote || undefined)
          : await ticketsApi.reject(ticket.id, trimmedNote || undefined);
      setTicket(updatedTicket);
      setDecisionNote('');
      setActionFeedback({
        type: 'success',
        message: `Ticket #${ticket.id} was ${decision === 'approve' ? 'approved' : 'rejected'}.`,
      });
    } catch (err: unknown) {
      if (axios.isAxiosError(err) && err.response?.status === 403) {
        const detail = String(err.response.data?.detail || '').toLowerCase();
        if (detail.includes('own ticket')) {
          recordSelfRaisedTicket(ticket.id, session.username);
          setSelfRaisedOverride(true);
        }
      }
      setActionFeedback({
        type: 'error',
        message: describeApiError(err, 'Failed to process decision. Please try again.').message,
      });
    } finally {
      setIsSubmitting(false);
    }
  };

  const handleStatusUpdate = async (nextStatus: string) => {
    if (!ticket || !nextStatus || isUpdatingStatus) return;
    setIsUpdatingStatus(true);
    setActionFeedback(null);

    try {
      const updatedTicket = await ticketsApi.update(ticket.id, { status: nextStatus });
      setTicket(updatedTicket);
      setActionFeedback({
        type: 'success',
        message: `Ticket #${ticket.id} updated to ${formatTicketStatus(updatedTicket.status)}.`,
      });
    } catch (err: unknown) {
      setActionFeedback({
        type: 'error',
        message: describeApiError(err, 'Failed to update ticket status. Please try again.').message,
      });
    } finally {
      setIsUpdatingStatus(false);
    }
  };

  if (isLoading) {
    return (
      <div className="flex justify-center items-center h-64">
        <LoadingSpinner />
      </div>
    );
  }

  if (error || !ticket) {
    return (
      <div className="p-6 max-w-5xl mx-auto space-y-4">
        <Link
          href="/dashboard/tickets"
          className="inline-flex items-center gap-1 text-xs font-medium text-slate-600 hover:text-slate-900"
        >
          <svg className="w-4 h-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.75}>
            <path strokeLinecap="round" strokeLinejoin="round" d="M15 19l-7-7 7-7" />
          </svg>
          <span>Back to tickets</span>
        </Link>
        <Card className="p-6 text-center text-red-700 bg-red-50 border-red-200 text-sm">
          {error || 'Ticket not found.'}
        </Card>
      </div>
    );
  }

  const statusUpper = ticket.status.toUpperCase();
  const isPendingApproval = statusUpper === 'PENDING_APPROVAL';
  const isSelfRaised =
    selfRaisedOverride || isKnownSelfRaisedTicket(ticket.id, ticket.user_id, session);
  const progressStatuses = (STAFF_STATUS_TRANSITIONS[statusUpper] || []).filter((st) =>
    ['IN_PROGRESS', 'RESOLVED', 'CLOSED'].includes(st)
  );
  const { cleanDescription, decisions: governanceDecisions } = extractGovernanceDecisions(
    ticket.description
  );
  const parsedDesc = parseTicketDescription(cleanDescription);
  const isApprovalRouted =
    ['PENDING_APPROVAL', 'APPROVED', 'REJECTED'].includes(statusUpper) ||
    /^Approval request/i.test(ticket.title);
  const formattedCreatedAt = new Date(ticket.created_at).toLocaleString([], {
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  });
  const formattedUpdatedAt = new Date(ticket.updated_at).toLocaleString([], {
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  });

  const handleCopyTicketId = async () => {
    try {
      await navigator.clipboard.writeText(`#${ticket.id}`);
    } catch {
      // Clipboard API may be unavailable in restricted browser contexts
    }
    setCopiedId(true);
    if (copyTimerRef.current) clearTimeout(copyTimerRef.current);
    copyTimerRef.current = setTimeout(() => {
      setCopiedId(false);
    }, 1500);
  };

  const handleCopySteps = async () => {
    if (!suggestedFix?.steps?.length) return;
    const formatted = suggestedFix.steps.map((step, i) => `${i + 1}. ${step}`).join('\n');
    try {
      await navigator.clipboard.writeText(formatted);
    } catch {
      // Clipboard API may be unavailable in restricted browser contexts
    }
    setCopiedSteps(true);
    if (copyStepsTimerRef.current) clearTimeout(copyStepsTimerRef.current);
    copyStepsTimerRef.current = setTimeout(() => {
      setCopiedSteps(false);
    }, 1500);
  };

  const handleGenerateAiFix = async () => {
    if (isSuggestingFix) return;
    setIsSuggestingFix(true);
    setSuggestFixError('');
    setCopiedSteps(false);
    try {
      const result = await kbApi.suggestFix({
        title: ticket.title,
        description: ticket.description,
        status: ticket.status,
      });
      setSuggestedFix(result);
    } catch (err: unknown) {
      setSuggestFixError(
        describeApiError(err, 'Unable to generate AI remediation steps right now.').message
      );
    } finally {
      setIsSuggestingFix(false);
    }
  };

  const showActionsBlock =
    isPendingApproval || (isStaff && !isPendingApproval && progressStatuses.length > 0);

  return (
    <div className="py-7 px-6 max-w-5xl mx-auto space-y-5">
      {/* Crisp Command Header */}
      <div className="space-y-2.5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <Link
              href="/dashboard/tickets"
              className="inline-flex items-center gap-1 text-xs font-medium text-slate-500 hover:text-slate-900 transition-colors"
            >
              <svg className="w-3.5 h-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.75}>
                <path strokeLinecap="round" strokeLinejoin="round" d="M15 19l-7-7 7-7" />
              </svg>
              <span>Back to tickets</span>
            </Link>

            <span className="text-slate-300 text-xs" aria-hidden="true">/</span>

            <button
              type="button"
              onClick={handleCopyTicketId}
              title="Copy Ticket ID"
              className={`inline-flex items-center gap-1.5 font-mono text-xs font-medium px-2 py-0.5 rounded-md border transition-colors cursor-pointer ${
                copiedId
                  ? 'bg-emerald-50 text-emerald-700 border-emerald-200'
                  : 'bg-white text-slate-600 border-slate-200 hover:border-blue-300 hover:text-blue-700'
              }`}
            >
              {copiedId ? (
                <>
                  <svg className="w-3 h-3" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2}>
                    <path strokeLinecap="round" strokeLinejoin="round" d="M5 13l4 4L19 7" />
                  </svg>
                  <span>Copied</span>
                </>
              ) : (
                <>
                  <span>#{ticket.id}</span>
                  <svg className="w-3 h-3 text-slate-400" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.75}>
                    <rect x="9" y="9" width="13" height="13" rx="2" ry="2" />
                    <path strokeLinecap="round" strokeLinejoin="round" d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1" />
                  </svg>
                </>
              )}
            </button>
          </div>

          {actionFeedback && (
            <div
              role={actionFeedback.type === 'error' ? 'alert' : 'status'}
              className={`inline-flex items-center gap-2 rounded-full border px-3 py-1 text-xs font-medium ${
                actionFeedback.type === 'success'
                  ? 'bg-emerald-50 text-emerald-700 border-emerald-200'
                  : 'bg-red-50 text-red-700 border-red-200'
              }`}
            >
              <span>{actionFeedback.message}</span>
              <button
                type="button"
                onClick={() => setActionFeedback(null)}
                className="text-current/60 hover:text-current cursor-pointer leading-none"
                aria-label="Dismiss feedback"
              >
                &times;
              </button>
            </div>
          )}
        </div>

        <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2">
          <h1 className="text-xl font-semibold tracking-tight text-slate-900">
            {formatTicketTitle(ticket.title)}
          </h1>
          <div className="flex flex-wrap items-center gap-2 self-start sm:self-auto">
            {statusUpper === 'APPROVED' && (
              <span
                className="inline-flex items-center gap-1.5 text-xs font-medium text-emerald-700 bg-emerald-50 border border-emerald-200/80 px-2.5 py-1 rounded-md"
                role="status"
              >
                Authorized &middot; Ready for fulfillment
              </span>
            )}
            <span className="inline-flex items-center gap-2 text-xs font-medium text-slate-700 bg-white border border-slate-200 px-2.5 py-1 rounded-md">
              <span className={`w-1.5 h-1.5 rounded-full ${getTicketStatusDotClass(ticket.status)}`} />
              {formatTicketStatus(ticket.status, !isStaff)}
            </span>
          </div>
        </div>
      </div>

      {/* Unified Two-Surface Workspace */}
      <div className="grid grid-cols-1 lg:grid-cols-3 gap-6 items-start">
        {/* Left Column: Unified Primary Workspace Card */}
        <div className="lg:col-span-2 bg-white border border-slate-200/90 rounded-lg divide-y divide-slate-200/80">
          {/* Section A: Request & AI Triage Summary */}
          <section className="p-6" aria-label="Request and AI Triage Summary">
            {parsedDesc.isStructured ? (
              <div>
                {(parsedDesc.requestedAction || parsedDesc.extractedTargets.length > 0) && (
                  <dl className="grid grid-cols-2 sm:grid-cols-3 gap-x-6 gap-y-3 pb-5 mb-5 border-b border-slate-100">
                    {parsedDesc.requestedAction && (
                      <div>
                        <dt className="text-[11px] font-semibold uppercase tracking-wider text-slate-400">
                          Requested Action
                        </dt>
                        <dd className="mt-1 text-sm font-medium text-slate-900">
                          {parsedDesc.requestedAction}
                        </dd>
                      </div>
                    )}
                    {parsedDesc.extractedTargets.map((item) => (
                      <div key={item.label}>
                        <dt className="text-[11px] font-semibold uppercase tracking-wider text-slate-400">
                          {item.label}
                        </dt>
                        <dd className="mt-1 text-sm font-medium text-slate-900">{item.value}</dd>
                      </div>
                    ))}
                  </dl>
                )}

                {parsedDesc.originalMessage && (
                  <div>
                    <h2 className="text-[11px] font-semibold uppercase tracking-wider text-slate-400">
                      Requester Message
                    </h2>
                    <p className="mt-1.5 text-sm leading-relaxed text-slate-800 whitespace-pre-wrap">
                      {parsedDesc.originalMessage}
                    </p>
                  </div>
                )}

                {parsedDesc.aiAssessment && (
                  <div>
                    <h2 className="text-[11px] font-semibold uppercase tracking-wider text-slate-400 mt-5">
                      AI Triage Assessment
                    </h2>
                    <div className="mt-2 bg-slate-50/80 border-l-2 border-slate-300 px-3.5 py-2.5 rounded-r-md text-sm text-slate-700 leading-relaxed whitespace-pre-wrap">
                      {parsedDesc.aiAssessment}
                    </div>
                  </div>
                )}
              </div>
            ) : (
              <div>
                <h2 className="text-[11px] font-semibold uppercase tracking-wider text-slate-400">
                  Requester Message
                </h2>
                <p className="mt-1.5 text-sm leading-relaxed text-slate-800 whitespace-pre-wrap">
                  {parsedDesc.rawFallback}
                </p>
              </div>
            )}
          </section>

          {/* Section B: AI Resolution Copilot */}
          <section className="p-6" aria-label="AI Resolution Copilot">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div>
                <h2 className="text-sm font-semibold text-slate-900">AI Resolution Copilot</h2>
                <p className="text-xs text-slate-500 mt-0.5">Grounded in indexed IT policies</p>
              </div>
              <button
                type="button"
                onClick={handleGenerateAiFix}
                disabled={isSuggestingFix}
                className="bg-blue-600 hover:bg-blue-700 text-white text-xs font-medium px-3.5 py-1.5 rounded-md transition-colors disabled:opacity-50 cursor-pointer"
              >
                {isSuggestingFix ? 'Generating...' : 'Generate AI Fix'}
              </button>
            </div>

            {isSearchingKb ? (
              <p className="mt-3 text-xs text-slate-400">Searching Knowledge Base policies...</p>
            ) : kbMatches.length > 0 ? (
              <div className="space-y-2.5">
                {kbMatches.map((match, idx) => (
                  <div
                    key={`${match.source}-${idx}`}
                    className="mt-4 bg-blue-50/60 border-l-2 border-blue-600 px-3.5 py-2.5 rounded-r-md"
                  >
                    <span className="inline-flex items-center bg-blue-100/80 text-blue-800 text-[11px] font-medium px-2 py-0.5 rounded">
                      {match.source}
                    </span>
                    <p className="mt-1.5 text-xs text-slate-700 leading-relaxed">{match.snippet}</p>
                  </div>
                ))}
              </div>
            ) : (
              <p className="mt-3 text-xs text-slate-400">
                No matching policy document in Knowledge Base &mdash; AI Fix uses standard IT runbook.
              </p>
            )}

            {suggestFixError && (
              <div
                role="alert"
                className="mt-3 rounded-md border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-700"
              >
                {suggestFixError}
              </div>
            )}

            {suggestedFix && suggestedFix.steps.length > 0 && (
              <div className="mt-4 bg-slate-50/70 border border-slate-200/80 rounded-md p-4">
                <div className="flex flex-wrap items-center justify-between gap-2 mb-3">
                  <h3 className="text-[11px] font-semibold uppercase tracking-wider text-slate-400">
                    Recommended Resolution Steps
                  </h3>
                  <button
                    type="button"
                    onClick={handleCopySteps}
                    className={`inline-flex items-center gap-1 text-[11px] font-medium px-2 py-0.5 rounded border transition-colors cursor-pointer ${
                      copiedSteps
                        ? 'bg-emerald-50 text-emerald-700 border-emerald-200'
                        : 'bg-white text-slate-600 border-slate-200 hover:border-slate-300 hover:text-slate-900'
                    }`}
                  >
                    {copiedSteps ? 'Copied' : 'Copy Steps'}
                  </button>
                </div>

                <ol className="text-sm text-slate-700 space-y-2 leading-relaxed">
                  {suggestedFix.steps.map((step, index) => (
                    <li key={`${index}-${step}`} className="flex items-start gap-2.5">
                      <span className="font-semibold text-[#0F172A] tabular-nums shrink-0">
                        {index + 1}.
                      </span>
                      <span>{step}</span>
                    </li>
                  ))}
                </ol>
              </div>
            )}
          </section>

          {/* Section C: Requester History */}
          <section className="px-6 py-4 bg-slate-50/40 rounded-b-lg" aria-label="Requester History">
            {isLoadingHistory ? (
              <p className="text-xs text-slate-400">Loading requester history...</p>
            ) : requesterHistory.length > 0 ? (
              <div>
                <h2 className="text-[11px] font-semibold uppercase tracking-wider text-slate-400 mb-2.5">
                  Other Tickets by User #{ticket.user_id}
                </h2>
                <ul className="space-y-1">
                  {requesterHistory.map((item) => (
                    <li key={item.id}>
                      <Link
                        href={`/dashboard/tickets/${item.id}`}
                        className="flex items-center justify-between py-1.5 px-2.5 -mx-2.5 rounded-md hover:bg-white transition-colors text-xs gap-3"
                      >
                        <div className="min-w-0 flex items-center gap-2">
                          <span className="font-mono text-slate-400 shrink-0">#{item.id}</span>
                          <span className="font-medium text-slate-800 truncate">
                            {formatTicketTitle(item.title)}
                          </span>
                        </div>

                        <div className="flex items-center gap-3 shrink-0">
                          <span className="tabular-nums text-slate-400">
                            {new Date(item.created_at).toLocaleDateString([], {
                              month: 'short',
                              day: 'numeric',
                              year: 'numeric',
                            })}
                          </span>
                          <span className="inline-flex items-center gap-1.5 font-medium text-slate-700">
                            <span className={`w-1.5 h-1.5 rounded-full ${getTicketStatusDotClass(item.status)}`} />
                            {formatTicketStatus(item.status, !isStaff)}
                          </span>
                        </div>
                      </Link>
                    </li>
                  ))}
                </ul>
              </div>
            ) : (
              <p className="text-xs text-slate-400">
                No prior tickets logged by User #{ticket.user_id}.
              </p>
            )}
          </section>
        </div>

        {/* Right Column: Unified Inspector & Audit Rail */}
        <aside
          className="lg:col-span-1 bg-white border border-slate-200/90 rounded-lg divide-y divide-slate-200/80"
          aria-label="Ticket Inspector and Audit Rail"
        >
          {/* Block 1: Ticket Metadata */}
          <div className="p-5">
            <h2 className="text-sm font-semibold text-slate-900 mb-3.5">Inspector</h2>

            <dl className="space-y-3 text-xs">
              <div className="flex items-center justify-between gap-2">
                <dt className="text-slate-500">Status</dt>
                <dd className="inline-flex items-center gap-1.5 font-medium text-slate-900">
                  <span className={`w-1.5 h-1.5 rounded-full ${getTicketStatusDotClass(ticket.status)}`} />
                  {formatTicketStatus(ticket.status, !isStaff)}
                </dd>
              </div>

              <div className="flex items-center justify-between gap-2">
                <dt className="text-slate-500">Priority</dt>
                <dd className="font-medium text-slate-900">{formatTicketPriority(ticket.priority)}</dd>
              </div>

              <div className="flex items-center justify-between gap-2">
                <dt className="text-slate-500">Requester</dt>
                <dd className="font-mono text-slate-800">User #{ticket.user_id}</dd>
              </div>

              <div className="flex items-center justify-between gap-2">
                <dt className="text-slate-500">Created</dt>
                <dd className="tabular-nums text-slate-700">{formattedCreatedAt}</dd>
              </div>

              <div className="flex items-center justify-between gap-2">
                <dt className="text-slate-500">Updated</dt>
                <dd className="tabular-nums text-slate-700">{formattedUpdatedAt}</dd>
              </div>
            </dl>
          </div>

          {/* Block 2: Governance & Lifecycle Actions */}
          {showActionsBlock && (
            <div className="p-5">
              <h2 className="text-[11px] font-semibold uppercase tracking-wider text-slate-400 mb-3">
                Actions
              </h2>

              {isAdmin && isPendingApproval && (
                isSelfRaised ? (
                  <div className="px-3 py-2.5 rounded-md text-xs bg-slate-50 text-slate-600 border border-slate-200 leading-relaxed">
                    <span className="font-medium text-slate-800">Maker-Checker protection:</span>{' '}
                    You cannot approve or reject a ticket you raised. A peer administrator must review it.
                  </div>
                ) : (
                  <div className="space-y-2.5">
                    <div className="space-y-1">
                      <label
                        htmlFor="governance-decision-note"
                        className="block text-[10px] font-semibold uppercase tracking-wider text-slate-400"
                      >
                        Governance Decision Note (Optional)
                      </label>
                      <input
                        id="governance-decision-note"
                        type="text"
                        value={decisionNote}
                        onChange={(e) => setDecisionNote(e.target.value)}
                        disabled={isSubmitting}
                        maxLength={1000}
                        placeholder="Add approval or rejection rationale..."
                        className="w-full text-xs bg-white border border-slate-200 rounded-md px-2.5 py-1.5 text-slate-800 placeholder:text-slate-400 focus:outline-none focus:border-blue-500"
                      />
                    </div>
                    <div className="flex flex-col gap-2">
                      <button
                        type="button"
                        id="approve-ticket-btn"
                        onClick={() => handleDecision('approve')}
                        disabled={isSubmitting}
                        className="w-full inline-flex items-center justify-center px-3 py-2 rounded-md text-xs font-medium text-white bg-blue-600 hover:bg-blue-700 disabled:opacity-50 transition-colors cursor-pointer"
                      >
                        {isSubmitting ? 'Working...' : 'Approve Request'}
                      </button>
                      <button
                        type="button"
                        id="reject-ticket-btn"
                        onClick={() => handleDecision('reject')}
                        disabled={isSubmitting}
                        className="w-full inline-flex items-center justify-center px-3 py-2 rounded-md text-xs font-medium text-red-600 bg-white border border-slate-200 hover:bg-red-50 disabled:opacity-50 transition-colors cursor-pointer"
                      >
                        Reject
                      </button>
                    </div>
                  </div>
                )
              )}

              {isStaff && !isAdmin && isPendingApproval && (
                <p className="text-xs text-slate-500 leading-relaxed">
                  Pending administrator approval before lifecycle updates.
                </p>
              )}

              {!isStaff && isPendingApproval && (
                <p className="text-xs text-slate-500 leading-relaxed" role="status">
                  Awaiting administrator approval. No changes will occur until authorized.
                </p>
              )}

              {isStaff && !isPendingApproval && progressStatuses.length > 0 && (
                <div className="flex flex-col gap-2">
                  {progressStatuses.map((nextStatus) => (
                    <Button
                      key={nextStatus}
                      type="button"
                      variant={nextStatus === 'RESOLVED' ? 'primary' : 'secondary'}
                      disabled={isUpdatingStatus}
                      onClick={() => handleStatusUpdate(nextStatus)}
                      className="w-full h-8 text-xs"
                    >
                      Mark {formatTicketStatus(nextStatus)}
                    </Button>
                  ))}
                </div>
              )}
            </div>
          )}

          {/* Block 3: Audit Timeline */}
          <div className="p-5">
            <h2 className="text-[11px] font-semibold uppercase tracking-wider text-slate-400 mb-3.5">
              Audit Timeline
            </h2>

            <ol className="relative border-l border-slate-200 ml-2 space-y-4">
              <li className="relative pl-5">
                <span className="absolute -left-[4.5px] top-1 w-2 h-2 rounded-full bg-blue-600 ring-4 ring-white" />
                <p className="text-xs font-medium text-slate-900">Request Logged</p>
                <p className="text-[11px] text-slate-500 mt-0.5">
                  <span className="font-mono text-slate-600">User #{ticket.user_id}</span>
                  {' '}&middot;{' '}
                  <span className="tabular-nums">{formattedCreatedAt}</span>
                </p>
              </li>

              <li className="relative pl-5">
                <span className="absolute -left-[4.5px] top-1 w-2 h-2 rounded-full bg-slate-400 ring-4 ring-white" />
                <p className="text-xs font-medium text-slate-900">AI Triage &amp; Routing</p>
                <p className="text-[11px] text-slate-500 mt-0.5">
                  {isApprovalRouted ? 'Approval workflow queued' : 'Escalated to service queue'}
                </p>
              </li>

              {governanceDecisions.map((entry, idx) => (
                <li key={`${entry.actor}-${idx}`} className="relative pl-5">
                  <span
                    className={`absolute -left-[4.5px] top-1 w-2 h-2 rounded-full ring-4 ring-white ${
                      entry.decision.toLowerCase() === 'approved' ? 'bg-emerald-500' : 'bg-rose-500'
                    }`}
                  />
                  <p className="text-xs font-medium text-slate-900">
                    {entry.decision} by{' '}
                    <span className="font-mono text-[11px] text-slate-600">{entry.actor}</span>
                  </p>
                  <p className="mt-1 text-[11px] text-slate-600 bg-slate-50 border border-slate-200/80 rounded px-2 py-1 leading-relaxed">
                    {entry.reason}
                  </p>
                </li>
              ))}

              <li className="relative pl-5">
                <span className="absolute -left-[4.5px] top-1 w-2 h-2 rounded-full bg-[#0F172A] ring-4 ring-white" />
                <p className="text-xs font-medium text-slate-900">Current State</p>
                <div className="mt-1 flex items-center justify-between gap-2 text-[11px]">
                  <span className="inline-flex items-center gap-1.5 font-medium text-slate-700">
                    <span className={`w-1.5 h-1.5 rounded-full ${getTicketStatusDotClass(ticket.status)}`} />
                    {formatTicketStatus(ticket.status, !isStaff)}
                  </span>
                  <span className="tabular-nums text-slate-400">{formattedUpdatedAt}</span>
                </div>
              </li>
            </ol>
          </div>
        </aside>
      </div>
    </div>
  );
}
