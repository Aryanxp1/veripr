import { apiFetch, apiJson } from './api';

export async function loginWithToken(token: string): Promise<{ user_id: string; is_admin: boolean }> {
  const parsed = await apiJson<{ user_id?: string; is_admin?: boolean }>('/api/auth/login', {
    method: 'POST',
    body: JSON.stringify({ token: token.trim() }),
  });
  return {
    user_id: String(parsed.user_id || ''),
    is_admin: Boolean(parsed.is_admin),
  };
}

export async function logoutSession(): Promise<boolean> {
  const res = await apiFetch('/api/auth/logout', { method: 'POST' });
  if (!res.ok) {
    return false;
  }
  return true;
}
