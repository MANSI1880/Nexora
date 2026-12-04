'use client';

import React, { useEffect, useState, useRef, useCallback, useSyncExternalStore } from 'react';
import Link from 'next/link';
import { useRouter } from 'next/navigation';
import { getUserSession, UserSession } from '@/lib/auth';
import { kbApi, KbSearchMatch } from '@/lib/kb';
import { ticketsApi } from '@/lib/tickets';
import { describeApiError } from '@/lib/apiErrors';
import {
  formatTicketStatus,
  formatTicketTitle,
  getTicketStatusDotClass,
} from '@/lib/ticketStatus';
import { KbDocumentItem, KbUploadResponse, TicketResponse } from '@/types/api';
import { Button } from '@/components/ui/Button';

const emptySubscribe = () => () => {};
const SERVER_SESSION: UserSession = { username: '', role: 'user' };

export default function DashboardPage() {
  const router = useRouter();
  const session = useSyncExternalStore(
    emptySubscribe,
    () => getUserSession(),
    () => SERVER_SESSION
  );
  const role = session.role;
  const isAdmin = role === 'admin';
  const isStaff = role === 'admin' || role === 'it_support';

  const [tickets, setTickets] = useState<TicketResponse[]>([]);
  const [isLoadingTickets, setIsLoadingTickets] = useState<boolean>(true);
  const [ticketsError, setTicketsError] = useState<string | null>(null);

  const [documents, setDocuments] = useState<KbDocumentItem[]>([]);
  const [totalChunks, setTotalChunks] = useState<number>(0);
  const [isLoadingDocs, setIsLoadingDocs] = useState<boolean>(true);
  const [docsError, setDocsError] = useState<string | null>(null);

  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [isDragging, setIsDragging] = useState<boolean>(false);
  const [isUploading, setIsUploading] = useState<boolean>(false);
  const [uploadResult, setUploadResult] = useState<KbUploadResponse | null>(null);
  const [uploadError, setUploadError] = useState<string | null>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);

  const [previewDoc, setPreviewDoc] = useState<KbDocumentItem | null>(null);
  const [previewMatches, setPreviewMatches] = useState<KbSearchMatch[]>([]);
  const [isLoadingPreview, setIsLoadingPreview] = useState<boolean>(false);
  const [previewError, setPreviewError] = useState<string | null>(null);
  const previewSeqRef = useRef<number>(0);

  const refreshDocuments = useCallback(async () => {
    try {
      const data = await kbApi.getDocuments();
      setDocuments(data.documents);
      setTotalChunks(data.total_chunks);
      setDocsError(null);
    } catch (err) {
      setDocsError(describeApiError(err, 'Unable to load Knowledge Base index.').message);
    } finally {
      setIsLoadingDocs(false);
    }
  }, []);

  useEffect(() => {
    let active = true;

    async function loadDashboardData() {
      const [ticketsResult, docsResult] = await Promise.allSettled([
        ticketsApi.getAll(),
        kbApi.getDocuments(),
      ]);
      if (!active) return;

      if (ticketsResult.status === 'fulfilled') {
        setTickets(ticketsResult.value);
        setTicketsError(null);
      } else {
        setTicketsError(describeApiError(ticketsResult.reason, 'Unable to load tickets.').message);
      }
      setIsLoadingTickets(false);

      if (docsResult.status === 'fulfilled') {
        setDocuments(docsResult.value.documents);
        setTotalChunks(docsResult.value.total_chunks);
        setDocsError(null);
      } else {
        setDocsError(
          describeApiError(docsResult.reason, 'Unable to load Knowledge Base index.').message
        );
      }
      setIsLoadingDocs(false);
    }

    loadDashboardData();

    return () => {
      active = false;
    };
  }, []);

  const selectPolicyFile = (file: File | null) => {
    setUploadResult(null);
    setUploadError(null);
    setSelectedFile(file);
  };

  const handleFileChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    selectPolicyFile(e.target.files?.[0] || null);
  };

  const handleDrop = (e: React.DragEvent<HTMLLabelElement>) => {
    e.preventDefault();
    setIsDragging(false);
    if (isUploading) return;
    const dropped = e.dataTransfer.files?.[0] || null;
    if (dropped) {
      selectPolicyFile(dropped);
    }
  };

  const handleUpload = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!selectedFile || isUploading) return;

    setIsUploading(true);
    setUploadResult(null);
    setUploadError(null);
    try {
      const res = await kbApi.uploadPolicy(selectedFile);
      setUploadResult(res);
      setSelectedFile(null);
      if (fileInputRef.current) {
        fileInputRef.current.value = '';
      }
      await refreshDocuments();
    } catch (err) {
      setUploadError(describeApiError(err, 'Failed to index policy document.').message);
    } finally {
      setIsUploading(false);
    }
  };

  const handleSelectPolicyDoc = async (doc: KbDocumentItem) => {
    if (previewDoc?.source === doc.source) {
      previewSeqRef.current += 1;
      setPreviewDoc(null);
      setPreviewMatches([]);
      setPreviewError(null);
      setIsLoadingPreview(false);
      return;
    }

    const requestSeq = ++previewSeqRef.current;
    setPreviewDoc(doc);
    setPreviewMatches([]);
    setPreviewError(null);
    setIsLoadingPreview(true);

    const strippedName = doc.source.replace(/\.[^.]+$/, '').replace(/[_-]+/g, ' ').trim();
    const primaryQuery = doc.title && doc.title.trim() ? doc.title.trim() : strippedName || doc.source;

    try {
      let res = await kbApi.search(primaryQuery, 2);
      if (
        (!res.matches || res.matches.length === 0) &&
        strippedName &&
        strippedName.toLowerCase() !== primaryQuery.toLowerCase()
      ) {
        res = await kbApi.search(strippedName, 2);
      }
      if (previewSeqRef.current !== requestSeq) return;

      const allMatches = res.matches || [];
      const docMatches = allMatches.filter(
        (m) =>
          m.source.toLowerCase() === (doc.title || '').toLowerCase() ||
          m.source.toLowerCase() === doc.source.toLowerCase()
      );
      setPreviewMatches(docMatches.length > 0 ? docMatches : allMatches);
    } catch (err) {
      if (previewSeqRef.current !== requestSeq) return;
      setPreviewError(describeApiError(err, 'Unable to load policy preview.').message);
    } finally {
      if (previewSeqRef.current === requestSeq) {
        setIsLoadingPreview(false);
      }
    }
  };

  const pendingApprovalCount = tickets.filter(
    (t) => t.status.toUpperCase() === 'PENDING_APPROVAL'
  ).length;
  const activeCount = tickets.filter((t) =>
    ['OPEN', 'IN_PROGRESS', 'APPROVED'].includes(t.status.toUpperCase())
  ).length;
  const resolvedCount = tickets.filter((t) =>
    ['RESOLVED', 'CLOSED'].includes(t.status.toUpperCase())
  ).length;

  const recentTickets = [...tickets]
    .sort((a, b) => new Date(b.updated_at).getTime() - new Date(a.updated_at).getTime())
    .slice(0, 6);

  const totalTickets = tickets.length;
  const statusDistribution = [
    {
      key: 'PENDING_APPROVAL',
      label: 'Pending Approval',
      barClass: 'bg-amber-500',
      count: tickets.filter((t) => t.status.toUpperCase() === 'PENDING_APPROVAL').length,
      conditional: false,
    },
    {
      key: 'APPROVED',
      label: 'Approved',
      barClass: 'bg-teal-500',
      count: tickets.filter((t) => t.status.toUpperCase() === 'APPROVED').length,
      conditional: true,
    },
    {
      key: 'OPEN',
      label: 'Open',
      barClass: 'bg-blue-600',
      count: tickets.filter((t) => t.status.toUpperCase() === 'OPEN').length,
      conditional: false,
    },
    {
      key: 'IN_PROGRESS',
      label: 'In Progress',
      barClass: 'bg-indigo-500',
      count: tickets.filter((t) => t.status.toUpperCase() === 'IN_PROGRESS').length,
      conditional: false,
    },
    {
      key: 'RESOLVED',
      label: 'Resolved',
      barClass: 'bg-emerald-500',
      count: tickets.filter((t) => t.status.toUpperCase() === 'RESOLVED').length,
      conditional: false,
    },
    {
      key: 'REJECTED',
      label: 'Rejected',
      barClass: 'bg-rose-500',
      count: tickets.filter((t) => t.status.toUpperCase() === 'REJECTED').length,
      conditional: true,
    },
    {
      key: 'CLOSED',
      label: 'Closed',
      barClass: 'bg-slate-400',
      count: tickets.filter((t) => t.status.toUpperCase() === 'CLOSED').length,
      conditional: false,
    },
  ].map((segment) => ({
    ...segment,
    pct: totalTickets > 0 ? Math.round((segment.count / totalTickets) * 100) : 0,
  }));

  const todayLabel = new Intl.DateTimeFormat('en-US', {
    weekday: 'short',
    month: 'short',
    day: 'numeric',
    year: 'numeric',
  }).format(new Date());
  const roleLabel = isAdmin ? 'Administrator' : isStaff ? 'IT Support' : 'Employee';

  return (
    <div className="max-w-7xl mx-auto py-7 px-6 space-y-6">
      {/* Flat Unboxed Page Header */}
      <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4">
        <div>
          <h1 className="text-xl font-semibold tracking-tight text-slate-900">Overview</h1>
          <p className="text-xs text-slate-500 mt-0.5" suppressHydrationWarning>
            {roleLabel} workspace &middot; {todayLabel}
          </p>
        </div>
        <Link
          href="/dashboard/chat"
          className="inline-flex items-center gap-1.5 justify-center px-3.5 py-2 rounded-lg text-xs font-medium bg-blue-600 hover:bg-blue-700 text-white transition-colors shrink-0"
        >
          <svg className="w-4 h-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.75}>
            <path strokeLinecap="round" strokeLinejoin="round" d="M12 4v16m8-8H4" />
          </svg>
          <span>New AI Session</span>
        </Link>
      </div>

      {/* Connected Metric Strip with Ice-Blue Icon Wells */}
      <div
        className={`bg-white border border-slate-200/90 rounded-xl grid grid-cols-1 ${
          isStaff ? 'sm:grid-cols-2 lg:grid-cols-4' : 'sm:grid-cols-3'
        } divide-y lg:divide-y-0 lg:divide-x divide-slate-200/80`}
      >
        <div className="p-4 sm:px-5 flex items-start gap-3.5">
          <div className="w-9 h-9 rounded-lg bg-blue-50 text-blue-600 border border-blue-100 flex items-center justify-center shrink-0">
            <svg className="w-4 h-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.75}>
              <path strokeLinecap="round" strokeLinejoin="round" d="M12 8v4l3 3m6-3a9 9 0 11-18 0 9 9 0 0118 0z" />
            </svg>
          </div>
          <div>
            <p className="text-xs font-medium text-slate-500">Pending Approvals</p>
            <p className="text-2xl font-semibold tabular-nums text-slate-900 mt-0.5">
              {isLoadingTickets ? '—' : pendingApprovalCount}
            </p>
            <p className="text-[11px] text-slate-400 mt-0.5">Awaiting review</p>
          </div>
        </div>

        <div className="p-4 sm:px-5 flex items-start gap-3.5">
          <div className="w-9 h-9 rounded-lg bg-blue-50 text-blue-600 border border-blue-100 flex items-center justify-center shrink-0">
            <svg className="w-4 h-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.75}>
              <path strokeLinecap="round" strokeLinejoin="round" d="M13 10V3L4 14h7v7l9-11h-7z" />
            </svg>
          </div>
          <div>
            <p className="text-xs font-medium text-slate-500">Active Tickets</p>
            <p className="text-2xl font-semibold tabular-nums text-slate-900 mt-0.5">
              {isLoadingTickets ? '—' : activeCount}
            </p>
            <p className="text-[11px] text-slate-400 mt-0.5">In progress</p>
          </div>
        </div>

        <div className="p-4 sm:px-5 flex items-start gap-3.5">
          <div className="w-9 h-9 rounded-lg bg-blue-50 text-blue-600 border border-blue-100 flex items-center justify-center shrink-0">
            <svg className="w-4 h-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.75}>
              <path strokeLinecap="round" strokeLinejoin="round" d="M9 12l2 2 4-4m6 2a9 9 0 11-18 0 9 9 0 0118 0z" />
            </svg>
          </div>
          <div>
            <p className="text-xs font-medium text-slate-500">Resolved</p>
            <p className="text-2xl font-semibold tabular-nums text-slate-900 mt-0.5">
              {isLoadingTickets ? '—' : resolvedCount}
            </p>
            <p className="text-[11px] text-slate-400 mt-0.5">Completed</p>
          </div>
        </div>

        {isStaff && (
          <div className="p-4 sm:px-5 flex items-start gap-3.5">
            <div className="w-9 h-9 rounded-lg bg-blue-50 text-blue-600 border border-blue-100 flex items-center justify-center shrink-0">
              <svg className="w-4 h-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.75}>
                <path strokeLinecap="round" strokeLinejoin="round" d="M12 6.253v13m0-13C10.832 5.477 9.246 5 7.5 5S4.168 5.477 3 6.253v13C4.168 18.477 5.754 18 7.5 18s3.332.477 4.5 1.253m0-13C13.168 5.477 14.754 5 16.5 5c1.747 0 3.332.477 4.5 1.253v13C19.832 18.477 18.247 18 16.5 18c-1.746 0-3.332.477-4.5 1.253" />
              </svg>
            </div>
            <div>
              <p className="text-xs font-medium text-slate-500">Knowledge Docs</p>
              <p className="text-2xl font-semibold tabular-nums text-slate-900 mt-0.5">
                {isLoadingDocs ? '—' : documents.length}
              </p>
              <p className="text-[11px] text-slate-400 mt-0.5">{totalChunks} indexed chunks</p>
            </div>
          </div>
        )}
      </div>

      {/* Segmented Ticket Status Distribution */}
      <section className="bg-white border border-slate-200/90 rounded-lg p-5" aria-label="Ticket Distribution">
        <div className="flex items-center justify-between gap-2 mb-3">
          <h2 className="text-sm font-semibold text-slate-900">Ticket Distribution</h2>
          <span className="text-xs tabular-nums text-slate-500">
            {isLoadingTickets ? 'Loading...' : `${totalTickets} total`}
          </span>
        </div>

        <div className="h-2.5 w-full rounded-full bg-slate-100 overflow-hidden flex gap-0.5">
          {!isLoadingTickets &&
            totalTickets > 0 &&
            statusDistribution
              .filter((seg) => seg.count > 0)
              .map((seg) => (
                <div
                  key={seg.key}
                  className={`h-full ${seg.barClass} transition-all`}
                  style={{ width: `${(seg.count / totalTickets) * 100}%` }}
                  title={`${seg.label}: ${seg.count} (${seg.pct}%)`}
                />
              ))}
        </div>

        {!isLoadingTickets && totalTickets === 0 ? (
          <p className="text-xs text-slate-400 mt-3">No tickets logged yet</p>
        ) : (
          <div className="mt-3.5 flex flex-wrap items-center gap-x-6 gap-y-2 text-xs">
            {statusDistribution
              .filter((seg) => !seg.conditional || seg.count > 0)
              .map((seg) => (
                <div key={seg.key} className="inline-flex items-center gap-2">
                  <span className={`w-2 h-2 rounded-full ${seg.barClass}`} />
                  <span className="text-slate-600">{seg.label}</span>
                  <span className="font-semibold text-slate-900 tabular-nums">
                    {isLoadingTickets ? '—' : seg.count}
                  </span>
                  {!isLoadingTickets && (
                    <span className="text-[11px] text-slate-400 tabular-nums">({seg.pct}%)</span>
                  )}
                </div>
              ))}
          </div>
        )}
      </section>

      {/* Main Content Area */}
      {isStaff ? (
        <div className="grid grid-cols-1 lg:grid-cols-12 gap-6 items-start">
          {/* Left 7 Columns: Compact Recent Tickets Table */}
          <section className="lg:col-span-7 bg-white border border-slate-200/90 rounded-xl overflow-hidden">
            <div className="px-5 py-3.5 border-b border-slate-200/80 flex items-center justify-between">
              <h2 className="text-sm font-semibold text-slate-900">Recent Tickets</h2>
              <Link
                href="/dashboard/tickets"
                className="text-xs font-medium text-blue-600 hover:text-blue-700 hover:underline"
              >
                View all
              </Link>
            </div>

            {ticketsError ? (
              <div role="alert" className="p-5 text-xs text-red-600">{ticketsError}</div>
            ) : isLoadingTickets ? (
              <div className="p-5 space-y-2.5 animate-pulse">
                {[1, 2, 3, 4].map((row) => (
                  <div key={row} className="h-8 bg-slate-100 rounded-md" />
                ))}
              </div>
            ) : recentTickets.length === 0 ? (
              <div className="p-8 text-center text-xs text-slate-500">No tickets yet.</div>
            ) : (
              <div className="overflow-x-auto">
                <table className="min-w-full divide-y divide-slate-200/80 text-[13px]">
                  <thead className="bg-slate-50/80 border-b border-slate-200">
                    <tr>
                      <th scope="col" className="px-4 py-2.5 text-left text-[11px] font-semibold uppercase tracking-wider text-slate-500">
                        ID
                      </th>
                      <th scope="col" className="px-4 py-2.5 text-left text-[11px] font-semibold uppercase tracking-wider text-slate-500">
                        Subject
                      </th>
                      <th scope="col" className="px-4 py-2.5 text-left text-[11px] font-semibold uppercase tracking-wider text-slate-500">
                        Status
                      </th>
                      <th scope="col" className="px-4 py-2.5 text-right text-[11px] font-semibold uppercase tracking-wider text-slate-500">
                        Updated
                      </th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-200/80">
                    {recentTickets.map((ticket) => (
                      <tr
                        key={ticket.id}
                        onClick={() => router.push(`/dashboard/tickets/${ticket.id}`)}
                        className="group hover:bg-blue-50/40 cursor-pointer transition-colors"
                      >
                        <td className="px-4 py-2.5 font-mono text-xs text-slate-500 whitespace-nowrap">
                          #{ticket.id}
                        </td>
                        <td className="px-4 py-2.5 font-medium text-slate-900 max-w-xs truncate">
                          <Link
                            href={`/dashboard/tickets/${ticket.id}`}
                            onClick={(e) => e.stopPropagation()}
                            className="group-hover:text-blue-600 transition-colors"
                          >
                            {formatTicketTitle(ticket.title)}
                          </Link>
                        </td>
                        <td className="px-4 py-2.5 whitespace-nowrap">
                          <span className="inline-flex items-center gap-1.5 text-xs font-medium text-slate-700">
                            <span className={`w-1.5 h-1.5 rounded-full ${getTicketStatusDotClass(ticket.status)}`} />
                            {formatTicketStatus(ticket.status)}
                          </span>
                        </td>
                        <td className="px-4 py-2.5 text-right text-xs tabular-nums text-slate-500 whitespace-nowrap">
                          {new Date(ticket.updated_at).toLocaleDateString()}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>

          {/* Right 5 Columns: Knowledge Base Panel with Bespoke Dashed Dropzone */}
          <section className="lg:col-span-5 bg-white border border-slate-200/90 rounded-xl overflow-hidden">
            <div className="px-5 py-3.5 border-b border-slate-200/80 flex items-center justify-between">
              <h2 className="text-sm font-semibold text-slate-900">Knowledge Base</h2>
              <span className="text-xs tabular-nums text-slate-500">
                {documents.length} files &middot; {totalChunks} chunks
              </span>
            </div>

            <div className="p-4 space-y-4">
              {isAdmin && (
                <form onSubmit={handleUpload} className="space-y-3 pb-4 border-b border-slate-200/80">
                  <label
                    htmlFor="kb-policy-file"
                    onDragOver={(e) => {
                      e.preventDefault();
                      setIsDragging(true);
                    }}
                    onDragLeave={() => setIsDragging(false)}
                    onDrop={handleDrop}
                    className={`block border border-dashed rounded-lg p-3.5 cursor-pointer transition-colors ${
                      isDragging
                        ? 'border-blue-500 bg-blue-50'
                        : 'border-blue-200 bg-blue-50/35 hover:bg-blue-50/70'
                    }`}
                  >
                    <input
                      id="kb-policy-file"
                      ref={fileInputRef}
                      type="file"
                      accept=".txt,.md,.pdf"
                      onChange={handleFileChange}
                      disabled={isUploading}
                      className="sr-only"
                    />
                    <div className="flex items-center justify-between gap-3">
                      <div className="flex items-center gap-2.5 min-w-0">
                        <div className="w-8 h-8 rounded-md bg-white border border-blue-100 text-blue-600 flex items-center justify-center shrink-0">
                          <svg className="w-4 h-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.75}>
                            <path strokeLinecap="round" strokeLinejoin="round" d="M4 16v1a3 3 0 003 3h10a3 3 0 003-3v-1m-4-8l-4-4m0 0L8 8m4-4v12" />
                          </svg>
                        </div>
                        <div className="min-w-0">
                          <p className="text-xs font-medium text-slate-800 truncate">
                            {selectedFile ? selectedFile.name : 'Choose or drop policy file'}
                          </p>
                          <p className="text-[11px] text-slate-500">
                            {selectedFile
                              ? `${Math.max(1, Math.round(selectedFile.size / 1024))} KB ready to index`
                              : 'Upserts directly into ChromaDB'}
                          </p>
                        </div>
                      </div>
                      <div className="flex items-center gap-1 shrink-0">
                        <span className="bg-blue-50 text-blue-700 text-[10px] font-mono px-1.5 py-0.5 rounded border border-blue-100">
                          TXT
                        </span>
                        <span className="bg-blue-50 text-blue-700 text-[10px] font-mono px-1.5 py-0.5 rounded border border-blue-100">
                          MD
                        </span>
                        <span className="bg-blue-50 text-blue-700 text-[10px] font-mono px-1.5 py-0.5 rounded border border-blue-100">
                          PDF
                        </span>
                      </div>
                    </div>
                  </label>

                  <div className="flex items-center justify-end gap-2">
                    {selectedFile && (
                      <button
                        type="button"
                        onClick={() => {
                          selectPolicyFile(null);
                          if (fileInputRef.current) fileInputRef.current.value = '';
                        }}
                        className="text-xs text-slate-500 hover:text-slate-700 px-2 py-1 cursor-pointer"
                      >
                        Clear
                      </button>
                    )}
                    <Button
                      type="submit"
                      variant="primary"
                      isLoading={isUploading}
                      disabled={!selectedFile || isUploading}
                      className="h-8 px-3.5 text-xs"
                    >
                      Upload &amp; Index Policy
                    </Button>
                  </div>

                  {uploadError && (
                    <div role="alert" className="rounded-lg bg-red-50 border border-red-200 p-2.5 text-xs text-red-700">
                      {uploadError}
                    </div>
                  )}

                  {uploadResult && (
                    <div role="status" className="rounded-lg bg-emerald-50 border border-emerald-200 p-2.5 flex items-center justify-between gap-2 text-xs text-emerald-800">
                      <span className="truncate">
                        Indexed <strong>{uploadResult.filename}</strong> ({uploadResult.chunk_count} chunks)
                      </span>
                      <Link href="/dashboard/chat" className="font-medium text-blue-700 hover:underline shrink-0">
                        Test query
                      </Link>
                    </div>
                  )}
                </form>
              )}

              {docsError ? (
                <div role="alert" className="text-xs text-red-600">{docsError}</div>
              ) : isLoadingDocs ? (
                <div className="space-y-2 animate-pulse">
                  {[1, 2, 3].map((row) => (
                    <div key={row} className="h-7 bg-slate-100 rounded-md" />
                  ))}
                </div>
              ) : documents.length === 0 ? (
                <div className="text-xs text-slate-500">No indexed documents.</div>
              ) : (
                <div>
                  <ul className="space-y-1 max-h-64 overflow-y-auto">
                    {documents.map((doc) => {
                      const isSelected = previewDoc?.source === doc.source;
                      return (
                        <li key={doc.source}>
                          <button
                            type="button"
                            onClick={() => handleSelectPolicyDoc(doc)}
                            aria-expanded={isSelected}
                            className={`w-full px-2.5 py-2 rounded-md border flex items-center justify-between gap-3 text-xs text-left transition-colors cursor-pointer ${
                              isSelected
                                ? 'bg-blue-50/60 border-blue-200/80 text-slate-900'
                                : 'border-transparent hover:bg-slate-50 text-slate-700'
                            }`}
                          >
                            <span className="font-mono truncate">{doc.source}</span>
                            <span className="tabular-nums text-slate-500 shrink-0">
                              {doc.chunk_count} chunks
                            </span>
                          </button>
                        </li>
                      );
                    })}
                  </ul>

                  {previewDoc && (
                    <div
                      className="bg-slate-50/90 border border-slate-200/80 rounded-md p-3.5 mt-3 space-y-2.5"
                      aria-label="Indexed Policy Preview"
                    >
                      <div className="flex items-center justify-between gap-2 border-b border-slate-200/80 pb-2">
                        <div className="flex items-center gap-2 min-w-0">
                          <span className="font-mono text-xs font-semibold text-slate-900 truncate">
                            {previewDoc.source}
                          </span>
                          <span className="bg-blue-50 text-blue-700 border border-blue-200/80 text-[11px] font-medium px-2 py-0.5 rounded-full tabular-nums shrink-0">
                            {previewDoc.chunk_count} chunks
                          </span>
                        </div>
                        <button
                          type="button"
                          onClick={() => {
                            previewSeqRef.current += 1;
                            setPreviewDoc(null);
                            setPreviewMatches([]);
                            setPreviewError(null);
                            setIsLoadingPreview(false);
                          }}
                          className="text-xs text-slate-500 hover:text-slate-900 px-2 py-0.5 rounded hover:bg-slate-200/60 transition-colors cursor-pointer shrink-0"
                        >
                          Close
                        </button>
                      </div>

                      {isLoadingPreview ? (
                        <p className="text-xs text-slate-500">
                          Loading indexed policy chunks...
                        </p>
                      ) : previewError ? (
                        <p className="text-xs text-red-600" role="alert">
                          {previewError}
                        </p>
                      ) : previewMatches.length > 0 ? (
                        <div className="space-y-2">
                          {previewMatches.map((match, idx) => (
                            <div
                              key={`${match.source}-${idx}`}
                              className="bg-white border border-slate-200/70 rounded p-2.5 text-xs leading-relaxed text-slate-700"
                            >
                              {match.snippet}
                            </div>
                          ))}
                        </div>
                      ) : (
                        <p className="text-xs text-slate-500">
                          No previewable text chunk returned for this document.
                        </p>
                      )}
                    </div>
                  )}
                </div>
              )}
            </div>
          </section>
        </div>
      ) : (
        <div className="grid grid-cols-1 lg:grid-cols-12 gap-6 items-start">
          {/* Employee Recent Tickets Table */}
          <section className="lg:col-span-8 bg-white border border-slate-200/90 rounded-xl overflow-hidden">
            <div className="px-5 py-3.5 border-b border-slate-200/80 flex items-center justify-between">
              <h2 className="text-sm font-semibold text-slate-900">Recent Tickets</h2>
              <Link
                href="/dashboard/tickets"
                className="text-xs font-medium text-blue-600 hover:text-blue-700 hover:underline"
              >
                View all
              </Link>
            </div>
            {ticketsError ? (
              <div role="alert" className="p-5 text-xs text-red-600">{ticketsError}</div>
            ) : isLoadingTickets ? (
              <div className="p-5 space-y-2.5 animate-pulse">
                {[1, 2, 3].map((row) => (
                  <div key={row} className="h-8 bg-slate-100 rounded-md" />
                ))}
              </div>
            ) : recentTickets.length === 0 ? (
              <div className="p-8 text-center text-xs text-slate-500">
                No tickets yet. Start an AI support session whenever you need help.
              </div>
            ) : (
              <div className="overflow-x-auto">
                <table className="min-w-full divide-y divide-slate-200/80 text-[13px]">
                  <thead className="bg-slate-50/80 border-b border-slate-200">
                    <tr>
                      <th scope="col" className="px-4 py-2.5 text-left text-[11px] font-semibold uppercase tracking-wider text-slate-500">
                        ID
                      </th>
                      <th scope="col" className="px-4 py-2.5 text-left text-[11px] font-semibold uppercase tracking-wider text-slate-500">
                        Subject
                      </th>
                      <th scope="col" className="px-4 py-2.5 text-left text-[11px] font-semibold uppercase tracking-wider text-slate-500">
                        Status
                      </th>
                      <th scope="col" className="px-4 py-2.5 text-right text-[11px] font-semibold uppercase tracking-wider text-slate-500">
                        Updated
                      </th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-200/80">
                    {recentTickets.map((ticket) => (
                      <tr
                        key={ticket.id}
                        onClick={() => router.push(`/dashboard/tickets/${ticket.id}`)}
                        className="group hover:bg-blue-50/40 cursor-pointer transition-colors"
                      >
                        <td className="px-4 py-2.5 font-mono text-xs text-slate-500 whitespace-nowrap">
                          #{ticket.id}
                        </td>
                        <td className="px-4 py-2.5 font-medium text-slate-900 max-w-xs truncate">
                          <Link
                            href={`/dashboard/tickets/${ticket.id}`}
                            onClick={(e) => e.stopPropagation()}
                            className="group-hover:text-blue-600 transition-colors"
                          >
                            {formatTicketTitle(ticket.title)}
                          </Link>
                        </td>
                        <td className="px-4 py-2.5 whitespace-nowrap">
                          <span className="inline-flex items-center gap-1.5 text-xs font-medium text-slate-700">
                            <span className={`w-1.5 h-1.5 rounded-full ${getTicketStatusDotClass(ticket.status)}`} />
                            {formatTicketStatus(ticket.status, true)}
                          </span>
                        </td>
                        <td className="px-4 py-2.5 text-right text-xs tabular-nums text-slate-500 whitespace-nowrap">
                          {new Date(ticket.updated_at).toLocaleDateString()}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>

          {/* Employee Quick Links */}
          <div className="lg:col-span-4 space-y-3">
            <Link
              href="/dashboard/chat"
              className="group flex items-start gap-3 p-4 bg-white border border-slate-200/90 rounded-xl hover:border-blue-300 hover:bg-blue-50/20 transition-colors"
            >
              <div className="w-9 h-9 rounded-lg bg-blue-50 text-blue-600 border border-blue-100 flex items-center justify-center shrink-0">
                <svg className="w-4 h-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.75}>
                  <path strokeLinecap="round" strokeLinejoin="round" d="M8 10h.01M12 10h.01M16 10h.01M9 16H5a2 2 0 01-2-2V6a2 2 0 012-2h14a2 2 0 012 2v8a2 2 0 01-2 2h-5l-5 5v-5z" />
                </svg>
              </div>
              <div>
                <p className="text-sm font-medium text-slate-900 group-hover:text-blue-600 transition-colors">
                  Ask AI IT Support
                </p>
                <p className="text-xs text-slate-500 mt-0.5">Troubleshoot issues or request software access.</p>
              </div>
            </Link>

            <Link
              href="/dashboard/tickets"
              className="group flex items-start gap-3 p-4 bg-white border border-slate-200/90 rounded-xl hover:border-blue-300 hover:bg-blue-50/20 transition-colors"
            >
              <div className="w-9 h-9 rounded-lg bg-blue-50 text-blue-600 border border-blue-100 flex items-center justify-center shrink-0">
                <svg className="w-4 h-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.75}>
                  <path strokeLinecap="round" strokeLinejoin="round" d="M9 5H7a2 2 0 00-2 2v12a2 2 0 002 2h10a2 2 0 002-2V7a2 2 0 00-2-2h-2M9 5a2 2 0 002 2h2a2 2 0 002-2M9 5a2 2 0 012-2h2a2 2 0 012 2" />
                </svg>
              </div>
              <div>
                <p className="text-sm font-medium text-slate-900 group-hover:text-blue-600 transition-colors">
                  View All Tickets
                </p>
                <p className="text-xs text-slate-500 mt-0.5">Check approval status and ticket history.</p>
              </div>
            </Link>
          </div>
        </div>
      )}

      {/* Live Architecture & Service Status Strip */}
      <section
        className="bg-white border border-slate-200/90 rounded-lg px-5 py-3.5"
        aria-label="System Architecture Status"
      >
        <div className="grid grid-cols-1 md:grid-cols-3 gap-4 md:gap-0 md:divide-x md:divide-slate-200/80 text-xs">
          <div className="flex items-center justify-between md:pr-5 gap-3">
            <div className="flex items-center gap-2 min-w-0">
              <span
                className={`w-2 h-2 rounded-full shrink-0 ${
                  ticketsError ? 'bg-red-500' : 'bg-emerald-500'
                }`}
              />
              <span className="font-medium text-slate-900 truncate">Neon PostgreSQL</span>
              <span
                className={`text-[11px] font-medium ${
                  ticketsError ? 'text-red-600' : 'text-emerald-700'
                }`}
              >
                {ticketsError ? 'Issue' : 'Connected'}
              </span>
            </div>
            <span className="text-slate-500 tabular-nums shrink-0">
              {isLoadingTickets
                ? 'Syncing...'
                : `${totalTickets} ${totalTickets === 1 ? 'record' : 'records'} synced`}
            </span>
          </div>

          <div className="flex items-center justify-between md:px-5 gap-3">
            <div className="flex items-center gap-2 min-w-0">
              <span
                className={`w-2 h-2 rounded-full shrink-0 ${
                  !isLoadingDocs && documents.length > 0 ? 'bg-blue-600' : 'bg-slate-400'
                }`}
              />
              <span className="font-medium text-slate-900 truncate">ChromaDB Vector Store</span>
              <span
                className={`text-[11px] font-medium ${
                  !isLoadingDocs && documents.length > 0 ? 'text-blue-700' : 'text-slate-500'
                }`}
              >
                {!isLoadingDocs && documents.length > 0 ? 'Indexed' : 'Awaiting index'}
              </span>
            </div>
            <span className="text-slate-500 tabular-nums shrink-0">
              {isLoadingDocs
                ? 'Checking...'
                : documents.length > 0
                  ? `${documents.length} policy ${documents.length === 1 ? 'doc' : 'docs'} active`
                  : 'Awaiting index'}
            </span>
          </div>

          <div className="flex items-center justify-between md:pl-5 gap-3">
            <div className="flex items-center gap-2 min-w-0">
              <span className="w-2 h-2 rounded-full bg-emerald-500 shrink-0" />
              <span className="font-medium text-slate-900 truncate">LangGraph Multi-Agent</span>
              <span className="text-[11px] font-medium text-emerald-700">Ready</span>
            </div>
            <span className="text-slate-500 shrink-0">Intent + RAG + RBAC Guard</span>
          </div>
        </div>
      </section>
    </div>
  );
}
