const DEFAULT_API_URL = 'http://localhost:8000';

/**
 * In dev, prefer same-origin URLs so Vite proxies to :8000.
 * Browsers allow ~6 HTTP/1.1 connections per host — five live SSE streams
 * already use that budget; direct `localhost:8000` calls then stall as "pending".
 */
export const getApiUrl = () => {
  const raw = (import.meta.env.VITE_API_URL ?? '').trim();
  if (import.meta.env.DEV && (!raw || raw === 'proxy')) {
    return '';
  }
  return (raw || DEFAULT_API_URL).replace(/\/$/, '');
};

export const apiUrl = (path) => `${getApiUrl()}${path.startsWith('/') ? path : `/${path}`}`;
