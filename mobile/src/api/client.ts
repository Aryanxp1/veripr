import { Platform } from 'react-native';
import type {
  ApprovalProofPayload,
  DeviceRecord,
  ExecutionTarget,
  JobRecord,
  JobType,
  NotificationRecord,
  PairingCompleteResponse,
  SyncedFindingSummary,
  SyncedRunPayload,
} from '../types/contracts';

export function canApplyPatch(finding: SyncedFindingSummary): boolean {
  return (
    finding.status === 'verified' &&
    finding.human_decision === 'approved' &&
    finding.patch_valid === true &&
    finding.sandbox_mode === 'docker' &&
    finding.sandbox_ran === true &&
    finding.sandbox_ok === true &&
    finding.sandbox_status === 'verified'
  );
}

export function normalizeCloudUrl(url: string): string {
  return url.trim().replace(/\/+$/, '');
}

export function parsePairingInput(rawCodeOrJson: string, fallbackCloudUrl: string): {
  cloudUrl: string;
  pairingCode: string;
} {
  const trimmed = rawCodeOrJson.trim();
  if (trimmed.startsWith('{')) {
    const parsed = JSON.parse(trimmed) as { cloud_url?: string; pairing_code?: string };
    if (!parsed.pairing_code) {
      throw new Error('QR payload is missing pairing_code.');
    }
    return {
      cloudUrl: normalizeCloudUrl(parsed.cloud_url || fallbackCloudUrl),
      pairingCode: parsed.pairing_code.trim().toUpperCase(),
    };
  }
  return {
    cloudUrl: normalizeCloudUrl(fallbackCloudUrl),
    pairingCode: trimmed.toUpperCase(),
  };
}

export class VeriPRCloudClient {
  constructor(
    public readonly cloudUrl: string,
    public readonly deviceToken: string,
    private readonly fetchImpl: typeof fetch = fetch,
  ) {}

  private async request<T>(path: string, init?: RequestInit): Promise<T> {
    const base = normalizeCloudUrl(this.cloudUrl);
    const headers: Record<string, string> = {
      'Content-Type': 'application/json',
      ...(init?.headers as Record<string, string> | undefined),
    };
    if (this.deviceToken) {
      headers.Authorization = `Bearer ${this.deviceToken}`;
    }
    const res = await this.fetchImpl(`${base}${path}`, {
      ...init,
      headers,
    });
    const text = await res.text();
    let parsed: unknown = {};
    try {
      parsed = text ? JSON.parse(text) : {};
    } catch {
      parsed = { detail: text };
    }
    if (!res.ok) {
      const detail = (parsed as { detail?: string })?.detail || `HTTP ${res.status}`;
      throw new Error(detail);
    }
    return parsed as T;
  }

  static async completePairing(
    cloudUrl: string,
    pairingCode: string,
    fetchImpl: typeof fetch = fetch,
    approvalKey?: { publicKeyPem: string; algorithm: string; requireBiometric: boolean; label?: string },
  ): Promise<PairingCompleteResponse> {
    const base = normalizeCloudUrl(cloudUrl);
    const res = await fetchImpl(`${base}/api/cloud/pairing/complete`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        pairing_code: pairingCode.trim().toUpperCase(),
        capabilities: {
          git: false,
          docker: false,
          trajectdb: false,
          future_agi: false,
          secret_store: Platform.OS === 'ios' ? 'ios_keychain' : 'android_keystore',
          platform: Platform.OS,
          app_version: '0.4.1',
        },
        allowed_repos: [],
        approval_public_key_pem: approvalKey?.publicKeyPem || '',
        approval_key_algorithm: approvalKey?.algorithm || '',
        approval_require_biometric: Boolean(approvalKey?.requireBiometric),
        approval_key_label: approvalKey?.label || '',
      }),
    });
    const data = (await res.json()) as PairingCompleteResponse & { detail?: string };
    if (!res.ok) {
      throw new Error(data?.detail || `Pairing failed (HTTP ${res.status})`);
    }
    return data;
  }

  listDevices(): Promise<DeviceRecord[]> {
    return this.request<DeviceRecord[]>('/api/cloud/devices');
  }

  listJobs(): Promise<JobRecord[]> {
    return this.request<JobRecord[]>('/api/cloud/jobs');
  }

  createJob(params: {
    job_type: JobType;
    execution_target: ExecutionTarget;
    target_device_id?: string | null;
    repo_path?: string | null;
    pr_ref?: string | null;
    run_id?: string | null;
    finding_id?: string | null;
    mode?: 'auto' | 'workspace' | 'staged' | 'range' | 'commit' | 'scan';
    approval_token?: string;
  }): Promise<JobRecord> {
    return this.request<JobRecord>('/api/cloud/jobs', {
      method: 'POST',
      body: JSON.stringify(params),
    });
  }

  cancelJob(jobId: string): Promise<JobRecord> {
    return this.request<JobRecord>(`/api/cloud/jobs/${encodeURIComponent(jobId)}/cancel`, {
      method: 'POST',
    });
  }

  listRuns(): Promise<SyncedRunPayload[]> {
    return this.request<SyncedRunPayload[]>('/api/cloud/runs');
  }

  getRun(runId: string): Promise<SyncedRunPayload> {
    return this.request<SyncedRunPayload>(`/api/cloud/runs/${encodeURIComponent(runId)}`);
  }

  requestApprovalChallenge(
    runId: string,
    findingId: string,
  ): Promise<{
    challenge_id: string;
    nonce: string;
    challenge_digest: string;
    canonical_message: string;
    patch_hash: string;
    expires_at: string;
    path: string;
    title: string;
    allowed_credentials: Array<{ credential_id: string; kind: 'webauthn' | 'device_key'; algorithm: string; require_biometric: boolean }>;
  }> {
    return this.request(
      `/api/cloud/runs/${encodeURIComponent(runId)}/findings/${encodeURIComponent(findingId)}/approval-challenge`,
      { method: 'POST', body: '{}' },
    );
  }

  decideFinding(
    runId: string,
    findingId: string,
    decision: 'approved' | 'rejected',
    reason = '',
    confirmation?: { challenge_id: string; patch_hash: string; approval_proof: ApprovalProofPayload },
  ): Promise<SyncedRunPayload & { approval_token?: string; approved_patch_hash?: string }> {
    return this.request<SyncedRunPayload & { approval_token?: string; approved_patch_hash?: string }>(
      `/api/cloud/runs/${encodeURIComponent(runId)}/findings/${encodeURIComponent(findingId)}/decision`,
      {
        method: 'POST',
        body: JSON.stringify({ decision, reason, ...(confirmation || {}) }),
      },
    );
  }

  registerPushToken(expoPushToken: string, platform: 'android' | 'ios', deviceId?: string): Promise<unknown> {
    return this.request('/api/cloud/push-tokens', {
      method: 'POST',
      body: JSON.stringify({ expo_push_token: expoPushToken, platform, device_id: deviceId }),
    });
  }

  listNotifications(): Promise<NotificationRecord[]> {
    return this.request<NotificationRecord[]>('/api/cloud/notifications');
  }

  markNotificationRead(notificationId: string): Promise<{ ok: boolean }> {
    return this.request<{ ok: boolean }>(
      `/api/cloud/notifications/${encodeURIComponent(notificationId)}/read`,
      { method: 'POST' },
    );
  }

  toClientWebSocketUrl(): string {
    const base = normalizeCloudUrl(this.cloudUrl);
    const wsBase = base.replace(/^https:/i, 'wss:').replace(/^http:/i, 'ws:');
    return `${wsBase}/api/cloud/ws/client`;
  }

  clientWebSocketHeaders(): Record<string, string> {
    return this.deviceToken ? { Authorization: `Bearer ${this.deviceToken}` } : {};
  }

  openClientSocket(): WebSocket {
    const Socket = WebSocket as typeof WebSocket & {
      new (url: string, protocols?: string | string[], options?: { headers?: Record<string, string> }): WebSocket;
    };
    return new Socket(this.toClientWebSocketUrl(), undefined, { headers: this.clientWebSocketHeaders() });
  }
}
