'use client';

import { useState } from 'react';
import { useRouter } from 'next/navigation';
import { authApi } from '@/lib/auth';
import { describeApiError } from '@/lib/apiErrors';
import Link from 'next/link';

const MIN_PASSWORD_LENGTH = 12;

export default function RegisterPage() {
  const [username, setUsername] = useState('');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);
  const router = useRouter();

  const handleRegister = async (e: React.FormEvent) => {
    e.preventDefault();
    setError('');

    const normalizedUsername = username.trim();
    const normalizedEmail = email.trim().toLowerCase();
    if (!normalizedEmail.endsWith('@gla.ac.in')) {
      setError('Only official @gla.ac.in email addresses are allowed.');
      return;
    }

    setLoading(true);
    try {
      await authApi.register(normalizedUsername, normalizedEmail, password);
      router.push('/login');
    } catch (err) {
      // 422 field errors arrive as a list; 409 and 429 as messages.
      setError(describeApiError(err, 'Registration failed. Please try again.').message);
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="min-h-screen flex items-center justify-center bg-gradient-to-br from-slate-50 via-blue-50/45 to-slate-100 py-12 px-4 sm:px-6 lg:px-8">
      <div className="max-w-sm w-full space-y-6 bg-white p-7 rounded-xl border border-slate-200/90 shadow-xs">
        <div>
          <h1 className="text-xl font-semibold tracking-tight text-slate-900">
            Create account
          </h1>
          <p className="mt-1 text-sm text-slate-500">
            Enterprise IT Service Desk
          </p>
        </div>

        <form className="space-y-4" onSubmit={handleRegister}>
          {error && (
            <div role="alert" className="bg-red-50 border border-red-200 text-red-700 p-2.5 rounded-lg text-xs">
              {error}
            </div>
          )}

          <div className="space-y-3.5">
            <div>
              <label htmlFor="username" className="block text-xs font-medium text-slate-700 mb-1">
                User ID
              </label>
              <input
                id="username"
                name="username"
                type="text"
                required
                className="appearance-none block w-full h-9 px-3 border border-slate-200 rounded-lg bg-white text-slate-900 placeholder:text-slate-400 caret-slate-900 focus:outline-none focus:border-blue-600 focus:ring-4 focus:ring-blue-600/10 text-sm transition-shadow"
                placeholder="e.g. user0001"
                value={username}
                onChange={(e) => setUsername(e.target.value)}
              />
            </div>

            <div>
              <label htmlFor="email" className="block text-xs font-medium text-slate-700 mb-1">
                Official Email (@gla.ac.in)
              </label>
              <input
                id="email"
                name="email"
                type="email"
                required
                className="appearance-none block w-full h-9 px-3 border border-slate-200 rounded-lg bg-white text-slate-900 placeholder:text-slate-400 caret-slate-900 focus:outline-none focus:border-blue-600 focus:ring-4 focus:ring-blue-600/10 text-sm transition-shadow"
                placeholder="user0001@gla.ac.in"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
              />
            </div>

            <div>
              <label htmlFor="password" className="block text-xs font-medium text-slate-700 mb-1">
                Password
              </label>
              <input
                id="password"
                name="password"
                type="password"
                required
                minLength={MIN_PASSWORD_LENGTH}
                aria-describedby="password-help"
                className="appearance-none block w-full h-9 px-3 border border-slate-200 rounded-lg bg-white text-slate-900 placeholder:text-slate-400 caret-slate-900 focus:outline-none focus:border-blue-600 focus:ring-4 focus:ring-blue-600/10 text-sm transition-shadow"
                placeholder="At least 12 characters"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
              />
            </div>
          </div>

          <p id="password-help" className="text-[11px] text-slate-500">
            Minimum {MIN_PASSWORD_LENGTH} characters. Letters, digits, &apos;.&apos;, &apos;_&apos;, and &apos;-&apos; allowed.
          </p>

          <button
            type="submit"
            disabled={loading}
            className="w-full h-9 flex items-center justify-center px-4 border border-transparent text-sm font-medium rounded-lg text-white bg-blue-600 hover:bg-blue-700 focus:outline-none focus:ring-4 focus:ring-blue-600/20 disabled:opacity-50 transition-colors cursor-pointer"
          >
            {loading ? 'Creating account...' : 'Create account'}
          </button>

          <div className="text-xs text-center text-slate-500 pt-1">
            Already registered?{' '}
            <Link href="/login" className="font-medium text-blue-600 hover:text-blue-700 hover:underline">
              Sign in
            </Link>
          </div>
        </form>
      </div>
    </div>
  );
}
