'use client';

import React, { useEffect, useState, useSyncExternalStore } from 'react';
import Link from 'next/link';
import { useRouter } from 'next/navigation';
import { ticketsApi } from '@/lib/tickets';
import { getUserSession, UserSession } from '@/lib/auth';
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

type TicketFilter = 'ALL' | 'PENDING_APPROVAL' | 'APPROVED' | 'IN_PROGRESS' | 'RESOLVED';

const FILTER_OPTIONS: { key: TicketFilter; label: string }[] = [
  { key: 'ALL', label: 'All' },
  { key: 'PENDING_APPROVAL', label: 'Pending Approval' },
  { key: 'APPROVED', label: 'Approved' },
  { key: 'IN_PROGRESS', label: 'In Progress' },
  { key: 'RESOLVED', label: 'Resolved' },
];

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
    return tickets.filter((t) => t.status.toUpperCase() === filterKey).length;
  };

  const normalizedQuery = searchQuery.trim().toLowerCase();
  const visibleTickets = tickets
    .filter((t) => activeFilter === 'ALL' || t.status.toUpperCase() === activeFilter)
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
    .sort((a, b) => new Date(b.updated_at).getTime() - new Date(a.updated_at).getTime());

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

      {/* Underline Tabs + Search Toolbar */}
      <div className="border-b border-slate-200 flex flex-col md:flex-row md:items-center md:justify-between gap-3">
        <div className="flex items-center gap-5 overflow-x-auto -mb-px">
          {FILTER_OPTIONS.map((opt) => {
            const count = countForFilter(opt.key);
            const isSelected = activeFilter === opt.key;
            return (
              <button
                key={opt.key}
                type="button"
                onClick={() => setActiveFilter(opt.key)}
                className={`inline-flex items-center gap-1.5 py-2.5 text-xs font-medium border-b-2 whitespace-nowrap transition-colors cursor-pointer ${
                  isSelected
                    ? 'border-blue-600 text-blue-600'
                    : 'border-transparent text-slate-500 hover:text-slate-900'
                }`}
              >
                <span>{opt.label}</span>
                <span className="text-[11px] tabular-nums text-slate-400">{count}</span>
              </button>
            );
          })}
        </div>

        <div className="relative pb-2 md:pb-1.5 shrink-0">
          <svg
            className="w-4 h-4 text-slate-400 absolute left-2.5 top-2 pointer-events-none"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            strokeWidth={1.75}
          >
            <path strokeLinecap="round" strokeLinejoin="round" d="M21 21l-6-6m2-5a7 7 0 11-14 0 7 7 0 0114 0z" />
          </svg>
          <input
            type="search"
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            placeholder="Search tickets..."
            aria-label="Search tickets"
            className="h-8 w-full md:w-60 pl-8 pr-2.5 text-xs bg-white text-slate-900 placeholder:text-slate-400 border border-slate-200 rounded-lg focus:outline-none focus:border-blue-600 focus:ring-4 focus:ring-blue-600/10"
          />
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
                        <span>{new Date(ticket.updated_at).toLocaleDateString()}</span>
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
