'use client';

import React, { useEffect, useState, useSyncExternalStore } from 'react';
import Link from 'next/link';
import axios from 'axios';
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
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [isUpdatingStatus, setIsUpdatingStatus] = useState(false);
  const [actionFeedback, setActionFeedback] = useState<{ type: 'success' | 'error'; message: string } | null>(null);

  const unwrappedParams = React.use(params);
  const ticketId = unwrappedParams.id;

  useEffect(() => {
    let active = true;
    ticketsApi
      .getById(ticketId)
      .then((data) => {
        if (active) setTicket(data);
      })
      .catch((err: unknown) => {
        if (active) setError('Unable to load ticket details. Please try again.');
        console.error(err);
      })
      .finally(() => {
        if (active) setIsLoading(false);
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
      const updatedTicket =
        decision === 'approve'
          ? await ticketsApi.approve(ticket.id)
          : await ticketsApi.reject(ticket.id);
      setTicket(updatedTicket);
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
  const parsedDesc = parseTicketDescription(ticket.description);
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

  return (
    <div className="py-7 px-6 max-w-5xl mx-auto space-y-5">
      {/* Top Breadcrumb + Title */}
      <div className="space-y-2">
        <Link
          href="/dashboard/tickets"
          className="inline-flex items-center gap-1 text-xs font-medium text-slate-500 hover:text-slate-900 transition-colors"
        >
          <svg className="w-4 h-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.75}>
            <path strokeLinecap="round" strokeLinejoin="round" d="M15 19l-7-7 7-7" />
          </svg>
          <span>Back to tickets</span>
        </Link>

        <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2.5">
            <span className="font-mono text-sm text-slate-500">#{ticket.id}</span>
            <h1 className="text-xl font-semibold tracking-tight text-[#0F172A]">
              {formatTicketTitle(ticket.title)}
            </h1>
          </div>
          <span className="inline-flex items-center gap-2 text-xs font-medium text-slate-700 bg-white border border-slate-200 px-2.5 py-1 rounded-md self-start sm:self-auto">
            <span className={`w-1.5 h-1.5 rounded-full ${getTicketStatusDotClass(ticket.status)}`} />
            {formatTicketStatus(ticket.status, !isStaff)}
          </span>
        </div>
      </div>

      {actionFeedback && (
        <div
          role={actionFeedback.type === 'error' ? 'alert' : 'status'}
          className={`p-3 rounded-md border text-xs flex items-center justify-between ${
            actionFeedback.type === 'success'
              ? 'bg-emerald-50 text-emerald-800 border-emerald-200'
              : 'bg-red-50 text-red-800 border-red-200'
          }`}
        >
          <span className="font-medium">{actionFeedback.message}</span>
          <button
            onClick={() => setActionFeedback(null)}
            className="text-slate-400 hover:text-slate-700 ml-4 cursor-pointer"
            aria-label="Dismiss feedback"
          >
            &times;
          </button>
        </div>
      )}

      {/* Employee read-only pending notice */}
      {!isStaff && isPendingApproval && (
        <div className="p-3.5 rounded-lg border border-slate-200 bg-white text-xs text-slate-600" role="status">
          <span className="font-medium text-slate-900">Awaiting administrator approval.</span>{' '}
          No changes will occur until an IT administrator approves this request.
        </div>
      )}

      {/* Approved fulfillment notice */}
      {statusUpper === 'APPROVED' && (
        <div className="p-3.5 rounded-lg border border-emerald-200 bg-emerald-50/70 text-xs text-emerald-900" role="status">
          <span className="font-semibold">Approved &mdash; Awaiting fulfillment.</span>{' '}
          This request has been authorized. An IT administrator will manually complete provisioning.
        </div>
      )}

      {/* Two-Column Enterprise Layout */}
      <div className="grid grid-cols-1 lg:grid-cols-3 gap-6 items-start">
        {/* Left 2 Columns: Structured Request Details */}
        <div className="lg:col-span-2 bg-white border border-slate-200/90 rounded-xl p-6 space-y-5">
          <h2 className="text-sm font-semibold text-slate-900 border-b border-slate-200 pb-3">
            Request Summary
          </h2>

          {parsedDesc.isStructured ? (
            <div className="space-y-5">
              {(parsedDesc.requestedAction || parsedDesc.extractedTargets.length > 0) && (
                <dl className="grid grid-cols-1 sm:grid-cols-2 gap-4 bg-slate-50/80 border border-slate-200 rounded-md p-4">
                  {parsedDesc.requestedAction && (
                    <div>
                      <dt className="text-[11px] font-semibold uppercase tracking-wider text-slate-500">
                        Requested Action
                      </dt>
                      <dd className="mt-1 text-sm font-medium text-slate-900">
                        {parsedDesc.requestedAction}
                      </dd>
                    </div>
                  )}
                  {parsedDesc.extractedTargets.map((item) => (
                    <div key={item.label}>
                      <dt className="text-[11px] font-semibold uppercase tracking-wider text-slate-500">
                        {item.label}
                      </dt>
                      <dd className="mt-1 text-sm font-medium text-slate-900">{item.value}</dd>
                    </div>
                  ))}
                </dl>
              )}

              {parsedDesc.originalMessage && (
                <div>
                  <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-500 mb-1.5">
                    Original Message
                  </h3>
                  <div className="text-sm text-slate-800 leading-relaxed whitespace-pre-wrap bg-slate-50/60 border border-slate-200 rounded-md p-3.5">
                    {parsedDesc.originalMessage}
                  </div>
                </div>
              )}

              {parsedDesc.aiAssessment && (
                <div>
                  <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-500 mb-1.5">
                    AI Assessment
                  </h3>
                  <div className="text-sm text-slate-700 leading-relaxed whitespace-pre-wrap border border-slate-200 rounded-md p-3.5">
                    {parsedDesc.aiAssessment}
                  </div>
                </div>
              )}
            </div>
          ) : (
            <div className="text-sm text-slate-700 leading-relaxed whitespace-pre-wrap">
              {parsedDesc.rawFallback}
            </div>
          )}
        </div>

        {/* Right 1 Column: Details & Governance + Activity Log */}
        <div className="space-y-5">
          <aside className="bg-white border border-slate-200/90 rounded-xl p-5 space-y-4">
            <h2 className="text-sm font-semibold text-slate-900">Details &amp; Governance</h2>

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

              {isStaff && (
                <div className="flex items-center justify-between gap-2">
                  <dt className="text-slate-500">Requester</dt>
                  <dd className="font-mono text-slate-800">User #{ticket.user_id}</dd>
                </div>
              )}

              <div className="flex items-center justify-between gap-2">
                <dt className="text-slate-500">Created</dt>
                <dd className="tabular-nums text-slate-700">{formattedCreatedAt}</dd>
              </div>

              <div className="flex items-center justify-between gap-2">
                <dt className="text-slate-500">Updated</dt>
                <dd className="tabular-nums text-slate-700">{formattedUpdatedAt}</dd>
              </div>
            </dl>

            {/* Governance Actions */}
            {isAdmin && isPendingApproval && (
              <div className="border-t border-slate-200 pt-4 space-y-2.5">
                <p className="text-[11px] font-semibold uppercase tracking-wider text-slate-500">
                  Approval Decision
                </p>
                {isSelfRaised ? (
                  <div className="px-3 py-2 rounded-md text-xs font-medium bg-slate-50 text-slate-600 border border-slate-200">
                    Self-raised (peer admin required)
                  </div>
                ) : (
                  <div className="flex items-center gap-2">
                    <button
                      type="button"
                      id="approve-ticket-btn"
                      onClick={() => handleDecision('approve')}
                      disabled={isSubmitting}
                      className="flex-1 inline-flex items-center justify-center px-3 py-2 rounded-md text-xs font-medium text-white bg-blue-600 hover:bg-blue-700 disabled:opacity-50 transition-colors cursor-pointer"
                    >
                      {isSubmitting ? 'Working...' : 'Approve'}
                    </button>
                    <button
                      type="button"
                      id="reject-ticket-btn"
                      onClick={() => handleDecision('reject')}
                      disabled={isSubmitting}
                      className="flex-1 inline-flex items-center justify-center px-3 py-2 rounded-md text-xs font-medium text-red-600 bg-white border border-slate-200 hover:bg-red-50 disabled:opacity-50 transition-colors cursor-pointer"
                    >
                      Reject
                    </button>
                  </div>
                )}
              </div>
            )}

            {isStaff && !isAdmin && isPendingApproval && (
              <div className="border-t border-slate-200 pt-4 text-xs text-slate-500">
                Pending administrator approval before lifecycle updates.
              </div>
            )}

            {isStaff && !isPendingApproval && progressStatuses.length > 0 && (
              <div className="border-t border-slate-200 pt-4 space-y-2">
                <p className="text-[11px] font-semibold uppercase tracking-wider text-slate-500">
                  Lifecycle Actions
                </p>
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
              </div>
            )}
          </aside>

          {/* Activity & Audit Timeline */}
          <section className="bg-white border border-slate-200/90 rounded-lg p-5 space-y-4" aria-label="Activity Log">
            <h2 className="text-sm font-semibold text-slate-900">Activity Log</h2>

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
          </section>
        </div>
      </div>
    </div>
  );
}
