'use client';

import React, { useEffect, useRef, useState, useSyncExternalStore } from 'react';
import Link from 'next/link';
import { useRouter } from 'next/navigation';
import { ticketsApi } from '@/lib/tickets';
import { getUserSession, UserSession } from '@/lib/auth';
import { formatIstDateTime, parseUtcTimestamp } from '@/lib/dateTime';
import {
  formatTicketPriority,
  formatTicketStatus,
  formatTicketTitle,
  getTicketStatusDotClass,
} from '@/lib/ticketStatus';
import { TicketResponse } from '@/types/api';
import { Card } from '@/components/ui/Card';

const emptySubscribe = () => () => {};
const SERVER_SESSION: UserSession = { username: '', role: 'user' };

type TicketFilter = 'ALL' | 'PENDING_APPROVAL' | 'OPEN' | 'IN_PROGRESS' | 'RESOLVED';

const FILTER_OPTIONS: { key: TicketFilter; label: string }[] = [
  { key: 'ALL', label: 'All' },
  { key: 'PENDING_APPROVAL', label: 'Pending Approval' },
  { key: 'OPEN', label: 'Open' },
  { key: 'IN_PROGRESS', label: 'In Progress' },
  { key: 'RESOLVED', label: 'Resolved' },
];

function escapeCsvCell(value: string | number | null | undefined): string {
  const str = String(value ?? '');
  if (/[",\r\n]/.test(str)) {
    return `"${str.replace(/"/g, '""')}"`;
  }
  return str;
}

export default function TicketsPage() {
  const router = useRouter();
  const session = useSyncExternalStore(
    emptySubscribe,
    () => getUserSession(),
    () => SERVER_SESSION
  );
  const isStaff = session.role === 'admin' || session.role === 'it_support';

  const [tickets, setTickets] = useState<TicketResponse[]>([]);
  const [isLoading, setIsLoading] = useState(true);
  const [error, setError] = useState('');
  const [activeFilter, setActiveFilter] = useState<TicketFilter>('ALL');
  const [searchQuery, setSearchQuery] = useState('');
  const searchInputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key !== '/' || e.metaKey || e.ctrlKey || e.altKey) return;
      const target = e.target as HTMLElement | null;
      if (
        target &&
        (target.tagName === 'INPUT' ||
          target.tagName === 'TEXTAREA' ||
          target.tagName === 'SELECT' ||
          target.isContentEditable)
      ) {
        return;
      }
      if (searchInputRef.current) {
        e.preventDefault();
        searchInputRef.current.focus();
        searchInputRef.current.select();
      }
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, []);

  useEffect(() => {
    let active = true;
    ticketsApi
      .getAll()
      .then((data) => {
        if (active) setTickets(data);
      })
      .catch((err: unknown) => {
        if (active) setError('Unable to load tickets. Please try again.');
        console.error(err);
      })
      .finally(() => {
        if (active) setIsLoading(false);
      });
    return () => {
      active = false;
    };
  }, []);

  if (isLoading) {
    return (
      <div className="py-7 px-6 max-w-7xl mx-auto space-y-5 animate-pulse">
        <div className="flex items-center justify-between">
          <div className="h-7 w-40 bg-slate-200/80 rounded-md" />
          <div className="h-8 w-28 bg-slate-200/80 rounded-lg" />
        </div>
        <div className="h-10 border-b border-slate-200 flex items-center justify-between">
          <div className="flex gap-4">
            {[1, 2, 3, 4].map((i) => (
              <div key={i} className="h-5 w-20 bg-slate-200/70 rounded" />
            ))}
          </div>
          <div className="h-8 w-52 bg-slate-200/70 rounded-md" />
        </div>
        <div className="bg-white border border-slate-200/90 rounded-xl p-4 space-y-3">
          {[1, 2, 3, 4, 5].map((r) => (
            <div key={r} className="h-10 bg-slate-100 rounded-md" />
          ))}
        </div>
      </div>
    );
  }

  if (error) {
    return (
      <div className="p-6 max-w-7xl mx-auto">
        <Card className="p-6 text-center text-red-700 bg-red-50 border-red-200 text-sm">{error}</Card>
      </div>
    );
  }

  const countForFilter = (filterKey: TicketFilter) => {
    if (filterKey === 'ALL') return tickets.length;
    return tickets.filter((t) => (t.status || '').toUpperCase() === filterKey).length;
  };

  const normalizedQuery = searchQuery.trim().toLowerCase();
  const visibleTickets = tickets
    .filter((t) => activeFilter === 'ALL' || (t.status || '').toUpperCase() === activeFilter)
    .filter((t) => {
      if (!normalizedQuery) return true;
      const readableTitle = formatTicketTitle(t.title).toLowerCase();
      return (
        String(t.id).includes(normalizedQuery) ||
        `#${t.id}`.includes(normalizedQuery) ||
        readableTitle.includes(normalizedQuery) ||
        t.title.toLowerCase().includes(normalizedQuery)
      );
    })
    .slice()
    .sort((a, b) => parseUtcTimestamp(b.updated_at).getTime() - parseUtcTimestamp(a.updated_at).getTime());

  const handleExportCsv = () => {
    if (visibleTickets.length === 0) return;
    const headers = ['Ticket ID', 'Title', 'Status', 'Priority', 'Requester ID', 'Created At (IST)', 'Updated At (IST)'];
    const rows = visibleTickets.map((t) =>
      [
        t.id,
        formatTicketTitle(t.title),
        formatTicketStatus(t.status, !isStaff),
        formatTicketPriority(t.priority),
        t.user_id,
        formatIstDateTime(t.created_at, { includeYear: true }),
        formatIstDateTime(t.updated_at, { includeYear: true }),
      ]
        .map(escapeCsvCell)
        .join(',')
    );
    const csvContent = [headers.map(escapeCsvCell).join(','), ...rows].join('\r\n');
    const blob = new Blob([csvContent], { type: 'text/csv;charset=utf-8;' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.setAttribute('download', 'nexora-tickets-export.csv');
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    URL.revokeObjectURL(url);
  };

  return (
    <div className="py-7 px-6 max-w-7xl mx-auto space-y-5">
      {/* Flat Unboxed Header */}
      <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
        <div className="flex items-center gap-2.5">
          <h1 className="text-xl font-semibold tracking-tight text-slate-900">
            {isStaff ? 'All Tickets' : 'My Tickets'}
          </h1>
          <span className="px-2 py-0.5 rounded-full bg-blue-50 text-blue-700 border border-blue-100 text-xs font-medium tabular-nums">
            {tickets.length}
          </span>
        </div>

        <Link
          href="/dashboard/chat"
          className="inline-flex items-center gap-1.5 justify-center px-3.5 py-2 rounded-lg text-xs font-medium text-white bg-blue-600 hover:bg-blue-700 transition-colors shrink-0"
        >
          <svg className="w-4 h-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.75}>
            <path strokeLinecap="round" strokeLinejoin="round" d="M12 4v16m8-8H4" />
          </svg>
          <span>New Request</span>
        </Link>
      </div>

      {/* Linear-style Command Bar: Segmented Status Tabs + Search + CSV Export */}
      <div className="flex flex-col lg:flex-row lg:items-center lg:justify-between gap-3">
        <div
          className="inline-flex items-center gap-1 bg-slate-100/80 p-1 rounded-lg overflow-x-auto max-w-full"
          role="tablist"
          aria-label="Filter tickets by status"
        >
          {FILTER_OPTIONS.map((opt) => {
            const count = countForFilter(opt.key);
            const isSelected = activeFilter === opt.key;
            return (
              <button
                key={opt.key}
                type="button"
                role="tab"
                aria-selected={isSelected}
                onClick={() => setActiveFilter(opt.key)}
                className={`inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-md text-xs font-medium whitespace-nowrap transition-colors cursor-pointer ${
                  isSelected
                    ? 'bg-white text-slate-900 shadow-xs border border-slate-200/80'
                    : 'text-slate-600 hover:text-slate-900 border border-transparent'
                }`}
              >
                <span>{opt.label}</span>
                <span
                  className={`text-[11px] tabular-nums ${
                    isSelected ? 'text-blue-600 font-semibold' : 'text-slate-400'
                  }`}
                >
                  {count}
                </span>
              </button>
            );
          })}
        </div>

        <div className="flex items-center gap-2 shrink-0">
          <div className="relative flex-1 sm:flex-initial">
            <svg
              className="w-3.5 h-3.5 text-slate-400 absolute left-2.5 top-1/2 -translate-y-1/2 pointer-events-none"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth={1.75}
            >
              <path strokeLinecap="round" strokeLinejoin="round" d="M21 21l-6-6m2-5a7 7 0 11-14 0 7 7 0 0114 0z" />
            </svg>
            <input
              ref={searchInputRef}
              type="text"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              placeholder="Search tickets..."
              aria-label="Search tickets"
              className="h-8 w-full sm:w-64 pl-8 pr-8 text-xs bg-white text-slate-900 placeholder:text-slate-400 border border-slate-200 rounded-md focus:outline-none focus:border-blue-600 focus:ring-4 focus:ring-blue-600/10"
            />
            <kbd
              aria-hidden="true"
              className="border border-slate-200 bg-slate-50 text-[11px] font-mono text-slate-400 px-1.5 py-0.5 rounded absolute right-2 top-1/2 -translate-y-1/2 pointer-events-none leading-none"
            >
              /
            </kbd>
          </div>

          <button
            type="button"
            onClick={handleExportCsv}
            disabled={visibleTickets.length === 0}
            className="inline-flex items-center gap-1.5 border border-slate-200 bg-white hover:bg-slate-50 text-slate-700 text-xs font-medium px-3 py-2 rounded-md transition-colors disabled:opacity-50 disabled:cursor-not-allowed cursor-pointer shrink-0 h-8"
          >
            <svg className="w-3.5 h-3.5 text-slate-500" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.75}>
              <path strokeLinecap="round" strokeLinejoin="round" d="M4 16v2a2 2 0 002 2h12a2 2 0 002-2v-2M7 10l5 5 5-5M12 15V3" />
            </svg>
            <span>Export CSV</span>
          </button>
        </div>
      </div>

      {/* Structured Data Table */}
      {visibleTickets.length === 0 ? (
        <div className="bg-white border border-slate-200/90 rounded-xl p-12 text-center">
          <div className="w-10 h-10 rounded-xl bg-blue-50 text-blue-600 border border-blue-100 mx-auto mb-3 flex items-center justify-center">
            <svg className="w-5 h-5" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.75}>
              <path strokeLinecap="round" strokeLinejoin="round" d="M9 5H7a2 2 0 00-2 2v12a2 2 0 002 2h10a2 2 0 002-2V7a2 2 0 00-2-2h-2M9 5a2 2 0 002 2h2a2 2 0 002-2M9 5a2 2 0 012-2h2a2 2 0 012 2" />
            </svg>
          </div>
          <p className="text-sm font-semibold text-slate-900">
            {tickets.length === 0 ? 'No tickets yet' : 'No matching tickets'}
          </p>
          <p className="text-xs text-slate-500 mt-1">
            {tickets.length === 0
              ? 'Create a new request in AI Chat whenever you need IT support.'
              : 'Adjust the status tab or search filter to view other requests.'}
          </p>
        </div>
      ) : (
        <div className="bg-white border border-slate-200/90 rounded-xl overflow-hidden">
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
                  {isStaff && (
                    <th scope="col" className="px-4 py-2.5 text-left text-[11px] font-semibold uppercase tracking-wider text-slate-500">
                      Requester
                    </th>
                  )}
                  <th scope="col" className="px-4 py-2.5 text-left text-[11px] font-semibold uppercase tracking-wider text-slate-500">
                    Priority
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
                {visibleTickets.map((ticket) => (
                  <tr
                    key={ticket.id}
                    onClick={() => router.push(`/dashboard/tickets/${ticket.id}`)}
                    className="group hover:bg-blue-50/40 cursor-pointer transition-colors"
                  >
                    <td className="px-4 py-3 font-mono text-xs text-slate-500 whitespace-nowrap">
                      #{ticket.id}
                    </td>
                    <td className="px-4 py-3 font-medium text-slate-900 max-w-md truncate">
                      <Link
                        href={`/dashboard/tickets/${ticket.id}`}
                        onClick={(e) => e.stopPropagation()}
                        className="group-hover:text-blue-600 transition-colors"
                      >
                        {formatTicketTitle(ticket.title)}
                      </Link>
                    </td>
                    {isStaff && (
                      <td className="px-4 py-3 text-slate-600 whitespace-nowrap">
                        <span className="inline-flex items-center gap-2">
                          <span className="w-6 h-6 rounded-full bg-blue-50 text-blue-700 border border-blue-100 text-[11px] font-semibold inline-flex items-center justify-center shrink-0">
                            U{ticket.user_id}
                          </span>
                          <span>User #{ticket.user_id}</span>
                        </span>
                      </td>
                    )}
                    <td className="px-4 py-3 text-slate-600 whitespace-nowrap">
                      {formatTicketPriority(ticket.priority)}
                    </td>
                    <td className="px-4 py-3 whitespace-nowrap">
                      <span className="inline-flex items-center gap-1.5 text-slate-700 font-medium">
                        <span className={`w-1.5 h-1.5 rounded-full ${getTicketStatusDotClass(ticket.status)}`} />
                        {formatTicketStatus(ticket.status, !isStaff)}
                      </span>
                    </td>
                    <td className="px-4 py-3 text-right tabular-nums text-slate-500 whitespace-nowrap">
                      <span className="inline-flex items-center gap-1.5">
                        <span>{formatIstDateTime(ticket.updated_at)}</span>
                        <svg
                          className="w-3.5 h-3.5 text-slate-300 group-hover:text-blue-600 group-hover:translate-x-0.5 transition-all"
                          viewBox="0 0 24 24"
                          fill="none"
                          stroke="currentColor"
                          strokeWidth={1.75}
                        >
                          <path strokeLinecap="round" strokeLinejoin="round" d="M9 5l7 7-7 7" />
                        </svg>
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </div>
  );
}
