import * as path from 'path';
import type { FindingItem, HealthInfo, ReviewRun, SandboxVerificationInfo } from './types';

export function escapeHoverMarkdown(text: string): string {
  return String(text || '').replace(/([\\[\]()*_`<>])/g, '\\$1');
}

export function resolveSafeFindingPath(repoPath: string, finding: FindingItem): string | null {
  const raw = String(finding.anchor?.resolved_path || finding.path || '').trim();
  if (!raw || raw.includes('\0')) {
    return null;
  }
  const normalizedRaw = raw.replace(/\\/g, '/');
  if (
    path.isAbsolute(raw) ||
    path.posix.isAbsolute(normalizedRaw) ||
    /^[A-Za-z]:/.test(normalizedRaw)
  ) {
    return null;
  }
  const repoRoot = path.resolve(repoPath);
  const resolved = path.resolve(repoRoot, normalizedRaw);
  const rel = path.relative(repoRoot, resolved);
  if (!rel || rel.startsWith('..') || path.isAbsolute(rel)) {
    return null;
  }
  return resolved;
}

export function humanCheckLabel(f: FindingItem): string {
  const ev = f.eval_verdict;
  const raw = ev?.check_label || (ev?.turing_used ? 'turing' : ev?.engine === 'turing' ? 'turing' : 'local fallback');
  if (raw === 'turing') {
    return 'check: turing';
  }
  if (raw === 'unverified') {
    return 'check: unverified';
  }
  return 'check: local fallback';
}

export function reviewSummary(findings: FindingItem[]): string {
  const verified = findings.filter((f) => f.status === 'verified').length;
  const unavailable = findings.filter((f) => f.eval_verdict?.verification_status === 'unavailable').length;
  const summary = 'VeriPR finished: ' + verified + ' verified, ' + (findings.length - verified) + ' quarantined.';
  return unavailable ? summary + ' Evaluation unavailable for ' + unavailable + ' finding(s).' : summary;
}

export function isFindingApplyEligible(f: FindingItem): boolean {
  const sb = f.sandbox_verification;
  return (
    f.status === 'verified' &&
    f.human_decision === 'approved' &&
    Boolean(f.patch_diff && f.patch_diff.trim().length > 0) &&
    f.patch_valid === true &&
    sb?.sandbox_mode === 'docker' &&
    sb?.ran === true &&
    sb?.ok === true &&
    sb?.verification_status === 'verified'
  );
}

export function findingLineRange(f: FindingItem): { start: number; end: number } {
  const rawStart = Number(f.anchor?.start_line ?? 1);
  const start = Number.isFinite(rawStart) && rawStart >= 1 ? Math.floor(rawStart) - 1 : 0;
  const rawEnd = Number(f.anchor?.end_line ?? rawStart);
  const end = Number.isFinite(rawEnd) && rawEnd >= rawStart ? Math.floor(rawEnd) - 1 : start;
  return { start, end };
}

export function formatDiagnosticMessage(f: FindingItem): string {
  const cites = f.citations && f.citations.length > 0
    ? ` [${f.citations.map((c) => `[[${c}]]`).join(' ')}]`
    : '';
  return `${f.title} (${humanCheckLabel(f)})${cites}\n${f.content}`;
}

export interface VerifySandboxResponse {
  ok: boolean;
  result: SandboxVerificationInfo;
  run: ReviewRun;
}

export interface ApplyPatchResponse {
  ok: boolean;
  message: string;
  run?: ReviewRun;
}

export interface ApprovalChallengeResponse {
  challenge_id: string;
  nonce: string;
  challenge_digest: string;
  canonical_message: string;
  patch_hash: string;
  channel_id: string;
  rp_id: string;
  expires_at: string;
  run_id: string;
  finding_id: string;
  path: string;
  title: string;
  patch_diff: string;
  allowed_credentials: Array<{
    credential_id: string;
    kind: 'webauthn' | 'device_key';
    algorithm: string;
    label: string;
    require_biometric: boolean;
  }>;
}

export interface ApprovalProofPayload {
  proof_type: 'webauthn' | 'device_key';
  credential_id: string;
  signature_b64: string;
  authenticator_data_b64?: string;
  client_data_json_b64?: string;
  user_presence_confirmed?: boolean;
  confirmation_method?: 'biometric' | 'hardware_key' | '';
}

export interface DecideApprovalResponse extends ReviewRun {
  approval_token?: string;
  approval_expires_at?: string;
  approved_patch_hash?: string;
}

export class VeriPRClient {
  private sessionCookie = '';

  constructor(
    private readonly baseUrl: string,
    private readonly apiToken: string = '',
  ) {}

  private url(path: string): string {
    return `${this.baseUrl.replace(/\/+$/, '')}${path}`;
  }

  private headers(): Record<string, string> {
    const h: Record<string, string> = {
      'Content-Type': 'application/json',
    };
    if (this.sessionCookie) {
      h.Cookie = this.sessionCookie;
    } else if (this.apiToken.trim()) {
      h.Authorization = `Bearer ${this.apiToken.trim()}`;
    }
    return h;
  }

  async ensureSessionCookie(unlockCode = ''): Promise<void> {
    if (this.sessionCookie) {
      return;
    }
    const route = this.apiToken.trim() ? '/api/auth/login' : '/api/auth/ui-session';
    const body = this.apiToken.trim()
      ? { token: this.apiToken.trim() }
      : { unlock_code: unlockCode.trim() };
    const resp = await fetch(this.url(route), {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    if (!resp.ok) {
      throw new Error(`UI session authentication failed (HTTP ${resp.status}).`);
    }
    const setCookie = resp.headers.get('set-cookie') || '';
    const pair = setCookie.split(';', 1)[0].trim();
    if (pair) {
      this.sessionCookie = pair;
    }
  }

  private async requestJson<T>(path: string, init?: RequestInit): Promise<T> {
    let resp: Response;
    try {
      resp = await fetch(this.url(path), {
        ...init,
        headers: { ...this.headers(), ...(init?.headers || {}) },
      });
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      throw new Error(
        `Cannot reach VeriPR server at ${this.baseUrl} (${msg}). Start it with start.bat or "python start.py".`,
      );
    }
    const text = await resp.text();
    let parsed: unknown = null;
    try {
      parsed = text ? JSON.parse(text) : null;
    } catch {
      parsed = null;
    }
    if (!resp.ok) {
      const detail =
        parsed && typeof parsed === 'object' && 'detail' in parsed
          ? String((parsed as Record<string, unknown>).detail)
          : text || `HTTP ${resp.status}`;
      throw new Error(detail);
    }
    return parsed as T;
  }

  health(): Promise<HealthInfo> {
    return this.requestJson<HealthInfo>('/api/health');
  }

  listRuns(): Promise<Array<{ repo_id: string; run_id: string; repo_path: string; target_label: string; created_at: string }>> {
    return this.requestJson('/api/runs');
  }

  async studioFindingUrl(runId: string, findingId: string): Promise<string> {
    const run = (await this.listRuns()).find((entry) => entry.run_id === runId);
    if (!run?.repo_id) {
      throw new Error('Review unavailable in recent runs. Open the repository history in VeriPR Studio.');
    }
    const route = [run.repo_id, runId].map(encodeURIComponent).join('/');
    return this.url('/studio/r/' + route + '?tab=findings&finding=' + encodeURIComponent(findingId));
  }

  getRun(runId: string): Promise<ReviewRun> {
    return this.requestJson<ReviewRun>(`/api/runs/${encodeURIComponent(runId)}`);
  }

  review(repoPath: string, mode: 'auto' | 'workspace' | 'staged'): Promise<ReviewRun> {
    return this.requestJson<ReviewRun>('/api/review', {
      method: 'POST',
      body: JSON.stringify({ repo_path: repoPath, mode }),
    });
  }

  requestApprovalChallenge(runId: string, findingId: string): Promise<ApprovalChallengeResponse> {
    return this.requestJson<ApprovalChallengeResponse>(
      `/api/runs/${encodeURIComponent(runId)}/findings/${encodeURIComponent(findingId)}/approval-challenge`,
      { method: 'POST', body: '{}' },
    );
  }

  decide(
    runId: string,
    findingId: string,
    decision: 'approved' | 'rejected',
    reason = '',
    confirmation?: { challenge_id: string; patch_hash: string; approval_proof: ApprovalProofPayload },
  ): Promise<DecideApprovalResponse> {
    return this.requestJson<DecideApprovalResponse>(
      `/api/runs/${encodeURIComponent(runId)}/findings/${encodeURIComponent(findingId)}/decision`,
      {
        method: 'POST',
        body: JSON.stringify({ decision, reason, ...(confirmation || {}) }),
      },
    );
  }

  verifySandbox(runId: string, findingId: string): Promise<VerifySandboxResponse> {
    return this.requestJson<VerifySandboxResponse>(
      `/api/runs/${encodeURIComponent(runId)}/findings/${encodeURIComponent(findingId)}/verify-sandbox`,
      { method: 'POST', body: '{}' },
    );
  }

  applyPatch(runId: string, findingId: string, approvalToken = ''): Promise<ApplyPatchResponse> {
    return this.requestJson<ApplyPatchResponse>(
      `/api/runs/${encodeURIComponent(runId)}/findings/${encodeURIComponent(findingId)}/apply`,
      {
        method: 'POST',
        body: JSON.stringify({ approval_token: approvalToken, allow_unverified_override: false }),
      },
    );
  }
}
