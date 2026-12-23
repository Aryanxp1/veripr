export type VerificationState =
  | 'verified'
  | 'partially_verified'
  | 'unverified'
  | 'unavailable'
  | 'failed';

export type CheckLabel = 'turing' | 'local fallback' | 'unverified';

export type FindingStatus =
  | 'verified'
  | 'quarantined_ungrounded'
  | 'quarantined_citation'
  | 'quarantined_fact_check'
  | 'quarantined_eval'
  | 'suppressed_memory';

export type HumanDecision = 'pending' | 'approved' | 'rejected' | 'applied';

export type JobType =
  | 'review_local'
  | 'review_remote_pr'
  | 'verify_sandbox'
  | 'decision'
  | 'apply_patch';

export type JobStatus = 'queued' | 'dispatched' | 'running' | 'completed' | 'failed' | 'cancelled';

export type ExecutionTarget = 'local_desktop' | 'remote_worker';

export interface DeviceCapabilities {
  git: boolean;
  docker: boolean;
  trajectdb: boolean;
  future_agi: boolean;
  secret_store: string;
  platform: string;
  app_version: string;
}

export interface DeviceRecord {
  device_id: string;
  owner_id: string;
  device_name: string;
  platform: string;
  scopes: string[];
  capabilities: DeviceCapabilities;
  allowed_repos: string[];
  online: boolean;
  last_seen_at: string;
  created_at: string;
  revoked_at: string | null;
}

export interface PairingCompleteResponse {
  device: DeviceRecord;
  device_token: string;
  cloud_url: string;
}

export interface JobEvent {
  seq: number;
  kind: string;
  message: string;
  created_at: string;
  data: Record<string, unknown>;
}

export interface JobRecord {
  job_id: string;
  owner_id: string;
  job_type: JobType;
  execution_target: ExecutionTarget;
  target_device_id: string | null;
  status: JobStatus;
  payload: Record<string, unknown>;
  result_run_id: string | null;
  error: string;
  events: JobEvent[];
  created_at: string;
  updated_at: string;
}

export interface SyncedObservationSummary {
  obs_id: string;
  tool_name: string;
  target: string;
  summary: string;
  excerpt: string;
  ok: boolean;
}

export interface SyncedFindingSummary {
  id: string;
  path: string;
  title: string;
  content: string;
  category: string;
  severity: string;
  rule_matched: string;
  status: FindingStatus;
  check_label: CheckLabel;
  turing_used: boolean;
  faithfulness_score: number;
  groundedness_score: number;
  start_line: number;
  end_line: number;
  existing_code: string;
  suggestion_code: string;
  patch_diff: string;
  patch_valid: boolean | null;
  citations: string[];
  human_decision: HumanDecision;
  sandbox_ran: boolean;
  sandbox_ok: boolean;
  sandbox_status: VerificationState;
  sandbox_mode: string;
  sandbox_summary: string;
  filter_reason: string;
}

export interface SyncedRunPayload {
  run_id: string;
  owner_id: string;
  device_id: string;
  repo_name: string;
  target_label: string;
  created_at: string;
  model: string;
  eval_engine: string;
  trace_id: string;
  verified_count: number;
  quarantined_count: number;
  total_tokens: number;
  estimated_cost_usd: number;
  duration_ms: number;
  summary_markdown: string;
  findings: SyncedFindingSummary[];
  observations: SyncedObservationSummary[];
}

export interface NotificationRecord {
  notification_id: string;
  owner_id: string;
  kind: string;
  title: string;
  body: string;
  run_id: string | null;
  job_id: string | null;
  read: boolean;
  push_sent: boolean;
  created_at: string;
}

export interface StoredPairingCredentials {
  cloudUrl: string;
  deviceId: string;
  ownerId: string;
  deviceToken: string;
}
