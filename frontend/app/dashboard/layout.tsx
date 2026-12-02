'use client';

import { useEffect, useSyncExternalStore } from 'react';
import { useRouter, usePathname } from 'next/navigation';
import { authApi, getUserSession, UserSession } from '@/lib/auth';
import Link from 'next/link';

const emptySubscribe = () => () => {};
const SERVER_SESSION: UserSession = { username: '', role: 'user' };

type NavKey = 'overview' | 'tickets' | 'chat';

const ROLE_CONFIG = {
  admin: {
    roleTag: 'Admin',
    breadcrumb: 'Admin Console',
    navItems: [
      { key: 'overview' as NavKey, name: 'Command Center', href: '/dashboard' },
      { key: 'tickets' as NavKey, name: 'All Tickets', href: '/dashboard/tickets' },
      { key: 'chat' as NavKey, name: 'AI Chat', href: '/dashboard/chat' },
    ],
  },
  it_support: {
    roleTag: 'IT Support',
    breadcrumb: 'IT Support',
    navItems: [
      { key: 'overview' as NavKey, name: 'Overview', href: '/dashboard' },
      { key: 'tickets' as NavKey, name: 'All Tickets', href: '/dashboard/tickets' },
      { key: 'chat' as NavKey, name: 'AI Chat', href: '/dashboard/chat' },
    ],
  },
  user: {
    roleTag: 'Employee',
    breadcrumb: 'Employee Portal',
    navItems: [
      { key: 'overview' as NavKey, name: 'Overview', href: '/dashboard' },
      { key: 'tickets' as NavKey, name: 'My Tickets', href: '/dashboard/tickets' },
      { key: 'chat' as NavKey, name: 'AI Support', href: '/dashboard/chat' },
    ],
  },
} as const;

function NavIcon({ itemKey, isActive }: { itemKey: NavKey; isActive: boolean }) {
  const colorClass = isActive ? 'text-blue-300' : 'text-slate-400 group-hover:text-slate-200';
  if (itemKey === 'overview') {
    return (
      <svg className={`w-4 h-4 shrink-0 transition-colors ${colorClass}`} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.75}>
        <path strokeLinecap="round" strokeLinejoin="round" d="M3 13h8V3H3v10zm0 8h8v-6H3v6zm10 0h8V11h-8v10zm0-18v6h8V3h-8z" />
      </svg>
    );
  }
  if (itemKey === 'tickets') {
    return (
      <svg className={`w-4 h-4 shrink-0 transition-colors ${colorClass}`} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.75}>
        <path strokeLinecap="round" strokeLinejoin="round" d="M9 5H7a2 2 0 00-2 2v12a2 2 0 002 2h10a2 2 0 002-2V7a2 2 0 00-2-2h-2M9 5a2 2 0 002 2h2a2 2 0 002-2M9 5a2 2 0 012-2h2a2 2 0 012 2" />
      </svg>
    );
  }
  return (
    <svg className={`w-4 h-4 shrink-0 transition-colors ${colorClass}`} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.75}>
      <path strokeLinecap="round" strokeLinejoin="round" d="M8 10h.01M12 10h.01M16 10h.01M9 16H5a2 2 0 01-2-2V6a2 2 0 012-2h14a2 2 0 012 2v8a2 2 0 01-2 2h-5l-5 5v-5z" />
    </svg>
  );
}

export default function DashboardLayout({ children }: { children: React.ReactNode }) {
  const router = useRouter();
  const pathname = usePathname();

  const session = useSyncExternalStore(
    emptySubscribe,
    () => getUserSession(),
    () => SERVER_SESSION
  );

  useEffect(() => {
    const token = localStorage.getItem('token');
    if (!token) {
      router.push('/login');
    }
  }, [router]);

  const handleLogout = () => {
    authApi.logout();
  };

  const roleConfig = ROLE_CONFIG[session.role];

  return (
    <div className="min-h-screen bg-[#F4F7FB] text-[#0F172A] flex flex-col md:flex-row">
      <aside className="w-full md:w-60 shrink-0 bg-[#0F172A] text-white md:h-screen md:sticky md:top-0 flex flex-col justify-between overflow-y-auto">
        <div>
          <div className="px-5 py-4 border-b border-white/10">
            <h1 className="text-lg font-semibold tracking-tight text-white">Nexora</h1>
            <p className="text-xs text-blue-200/75 mt-0.5">IT Service Desk</p>
          </div>

          <nav className="px-3 py-4 space-y-1">
            {roleConfig.navItems.map((item) => {
              const isActive =
                item.href === '/dashboard/tickets'
                  ? pathname.startsWith('/dashboard/tickets')
                  : pathname === item.href;
              return (
                <Link
                  key={item.href}
                  href={item.href}
                  className={`group flex items-center gap-2.5 px-3 py-2 rounded-lg text-[13px] transition-colors ${
                    isActive
                      ? 'bg-blue-500/15 text-white border border-blue-400/25 font-medium'
                      : 'text-slate-300 border border-transparent hover:text-white hover:bg-white/5'
                  }`}
                >
                  <NavIcon itemKey={item.key} isActive={isActive} />
                  <span>{item.name}</span>
                </Link>
              );
            })}
          </nav>
        </div>

        <div className="p-3 pb-14 border-t border-white/10 space-y-1">
          <div className="flex items-center justify-between px-3 py-2 rounded-lg text-xs text-slate-300 bg-white/5">
            <span className="truncate font-medium">{session.username || 'User Account'}</span>
            <span className="text-[10px] uppercase tracking-wider text-blue-200/70 ml-2 shrink-0">
              {session.role.replace('_', ' ')}
            </span>
          </div>
          <button
            onClick={handleLogout}
            className="w-full text-left flex items-center gap-2 px-3 py-2 hover:bg-white/5 rounded-lg text-[13px] font-medium text-slate-300 hover:text-red-400 transition-colors cursor-pointer"
          >
            <svg className="w-4 h-4 shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.75}>
              <path strokeLinecap="round" strokeLinejoin="round" d="M17 16l4-4m0 0l-4-4m4 4H7m6 4v1a3 3 0 01-3 3H6a3 3 0 01-3-3V7a3 3 0 013-3h4a3 3 0 013 3v1" />
            </svg>
            <span>Logout</span>
          </button>
        </div>
      </aside>

      <main className="flex-1 bg-[#F4F7FB] text-[#0F172A] min-h-screen flex flex-col min-w-0">
        <header className="h-12 bg-white border-b border-slate-200/90 px-6 flex items-center justify-between text-xs text-slate-500 shrink-0">
          <div className="flex items-center gap-1.5">
            <span className="font-medium text-slate-700">Nexora</span>
            <span>/</span>
            <span>{roleConfig.breadcrumb}</span>
          </div>
          <span className="inline-flex items-center px-2.5 py-0.5 rounded-full text-xs font-medium bg-blue-50 text-blue-700 border border-blue-200/80">
            {roleConfig.roleTag}
          </span>
        </header>

        <div className="flex-1">{children}</div>
      </main>
    </div>
  );
}
