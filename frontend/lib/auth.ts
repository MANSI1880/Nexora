import { apiClient } from './api';
import { Token, UserResponse } from '../types/api';

export const authApi = {
  login: async (username: string, password: string):Promise<Token> => {
    // FastAPI OAuth2PasswordRequestForm expects form-urlencoded data
    const formData = new URLSearchParams();
    formData.append('username', username);
    formData.append('password', password);
    
    const response = await apiClient.post<Token>('/api/auth/login', formData, {
      headers: {
        'Content-Type': 'application/x-www-form-urlencoded',
      },
    });
    return response.data;
  },

  register: async (username: string, email: string, password: string):Promise<UserResponse> => {
    const response = await apiClient.post<UserResponse>('/api/auth/register', {
      username,
      email,
      password,
    });
    return response.data;
  },

  logout: () => {
    if (typeof window !== 'undefined') {
      localStorage.removeItem('token');
      // eslint-disable-next-line @next/next/no-location-assign-relative-destination
      window.location.href = '/login';
    }
  },
};

export interface UserSession {
  username: string;
  role: 'admin' | 'it_support' | 'user';
  userId?: number;
}

const DEFAULT_SESSION: UserSession = { username: '', role: 'user' };
let cachedRawToken: string | null | undefined;
let cachedSession: UserSession = DEFAULT_SESSION;

export function getUserSession(): UserSession {
  if (typeof window === 'undefined') return DEFAULT_SESSION;

  const token = localStorage.getItem('token');
  if (token === cachedRawToken) {
    return cachedSession;
  }
  cachedRawToken = token;

  if (!token) {
    cachedSession = DEFAULT_SESSION;
    return cachedSession;
  }

  try {
    const parts = token.split('.');
    if (parts.length !== 3) {
      cachedSession = DEFAULT_SESSION;
      return cachedSession;
    }

    const base64Url = parts[1];
    const base64 = base64Url.replace(/-/g, '+').replace(/_/g, '/');
    const jsonPayload = decodeURIComponent(
      atob(base64)
        .split('')
        .map((c) => '%' + ('00' + c.charCodeAt(0).toString(16)).slice(-2))
        .join('')
    );
    const payload = JSON.parse(jsonPayload);
    const rawRole = typeof payload?.role === 'string' ? payload.role.trim().toLowerCase() : 'user';
    const role: UserSession['role'] =
      rawRole === 'admin' || rawRole === 'it_support' ? rawRole : 'user';
    const username = typeof payload?.sub === 'string' ? payload.sub : '';
    const userId =
      typeof payload?.user_id === 'number'
        ? payload.user_id
        : typeof payload?.id === 'number'
          ? payload.id
          : undefined;
    cachedSession = { username, role, userId };
    return cachedSession;
  } catch {
    cachedSession = DEFAULT_SESSION;
    return cachedSession;
  }
}

export function getUserRole(): string {
  return getUserSession().role;
}

export function canApproveTickets(): boolean {
  const role = getUserRole();
  return role === 'admin' || role === 'it_support';
}

const SELF_TICKETS_STORAGE_KEY = 'nexora_self_tickets';

function readSelfTicketMap(): Record<string, string> {
  if (typeof window === 'undefined') return {};
  try {
    const raw = localStorage.getItem(SELF_TICKETS_STORAGE_KEY);
    const parsed = raw ? JSON.parse(raw) : {};
    return parsed && typeof parsed === 'object' ? parsed : {};
  } catch {
    return {};
  }
}

export function recordSelfRaisedTicket(ticketId: string | number, username?: string): void {
  if (typeof window === 'undefined') return;
  const activeUsername = username || getUserSession().username;
  if (!activeUsername) return;
  const map = readSelfTicketMap();
  map[String(ticketId)] = activeUsername;
  try {
    localStorage.setItem(SELF_TICKETS_STORAGE_KEY, JSON.stringify(map));
  } catch {
    // ignore storage quota errors
  }
}

export function isKnownSelfRaisedTicket(
  ticketId: string | number,
  ticketUserId: number,
  session: UserSession
): boolean {
  if (typeof session.userId === 'number' && ticketUserId === session.userId) {
    return true;
  }
  const map = readSelfTicketMap();
  return Boolean(session.username && map[String(ticketId)] === session.username);
}
