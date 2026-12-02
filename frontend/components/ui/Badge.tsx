import React from 'react';

export type BadgeColor = 'gray' | 'blue' | 'green' | 'red' | 'yellow' | 'purple' | 'emerald' | 'rose';

export function Badge({
  children,
  color = 'gray',
  className = '',
}: {
  children: React.ReactNode;
  color?: BadgeColor;
  className?: string;
}) {
  const colors: Record<BadgeColor, string> = {
    gray: 'bg-slate-50 text-slate-600 border-slate-200/90',
    blue: 'bg-sky-50 text-sky-700 border-sky-200/80',
    green: 'bg-emerald-50 text-emerald-700 border-emerald-200/80',
    red: 'bg-rose-50 text-rose-700 border-rose-200/80',
    yellow: 'bg-amber-50 text-amber-700 border-amber-200/80',
    purple: 'bg-violet-50 text-violet-700 border-violet-200/80',
    emerald: 'bg-emerald-50 text-emerald-700 border-emerald-200/80',
    rose: 'bg-rose-50 text-rose-700 border-rose-200/80',
  };

  return (
    <span
      role="status"
      className={`inline-flex items-center px-2.5 py-0.5 rounded-full text-[11px] font-medium border ${colors[color]} ${className}`}
    >
      {children}
    </span>
  );
}
