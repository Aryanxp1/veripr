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
  }
}

let cachedBaseUrl = '';
let cachedDesktopToken = '';
let initPromise: Promise<void> | null = null;

export function isTauriDesktop(): boolean {
  return typeof window !== 'undefined' && typeof window.__TAURI_INTERNALS__?.invoke === 'function';
}

export async function initApiConnection(): Promise<void> {
  if (!isTauriDesktop()) return;
  if (cachedBaseUrl && cachedDesktopToken) return;
  if (initPromise) return initPromise;
  initPromise = (async () => {
    try {
      const conn = await window.__TAURI_INTERNALS__!.invoke<BackendConnection>('get_backend_connection');
      if (conn && conn.base_url) {
        cachedBaseUrl = conn.base_url.replace(/\/+$/, '');
        cachedDesktopToken = conn.token || '';
      }
    } catch {
      cachedBaseUrl = '';
      cachedDesktopToken = '';
    } finally {
      initPromise = null;
    }
  })();
  return initPromise;
}

export function apiUrl(path: string): string {
  if (/^https?:\/\//i.test(path)) return path;
  const clean = path.startsWith('/') ? path : `/${path}`;
  return cachedBaseUrl ? `${cachedBaseUrl}${clean}` : clean;
}

export async function apiFetch(input: string, init?: RequestInit): Promise<Response> {
  if (isTauriDesktop() && !cachedBaseUrl) {
    await initApiConnection();
  }
  const headers = new Headers(init?.headers || undefined);
  if (cachedDesktopToken && !headers.has('X-VeriPR-Token') && !headers.has('Authorization')) {
    headers.set('X-VeriPR-Token', cachedDesktopToken);
  }
  return fetch(apiUrl(input), {
    credentials: init?.credentials ?? (cachedBaseUrl ? 'omit' : 'same-origin'),
    ...init,
    headers,
  });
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
