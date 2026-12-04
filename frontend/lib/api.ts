import axios from 'axios';
import { shouldRedirectOnUnauthorized } from './authRedirect';

function normalizeApiUrl(rawUrl: string | undefined): string {
  const trimmed = (rawUrl || '').trim().replace(/\/+$/, '');
  if (!trimmed) return 'http://localhost:8000';
  if (/^https?:\/\//i.test(trimmed)) return trimmed;
  return `https://${trimmed}`;
}

const API_URL = normalizeApiUrl(process.env.NEXT_PUBLIC_API_URL);

export const apiClient = axios.create({
  baseURL: API_URL,
  headers: {
    'Content-Type': 'application/json',
  },
});

apiClient.interceptors.request.use((config) => {
  if (typeof window !== 'undefined') {
    const token = localStorage.getItem('token');
    if (token) {
      config.headers.Authorization = `Bearer ${token}`;
    }
  }
  return config;
});

apiClient.interceptors.response.use(
  (response) => response,
  (error) => {
    // A failed login also returns 401; let the login form show that error instead of reloading.
    if (shouldRedirectOnUnauthorized(error.response?.status, error.config?.url) && typeof window !== 'undefined') {
      localStorage.removeItem('token');
      // eslint-disable-next-line @next/next/no-location-assign-relative-destination
      window.location.href = '/login';
    }
    return Promise.reject(error);
  }
);
