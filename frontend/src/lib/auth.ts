export async function loginWithToken(token: string): Promise<{ user_id: string; is_admin: boolean }> {
  const res = await fetch('/api/auth/login', {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ token: token.trim() }),
  });
  const text = await res.text();
  let parsed: Record<string, unknown> = {};
  try {
    parsed = text ? (JSON.parse(text) as Record<string, unknown>) : {};
  } catch {
    parsed = { detail: text };
  }
  if (!res.ok) {
    throw new Error(String(parsed.detail || `HTTP ${res.status}`));
  }
  return {
    user_id: String(parsed.user_id || ''),
    is_admin: Boolean(parsed.is_admin),
  };
}

export async function logoutSession(): Promise<void> {
  await fetch('/api/auth/logout', { method: 'POST', credentials: 'same-origin' });
}
