export interface AnchorInfo {
  anchored: boolean;
  resolved_path?: string;
  start_line?: number;
  end_line?: number;
  anchor_side?: string;
  reason?: string;
}

export interface EvalVerdictInfo {
  passed?: boolean;
  engine?: string;
  check_label?: string;
  verification_status?: string;
  turing_used?: boolean;
  fallback_reason?: string;
  faithfulness_score?: number;
  groundedness_score?: number;
}

export interface SandboxVerificationInfo {
  ran: boolean;
  ok: boolean;
  verification_status: string;
  sandbox_mode: string;
  summary: string;
  command?: string;
  exit_code?: number;
  duration_ms?: number;
  output?: string;
}

export interface FindingItem {
  id: string;
  path: string;
  title: string;
  content: string;
  category: string;
  severity: 'critical' | 'high' | 'medium' | 'low' | string;
  status: string;
  filter_reason?: string;
  citations?: string[];
  existing_code?: string;
  suggestion_code?: string;
  patch_diff?: string;
  patch_valid?: boolean;
  human_decision: 'pending' | 'approved' | 'rejected' | 'applied' | string;
  rule_matched?: string;
  anchor?: AnchorInfo;
  eval_verdict?: EvalVerdictInfo;
  sandbox_verification?: SandboxVerificationInfo | null;
}

export interface ReviewMetrics {
  files_changed?: number;
  total_candidates?: number;
  verified_count?: number;
  total_tokens?: number;
  duration_ms?: number;
}

export interface ReviewRun {
  run_id: string;
  repo_path: string;
  target_label: string;
  model: string;
  summary_markdown?: string;
  findings: FindingItem[];
  metrics?: ReviewMetrics;
  warnings?: string[];
}

export interface HealthInfo {
  status?: string;
  model?: string;
  sandbox_docker_available?: boolean;
  has_future_agi_keys?: boolean;
}
