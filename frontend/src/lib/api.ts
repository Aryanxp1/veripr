interface BackendConnection {
  base_url: string;
  token: string;
}

interface TauriInternals {
  invoke: <T = unknown>(cmd: string, args?: Record<string, unknown>) => Promise<T>;
}

declare global {
  interface Window {
    __TAURI_INTERNALS__?: TauriInternals;
    __VERIPR_STUDIO_ORIGIN__?: string;
  }
}

let cachedBaseUrl = '';
let cachedDesktopToken = '';
let initPromise: Promise<void> | null = null;
let initError = '';

export function isTauriDesktop(): boolean {
  return typeof window !== 'undefined' && typeof window.__TAURI_INTERNALS__?.invoke === 'function';
}

export function apiConnectionError(): string {
  return initError;
}

export function resetApiConnection(): void {
  cachedBaseUrl = '';
  cachedDesktopToken = '';
}

export function studioHref(path: string): string {
  const clean = path.startsWith('/') ? path : `/${path}`;
  if (typeof window === 'undefined') return clean;
  const injected = window.__VERIPR_STUDIO_ORIGIN__?.replace(/\/+$/, '');
  if (injected) return `${injected}${clean}`;
  if (window.location.port === '4318') {
    return `${window.location.protocol}//${window.location.hostname}:8787${clean}`;
  }
  return clean;
}

export async function initApiConnection(): Promise<void> {
  if (!isTauriDesktop()) return;
  if (cachedBaseUrl && cachedDesktopToken) return;
  if (initPromise) return initPromise;
  initPromise = (async () => {
    initError = '';
    try {
      const conn = await window.__TAURI_INTERNALS__!.invoke<BackendConnection>('get_backend_connection');
      if (conn && conn.base_url) {
        cachedBaseUrl = conn.base_url.replace(/\/+$/, '');
        cachedDesktopToken = conn.token || '';
        return;
      }
      initError = 'Local VeriPR sidecar started without a backend URL.';
    } catch (err) {
      cachedBaseUrl = '';
      cachedDesktopToken = '';
      initError = err instanceof Error ? err.message : String(err || 'Local VeriPR sidecar failed to start.');
      try {
        const status = await window.__TAURI_INTERNALS__!.invoke<{ error?: string }>('get_sidecar_status');
        if (status?.error) initError = status.error;
      } catch {
        // Keep the invoke error when status is unavailable.
      }
    } finally {
      initPromise = null;
    }
    throw new Error(initError || 'Local VeriPR sidecar failed to start.');
  })();
  return initPromise;
}

export function apiUrl(path: string): string {
  if (/^https?:\/\//i.test(path)) return path;
  const clean = path.startsWith('/') ? path : `/${path}`;
  return cachedBaseUrl ? `${cachedBaseUrl}${clean}` : clean;
}

function credentialsFor(init?: RequestInit): RequestCredentials {
  if (!cachedBaseUrl) return init?.credentials ?? 'same-origin';
  if (init?.credentials === 'omit') return 'omit';
  return 'include';
}

export async function apiFetch(input: string, init?: RequestInit): Promise<Response> {
  if (isTauriDesktop() && !cachedBaseUrl) {
    await initApiConnection();
  }
  const send = () => {
    const headers = new Headers(init?.headers || undefined);
    if (cachedDesktopToken && !headers.has('X-VeriPR-Token') && !headers.has('Authorization')) {
      headers.set('X-VeriPR-Token', cachedDesktopToken);
    }
    return fetch(apiUrl(input), {
      ...init,
      headers,
      credentials: credentialsFor(init),
    });
  };
  try {
    return await send();
  } catch (err) {
    const aborted = (err instanceof DOMException && err.name === 'AbortError') || init?.signal?.aborted;
    if (!isTauriDesktop() || aborted) throw err;
    resetApiConnection();
    await initApiConnection();
    return send();
  }
}

export async function readJsonBody(res: Response): Promise<unknown> {
  const text = await res.text();
  if (!text) return {};
  try {
    return JSON.parse(text) as unknown;
  } catch {
    return { detail: text };
  }
}

export async function apiJson<T>(url: string, init?: RequestInit): Promise<T> {
  const headers = new Headers(init?.headers || undefined);
  if (!headers.has('Content-Type')) headers.set('Content-Type', 'application/json');
  const res = await apiFetch(url, { ...init, headers });
  const parsed = await readJsonBody(res);
  if (!res.ok) {
    const detail = parsed && typeof parsed === 'object' && 'detail' in parsed
      ? String((parsed as { detail?: unknown }).detail || '')
      : '';
    throw new Error(detail || `HTTP ${res.status}`);
  }
  return parsed as T;
}

export async function pickLocalRepoFolder(): Promise<string | null> {
  if (!isTauriDesktop()) return null;
  try {
    const selected = await window.__TAURI_INTERNALS__!.invoke<string | null>('pick_local_repo_folder');
    return selected && selected.trim() ? selected.trim() : null;
  } catch {
    return null;
  }
}
