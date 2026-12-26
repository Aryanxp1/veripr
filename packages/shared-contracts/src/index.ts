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

export type DeviceScope =
  | 'devices:read'
  | 'jobs:read'
  | 'jobs:create'
  | 'runs:read'
  | 'runs:decide'
  | 'runs:apply'
  | 'notifications:read'
  | 'worker:execute';

export type DevicePlatform = 'windows' | 'android' | 'ios' | 'macos' | 'linux' | 'web';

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

export interface PairingStartRequest {
  device_name: string;
  platform: DevicePlatform;
  requested_scopes: DeviceScope[];
  ttl_seconds?: number;
}

export interface PairingStartResponse {
  pairing_id: string;
  pairing_code: string;
  device_name: string;
  platform: DevicePlatform;
  requested_scopes: DeviceScope[];
  expires_at: string;
  qr_payload: Record<string, unknown>;
}

export interface PairingCompleteRequest {
  pairing_code: string;
  pairing_id?: string;
  capabilities: DeviceCapabilities;
  allowed_repos: string[];
  approval_public_key_pem?: string;
  approval_key_algorithm?: string;
  approval_require_biometric?: boolean;
  approval_key_label?: string;
}

export interface DeviceRecord {
  device_id: string;
  owner_id: string;
  device_name: string;
  platform: DevicePlatform;
  scopes: DeviceScope[];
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

export interface ApprovalProofPayload {
  proof_type: 'webauthn' | 'device_key';
  credential_id: string;
  signature_b64: string;
  authenticator_data_b64?: string;
  client_data_json_b64?: string;
  user_presence_confirmed?: boolean;
  confirmation_method?: 'biometric' | 'hardware_key' | '';
}

export interface JobCreateRequest {
  job_type: JobType;
  execution_target: ExecutionTarget;
  target_device_id?: string | null;
  repo_path?: string | null;
  pr_ref?: string | null;
  mode?: 'auto' | 'workspace' | 'staged' | 'range' | 'commit' | 'scan';
  model?: string | null;
  run_id?: string | null;
  finding_id?: string | null;
  decision?: 'approved' | 'rejected' | null;
  reason?: string;
  approval_token?: string;
  idempotency_key?: string;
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
  attempt_count: number;
  max_attempts: number;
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
  evidence_tier?: 'reproduced_regression' | 'confirmed_bug' | 'plausible_risk' | 'speculative';
  confidence?: number;
  calibrated_confidence?: number | null;
  regression_verification_status?:
    | 'reproduced_fail_to_pass'
    | 'failed_on_buggy_only'
    | 'passed_on_buggy'
    | 'unsupported'
    | 'unavailable'
    | 'not_run';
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

export interface PushTokenRegisterRequest {
  expo_push_token: string;
  platform: 'android' | 'ios';
  device_id?: string | null;
}

export interface PushTokenRecord {
  token_id: string;
  owner_id: string;
  device_id: string | null;
  platform: 'android' | 'ios';
  expo_push_token: string;
  created_at: string;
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

export interface DependencyCheckItem {
  id: string;
  name: string;
  ok: boolean;
  required: boolean;
  version: string;
  detail: string;
  fix_hint: string;
}

export interface DesktopDependenciesReport {
  setup_completed: boolean;
  provider_preset: string;
  model: string;
  base_url: string;
  allowed_repos: string[];
  secret_store_backend: string;
  configured_secrets: string[];
  dependencies: DependencyCheckItem[];
  cloud_bridge: Record<string, unknown>;
}

export interface DesktopSetupRequest {
  provider_preset?: string;
  model?: string;
  base_url?: string;
  api_key?: string | null;
  fi_api_key?: string | null;
  fi_secret_key?: string | null;
  github_token?: string | null;
  allowed_repos?: string[] | null;
}

export interface DesktopPairRequest {
  cloud_url: string;
  pairing_code: string;
}

export interface AllowedReposUpdateRequest {
  allowed_repos: string[];
}

export interface WsHelloFrame {
  type: 'hello';
  device_id: string;
  capabilities: DeviceCapabilities;
  allowed_repos: string[];
}

export interface WsHeartbeatFrame {
  type: 'heartbeat';
  device_id: string;
  capabilities: DeviceCapabilities;
  allowed_repos: string[];
}

export interface WsJobDispatchFrame {
  type: 'job_dispatch';
  job_id: string;
  job_type: JobType;
  attempt?: number;
  dispatch_token?: string;
  payload: Record<string, unknown>;
}

export interface WsJobProgressFrame {
  type: 'job_progress';
  job_id: string;
  job_type?: JobType | null;
  attempt?: number | null;
  dispatch_token?: string;
  event_id?: string;
  kind: string;
  message: string;
  data: Record<string, unknown>;
}

export interface WsJobResultFrame {
  type: 'job_result';
  job_id: string;
  job_type?: JobType | null;
  attempt?: number | null;
  dispatch_token?: string;
  ok: boolean;
  message: string;
  synced_run?: SyncedRunPayload | null;
  data: Record<string, unknown>;
}

export interface WsJobErrorFrame {
  type: 'job_error';
  job_id: string;
  job_type?: JobType | null;
  attempt?: number | null;
  dispatch_token?: string;
  error: string;
  code: string;
}

export interface WsJobCancelFrame {
  type: 'job_cancel';
  job_id: string;
}
