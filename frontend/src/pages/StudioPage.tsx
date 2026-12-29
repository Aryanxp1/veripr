import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link, useLocation, useNavigate, useParams, useSearchParams } from 'react-router-dom';
import { StudioIcon } from '../components/StudioIcon';
import SampleReview from '../components/SampleReview';
import StudioHeader from '../components/StudioHeader';
import TrajectoryExplorer from '../components/TrajectoryExplorer';
import SetupWizardModal from '../components/SetupWizardModal';
import { apiFetch, apiJson, isTauriDesktop, pickLocalRepoFolder } from '../lib/api';
import { loginWithToken, logoutSession } from '../lib/auth';
import { createPasskeyCredential, isWebAuthnAvailable, signWithPasskey, type WebAuthnAssertionProof } from '../lib/webauthn';
import searchIcon from '../assets/icons/icon-search.svg';
import '../styles/studio.css';

interface HealthInfo {
  ok: boolean;
  has_llm_key: boolean;
  has_future_agi_keys: boolean;
  has_github_token?: boolean;
  cloud_restricted?: boolean;
  public_deploy?: boolean;
  host_mutations_disabled?: boolean;
  auth_required?: boolean;
  authenticated?: boolean;
  user_id?: string | null;
  sandbox_docker_available?: boolean;
  sandbox_disabled_public?: boolean;
  model: string;
  fallback_model?: string;
  trajectdb_reachable?: boolean;
  trajectdb_url?: string;
}

interface RuleDocItem {
  name: string;
  content: string;
  line_count: number;
  is_default: boolean;
}

interface RulesPayload {
  rules_dir: string;
  is_repo_custom: boolean;
  default_rule: string;
  path_rule_map: Array<{ pattern: string; rule: string }>;
  content_sniffer_triggers: string[];
  rules: RuleDocItem[];
}

interface FeedbackItem {
  id: number;
  repo_name: string;
  decision: string;
  rule_matched: string;
  title: string;
  reason: string;
  created_at: string;
}

interface RepoEntry {
  repo_id: string;
  repo_name: string;
  repo_path: string;
  session_count: number;
  last_modified: string;
  latest_run_id: string;
  latest_model: string;
  verified_total: number;
  quarantined_total: number;
}

interface SessionSummary {
  run_id: string;
  repo_id: string;
  repo_path: string;
  repo_name: string;
  target_label: string;
  mode: string;
  created_at: string;
  model: string;
  previous_run_id: string | null;
  branch_name?: string;
  parent_run_id?: string | null;
  trajectdb_synced?: boolean;
  metrics: Record<string, number>;
}

interface SandboxVerificationResult {
  ran: boolean;
  ok: boolean;
  verification_status?: 'verified' | 'partially_verified' | 'unverified' | 'unavailable' | 'failed';
  sandbox_mode?: 'docker' | 'unverified' | 'disabled_public';
  docker_image?: string;
  checks_run?: string[];
  checks_skipped?: string[];
  command: string;
  exit_code: number;
  output: string;
  summary: string;
  duration_ms: number;
}

interface FindingItem {
  id: string;
  path: string;
  title: string;
  content: string;
  category: string;
  severity: string;
  rule_matched: string;
  existing_code: string;
  suggestion_code: string;
  patch_diff: string;
  patch_valid: boolean | null;
  patch_verification_status?: 'verified' | 'partially_verified' | 'unavailable' | 'failed';
  citations: string[];
  anchor: {
    anchored: boolean;
    anchor_side: string;
    resolved_path: string;
    start_line: number;
    end_line: number;
    relocated: boolean;
    reason: string;
  };
  eval_verdict: {
    faithfulness_score: number;
    groundedness_score: number;
    contradiction_score?: number;
    citation_valid: boolean;
    engine: string;
    passed: boolean;
    verification_status?: 'verified' | 'partially_verified' | 'unverified' | 'unavailable' | 'failed';
    check_label?: 'turing' | 'local fallback' | 'unverified';
    turing_used?: boolean;
    fallback_reason?: string;
    reasons: string[];
    details?: Record<string, unknown>;
  };
  status: string;
  human_decision: string;
  filter_reason: string;
  sandbox_verification?: SandboxVerificationResult | null;
  patch_override_audit?: {
    used: boolean;
    reason: string;
    actor: string;
    timestamp: string;
    sandbox_status_at_override: string;
  } | null;
}

interface ObservationItem {
  obs_id: string;
  tool_name: string;
  target: string;
  summary: string;
  excerpt: string;
  ok: boolean;
  error_class: string;
}

interface SpanItem {
  span_id: string;
  name: string;
  duration_ms: number;
  status: string;
  attributes: Record<string, unknown>;
}

interface DiffFileItem {
  old_path: string;
  new_path: string;
  status: string;
  raw_diff: string;
  hunks: Array<unknown>;
}

interface ReviewRun {
  run_id: string;
  repo_path: string;
  target_label: string;
  created_at: string;
  model: string;
  eval_engine: string;
  fact_check_status?: 'verified' | 'skipped' | 'unavailable';
  trace_id: string;
  parent_run_id?: string | null;
  branch_name?: string;
  branch_from_step?: number | null;
  branch_rule_override?: string | null;
  trajectdb_synced?: boolean;
  trajectdb_error?: string;
  summary_markdown: string;
  summary_citations_valid: boolean;
  warnings: string[];
  metrics: Record<string, number>;
  findings: FindingItem[];
  observations: ObservationItem[];
  spans: SpanItem[];
  checkpoints?: Array<Record<string, unknown>>;
  diff_files: DiffFileItem[];
}

interface CompareResponse {
  before: { run_id: string; target_label: string; mode: string; created_at: string };
  after: { run_id: string; target_label: string; mode: string; created_at: string };
  warning: string;
  buckets: Array<{ key: string; title: string; findings: FindingItem[] }>;
}

interface PreviewResponse {
  repo_path: string;
  target_label: string;
  files_count: number;
  files: Array<{ path: string; status: string; hunks: number }>;
}

function fmtDate(iso?: string) {
  if (!iso) return '-';
  const d = new Date(iso);
  return Number.isNaN(d.getTime())
    ? iso
    : d.toLocaleString(undefined, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' });
}

function fmtDuration(ms?: number) {
  if (ms === undefined || ms === null || Number.isNaN(ms)) return '-';
  if (ms < 1000) return `${Math.round(ms)}ms`;
  return `${(ms / 1000).toFixed(1)}s`;
}

function trunc(s: string, n: number) {
  return s && s.length > n ? `${s.slice(0, n)}…` : s || '-';
}

function humanCheckLabel(ev: FindingItem['eval_verdict']): { text: string; tone: 'verified' | 'warn' | 'quarantined' } {
  const raw = ev.check_label || (ev.turing_used ? 'turing' : ev.engine === 'turing' ? 'turing' : 'local fallback');
  if (raw === 'turing') return { text: 'Turing evaluation', tone: 'verified' };
  if (raw === 'unverified') return { text: 'Unverified', tone: 'quarantined' };
  return { text: 'Local evaluation', tone: 'warn' };
}

function isPatchEligible(f: FindingItem): boolean {
  return (
    f.status === 'verified' &&
    f.human_decision === 'approved' &&
    f.patch_valid === true &&
    f.sandbox_verification?.sandbox_mode === 'docker' &&
    f.sandbox_verification?.ran === true &&
    f.sandbox_verification?.ok === true &&
    f.sandbox_verification?.verification_status === 'verified'
  );
}

function needsReview(session: SessionSummary) {
  return Number(session.metrics?.verified_count || 0) > 0 || Number(session.metrics?.unavailable_eval_count || 0) > 0;
}

function computeMergeRisk(findings: FindingItem[]): { level: 'critical' | 'high' | 'medium' | 'clean'; label: string } {
  const verified = findings.filter((f) => f.status === 'verified' && f.human_decision !== 'rejected');
  if (verified.length === 0) {
    if (findings.some((f) => f.eval_verdict?.verification_status === 'unavailable')) {
      return { level: 'medium', label: 'Evaluation unavailable' };
    }
    return { level: 'clean', label: 'No open verified findings' };
  }
  if (verified.some((f) => f.severity === 'critical')) return { level: 'critical', label: 'Critical Risk' };
  if (verified.some((f) => f.severity === 'high')) return { level: 'high', label: 'High Risk' };
  return { level: 'medium', label: 'Needs Review' };
}

function computeReviewEffort(filesCount: number, verifiedCount: number, diffLines: number): number {
  const score = Math.ceil(filesCount / 3) + (verifiedCount >= 4 ? 2 : verifiedCount >= 1 ? 1 : 0) + (diffLines > 300 ? 1 : 0);
  return Math.max(1, Math.min(5, score || 1));
}

function friendlyBlockLabel(status: string): string {
  if (status === 'quarantined_ungrounded') return 'Unverified Quote';
  if (status === 'quarantined_citation') return 'Missing Evidence';
  if (status === 'quarantined_eval') return 'Eval Blocked';
  if (status === 'quarantined_fact_check') return 'Fact-Check Dropped';
  if (status === 'suppressed_memory') return 'Remembered Dismissal';
  return 'Filtered out';
}

function splitFilePath(fullPath: string): { dir: string; base: string } {
  const norm = (fullPath || '').replace(/\\/g, '/');
  const idx = norm.lastIndexOf('/');
  if (idx === -1) return { dir: '', base: norm };
  return { dir: norm.slice(0, idx), base: norm.slice(idx + 1) };
}

const BackChevron = () => (
  <svg viewBox="0 0 1024 1024" width="14" height="14" fill="currentColor" aria-hidden="true">
    <path d="M724 218.3V141c0-6.7-7.7-10.4-12.9-6.3L260.3 486.8a31.86 31.86 0 0 0 0 50.3l450.8 352.1c5.3 4.1 12.9.4 12.9-6.3v-77.3c0-4.9-2.3-9.6-6.1-12.6l-360-281 360-281.1c3.8-3 6.1-7.7 6.1-12.6z" />
  </svg>
);

type SidebarSection = 'home' | 'repos' | 'rules' | 'trajectory';

function sidebarSectionFromParam(raw: string | null): SidebarSection {
  if (raw === 'repos' || raw === 'rules' || raw === 'trajectory') return raw;
  return 'home';
}

function studioSectionHref(section: SidebarSection): string {
  return section === 'home' ? '/studio' : `/studio?section=${section}`;
}

export default function StudioPage() {
  const [workspaceMenuOpen, setWorkspaceMenuOpen] = useState(false);
  const { repoId, runId } = useParams<{ repoId?: string; runId?: string }>();
  const location = useLocation();
  const [searchParams, setSearchParams] = useSearchParams();
  const navigate = useNavigate();
  const composerInputRef = useRef<HTMLInputElement>(null);
  const routeLoadSeq = useRef(0);
  const loadedRunIdRef = useRef('');
  const reviewAbortRef = useRef<AbortController | null>(null);

  const isCompareRoute = Boolean(repoId && location.pathname.endsWith('/compare'));
  const compareBefore = isCompareRoute ? (searchParams.get('before') || '') : '';
  const compareAfter = isCompareRoute ? (searchParams.get('after') || '') : '';
  const evidenceParam = searchParams.get('evidence') || '';
  const evidenceParamRef = useRef(evidenceParam);
  evidenceParamRef.current = evidenceParam;

  const section = sidebarSectionFromParam(searchParams.get('section'));
  const [health, setHealth] = useState<HealthInfo | null>(null);
  const [healthFailed, setHealthFailed] = useState(false);
  const [authTokenInput, setAuthTokenInput] = useState('');
  const [authBusy, setAuthBusy] = useState(false);
  const [authErr, setAuthErr] = useState('');

  // Guided Composer state
  const [sourceTab, setSourceTab] = useState<'github' | 'local'>('github');
  const [repoInput, setRepoInput] = useState('https://github.com/Aryanxp1/veripr');
  const [localRepoInput, setLocalRepoInput] = useState('');
  const [modeInput, setModeInput] = useState<'auto' | 'workspace' | 'staged' | 'range' | 'commit' | 'scan'>('auto');
  const [baseRef, setBaseRef] = useState('');
  const [headRef, setHeadRef] = useState('');
  const [commitRef, setCommitRef] = useState('');
  const [prRef, setPrRef] = useState('');
  const [modelInput, setModelInput] = useState('');
  const [runningReview, setRunningReview] = useState(false);
  const [previewData, setPreviewData] = useState<PreviewResponse | null>(null);
  const [launcherStatus, setLauncherStatus] = useState('');
  const [launcherErr, setLauncherErr] = useState('');
  const [streamLogs, setStreamLogs] = useState<string[]>([]);
  const [sandboxBusyId, setSandboxBusyId] = useState('');
  const [mutationBusy, setMutationBusy] = useState(false);
  const mutationBusyRef = useRef(false);
  const mutationSeqRef = useRef(0);
  const [lineDiffMap, setLineDiffMap] = useState<
    Record<string, Array<{ type?: string; content?: string; kind?: string; text?: string }>>
  >({});

  const [repos, setRepos] = useState<RepoEntry[]>([]);
  const [recentRuns, setRecentRuns] = useState<SessionSummary[]>([]);
  const [repoSearch, setRepoSearch] = useState('');
  const [currentRepo, setCurrentRepo] = useState<RepoEntry | null>(null);
  const [sessions, setSessions] = useState<SessionSummary[]>([]);

  const [run, setRun] = useState<ReviewRun | null>(null);
  const [gateFilter, setGateFilter] = useState<'verified' | 'quarantined' | 'all'>('verified');
  const [sevFilter, setSevFilter] = useState('all');
  const [catFilter, setCatFilter] = useState('all');
  const [reviewSearch, setReviewSearch] = useState('');
  const [inboxFilter, setInboxFilter] = useState<'all' | 'needs_review' | 'clean'>('all');
  const [showFullComposer, setShowFullComposer] = useState(false);
  const [selectedFile, setSelectedFile] = useState<string>('__all__');
  const [selectedFindingId, setSelectedFindingId] = useState<string>('');
  const [workbenchMode, setWorkbenchMode] = useState<'triage' | 'files'>('triage');
  const [showQuarantinedQueue, setShowQuarantinedQueue] = useState(false);
  const [showWalkthrough, setShowWalkthrough] = useState(false);
  const [focusMode, setFocusMode] = useState(false);
  const [showInlineDiff, setShowInlineDiff] = useState(false);
  const [selectedObsId, setSelectedObsId] = useState('');
  const [compareData, setCompareData] = useState<CompareResponse | null>(null);

  const [loading, setLoading] = useState(false);
  const [errorMsg, setErrorMsg] = useState('');
  const [toastMsg, setToastMsg] = useState('');
  const [setupWizardOpen, setSetupWizardOpen] = useState(false);
  const [rulesData, setRulesData] = useState<RulesPayload | null>(null);
  const [feedbackItems, setFeedbackItems] = useState<FeedbackItem[]>([]);
  const [quickDemoBusy, setQuickDemoBusy] = useState(false);
  const [promptDialog, setPromptDialog] = useState<null | { kind: 'dismiss' | 'github' | 'unlock'; findingId?: string; value: string }>(null);
  const [approvalTokens, setApprovalTokens] = useState<Record<string, { token: string; expires: number }>>({});

  useEffect(() => {
    const entries = Object.values(approvalTokens);
    if (!entries.length) return;
    const nextExpiry = Math.min(...entries.map((entry) => entry.expires));
    const timer = window.setTimeout(() => {
      setApprovalTokens((prev) => Object.fromEntries(
        Object.entries(prev).filter(([, entry]) => entry.expires > Date.now()),
      ));
    }, Math.max(0, nextExpiry - Date.now()));
    return () => window.clearTimeout(timer);
  }, [approvalTokens]);

  function activeApproval(id: string) {
    const entry = approvalTokens[run?.run_id + ':' + id];
    return entry && entry.expires > Date.now() ? entry.token : '';
  }
  const [approvalChallenge, setApprovalChallenge] = useState<null | {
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
    allowed_credentials: Array<{ credential_id: string; kind: 'webauthn' | 'device_key'; algorithm: string; label: string; require_biometric: boolean }>;
    reason: string;
    signingBusy: boolean;
  }>(null);

  useEffect(() => {
    const hash = window.location.hash || '';
    const match = hash.match(/(?:^#|&)unlock=([^&]+)/);
    if (!match) return;
    const code = decodeURIComponent(match[1]);
    window.history.replaceState(null, '', window.location.pathname + window.location.search);
    apiJson('/api/auth/ui-session', {
      method: 'POST',
      body: JSON.stringify({ unlock_code: code }),
    })
      .then(() => notify('Interactive UI approval session unlocked.'))
      .catch(() => {});
  }, []);

  const findingParam = searchParams.get('finding') || '';
  const tabParam = searchParams.get('tab');
  const sessionTab: 'findings' | 'files' | 'verification' | 'trajectory' =
    tabParam === 'files'
      ? 'files'
      : tabParam === 'analysis' || tabParam === 'verification'
        ? 'verification'
        : tabParam === 'trajectory'
          ? 'trajectory'
          : 'findings';

  useEffect(() => {
    apiJson<HealthInfo>('/api/health')
      .then((h) => {
        setHealth(h);
        setHealthFailed(false);
        if (h.cloud_restricted) {
          setSourceTab('github');
        }
        if (isTauriDesktop() && !h.has_llm_key) {
          setSetupWizardOpen(true);
        }
      })
      .catch(() => {
        setHealth(null);
        setHealthFailed(true);
      });
  }, []);

  useEffect(() => {
    if (section !== 'rules') return;
    const qs = repoId ? `?repo_id=${encodeURIComponent(repoId)}` : '';
    Promise.all([
      apiJson<RulesPayload>(`/api/rules${qs}`).catch(() => null),
      apiJson<{ items: FeedbackItem[] }>(`/api/memory/feedback${qs}`).catch(() => ({ items: [] })),
    ]).then(([rData, fData]) => {
      if (rData) setRulesData(rData);
      setFeedbackItems(fData.items || []);
    });
  }, [section, repoId]);

  const loadRouteData = useCallback(async () => {
    const seq = ++routeLoadSeq.current;
    setLoading(true);
    setErrorMsg('');
    try {
      if (isCompareRoute && repoId) {
        const [sessRes, cmpRes] = await Promise.all([
          apiJson<{ repo: RepoEntry; sessions: SessionSummary[] }>(`/api/repos/${encodeURIComponent(repoId)}/sessions`),
          apiJson<CompareResponse>(`/api/compare?before=${encodeURIComponent(compareBefore)}&after=${encodeURIComponent(compareAfter)}`),
        ]);
        if (seq !== routeLoadSeq.current) return;
        setCurrentRepo(sessRes.repo);
        setSessions(sessRes.sessions);
        setCompareData(cmpRes);
        loadedRunIdRef.current = '';
      } else if (repoId && runId) {
        const [sessRes, runRes] = await Promise.all([
          apiJson<{ repo: RepoEntry; sessions: SessionSummary[] }>(`/api/repos/${encodeURIComponent(repoId)}/sessions`),
          apiJson<ReviewRun>(`/api/runs/${encodeURIComponent(runId)}`),
        ]);
        if (seq !== routeLoadSeq.current) return;
        setCurrentRepo(sessRes.repo);
        setSessions(sessRes.sessions);
        setRun(runRes);
        if (loadedRunIdRef.current !== runId) {
          const hasVerified = runRes.findings.some((f) => f.status === 'verified');
          setGateFilter(hasVerified || runRes.findings.length === 0 ? 'verified' : 'all');
          setSelectedFile('__all__');
          setSelectedObsId(evidenceParamRef.current || runRes.observations[0]?.obs_id || '');
          loadedRunIdRef.current = runId;
        }
      } else if (repoId) {
        const sessRes = await apiJson<{ repo: RepoEntry; sessions: SessionSummary[] }>(`/api/repos/${encodeURIComponent(repoId)}/sessions`);
        if (seq !== routeLoadSeq.current) return;
        setCurrentRepo(sessRes.repo);
        setSessions(sessRes.sessions);
        setRun(null);
        loadedRunIdRef.current = '';
      } else {
        const [list, runsList] = await Promise.all([
          apiJson<RepoEntry[]>('/api/repos'),
          apiJson<SessionSummary[]>('/api/runs').catch(() => [] as SessionSummary[]),
        ]);
        if (seq !== routeLoadSeq.current) return;
        setRepos(list);
        setRecentRuns(runsList.slice(0, 8));
        setRun(null);
        loadedRunIdRef.current = '';
      }
    } catch (err) {
      if (seq !== routeLoadSeq.current) return;
      setRun(null);
      setCompareData(null);
      setErrorMsg(err instanceof Error ? err.message : 'Failed to load Studio data');
    } finally {
      if (seq === routeLoadSeq.current) setLoading(false);
    }
  }, [isCompareRoute, repoId, runId, compareBefore, compareAfter]);

  useEffect(() => {
    loadRouteData();
  }, [loadRouteData]);

  useEffect(() => {
    if (!repoId) return;
    let active = true;
    apiJson<SessionSummary[]>('/api/runs')
      .then(reviews => { if (active) setRecentRuns(reviews.slice(0, 8)); })
      .catch(() => { /* Keep the previously loaded recent reviews. */ });
    return () => { active = false; };
  }, [repoId, runId]);

  useEffect(() => {
    if (evidenceParam) setSelectedObsId(evidenceParam);
  }, [evidenceParam]);

  useEffect(() => {
    return () => {
      reviewAbortRef.current?.abort();
    };
  }, [location.pathname]);

  async function downloadRunExport(runId: string, kind: 'html' | 'sarif') {
    const suffix = kind === 'html' ? 'export' : 'export.sarif';
    try {
      const res = await apiFetch(`/api/runs/${encodeURIComponent(runId)}/${suffix}`);
      if (!res.ok) {
        const text = await res.text();
        let detail = `HTTP ${res.status}`;
        try {
          detail = JSON.parse(text).detail || detail;
        } catch {}
        throw new Error(detail);
      }
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      link.download = kind === 'html' ? `veripr-${runId}.html` : `veripr-${runId}.sarif.json`;
      link.click();
      URL.revokeObjectURL(url);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'Export failed');
    }
  }

  function handleCancelReview() {
    reviewAbortRef.current?.abort();
    setLauncherStatus('');
    setLauncherErr('Review cancelled.');
  }

  function notify(msg: string) {
    setToastMsg(msg);
    setTimeout(() => {
      setToastMsg((curr) => (curr === msg ? '' : curr));
    }, 4000);
  }

  function reviewTargetError(): string {
    if (sourceTab === 'github') {
      return repoInput.trim() ? '' : 'Enter a GitHub PR or repository URL.';
    }
    return localRepoInput.trim() ? '' : 'Enter a local repository folder path.';
  }

  function buildReviewBody() {
    if (sourceTab === 'github') {
      const target = repoInput.trim();
      const isPrUrl = /\/pull\/\d+/i.test(target) || /^[^/\s]+\/[^/\s#]+#\d+$/.test(target);
      return {
        repo_path: target,
        mode: isPrUrl ? 'auto' : modeInput === 'workspace' || modeInput === 'staged' ? 'scan' : modeInput,
        base_ref: baseRef.trim() || null,
        head_ref: headRef.trim() || null,
        commit: commitRef.trim() || null,
        pr_ref: isPrUrl ? target : prRef.trim() || null,
        model: modelInput.trim() || null,
      };
    }
    return {
      repo_path: localRepoInput.trim(),
      mode: modeInput,
      base_ref: baseRef.trim() || null,
      head_ref: headRef.trim() || null,
      commit: commitRef.trim() || null,
      pr_ref: prRef.trim() || null,
      model: modelInput.trim() || null,
    };
  }

  async function handleBrowseLocalRepo() {
    const picked = await pickLocalRepoFolder();
    if (picked) setLocalRepoInput(picked);
  }

  async function handleRunQuickDemo() {
    setQuickDemoBusy(true);
    setErrorMsg('');
    setLauncherErr('');
    try {
      const res = await apiJson<{
        base_run?: { run_id?: string };
        branch_run?: { run_id?: string };
        diff?: { branch?: { run_id?: string } };
      }>('/api/trajectories/counterfactual-demo', {
        method: 'POST',
        body: JSON.stringify({ rule_preset: 'security_api.md' }),
      });
      const targetRunId = res.branch_run?.run_id || res.diff?.branch?.run_id || res.base_run?.run_id;
      const repoList = await apiJson<RepoEntry[]>('/api/repos');
      setRepos(repoList);
      if (targetRunId) {
        const targetRepoPath = String((res.branch_run as { repo_path?: string } | undefined)?.repo_path || '').replace(/\\/g, '/').replace(/\/+$/, '').toLowerCase();
        const match =
          repoList.find((r) => r.latest_run_id === targetRunId) ||
          (targetRepoPath
            ? repoList.find((r) => r.repo_path.replace(/\\/g, '/').replace(/\/+$/, '').toLowerCase() === targetRepoPath)
            : undefined);
        if (match) {
          navigate(`/studio/r/${encodeURIComponent(match.repo_id)}/${encodeURIComponent(targetRunId)}`);
          return;
        }
      }
      await loadRouteData();
    } catch (err) {
      setLauncherErr(err instanceof Error ? err.message : 'Demo run failed');
    } finally {
      setQuickDemoBusy(false);
    }
  }

  async function handleDryRun() {
    const targetErr = reviewTargetError();
    if (targetErr) {
      setLauncherErr(targetErr);
      setPreviewData(null);
      setLauncherStatus('');
      return;
    }
    setLauncherErr('');
    setPreviewData(null);
    setLauncherStatus('Checking which files will be reviewed…');
    try {
      const data = await apiJson<PreviewResponse>('/api/review/preview', {
        method: 'POST',
        body: JSON.stringify(buildReviewBody()),
      });
      setPreviewData(data);
      setLauncherStatus(`Ready: ${data.files_count} file(s) found (${data.target_label}).`);
    } catch (err) {
      setLauncherErr(err instanceof Error ? err.message : 'File preview failed');
      setLauncherStatus('');
    }
  }

  function formatStreamStep(ev: Record<string, unknown>): string {
    const stage = String(ev.stage || '');
    if (stage === 'rules') return `Matched ${ev.rules ?? 0} rule set(s) across ${ev.files ?? 0} file(s)`;
    if (stage === 'round') return `AI review pass #${ev.round}${ev.grace ? ' (wrapping up)' : ''}`;
    if (stage === 'tool') return `Read ${ev.target || ev.name}`;
    if (stage === 'eval') return `Checked finding ${ev.finding_id}: ${ev.status} (${ev.engine})`;
    if (stage === 'fact_check') return `Double-checked ${ev.checked} finding(s), filtered ${ev.dropped} false alarm(s)`;
    return JSON.stringify(ev);
  }

  async function handleStartReview() {
    const targetErr = reviewTargetError();
    if (targetErr) {
      setLauncherErr(targetErr);
      setLauncherStatus('');
      return;
    }
    reviewAbortRef.current?.abort();
    const ac = new AbortController();
    reviewAbortRef.current = ac;
    setRunningReview(true);
    setLauncherErr('');
    setPreviewData(null);
    setStreamLogs([]);
    setLauncherStatus('Starting grounded review…');
    try {
      const res = await apiFetch('/api/review/stream', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(buildReviewBody()),
        signal: ac.signal,
      });
      if (!res.ok || !res.body) {
        const text = await res.text();
        let detail = `HTTP ${res.status}`;
        try {
          detail = JSON.parse(text).detail || detail;
        } catch {}
        throw new Error(detail);
      }

      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buffer = '';
      let created: ReviewRun | null = null;

      while (true) {
        if (ac.signal.aborted) {
          await reader.cancel();
          return;
        }
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const blocks = buffer.split('\n\n');
        buffer = blocks.pop() || '';
        for (const block of blocks) {
          let evtName = 'message';
          let dataRaw = '';
          for (const line of block.split('\n')) {
            if (line.startsWith('event:')) evtName = line.slice(6).trim();
            else if (line.startsWith('data:')) dataRaw += line.slice(5).trim();
          }
          if (!dataRaw) continue;
          let payload: Record<string, unknown>;
          try {
            payload = JSON.parse(dataRaw) as Record<string, unknown>;
          } catch {
            await reader.cancel();
            throw new Error('Malformed review event received from stream.');
          }
          if (evtName === 'step') {
            const formatted = formatStreamStep(payload);
            setLauncherStatus(formatted);
            setStreamLogs((prev) => [...prev.slice(-14), formatted]);
          } else if (evtName === 'complete') {
            created = payload as unknown as ReviewRun;
          } else if (evtName === 'error') {
            throw new Error(String(payload.detail || 'Review failed'));
          }
        }
      }

      if (ac.signal.aborted) return;
      if (!created) throw new Error('Review stream ended unexpectedly.');
      const repoList = await apiJson<RepoEntry[]>('/api/repos', { signal: ac.signal });
      if (ac.signal.aborted) return;
      const createdNormPath = String(created.repo_path || '').replace(/\\/g, '/').replace(/\/+$/, '').toLowerCase();
      const found =
        repoList.find((r) => r.latest_run_id === created.run_id) ||
        (createdNormPath
          ? repoList.find((r) => r.repo_path.replace(/\\/g, '/').replace(/\/+$/, '').toLowerCase() === createdNormPath)
          : undefined);
      if (found) {
        navigate(`/studio/r/${encodeURIComponent(found.repo_id)}/${encodeURIComponent(created.run_id)}`);
      } else {
        setLauncherErr(`Review ${created.run_id} finished, but matching repository was not found in the inbox.`);
        await loadRouteData();
      }
    } catch (err) {
      if (ac.signal.aborted || (err instanceof DOMException && err.name === 'AbortError')) return;
      setLauncherErr(err instanceof Error ? err.message : 'Review failed');
      setLauncherStatus('');
    } finally {
      if (reviewAbortRef.current === ac) {
        reviewAbortRef.current = null;
        setRunningReview(false);
      }
    }
  }

  async function submitHitlDecision(
    findingId: string,
    decision: 'approved' | 'rejected',
    reason: string,
    confirmation?: {
      challenge_id: string;
      patch_hash: string;
      approval_proof: WebAuthnAssertionProof;
    },
  ) {
    if (!run || mutationBusyRef.current) return;
    const activeRunId = run.run_id;
    const seq = ++mutationSeqRef.current;
    mutationBusyRef.current = true;
    setMutationBusy(true);
    setErrorMsg('');
    try {
      const { approval_token, approval_expires_at, ...updated } = await apiJson<ReviewRun & { approval_token?: string; approval_expires_at?: string }>(
        `/api/runs/${encodeURIComponent(activeRunId)}/findings/${encodeURIComponent(findingId)}/decision`,
        {
          method: 'POST',
          body: JSON.stringify({
            decision,
            reason,
            ...(confirmation || {}),
          }),
        },
      );
      if (seq !== mutationSeqRef.current) return;
      const expires = Date.parse(approval_expires_at || '');
      const authorized = decision === 'approved' && approval_token && expires > Date.now();
      if (authorized) {
        setApprovalTokens((prev) => ({ ...prev, [activeRunId + ':' + findingId]: { token: approval_token, expires } }));
      } else {
        setApprovalTokens((prev) => {
          const next = { ...prev };
          delete next[`${activeRunId}:${findingId}`];
          return next;
        });
      }
      setRun(updated);
      if (decision === 'approved' && !authorized) {
        setErrorMsg('No current authorization. Confirm again before applying.');
        return;
      }
      notify(decision === 'approved' ? 'Finding approved (single-use patch authorization issued).' : 'Finding dismissed and saved to memory.');
    } catch (err) {
      if (seq !== mutationSeqRef.current) return;
      setErrorMsg(err instanceof Error ? err.message : 'Failed to save decision');
    } finally {
      mutationBusyRef.current = false;
      setMutationBusy(false);
    }
  }

  async function registerPasskeyCredential() {
    try {
      const enrollmentToken = window.prompt(
        'Enter your one-time WebAuthn enrollment token (vpenr_...)\nMint one interactively with: veripr auth issue-enrollment-token --owner <user>\nNote: fmt:none / self-attested passkeys prove UV=1 key possession, not hardware attestation.',
        '',
      );
      if (!enrollmentToken || !enrollmentToken.trim()) {
        return;
      }
      const cleanToken = enrollmentToken.trim();
      const opts = await apiJson<{
        challenge_id: string;
        challenge: string;
        rp: { id: string; name: string };
        user: { id: string; name: string; displayName: string };
        pubKeyCredParams: Array<{ type: 'public-key'; alg: number }>;
        timeout?: number;
      }>('/api/auth/approval-credentials/webauthn/register/options', {
        method: 'POST',
        body: JSON.stringify({ label: 'Browser Passkey', enrollment_token: cleanToken }),
      });
      const reg = await createPasskeyCredential(opts);
      await apiJson('/api/auth/approval-credentials/webauthn/register/verify', {
        method: 'POST',
        body: JSON.stringify({
          challenge_id: opts.challenge_id,
          label: 'Browser Passkey',
          enrollment_token: cleanToken,
          ...reg,
        }),
      });
      notify('WebAuthn passkey enrolled (UV=1). Unattested fmt:none / self-attested keys do not prove hardware attestation.');
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'Failed to enroll WebAuthn passkey.');
    }
  }

  async function requestApprovalModal(findingId: string) {
    if (!run || mutationBusyRef.current) return;
    const activeRunId = run.run_id;
    setErrorMsg('');
    try {
      const chal = await apiJson<{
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
        allowed_credentials: Array<{ credential_id: string; kind: 'webauthn' | 'device_key'; algorithm: string; label: string; require_biometric: boolean }>;
      }>(
        `/api/runs/${encodeURIComponent(activeRunId)}/findings/${encodeURIComponent(findingId)}/approval-challenge`,
        { method: 'POST', body: '{}' },
      );
      setApprovalChallenge({ ...chal, reason: 'Confirmed via step-up verification', signingBusy: false });
    } catch (err) {
      const msg = err instanceof Error ? err.message : 'Failed to start approval challenge';
      if (/interactive ui session/i.test(msg)) {
        setPromptDialog({ kind: 'unlock', findingId, value: '' });
      } else {
        setErrorMsg(msg);
      }
    }
  }

  async function confirmStepUpApproval() {
    if (!approvalChallenge) return;
    const ch = approvalChallenge;
    setApprovalChallenge({ ...ch, signingBusy: true });
    setErrorMsg('');
    try {
      const hasWebAuthn = ch.allowed_credentials.some((c) => c.kind === 'webauthn');
      if (!hasWebAuthn || !isWebAuthnAvailable()) {
        throw new Error(
          'WebAuthn passkey (UV=1) is required for patch approval; insecure local desktop key signing has been disabled.',
        );
      }
      const waCreds = ch.allowed_credentials.filter((c) => c.kind === 'webauthn').map((c) => c.credential_id);
      const proof = await signWithPasskey({
        challengeDigest: ch.challenge_digest,
        rpId: ch.rp_id,
        allowedCredentialIds: waCreds,
      });
      setApprovalChallenge(null);
      await submitHitlDecision(ch.finding_id, 'approved', ch.reason.trim() || 'Confirmed via WebAuthn passkey', {
        challenge_id: ch.challenge_id,
        patch_hash: ch.patch_hash,
        approval_proof: proof,
      });
    } catch (err) {
      setApprovalChallenge({ ...ch, signingBusy: false });
      setErrorMsg(err instanceof Error ? err.message : 'Step-up verification failed.');
    }
  }

  function handleHitlDecision(findingId: string, decision: 'approved' | 'rejected') {
    if (!run || mutationBusyRef.current) return;
    if (decision === 'rejected') {
      setPromptDialog({ kind: 'dismiss', findingId, value: '' });
      return;
    }
    void requestApprovalModal(findingId);
  }

  async function handleVerifySandbox(findingId: string) {
    if (!run || mutationBusyRef.current) return;
    const activeRunId = run.run_id;
    const seq = ++mutationSeqRef.current;
    mutationBusyRef.current = true;
    setMutationBusy(true);
    setErrorMsg('');
    setSandboxBusyId(findingId);
    try {
      const res = await apiJson<{ ok: boolean; result: SandboxVerificationResult; run: ReviewRun }>(
        `/api/runs/${encodeURIComponent(activeRunId)}/findings/${encodeURIComponent(findingId)}/verify-sandbox`,
        { method: 'POST' },
      );
      if (seq !== mutationSeqRef.current) return;
      setRun(res.run);
      notify(res.ok ? 'Docker sandbox test passed.' : `Sandbox status: ${res.result.verification_status}`);
    } catch (err) {
      if (seq !== mutationSeqRef.current) return;
      setErrorMsg(err instanceof Error ? err.message : 'Sandbox verification failed');
    } finally {
      setSandboxBusyId('');
      mutationBusyRef.current = false;
      setMutationBusy(false);
    }
  }

  async function handleApplyPatch(findingId: string) {
    if (!run || mutationBusyRef.current) return;
    const activeRunId = run.run_id;
    const seq = ++mutationSeqRef.current;
    mutationBusyRef.current = true;
    setMutationBusy(true);
    setErrorMsg('');
    const tokenKey = `${activeRunId}:${findingId}`;
    const approvalToken = activeApproval(findingId);
    try {
      if (!approvalToken) throw new Error('Confirm approval in this tab before applying.');
      const res = await apiJson<{ ok: boolean; message: string; run: ReviewRun }>(
        `/api/runs/${encodeURIComponent(activeRunId)}/findings/${encodeURIComponent(findingId)}/apply`,
        {
          method: 'POST',
          body: JSON.stringify({ approval_token: approvalToken, allow_unverified_override: false }),
        },
      );
      if (seq !== mutationSeqRef.current) return;
      setApprovalTokens((prev) => {
        const next = { ...prev };
        delete next[tokenKey];
        return next;
      });
      setRun(res.run);
      notify(res.message || 'Patch applied.');
    } catch (err) {
      if (seq !== mutationSeqRef.current) return;
      setErrorMsg(err instanceof Error ? err.message : 'Patch apply failed');
    } finally {
      mutationBusyRef.current = false;
      setMutationBusy(false);
    }
  }

  async function handleToggleLineDiff(findingId: string) {
    if (!run) return;
    if (lineDiffMap[findingId]) {
      setLineDiffMap((prev) => {
        const next = { ...prev };
        delete next[findingId];
        return next;
      });
      return;
    }
    try {
      const rows = await apiJson<Array<{ type?: string; content?: string; kind?: string; text?: string }>>(
        `/api/runs/${encodeURIComponent(run.run_id)}/findings/${encodeURIComponent(findingId)}/line-diff`,
      );
      setLineDiffMap((prev) => ({ ...prev, [findingId]: rows }));
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'Could not compute line diff');
    }
  }

  function handlePostGithub() {
    if (!run) return;
    const inferred = run.target_label.startsWith('PR ') ? run.target_label.replace(/^PR /, '') : prRef.trim();
    setPromptDialog({ kind: 'github', value: inferred });
  }

  async function submitGithubPost(target: string) {
    if (!run || !target.trim()) return;
    try {
      const res = await apiJson<{ ok: boolean; message: string }>(
        `/api/runs/${encodeURIComponent(run.run_id)}/post-github`,
        { method: 'POST', body: JSON.stringify({ pr_ref: target.trim() }) },
      );
      notify(res.message || 'Posted approved findings to GitHub PR.');
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'GitHub post failed');
    }
  }

  async function openRunById(targetRunId: string) {
    try {
      const targetRun = await apiJson<ReviewRun>(`/api/runs/${encodeURIComponent(targetRunId)}`);
      const repoList = await apiJson<RepoEntry[]>('/api/repos');
      const matched = repoList.find(
        (r) =>
          r.repo_path.replace(/\\/g, '/').replace(/\/+$/, '').toLowerCase() ===
          String(targetRun.repo_path || '').replace(/\\/g, '/').replace(/\/+$/, '').toLowerCase(),
      );
      if (matched) {
        navigate(`/studio/r/${encodeURIComponent(matched.repo_id)}/${encodeURIComponent(targetRunId)}`);
      } else {
        setErrorMsg(`Could not find repository matching run ${targetRunId}.`);
      }
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'Could not open run');
    }
  }

  function jumpToEvidence(obsId: string) {
    setSelectedObsId(obsId);
    setSearchParams({ tab: 'verification', evidence: obsId });
  }

  function openSection(next: SidebarSection) {
    navigate(studioSectionHref(next));
  }

  function goToNewReview() {
    openSection('home');
    setTimeout(() => composerInputRef.current?.focus(), 60);
  }

  const filteredRepos = useMemo(() => {
    const q = repoSearch.trim().toLowerCase();
    if (!q) return repos;
    return repos.filter((r) => r.repo_name.toLowerCase().includes(q) || r.repo_path.toLowerCase().includes(q));
  }, [repos, repoSearch]);

  const findingsFiltered = useMemo(() => {
    if (!run) return [];
    return run.findings.filter((f) => {
      if (selectedFile !== '__all__' && f.path !== selectedFile) return false;
      if (gateFilter === 'verified' && f.status !== 'verified') return false;
      if (gateFilter === 'quarantined' && f.status === 'verified') return false;
      if (sevFilter !== 'all' && f.severity !== sevFilter) return false;
      if (catFilter !== 'all' && f.category !== catFilter) return false;
      return true;
    });
  }, [run, selectedFile, gateFilter, sevFilter, catFilter]);

  const fileTreeEntries = useMemo(() => {
    if (!run) return [];
    const byPath = new Map<string, { path: string; status: string; verified: number; filtered: number; rawDiff: string }>();
    for (const df of run.diff_files) {
      const p = df.new_path && df.new_path !== '/dev/null' ? df.new_path : df.old_path;
      byPath.set(p, { path: p, status: df.status || 'modified', verified: 0, filtered: 0, rawDiff: df.raw_diff || '' });
    }
    for (const f of run.findings) {
      if (!byPath.has(f.path)) {
        byPath.set(f.path, { path: f.path, status: 'modified', verified: 0, filtered: 0, rawDiff: '' });
      }
      const entry = byPath.get(f.path)!;
      if (f.status === 'verified') entry.verified += 1;
      else entry.filtered += 1;
    }
    return Array.from(byPath.values());
  }, [run]);

  const triageVerifiedFindings = useMemo(() => {
    if (!run) return [];
    return run.findings.filter((f) => f.status === 'verified');
  }, [run]);

  const triageQuarantinedFindings = useMemo(() => {
    if (!run) return [];
    return run.findings.filter((f) => f.status !== 'verified');
  }, [run]);

  const triageOrderedQueue = useMemo(() => {
    if (showQuarantinedQueue || triageVerifiedFindings.length === 0) {
      return [...triageVerifiedFindings, ...triageQuarantinedFindings];
    }
    return triageVerifiedFindings;
  }, [triageVerifiedFindings, triageQuarantinedFindings, showQuarantinedQueue]);

  const activeTriageFinding = useMemo(() => {
    if (!run || run.findings.length === 0) return null;
    if (selectedFindingId) {
      const exact = run.findings.find((f) => f.id === selectedFindingId);
      if (exact) return exact;
    }
    return triageVerifiedFindings[0] || triageQuarantinedFindings[0] || null;
  }, [run, selectedFindingId, triageVerifiedFindings, triageQuarantinedFindings]);

  useEffect(() => {
    setSelectedFindingId(findingParam);
    setShowQuarantinedQueue(false);
    setShowInlineDiff(false);
  }, [runId, findingParam]);

  useEffect(() => {
    if (!repoId || !runId || sessionTab !== 'findings') return;
    function onKeyDown(e: KeyboardEvent) {
      const tag = (e.target as HTMLElement | null)?.tagName?.toLowerCase();
      if (tag === 'input' || tag === 'textarea' || tag === 'select') return;
      if (e.metaKey || e.ctrlKey || e.altKey) return;
      const key = e.key.toLowerCase();
      if (key === 'f') {
        e.preventDefault();
        setFocusMode((v) => !v);
      } else if (key === 'j' || key === 'k') {
        if (workbenchMode === 'triage' && triageOrderedQueue.length > 0) {
          e.preventDefault();
          const curId = activeTriageFinding?.id || triageOrderedQueue[0].id;
          const idx = triageOrderedQueue.findIndex((f) => f.id === curId);
          const nextIdx = key === 'j'
            ? Math.min(triageOrderedQueue.length - 1, Math.max(0, idx) + 1)
            : Math.max(0, (idx < 0 ? 0 : idx) - 1);
          setSelectedFindingId(triageOrderedQueue[nextIdx].id);
        } else if (workbenchMode === 'files' && fileTreeEntries.length > 0) {
          e.preventDefault();
          const order = ['__all__', ...fileTreeEntries.map((x) => x.path)];
          const idx = order.indexOf(selectedFile);
          const nextIdx = key === 'j'
            ? Math.min(order.length - 1, idx + 1)
            : Math.max(0, idx - 1);
          setSelectedFile(order[nextIdx]);
        }
      }
    }
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [repoId, runId, sessionTab, workbenchMode, triageOrderedQueue, activeTriageFinding, fileTreeEntries, selectedFile]);

  const matchingReviews = useMemo(() => {
    const query = reviewSearch.trim().toLowerCase();
    return recentRuns.filter(review =>
      [review.repo_name, review.target_label, review.run_id].some(value => value?.toLowerCase().includes(query))
    );
  }, [recentRuns, reviewSearch]);

  const filteredInboxRuns = useMemo(() => {
    return matchingReviews.filter((s) => {
      if (inboxFilter === 'needs_review') return needsReview(s);
      if (inboxFilter === 'clean') return !needsReview(s);
      return true;
    });
  }, [matchingReviews, inboxFilter]);

  const groupedByFile = useMemo(() => {
    const map = new Map<string, FindingItem[]>();
    for (const f of findingsFiltered) {
      if (!map.has(f.path)) map.set(f.path, []);
      map.get(f.path)!.push(f);
    }
    return Array.from(map.entries());
  }, [findingsFiltered]);

  const selectedObs = useMemo(() => {
    if (!run) return null;
    return run.observations.find((o) => o.obs_id === selectedObsId) || run.observations[0] || null;
  }, [run, selectedObsId]);

  function renderUnifiedDiff(f: FindingItem) {
    const startLine = f.anchor?.start_line || 1;
    const lcsRows = lineDiffMap[f.id];
    if (lcsRows) {
      return (
        <div className="vp-diff-block">
          <div className="vp-diff-head">
            <span>Suggested change (line diff)</span>
            <button type="button" className="ocr-btn" style={{ height: 24, fontSize: 11 }} onClick={() => handleToggleLineDiff(f.id)}>
              Show side-by-side
            </button>
          </div>
          <div className="vp-diff-lines">
            {lcsRows.length === 0 ? (
              <div className="vp-diff-line ctx">  (no textual line delta)</div>
            ) : (
              lcsRows.map((row, idx) => {
                const kind = row.type || row.kind || 'context';
                const isDel = kind === 'deleted' || kind === 'del';
                const isAdd = kind === 'added' || kind === 'add';
                return (
                  <div key={idx} className={`vp-diff-line ${isDel ? 'del' : isAdd ? 'add' : 'ctx'}`}>
                    <span className="vp-diff-num">{startLine + idx}</span>
                    <span>{isDel ? '- ' : isAdd ? '+ ' : '  '}{row.content ?? row.text ?? ''}</span>
                  </div>
                );
              })
            )}
          </div>
        </div>
      );
    }

    if (!f.existing_code && !f.suggestion_code) return null;
    const oldLines = f.existing_code ? f.existing_code.split('\n') : [];
    const newLines = f.suggestion_code ? f.suggestion_code.split('\n') : [];

    return (
      <div className="vp-diff-block">
        <div className="vp-diff-head">
          <span>{f.suggestion_code ? 'Suggested fix' : 'Flagged code'}</span>
          {f.patch_diff && (
            <button type="button" className="ocr-btn" style={{ height: 24, fontSize: 11 }} onClick={() => handleToggleLineDiff(f.id)}>
              LCS diff
            </button>
          )}
        </div>
        <div className="vp-diff-lines">
          {oldLines.map((ln, idx) => (
            <div key={`o-${idx}`} className="vp-diff-line del">
              <span className="vp-diff-num">{startLine + idx}</span>
              <span>- {ln}</span>
            </div>
          ))}
          {newLines.map((ln, idx) => (
            <div key={`n-${idx}`} className="vp-diff-line add">
              <span className="vp-diff-num">{startLine + idx}</span>
              <span>+ {ln}</span>
            </div>
          ))}
        </div>
      </div>
    );
  }

  function renderFindingCard(f: FindingItem, interactiveHitl: boolean) {
    const isVerified = f.status === 'verified';
    const check = humanCheckLabel(f.eval_verdict);
    const startLine = f.anchor?.start_line || 0;
    const endLine = f.anchor?.end_line || startLine;
    const loc = startLine ? `${f.anchor?.resolved_path || f.path}:${startLine}${endLine > startLine ? `-${endLine}` : ''}` : f.path;
    const canApply = isPatchEligible(f) && Boolean(activeApproval(f.id));
    const sb = f.sandbox_verification;
    const sbStatus = sb?.verification_status || (sb?.ok ? 'verified' : 'unverified');

    const lockHint = f.human_decision === 'applied'
      ? 'Fix applied'
      : f.human_decision !== 'approved'
        ? 'Approve finding first'
        : sbStatus !== 'verified'
          ? 'Pass Docker check first'
          : canApply ? 'Ready to apply' : 'Confirm approval in this tab';

    return (
      <article
        key={f.id}
        className={`vp-finding sev-${f.severity} ${isVerified ? '' : 'is-quarantined'}`}
      >
        <div className="vp-finding-head">
          <div style={{ minWidth: 0, flex: '1 1 300px' }}>
            <h4 className="vp-finding-title">{f.title}</h4>
            <div style={{ marginTop: 6, display: 'flex', flexWrap: 'wrap', gap: 6, alignItems: 'center' }}>
              <span className="vp-finding-loc">{loc}</span>
              <span className="ocr-badge">{f.severity}</span>
              <span className="ocr-badge">{f.category}</span>
              {f.human_decision !== 'pending' && (
                <span className={`ocr-badge ${f.human_decision === 'rejected' ? 'quarantined' : 'verified'}`}>
                  {f.human_decision}
                </span>
              )}
            </div>
          </div>
          <div className="vp-finding-badges">
            <span className={`ocr-badge ${check.tone}`}>{check.text}</span>
            {!isVerified && <span className="ocr-badge quarantined">{friendlyBlockLabel(f.status)}</span>}
          </div>
        </div>

        <p className="vp-finding-body">{f.content}</p>

        {!isVerified && f.filter_reason && (
          <div className="vp-alert err" style={{ marginBottom: 10 }}>
            <strong>{friendlyBlockLabel(f.status)}:</strong> {f.filter_reason}
          </div>
        )}

        {renderUnifiedDiff(f)}

        {sb && (sb.ran || sb.verification_status === 'unavailable' || sb.verification_status === 'unverified') && (
          <div className={`vp-alert ${sbStatus === 'verified' ? 'ok' : sbStatus === 'partially_verified' ? 'warn' : sbStatus === 'failed' ? 'err' : ''}`} style={{ marginTop: 10, marginBottom: 6 }}>
            <strong>
              {sbStatus === 'verified'
                ? 'Docker sandbox passed'
                : sbStatus === 'partially_verified'
                  ? 'Partially verified in Docker'
                  : sbStatus === 'failed'
                    ? 'Docker sandbox failed'
                    : sb.sandbox_mode === 'disabled_public'
                      ? 'Sandbox disabled on public deploy'
                      : 'Docker unavailable (unverified)'}
            </strong>
            {' — '}{sb.summary} {sb.duration_ms ? `(${fmtDuration(sb.duration_ms)})` : ''}
          </div>
        )}

        <details className="vp-proof-accordion">
          <summary>
            <span>Proof &amp; Verification Details</span>
            <span style={{ fontSize: 11.5, color: '#6e7681' }}>
              Faithfulness {Number(f.eval_verdict?.faithfulness_score ?? 0).toFixed(2)} · Groundedness {Number(f.eval_verdict?.groundedness_score ?? 0).toFixed(2)} · Rule: {f.rule_matched}
            </span>
          </summary>
          <div className="vp-proof-body">
            <div>
              <strong>Verification engine:</strong> <code>{f.eval_verdict?.engine || 'local'}</code>
              {f.eval_verdict?.fallback_reason ? ` — ${f.eval_verdict.fallback_reason}` : ''}
            </div>
            <div>
              <strong>Quote anchor:</strong>{' '}
              {f.anchor?.anchored
                ? `Verbatim match at ${f.anchor.resolved_path}:${f.anchor.start_line}-${f.anchor.end_line} (${f.anchor.anchor_side})`
                : f.anchor?.reason || 'Not anchored'}
            </div>
            {f.citations && f.citations.length > 0 && (
              <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 6 }}>
                <strong>Evidence:</strong>
                {f.citations.map((cid) => (
                  <button key={cid} type="button" className="ocr-cite-btn" onClick={() => jumpToEvidence(cid)}>
                    [[{cid}]]
                  </button>
                ))}
              </div>
            )}
            {f.eval_verdict?.reasons && f.eval_verdict.reasons.length > 0 && (
              <div><strong>Gate checks:</strong> {f.eval_verdict.reasons.join(' · ')}</div>
            )}
            {f.patch_override_audit?.used && (
              <div style={{ color: '#fcd34d' }}>
                <strong>Audited override:</strong> {f.patch_override_audit.actor} — {f.patch_override_audit.reason}
              </div>
            )}
            {sb?.output && (
              <pre style={{ margin: 0, padding: 10, borderRadius: 6, background: '#07090b', fontSize: 11.5, overflowX: 'auto', color: '#c9d1d9' }}>
                {sb.output}
              </pre>
            )}
            {f.patch_diff && (
              <pre style={{ margin: 0, padding: 10, borderRadius: 6, background: '#07090b', fontSize: 11.5, overflowX: 'auto', color: '#c9d1d9' }}>
                {f.patch_diff}
              </pre>
            )}
          </div>
        </details>

        {interactiveHitl && isVerified && (
          <div className="vp-action-bar">
            <div className="vp-action-steps">
              <span className="vp-step-tag">1.</span>
              <button
                type="button"
                className={`ocr-btn ${f.human_decision === 'approved' ? 'ocr-btn-primary' : ''}`}
                onClick={() => handleHitlDecision(f.id, 'approved')}
              >
                {f.human_decision === 'approved' ? (activeApproval(f.id) ? 'Approved' : 'Confirm again') : 'Approve'}
              </button>
              <button
                type="button"
                className="ocr-btn ocr-btn-danger"
                onClick={() => handleHitlDecision(f.id, 'rejected')}
              >
                Dismiss
              </button>

              {f.patch_diff && (
                <>
                  <span className="vp-step-tag" style={{ marginLeft: 8 }}>2.</span>
                  <button
                    type="button"
                    className="ocr-btn"
                    disabled={sandboxBusyId === f.id}
                    onClick={() => handleVerifySandbox(f.id)}
                  >
                    {sandboxBusyId === f.id
                      ? 'Testing in Docker…'
                      : sbStatus === 'verified'
                        ? 'Re-test in Docker'
                        : 'Test in Docker'}
                  </button>

                  <span className="vp-step-tag" style={{ marginLeft: 8 }}>3.</span>
                  <button
                    type="button"
                    className={canApply ? 'vp-btn-emerald' : 'ocr-btn'}
                    style={{ height: 32, padding: '0 12px', fontSize: 12.5 }}
                    disabled={!canApply}
                    title={lockHint}
                    onClick={() => handleApplyPatch(f.id)}
                  >
                    {f.human_decision === 'applied' ? 'Applied' : 'Apply Fix'}
                  </button>
                </>
              )}
            </div>
            {f.patch_diff && <span className="vp-lock-hint">{lockHint}</span>}
          </div>
        )}
      </article>
    );
  }

  function renderComposer() {
    const scopeOptions: Array<{ id: typeof modeInput; title: string; desc: string }> = [
      { id: 'auto', title: 'Auto-detect', desc: 'Changes or PR diff' },
      { id: 'workspace', title: 'Uncommitted', desc: 'Working tree vs HEAD' },
      { id: 'staged', title: 'Staged changes', desc: 'Ready to commit' },
      { id: 'scan', title: 'Full repo audit', desc: 'Scan whole codebase' },
      { id: 'range', title: 'Branch compare', desc: 'base..head refs' },
      { id: 'commit', title: 'Single commit', desc: 'Inspect one SHA' },
    ];

    return (
      <section className="vp-composer" aria-label="Start a New Code Review">
        <div className="vp-composer-top">
          <div>
            <h2 style={{ margin: 0, fontSize: 17, fontWeight: 700, color: '#f0f6fc' }}>Start a Review</h2>
            <p style={{ margin: '3px 0 0', fontSize: 13, color: '#8b949e' }}>
              Paste a GitHub PR/repo URL or pick a local folder. Every finding is grounded in verbatim code.
            </p>
          </div>
          <div className="vp-seg-tabs" role="tablist">
            <button
              type="button"
              role="tab"
              aria-selected={sourceTab === 'github'}
              className={`vp-seg-tab ${sourceTab === 'github' ? 'is-active' : ''}`}
              onClick={() => setSourceTab('github')}
            >
              GitHub PR / Repo
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={sourceTab === 'local'}
              className={`vp-seg-tab ${sourceTab === 'local' ? 'is-active' : ''}`}
              onClick={() => setSourceTab('local')}
            >
              Local Repository
            </button>
          </div>
        </div>

        {sourceTab === 'github' ? (
          <div>
            <label className="vp-field-label" htmlFor="vp-gh-input">GitHub PR or repository URL</label>
            <input
              ref={composerInputRef}
              id="vp-gh-input"
              className="vp-input"
              value={repoInput}
              onChange={(e) => setRepoInput(e.target.value)}
              placeholder="https://github.com/owner/repo/pull/123  or  owner/repo"
            />
            <div className="vp-presets">
              <span>Example repository</span>
              <button
                type="button"
                className="vp-preset-pill"
                onClick={() => {
                  setRepoInput('https://github.com/Aryanxp1/veripr');
                  setModeInput('scan');
                  setPrRef('');
                }}
              >
                Aryanxp1/veripr
              </button>
            </div>
          </div>
        ) : (
          <div>
            <label className="vp-field-label" htmlFor="vp-local-input">Local folder path</label>
            <div className="vp-input-row">
              <input
                ref={composerInputRef}
                id="vp-local-input"
                className="vp-input"
                style={{ flex: 1, minWidth: 220 }}
                value={localRepoInput}
                onChange={(e) => setLocalRepoInput(e.target.value)}
                placeholder="C:\Users\you\Development\my-repo"
              />
              {isTauriDesktop() && (
                <button type="button" className="ocr-btn" style={{ height: 38 }} onClick={handleBrowseLocalRepo}>
                  Browse…
                </button>
              )}
            </div>
            <div className="vp-scope-grid">
              {scopeOptions.map((opt) => (
                <button
                  key={opt.id}
                  type="button"
                  className={`vp-scope-card ${modeInput === opt.id ? 'is-active' : ''}`}
                  onClick={() => setModeInput(opt.id)}
                >
                  <span className="vp-scope-title">{opt.title}</span>
                  <span className="vp-scope-desc">{opt.desc}</span>
                </button>
              ))}
            </div>
            {modeInput === 'range' && (
              <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 10, marginTop: 10 }}>
                <div>
                  <label className="vp-field-label">Base branch / ref</label>
                  <input className="vp-input" value={baseRef} onChange={(e) => setBaseRef(e.target.value)} placeholder="main" />
                </div>
                <div>
                  <label className="vp-field-label">Head branch / ref</label>
                  <input className="vp-input" value={headRef} onChange={(e) => setHeadRef(e.target.value)} placeholder="HEAD" />
                </div>
              </div>
            )}
            {modeInput === 'commit' && (
              <div style={{ marginTop: 10 }}>
                <label className="vp-field-label">Commit SHA</label>
                <input className="vp-input" value={commitRef} onChange={(e) => setCommitRef(e.target.value)} placeholder="HEAD" />
              </div>
            )}
          </div>
        )}

        <details className="vp-adv-details">
          <summary>Advanced options</summary>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: 10, marginTop: 10 }}>
            <div>
              <label className="vp-field-label">Model override</label>
              <input className="vp-input" value={modelInput} onChange={(e) => setModelInput(e.target.value)} placeholder={health?.model || 'default from settings'} />
            </div>
            {sourceTab === 'github' && (
              <div>
                <label className="vp-field-label">Scan scope (for repo URLs)</label>
                <select className="vp-input" value={modeInput} onChange={(e) => setModeInput(e.target.value as typeof modeInput)}>
                  <option value="auto">Auto-detect</option>
                  <option value="scan">Full repository audit</option>
                  <option value="commit">Latest commit</option>
                </select>
              </div>
            )}
          </div>
        </details>

        <div className="vp-composer-foot">
          <div style={{ fontSize: 12.5 }}>
            {launcherStatus && <span style={{ color: '#4ade80' }} aria-live="polite">{launcherStatus}</span>}
            {launcherErr && <span style={{ color: '#fca5a5' }} role="alert">{launcherErr}</span>}
            {!launcherStatus && !launcherErr && (
              <span style={{ color: '#8b949e' }}>
                Using <code>{modelInput || health?.model || 'configured model'}</code>
              </span>
            )}
          </div>
          <div style={{ display: 'flex', gap: 8 }}>
            <button type="button" className="ocr-btn" style={{ height: 36 }} disabled={runningReview || quickDemoBusy} onClick={handleDryRun}>
              Preview files
            </button>
            {runningReview ? (
              <button type="button" className="ocr-btn" style={{ height: 36 }} onClick={handleCancelReview}>
                Cancel
              </button>
            ) : (
              <button type="button" className="vp-btn-emerald" disabled={quickDemoBusy} onClick={handleStartReview}>
                Start Review
              </button>
            )}
          </div>
        </div>

        {streamLogs.length > 0 && (
          <div className="vp-progress-box">
            {streamLogs.map((ln, idx) => (
              <div key={idx} className="ocr-stream-line">
                <span className="ocr-stream-idx">{idx + 1}.</span> {ln}
              </div>
            ))}
          </div>
        )}

        {previewData && (
          <div style={{ marginTop: 12, paddingTop: 12, borderTop: '1px solid #21262d', fontSize: 12.5, color: '#9da7b3' }}>
            <strong style={{ color: '#f0f6fc' }}>Files to inspect ({previewData.files_count}):</strong>{' '}
            <span className="ocr-mono">{previewData.target_label}</span>
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, marginTop: 8 }}>
              {previewData.files.map((f, i) => (
                <span key={i} className="ocr-mono">{f.path} ({f.status})</span>
              ))}
              {previewData.files.length === 0 && (
                <span>No changed files found. Try switching to Full repo audit.</span>
              )}
            </div>
          </div>
        )}
      </section>
    );
  }

  const inSessionView = Boolean(repoId && runId && run);
  const inRepoView = Boolean(repoId && !runId && !isCompareRoute);

  return (
    <div className="vp-shell">
      <StudioHeader />
      <div className="vp-layout">
        <aside className="vp-sidebar" aria-label="Studio Navigation">
          <div className="studio-sidebar-heading">Workspace</div>
          <button type="button" className="studio-workspace-toggle"
            aria-expanded={workspaceMenuOpen} aria-controls="studio-workspace-nav"
            onClick={() => setWorkspaceMenuOpen(open => !open)}>
            Workspace <StudioIcon name="chevron" />
          </button>
          <button type="button" className="vp-sidebar-cta" onClick={() => { setWorkspaceMenuOpen(false); goToNewReview(); }}>
            <StudioIcon name="plus" /> New review
          </button>


          <nav id="studio-workspace-nav" className={`vp-sidebar-nav ${workspaceMenuOpen ? 'is-open' : ''}`}
            aria-label="Workspace" onClick={() => setWorkspaceMenuOpen(false)}>
            <button
              type="button"
              className={`vp-nav-item ${!repoId && section === 'home' ? 'is-active' : ''}`}
              onClick={() => openSection('home')}
            >
              <StudioIcon name="home" /><span>Review inbox</span>
            </button>
            <button
              type="button"
              className={`vp-nav-item ${inRepoView || (!repoId && section === 'repos') ? 'is-active' : ''}`}
              onClick={() => openSection('repos')}
            >
              <StudioIcon name="repo" /><span>Repositories</span>
              {repos.length > 0 && <span className="vp-nav-count">{repos.length}</span>}
            </button>
            <button
              type="button"
              className={`vp-nav-item ${!repoId && section === 'rules' ? 'is-active' : ''}`}
              onClick={() => openSection('rules')}
            >
              <StudioIcon name="book" /><span>Rules &amp; Memory</span>
            </button>
            <button
              type="button"
              className={`vp-nav-item ${!repoId && section === 'trajectory' ? 'is-active' : ''}`}
              onClick={() => openSection('trajectory')}
            >
              <StudioIcon name="graph" /><span>Trajectory Lab</span>
            </button>
            {!health?.public_deploy && (
              <button
                type="button"
                className="vp-nav-item"
                onClick={() => setSetupWizardOpen(true)}
              >
                <StudioIcon name="settings" /><span>Settings &amp; Pairing</span>
              </button>
            )}
          </nav>

          {recentRuns.length > 0 && (
            <section className="review-switcher" aria-label="Recent reviews">
              <h2>Recent reviews</h2>
              <input type="search" aria-label="Search recent reviews" placeholder="Find a review…" value={reviewSearch} onChange={event => setReviewSearch(event.target.value)} />
              <div className="review-switcher-list">
                {matchingReviews.map(review => (
                  <Link key={review.run_id} aria-current={run?.run_id === review.run_id && inSessionView ? 'page' : undefined}
                    to={`/studio/r/${encodeURIComponent(review.repo_id)}/${encodeURIComponent(review.run_id)}`}>
                    <strong>{review.repo_name}</strong>
                    <span>{review.target_label}</span>
                    <small>{fmtDate(review.created_at)}</small>
                  </Link>
                ))}
                {!matchingReviews.length && <p>No matching reviews</p>}
              </div>
            </section>
          )}
          <div className="vp-health-foot">
            <div className="vp-health-row">
              <span>Turing</span>
              <span style={{ color: health?.has_future_agi_keys ? '#c9d1d9' : '#f2cc60', fontFamily: 'ui-monospace, Menlo, monospace', fontSize: 11 }}>
                {!health ? 'Checking…' : health.has_future_agi_keys ? 'Keys configured' : 'Local'}
              </span>
            </div>
            <div className="vp-health-row">
              <span>Docker</span>
              <span style={{ color: health?.sandbox_docker_available ? '#2bde5e' : '#f2cc60', fontFamily: 'ui-monospace, Menlo, monospace', fontSize: 11 }}>
                {!health ? (healthFailed ? 'Unavailable' : 'Checking…') : health.sandbox_disabled_public ? 'Disabled' : health.sandbox_docker_available ? 'Available' : 'Unavailable'}
              </span>
            </div>
            <div className="vp-health-row">
              <span>Model</span>
              <code style={{ fontSize: 11, color: '#e6edf3' }}>{trunc(health?.model || '—', 16)}</code>
            </div>
          </div>
        </aside>

        <main className="vp-main">
          {health?.auth_required && (
            <div className={`vp-auth-banner ${health.authenticated ? 'signed-in' : ''}`}>
              {health.authenticated ? (
                <>
                  <span style={{ color: '#86efac' }}>
                    Signed in as <code>{health.user_id}</code>
                    {health.host_mutations_disabled ? ' · public deploy (host mutations disabled)' : ''}
                  </span>
                  <button
                    type="button"
                    className="ocr-btn"
                    onClick={async () => {
                      const ok = await logoutSession();
                      if (ok) {
                        window.location.reload();
                      } else {
                        setAuthErr('Sign out failed — please try again.');
                      }
                    }}
                  >
                    Sign out
                  </button>
                </>
              ) : (
                <form
                  onSubmit={async (e) => {
                    e.preventDefault();
                    setAuthBusy(true);
                    setAuthErr('');
                    try {
                      await loginWithToken(authTokenInput);
                      window.location.reload();
                    } catch (err) {
                      setAuthErr(err instanceof Error ? err.message : 'Sign-in failed');
                    } finally {
                      setAuthBusy(false);
                    }
                  }}
                  style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 8, width: '100%' }}
                >
                  <span style={{ color: '#fcd34d' }}>Sign in with your API token to run reviews and view history:</span>
                  <label htmlFor="vp-auth-token" style={{ color: '#fcd34d' }}>API token</label>
                  <input
                    id="vp-auth-token"
                    type="password"
                    className="vp-input"
                    style={{ flex: '1 1 200px', maxWidth: 280, height: 32 }}
                    value={authTokenInput}
                    onChange={(e) => setAuthTokenInput(e.target.value)}
                    placeholder="Enter API token"
                    autoComplete="current-password"
                    aria-invalid={Boolean(authErr)}
                    aria-describedby={authErr ? 'vp-auth-err' : undefined}
                  />
                  <button type="submit" className="vp-btn-emerald" style={{ height: 32 }} disabled={authBusy || !authTokenInput.trim()}>
                    {authBusy ? 'Signing in…' : 'Sign in'}
                  </button>
                  {authErr && <span id="vp-auth-err" role="alert" style={{ color: '#fca5a5' }}>{authErr}</span>}
                </form>
              )}
            </div>
          )}

          {toastMsg && <div className="vp-alert ok" role="status">{toastMsg}</div>}
          {errorMsg && <div className="vp-alert err" role="alert">{errorMsg}</div>}
          {loading && <div style={{ padding: '48px 0', textAlign: 'center', color: '#8b949e' }}>Loading…</div>}

          {/* HOME: Quick Bar / Composer + Graphite-style PR Inbox */}
          {!loading && !repoId && section === 'home' && (
            <>
              {recentRuns.length === 0 || showFullComposer ? (
                <>
                  {recentRuns.length > 0 && (
                    <div style={{ display: 'flex', justifyContent: 'flex-end', marginBottom: 8 }}>
                      <button type="button" className="ocr-btn" onClick={() => setShowFullComposer(false)}>
                        Collapse options
                      </button>
                    </div>
                  )}
                  {renderComposer()}
                </>
              ) : (
                <div className="vp-quick-bar">
                  <div className="studio-quick-label"><StudioIcon name="plus" /> New review</div>
                  <div className="vp-seg-tabs" style={{ padding: 2 }}>
                    <button type="button" className={`vp-seg-tab ${sourceTab === 'github' ? 'is-active' : ''}`} style={{ padding: '5px 10px', fontSize: 12 }} onClick={() => setSourceTab('github')}>
                      GitHub
                    </button>
                    <button type="button" className={`vp-seg-tab ${sourceTab === 'local' ? 'is-active' : ''}`} style={{ padding: '5px 10px', fontSize: 12 }} onClick={() => setSourceTab('local')}>
                      Local
                    </button>
                  </div>
                  <input
                    ref={composerInputRef}
                    className="vp-input"
                    aria-label={sourceTab === 'github' ? 'GitHub PR or repository URL' : 'Local repository folder path'}
                    style={{ flex: '1 1 260px', height: 36 }}
                    value={sourceTab === 'github' ? repoInput : localRepoInput}
                    onChange={(e) => (sourceTab === 'github' ? setRepoInput(e.target.value) : setLocalRepoInput(e.target.value))}
                    placeholder={sourceTab === 'github' ? 'Paste GitHub PR or repo URL…' : 'Local repo folder path…'}
                  />
                  {runningReview ? (
                    <button type="button" className="ocr-btn" style={{ height: 36 }} onClick={handleCancelReview}>
                      Cancel
                    </button>
                  ) : (
                    <button type="button" className="vp-btn-emerald" disabled={quickDemoBusy} onClick={handleStartReview}>
                      Start Review
                    </button>
                  )}
                  <button type="button" className="ocr-btn" style={{ height: 36 }} onClick={() => setShowFullComposer(true)}>
                    More options
                  </button>
                  {launcherErr && <span style={{ color: '#fca5a5', flex: '1 1 100%' }} role="alert">{launcherErr}</span>}
                </div>
              )}

              <div className="vp-section-head vp-inbox-head">
                <div>
                  <h1 style={{ fontSize: 19 }}>Review Inbox</h1>
                  <input className="vp-input inbox-search" type="search" aria-label="Search review inbox" placeholder="Search reviews…" value={reviewSearch} onChange={event => setReviewSearch(event.target.value)} />
                </div>
                <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap' }}>
                  <div className="vp-seg-tabs" style={{ padding: 2 }}>
                    <button type="button" aria-pressed={inboxFilter === 'all'} className={`vp-seg-tab ${inboxFilter === 'all' ? 'is-active' : ''}`} style={{ padding: '4px 10px', fontSize: 12 }} onClick={() => setInboxFilter('all')}>
                      All ({matchingReviews.length})
                    </button>
                    <button type="button" aria-pressed={inboxFilter === 'needs_review'} className={`vp-seg-tab ${inboxFilter === 'needs_review' ? 'is-active' : ''}`} style={{ padding: '4px 10px', fontSize: 12 }} onClick={() => setInboxFilter('needs_review')}>
                      Needs Review ({matchingReviews.filter(needsReview).length})
                    </button>
                    <button type="button" aria-pressed={inboxFilter === 'clean'} className={`vp-seg-tab ${inboxFilter === 'clean' ? 'is-active' : ''}`} style={{ padding: '4px 10px', fontSize: 12 }} onClick={() => setInboxFilter('clean')}>
                      Clean ({matchingReviews.filter((r) => !needsReview(r)).length})
                    </button>
                  </div>
                  {repos.length > 0 && (
                    <button type="button" className="ocr-btn" onClick={() => openSection('repos')}>
                      Repositories
                    </button>
                  )}
                </div>
              </div>

              <div className="ocr-table-scroll">
                <table className="ocr-table vp-inbox-table">
                  <thead>
                    <tr>
                      <th>Repository &amp; Target</th>
                      <th>Status</th>
                      <th>Findings</th>
                      <th>Model</th>
                      <th>When</th>
                      <th></th>
                    </tr>
                  </thead>
                  <tbody>
                    {filteredInboxRuns.length === 0 ? (
                      <tr>
                        <td colSpan={6} style={{ textAlign: 'center', padding: 28, color: '#8b949e' }}>
                          {recentRuns.length === 0
                            ? <>Your first review will appear here. Run the live demo or start a review above.</>
                            : 'No reviews match these filters.'}
                        </td>
                      </tr>
                    ) : (
                      filteredInboxRuns.map((s) => {
                        const m = s.metrics || {};
                        const ver = Number(m.verified_count || 0);
                        const caught = Math.max(0, Number(m.total_candidates || 0) - ver);
                        return (
                          <tr key={s.run_id}>
                            <td>
                              <Link className="row-link" to={`/studio/r/${encodeURIComponent(s.repo_id)}/${encodeURIComponent(s.run_id)}`}>
                                {s.repo_name}
                              </Link>
                              <div style={{ marginTop: 3 }}>
                                <span className="ocr-mono" style={{ fontSize: 11 }}>{s.target_label}</span>
                              </div>
                            </td>
                            <td data-label="Status">
                              <span className={`vp-risk-badge ${needsReview(s) ? 'medium' : 'clean'}`}>
                                {m.unavailable_eval_count ? 'Evaluation unavailable' : ver > 0 ? 'Needs Review' : 'Clean'}
                              </span>
                            </td>
                            <td data-label="Findings">
                              <span className="ocr-badge verified">{ver} verified</span>{' '}
                              {caught > 0 && <span className="ocr-badge quarantined">{caught} filtered</span>}
                            </td>
                            <td data-label="Model"><span style={{ fontSize: 12 }}>{s.model}</span></td>
                            <td data-label="When">{fmtDate(s.created_at)}</td>
                            <td>
                              <Link className="check-link" to={`/studio/r/${encodeURIComponent(s.repo_id)}/${encodeURIComponent(s.run_id)}`}>
                                Review <StudioIcon name="arrow" />
                              </Link>
                            </td>
                          </tr>
                        );
                      })
                    )}
                  </tbody>
                </table>
              </div>
              <SampleReview running={quickDemoBusy} disabled={runningReview} hasKey={health?.has_llm_key} onRun={handleRunQuickDemo} />
            </>
          )}

          {/* REPOSITORIES LIST */}
          {!loading && !repoId && section === 'repos' && (
            <>
              <div className="vp-section-head">
                <div>
                  <h1>Repositories</h1>
                  <p className="vp-section-sub">All repositories reviewed in this workspace.</p>
                </div>
                <div className="ocr-search-field">
                  <input
                    type="search"
                    aria-label="Filter repositories" placeholder="Filter repositories…"
                    value={repoSearch}
                    onChange={(e) => setRepoSearch(e.target.value)}
                  />
                  <img src={searchIcon} alt="" className="ocr-search-icon" />
                </div>
              </div>
              <div className="ocr-table-scroll">
                <table className="ocr-table vp-repos-table">
                  <thead>
                    <tr>
                      <th>Repository</th>
                      <th>Sessions</th>
                      <th>Findings</th>
                      <th>Last Review</th>
                      <th></th>
                    </tr>
                  </thead>
                  <tbody>
                    {filteredRepos.length === 0 ? (
                      <tr>
                        <td colSpan={5} style={{ textAlign: 'center', padding: 28, color: '#8b949e' }}>
                          {repoSearch ? <>No repositories match your search. <button type="button" className="check-link" onClick={() => setRepoSearch('')}>Clear search</button></> : 'No repositories yet.'}
                        </td>
                      </tr>
                    ) : (
                      filteredRepos.map((r) => (
                        <tr key={r.repo_id}>
                          <td>
                            <Link className="row-link" to={`/studio/r/${encodeURIComponent(r.repo_id)}`}>{r.repo_name}</Link>
                            <div style={{ fontSize: 11.5, color: '#6e7681', fontFamily: 'ui-monospace, Menlo, monospace', marginTop: 2 }}>
                              {r.repo_path}
                            </div>
                          </td>
                          <td data-label="Sessions">{r.session_count}</td>
                          <td data-label="Findings">
                            <span className="ocr-badge verified">{r.verified_total} verified</span>{' '}
                            {r.quarantined_total > 0 && <span className="ocr-badge quarantined">{r.quarantined_total} filtered</span>}
                          </td>
                          <td data-label="Last review">{fmtDate(r.last_modified)}</td>
                          <td>
                            <Link className="check-link" to={`/studio/r/${encodeURIComponent(r.repo_id)}/${encodeURIComponent(r.latest_run_id)}`}>
                              Open latest <StudioIcon name="arrow" />
                            </Link>
                          </td>
                        </tr>
                      ))
                    )}
                  </tbody>
                </table>
              </div>
            </>
          )}

          {/* RULES & MEMORY */}
          {!loading && !repoId && section === 'rules' && (
            <>
              <div className="vp-section-head">
                <div>
                  <h1>Rules &amp; Memory</h1>
                  <p className="vp-section-sub">
                    {rulesData?.is_repo_custom ? 'Custom repository rules from .veripr/' : 'Built-in review rule presets'} and decisions remembered from past reviews.
                  </p>
                </div>
                <span className="ocr-mono">veripr init --repo .</span>
              </div>

              {rulesData && (
                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(280px, 1fr))', gap: 16, marginBottom: 16 }}>
                  <div className="vp-card" style={{ marginBottom: 0 }}>
                    <div className="vp-field-label">Path Routing ({rulesData.path_rule_map.length})</div>
                    {rulesData.path_rule_map.map((m, idx) => (
                      <div key={idx} style={{ display: 'flex', justifyContent: 'space-between', padding: '6px 0', borderTop: idx ? '1px solid #21262d' : 'none', fontSize: 12.5 }}>
                        <code style={{ color: '#c9d1d9' }}>{m.pattern}</code>
                        <span className="ocr-badge verified">{m.rule}</span>
                      </div>
                    ))}
                    <div className="vp-field-hint" style={{ marginTop: 10 }}>
                      Auto-escalates to <code>security_api.md</code> when diffs mention: {rulesData.content_sniffer_triggers.join(', ')}
                    </div>
                  </div>
                  <div className="vp-card" style={{ marginBottom: 0 }}>
                    <div className="vp-field-label">Rule Files ({rulesData.rules.length})</div>
                    {rulesData.rules.map((rd) => (
                      <details key={rd.name} className="vp-proof-accordion" style={{ marginTop: 8 }}>
                        <summary>
                          <code>{rd.name}</code>
                          <span style={{ fontSize: 11.5 }}>{rd.line_count} lines</span>
                        </summary>
                        <div className="vp-proof-body">
                          <pre style={{ margin: 0, whiteSpace: 'pre-wrap', fontSize: 11.5, maxHeight: 200, overflowY: 'auto' }}>{rd.content}</pre>
                        </div>
                      </details>
                    ))}
                  </div>
                </div>
              )}

              <div className="vp-card">
                <div className="vp-field-label">Remembered Reviewer Decisions ({feedbackItems.length})</div>
                {feedbackItems.length === 0 ? (
                  <p className="vp-field-hint" style={{ margin: 0 }}>
                    Approve or dismiss any finding during a review and VeriPR will remember it here.
                  </p>
                ) : (
                  feedbackItems.slice(0, 12).map((fb) => (
                    <div key={fb.id} style={{ display: 'flex', justifyContent: 'space-between', flexWrap: 'wrap', gap: 8, padding: '8px 0', borderTop: '1px solid #21262d', fontSize: 12.5 }}>
                      <span>
                        <span className={`ocr-badge ${fb.decision === 'rejected' ? 'quarantined' : 'verified'}`}>{fb.decision}</span>{' '}
                        <strong style={{ color: '#f0f6fc' }}>{fb.title}</strong>{' '}
                        <span style={{ color: '#8b949e' }}>({fb.repo_name})</span>
                      </span>
                      <span style={{ color: '#8b949e' }}>{fb.reason || '—'}</span>
                    </div>
                  ))
                )}
              </div>
            </>
          )}

          {/* TRAJECTORY LAB */}
          {!loading && !repoId && section === 'trajectory' && (
            <>
              <div className="vp-section-head">
                <div>
                  <h1>Trajectory Lab</h1>
                  <p className="vp-section-sub">Inspect past agent runs, query history in SQL, and fork counterfactual branches.</p>
                </div>
              </div>
              <TrajectoryExplorer
                defaultModel={health?.model}
                fallbackModel={health?.fallback_model}
                onBranchCreated={loadRouteData}
                onOpenRun={openRunById}
              />
            </>
          )}

          {/* REPO SESSIONS VIEW */}
          {!loading && inRepoView && (
            <section>
              <div className="vp-pr-header">
                <div className="vp-pr-title-row">
                  <Link className="ocr-back-link" to="/studio" aria-label="Back to home"><BackChevron /></Link>
                  <div>
                    <h1>{currentRepo?.repo_name || 'Sessions'}</h1>
                    <div className="vp-field-hint" style={{ margin: 0 }}>{currentRepo?.repo_path}</div>
                  </div>
                </div>
                <button type="button" className="vp-btn-emerald" onClick={goToNewReview}>
                  + New Review
                </button>
              </div>
              <div className="ocr-table-scroll">
                <table className="ocr-table">
                  <thead>
                    <tr>
                      <th>Target</th>
                      <th>Mode</th>
                      <th>Findings</th>
                      <th>Model</th>
                      <th>Duration</th>
                      <th>Date</th>
                      <th></th>
                    </tr>
                  </thead>
                  <tbody>
                    {sessions.map((s) => {
                      const m = s.metrics || {};
                      const ver = Number(m.verified_count || 0);
                      const caught = Math.max(0, Number(m.total_candidates || 0) - ver);
                      return (
                        <tr key={s.run_id}>
                          <td>
                            <Link className="row-link" to={`/studio/r/${encodeURIComponent(repoId!)}/${encodeURIComponent(s.run_id)}`}>
                              <span className="ocr-mono">{s.target_label}</span>
                            </Link>
                            {s.branch_name && s.branch_name !== 'main' && (
                              <span className="ocr-badge warn" style={{ marginLeft: 6 }}>{s.branch_name}</span>
                            )}
                          </td>
                          <td>{s.mode}</td>
                          <td>
                            <span className="ocr-badge verified">{ver} verified</span>{' '}
                            {caught > 0 && <span className="ocr-badge quarantined">{caught} filtered</span>}
                          </td>
                          <td>{s.model}</td>
                          <td>{fmtDuration(m.duration_ms)}</td>
                          <td>{fmtDate(s.created_at)}</td>
                          <td>
                            {s.previous_run_id ? (
                              <Link className="check-link" to={`/studio/r/${encodeURIComponent(repoId!)}/compare?before=${encodeURIComponent(s.previous_run_id)}&after=${encodeURIComponent(s.run_id)}`}>
                                Compare
                              </Link>
                            ) : '—'}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            </section>
          )}

          {/* REVIEW SESSION DETAIL (Stitch Triage Queue Focus + Walkthrough + File Diff) */}
          {!loading && inSessionView && run && (() => {
            const verifiedCount = run.metrics.verified_count ?? 0;
            const filteredCount = Math.max(0, (run.metrics.total_candidates ?? 0) - verifiedCount);
            const verifiedItems = run.findings.filter((f) => f.status === 'verified');
            const resolvedCount = verifiedItems.filter((f) => f.human_decision !== 'pending').length;
            const resolvedPct = verifiedItems.length > 0 ? Math.round((resolvedCount / verifiedItems.length) * 100) : 100;
            const diffLinesTotal = run.diff_files.reduce((acc, df) => acc + (df.raw_diff ? df.raw_diff.split('\n').length : 0), 0);
            const risk = computeMergeRisk(run.findings);
            const effort = computeReviewEffort(run.diff_files.length || run.metrics.files_changed || 0, verifiedCount, diffLinesTotal);
            const activeFileEntry = selectedFile !== '__all__'
              ? fileTreeEntries.find((x) => x.path === selectedFile) || null
              : null;

            const focused = activeTriageFinding;
            const focusedFileDiff = focused
              ? fileTreeEntries.find((x) => x.path === (focused.anchor?.resolved_path || focused.path))?.rawDiff || ''
              : '';

            return (
              <section className={sessionTab === 'findings' && workbenchMode === 'triage' ? 'vp-session-triage' : undefined}>
                <div className="vp-triage-topbar">
                  <div className="vp-triage-topbar-left">
                    <Link className="ocr-back-link" to={`/studio/r/${encodeURIComponent(repoId!)}`} aria-label="Back to sessions"><BackChevron /></Link>
                    <h1 className="vp-triage-topbar-title">
                      {currentRepo?.repo_name || 'Review'}
                      <span title={run.target_label}>{run.target_label}</span>
                    </h1>
                    {run.branch_name && run.branch_name !== 'main' && !run.target_label?.includes(run.branch_name) && (
                      <code className="review-branch">{run.branch_name}</code>
                    )}
                  </div>
                  <div className="vp-triage-topbar-actions">
                    {sessionTab === 'findings' && (
                    <button
                      type="button"
                      className="ocr-btn"
                      style={{ height: 30, fontSize: 12 }}
                      onClick={() => setWorkbenchMode((m) => (m === 'triage' ? 'files' : 'triage'))}
                    >
                      {workbenchMode === 'triage' ? 'File diff' : 'Triage queue'}
                    </button>
                    )}
                    <details className="vp-more-menu">
                      <summary>More</summary>
                      <div className="vp-more-menu-panel">
                        <button type="button" onClick={(e) => { e.currentTarget.closest('details')?.removeAttribute('open'); setShowWalkthrough((v) => !v); }}>
                          {showWalkthrough ? 'Hide walkthrough' : 'Walkthrough'}
                        </button>
                        <button type="button" onClick={(e) => { e.currentTarget.closest('details')?.removeAttribute('open'); void downloadRunExport(run.run_id, 'html'); }}>Export HTML</button>
                        <button type="button" onClick={(e) => { e.currentTarget.closest('details')?.removeAttribute('open'); void downloadRunExport(run.run_id, 'sarif'); }}>Export SARIF</button>
                        <button type="button" onClick={(e) => { e.currentTarget.closest('details')?.removeAttribute('open'); handlePostGithub(); }}>Post to GitHub</button>
                      </div>
                    </details>
                  </div>
                </div>

                {/* Collapsible CodeRabbit-Style PR Walkthrough Card */}
                {showWalkthrough && (
                  <div className="vp-walkthrough" style={{ marginTop: 12 }}>
                    <div className="vp-walkthrough-body" style={{ borderTop: 'none' }}>
                      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: 10 }}>
                        <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
                          <strong style={{ fontSize: 14, color: '#f0f6fc' }}>PR Walkthrough</strong>
                          <span className={`vp-risk-badge ${risk.level}`}>{risk.label}</span>
                          <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: 12, color: '#9da7b3' }}>
                            Effort {effort}/5
                            <span className="vp-effort-dots" aria-hidden="true">
                              {[1, 2, 3, 4, 5].map((n) => (
                                <span key={n} className={`vp-effort-dot ${n <= effort ? 'on' : ''}`} />
                              ))}
                            </span>
                          </span>
                        </div>
                        <span style={{ fontSize: 12, color: '#8b949e' }}>
                          Run <code>{trunc(run.run_id, 12)}</code> · {run.metrics.files_changed ?? 0} file(s) · {fmtDuration(run.metrics.duration_ms)}
                        </span>
                      </div>
                      {run.summary_markdown && (
                        <div style={{ fontSize: 13.5, lineHeight: 1.55, color: '#c9d1d9', whiteSpace: 'pre-wrap' }}>
                          {run.summary_markdown.slice(0, 420)}{run.summary_markdown.length > 420 ? '…' : ''}
                        </div>
                      )}
                      <div className="vp-walkthrough-grid">
                        <div className="vp-wt-stat">
                          <div className="vp-wt-label">Review Resolution</div>
                          <div className="vp-wt-val">{resolvedCount} / {verifiedItems.length || 0} decided ({resolvedPct}%)</div>
                          <div className="vp-progress-track"><div className="vp-progress-fill" style={{ width: `${resolvedPct}%` }} /></div>
                        </div>
                        <div className="vp-wt-stat">
                          <div className="vp-wt-label">Noise Filtered</div>
                          <div className="vp-wt-val" style={{ color: '#4ade80' }}>{filteredCount} false alarm{filteredCount === 1 ? '' : 's'} blocked</div>
                        </div>
                        <div className="vp-wt-stat">
                          <div className="vp-wt-label">Model &amp; Eval</div>
                          <div className="vp-wt-val"><code>{trunc(run.model, 22)}</code></div>
                        </div>
                      </div>
                    </div>
                  </div>
                )}

                {run.warnings.length > 0 && (
                  <details className="review-warnings">
                    <summary>{run.warnings.length === 1 && run.warnings[0].startsWith('summary_citation_warning')
                      ? 'A summary citation could not be verified'
                      : `${run.warnings.length} review warning${run.warnings.length === 1 ? '' : 's'}`}</summary>
                    <ul>{run.warnings.map((warning, index) => <li key={index}>{warning}</li>)}</ul>
                  </details>
                )}

                <div className="ocr-tabs" style={{ marginTop: 10, marginBottom: 0 }}>
                  <button type="button" className="ocr-tab" aria-current={sessionTab === 'findings' ? 'page' : undefined} onClick={() => setSearchParams({})}>
                    Triage ({verifiedCount})
                  </button>
                  <button type="button" className="ocr-tab" aria-current={sessionTab === 'files' ? 'page' : undefined} onClick={() => setSearchParams({ tab: 'files' })}>
                    Changed files ({run.diff_files.length})
                  </button>
                  <button type="button" className="ocr-tab" aria-current={sessionTab === 'verification' ? 'page' : undefined} onClick={() => setSearchParams({ tab: 'verification' })}>
                    Verification &amp; traces
                  </button>
                  <button type="button" className="ocr-tab" aria-current={sessionTab === 'trajectory' ? 'page' : undefined} onClick={() => setSearchParams({ tab: 'trajectory' })}>
                    Branch &amp; replay
                  </button>
                </div>

                {sessionTab === 'findings' && workbenchMode === 'triage' && (
                  <div className={`vp-triage-shell ${focusMode ? 'is-focus' : ''}`}>
                    {/* MIDDLE COLUMN: Stitch Finding Triage Queue */}
                    {!focusMode && (
                      <section className="vp-triage-queue" aria-label="Finding triage queue">
                        <div className="vp-triage-queue-head">
                          <span>Verified findings ({triageVerifiedFindings.length})</span>
                          <span style={{ fontFamily: 'ui-monospace, Menlo, monospace', textTransform: 'none', fontWeight: 400 }}>J / K</span>
                        </div>

                        {triageVerifiedFindings.length === 0 ? (
                          <div className="vp-quarantine-summary-btn" style={{ cursor: 'default' }}>
                            No verified findings in this review.
                          </div>
                        ) : (
                          triageVerifiedFindings.map((f) => {
                            const check = humanCheckLabel(f.eval_verdict);
                            const sLine = f.anchor?.start_line || 0;
                            const eLine = f.anchor?.end_line || sLine;
                            const lineRange = sLine ? `:L${sLine}${eLine > sLine ? `-L${eLine}` : ''}` : '';
                            const selected = focused?.id === f.id;
                            return (
                              <button
                                key={f.id}
                                type="button"
                                aria-pressed={selected}
                                className={`vp-triage-item ${selected ? 'is-selected' : ''}`}
                                onClick={() => setSelectedFindingId(f.id)}
                              >
                                <div className="vp-triage-item-top">
                                  <div className="vp-triage-item-title">{f.title}</div>
                                  <span className={`vp-sev-pill ${f.severity}`}>{f.severity}</span>
                                </div>
                                <div className="vp-triage-item-meta">
                                  {(f.anchor?.resolved_path || f.path)}{lineRange}
                                </div>
                                <div className="vp-triage-item-foot">
                                  <span className={`vp-check-mono ${check.tone}`}>{check.text}</span>
                                  {f.human_decision !== 'pending' && <span>{f.human_decision}</span>}
                                </div>
                              </button>
                            );
                          })
                        )}

                        {triageQuarantinedFindings.length > 0 && (
                          <>
                            <div className="vp-quarantine-divider">
                              <span>Quarantined ({triageQuarantinedFindings.length} Blocked)</span>
                              <button
                                type="button"
                                onClick={() => setShowQuarantinedQueue((v) => !v)}
                                style={{ background: 'none', border: 'none', color: '#8b949e', fontSize: 11, cursor: 'pointer', padding: 0 }}
                              >
                                {showQuarantinedQueue ? 'Collapse' : 'Inspect'}
                              </button>
                            </div>
                            {!showQuarantinedQueue ? (
                              <button
                                type="button"
                                className="vp-quarantine-summary-btn"
                                onClick={() => {
                                  setShowQuarantinedQueue(true);
                                  if (triageQuarantinedFindings[0]) setSelectedFindingId(triageQuarantinedFindings[0].id);
                                }}
                              >
                                {triageQuarantinedFindings.length} hallucinated candidate{triageQuarantinedFindings.length === 1 ? '' : 's'} blocked (missing citation / quote mismatch / eval guardrail)
                              </button>
                            ) : (
                              triageQuarantinedFindings.map((f) => {
                                const selected = focused?.id === f.id;
                                return (
                                  <button
                                    key={f.id}
                                    type="button"
                                    aria-pressed={selected}
                                className={`vp-triage-item is-quarantined ${selected ? 'is-selected' : ''}`}
                                    onClick={() => setSelectedFindingId(f.id)}
                                  >
                                    <div className="vp-triage-item-top">
                                      <div className="vp-triage-item-title">{f.title}</div>
                                      <span className={`vp-sev-pill ${f.severity}`}>{f.severity}</span>
                                    </div>
                                    <div className="vp-triage-item-meta">{f.path}</div>
                                    <div className="vp-triage-item-foot">
                                      <span className="vp-check-mono quarantined">{friendlyBlockLabel(f.status)}</span>
                                    </div>
                                  </button>
                                );
                              })
                            )}
                          </>
                        )}
                      </section>
                    )}

                    {/* RIGHT COLUMN: Stitch Focused Finding Detail + Sticky Fail-Closed Gate Bar */}
                    <section className="vp-triage-detail" aria-label="Focused finding detail">
                      {!focused ? (
                        <div className="vp-triage-detail-scroll">
                          <div style={{ margin: 'auto', textAlign: 'center', color: '#8b949e', maxWidth: 420 }}>
                            <h3 style={{ color: '#f0f6fc', margin: '0 0 8px' }}>No verified findings</h3>
                            <p style={{ margin: 0, fontSize: 13.5 }}>
                              No grounded issues were flagged across {run.metrics.files_changed ?? 0} changed file(s).
                              {triageQuarantinedFindings.length > 0 && ` ${triageQuarantinedFindings.length} ungrounded candidate(s) were automatically blocked.`}
                            </p>
                          </div>
                        </div>
                      ) : (() => {
                        const isVerified = focused.status === 'verified';
                        const check = humanCheckLabel(focused.eval_verdict);
                        const sLine = focused.anchor?.start_line || 0;
                        const eLine = focused.anchor?.end_line || sLine;
                        const loc = sLine
                          ? `${focused.anchor?.resolved_path || focused.path}:L${sLine}${eLine > sLine ? `-L${eLine}` : ''}`
                          : focused.path;
                        const sb = focused.sandbox_verification;
                        const sbStatus = sb?.verification_status || (sb?.ok ? 'verified' : 'unverified');
                        const canApply = isPatchEligible(focused) && Boolean(activeApproval(focused.id));
                        const lockHint = focused.human_decision === 'applied'
                          ? 'Fix applied'
                          : focused.human_decision !== 'approved'
                            ? 'Approve finding first'
                            : sbStatus !== 'verified'
                              ? 'Verify in Docker first'
                              : canApply ? 'Ready to apply patch' : 'Confirm approval in this tab';
                        const oldLines = focused.existing_code ? focused.existing_code.split('\n') : [];
                        const newLines = focused.suggestion_code ? focused.suggestion_code.split('\n') : [];
                        const lcsRows = lineDiffMap[focused.id];

                        return (
                          <>
                            <div className="vp-triage-detail-scroll" key={focused.id}>
                            <div className="vp-triage-detail-head">
                              <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap', minWidth: 0 }}>
                                <span className={`vp-sev-pill ${focused.severity}`}>{focused.severity}</span>
                                <h2 className="vp-triage-detail-title">{focused.title}</h2>
                              </div>
                              <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                                <span className={`vp-check-pill ${check.tone}`}>{check.text}</span>
                                <button
                                  type="button"
                                  className="ocr-btn"
                                  style={{ height: 26, fontSize: 11.5 }}
                                  onClick={() => setFocusMode((v) => !v)}
                                >
                                  {focusMode ? 'Show Queue' : 'Focus'} <span className="vp-kbd">F</span>
                                </button>
                              </div>
                            </div>

                            <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'center', fontSize: 12, color: '#8b949e', fontFamily: 'ui-monospace, Menlo, monospace' }}>
                              <span style={{ color: '#c9d1d9' }}>{loc}</span>
                              <span>·</span>
                              <span>{focused.category}</span>
                              <span>·</span>
                              <span>rule: {focused.rule_matched}</span>
                              {focused.human_decision !== 'pending' && (
                                <>
                                  <span>·</span>
                                  <span className={`ocr-badge ${focused.human_decision === 'rejected' ? 'quarantined' : 'verified'}`}>
                                    {focused.human_decision}
                                  </span>
                                </>
                              )}
                            </div>

                            <p className="vp-triage-prose">
                              {(focused.content || '').split(/(`[^`\n]+`)/g).map((part, index) =>
                                index % 2 ? <code key={index}>{part.slice(1, -1)}</code> : part
                              )}
                            </p>

                            {!isVerified && focused.filter_reason && (
                              <div className="vp-alert err" style={{ margin: 0 }}>
                                <strong>{friendlyBlockLabel(focused.status)}:</strong> {focused.filter_reason}
                              </div>
                            )}

                            {(oldLines.length > 0 || newLines.length > 0 || lcsRows) && (
                              <div className="vp-stitch-diff-card">
                                <div className="vp-stitch-diff-head">
                                  <span>{focused.suggestion_code ? 'Proposed changes' : 'Source code'}</span>
                                  <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                                    {focused.citations && focused.citations.length > 0 && focused.citations.map((cid) => (
                                      <button
                                        key={cid}
                                        type="button"
                                        className="ocr-cite-btn"
                                        onClick={() => jumpToEvidence(cid)}
                                      >
                                        [[{cid}]]
                                      </button>
                                    ))}
                                    {focused.patch_diff && (
                                      <button
                                        type="button"
                                        className="ocr-btn"
                                        style={{ height: 22, fontSize: 11, padding: '0 8px' }}
                                        onClick={() => handleToggleLineDiff(focused.id)}
                                      >
                                        {lcsRows ? 'Show original' : 'Compare lines'}
                                      </button>
                                    )}
                                  </div>
                                </div>
                                <div className="vp-stitch-diff-body">
                                  {lcsRows ? (
                                    lcsRows.map((row, idx) => {
                                      const kind = row.type || row.kind || 'context';
                                      const cls = kind === 'deleted' || kind === 'del' ? 'del' : kind === 'added' || kind === 'add' ? 'add' : 'ctx';
                                      const prefix = cls === 'del' ? '- ' : cls === 'add' ? '+ ' : '  ';
                                      return <div key={idx} className={`vp-stitch-diff-row ${cls}`}>{prefix}{row.content ?? row.text ?? ''}</div>;
                                    })
                                  ) : (
                                    <>
                                      {oldLines.map((ln, idx) => (
                                        <div key={`o-${idx}`} className="vp-stitch-diff-row del">- {ln}</div>
                                      ))}
                                      {newLines.map((ln, idx) => (
                                        <div key={`n-${idx}`} className="vp-stitch-diff-row add">+ {ln}</div>
                                      ))}
                                    </>
                                  )}
                                </div>
                              </div>
                            )}

                            {(isVerified || sb) && (() => {
                              const sandboxTone = sb
                                ? sbStatus
                                : !health
                                  ? (healthFailed ? 'unavailable' : 'pending')
                                  : health.sandbox_disabled_public
                                    ? 'unavailable'
                                    : health.sandbox_docker_available
                                      ? 'pending'
                                      : 'offline';
                              const sandboxLabel = sb
                                ? sbStatus.replace(/_/g, ' ')
                                : !health
                                  ? (healthFailed ? 'Docker status unavailable' : 'checking Docker')
                                  : health.sandbox_disabled_public
                                    ? 'disabled'
                                    : health.sandbox_docker_available
                                      ? 'not verified yet'
                                      : 'Docker unavailable';
                              const sandboxCopy = sb?.summary
                                || (!health
                                  ? (healthFailed
                                    ? 'Docker status could not be checked. Apply stays locked until sandbox verification passes.'
                                    : 'Checking whether Docker is available. Apply stays locked until sandbox verification passes.')
                                  : health.sandbox_disabled_public
                                    ? 'Sandbox verification is disabled on this public deploy. Apply stays locked.'
                                    : health.sandbox_docker_available
                                      ? 'Approve this finding, then verify the patch in a network-isolated container. Apply stays locked until verification passes.'
                                      : 'Start Docker Desktop and select Verify in Docker to check this patch.');
                              return (
                              <section className={`sandbox-result is-${sandboxTone}`} aria-label="Docker sandbox verification">
                                <header>
                                  <strong>Docker sandbox</strong>
                                  <span>{sandboxLabel}</span>
                                </header>
                                <p>{sandboxCopy}</p>
                                {sb?.output && <details><summary>Execution log{sb.duration_ms ? ` · ${fmtDuration(sb.duration_ms)}` : ''}</summary><pre>{sb.output}</pre></details>}
                              </section>
                              );
                            })()}

                            {focusedFileDiff && (
                              <details className="vp-proof-accordion" open={showInlineDiff} onToggle={(e) => setShowInlineDiff((e.target as HTMLDetailsElement).open)}>
                                <summary>
                                  <span>Full File Diff ({focused.anchor?.resolved_path || focused.path})</span>
                                  <span style={{ fontSize: 11.5, color: '#6e7681' }}>{focusedFileDiff.split('\n').length} lines</span>
                                </summary>
                                <div className="vp-diff-lines" style={{ maxHeight: 260, overflowY: 'auto' }}>
                                  {focusedFileDiff.split('\n').map((ln, idx) => {
                                    const cls = ln.startsWith('+') && !ln.startsWith('+++')
                                      ? 'add'
                                      : ln.startsWith('-') && !ln.startsWith('---')
                                        ? 'del'
                                        : 'ctx';
                                    return <div key={idx} className={`vp-diff-line ${cls}`}><span>{ln}</span></div>;
                                  })}
                                </div>
                              </details>
                            )}

                            <details className="vp-proof-accordion">
                              <summary>
                                <span>Proof &amp; Verification Details</span>
                                <span style={{ fontSize: 11.5, color: '#6e7681' }}>
                                  Faithfulness {Number(focused.eval_verdict?.faithfulness_score ?? 0).toFixed(2)} · Groundedness {Number(focused.eval_verdict?.groundedness_score ?? 0).toFixed(2)}
                                </span>
                              </summary>
                              <div className="vp-proof-body">
                                <div>
                                  <strong>Verification engine:</strong> <code>{focused.eval_verdict?.engine || 'local'}</code>
                                  {focused.eval_verdict?.fallback_reason ? ` — ${focused.eval_verdict.fallback_reason}` : ''}
                                </div>
                                <div>
                                  <strong>Quote anchor:</strong>{' '}
                                  {focused.anchor?.anchored
                                    ? `Verbatim match at ${focused.anchor.resolved_path}:${focused.anchor.start_line}-${focused.anchor.end_line} (${focused.anchor.anchor_side})`
                                    : focused.anchor?.reason || 'Not anchored'}
                                </div>
                                {focused.eval_verdict?.reasons && focused.eval_verdict.reasons.length > 0 && (
                                  <div><strong>Gate checks:</strong> {focused.eval_verdict.reasons.join(' · ')}</div>
                                )}

                                {focused.patch_diff && (
                                  <pre style={{ margin: 0, padding: 10, borderRadius: 6, background: '#07090b', fontSize: 11.5, overflowX: 'auto', color: '#c9d1d9' }}>
                                    {focused.patch_diff}
                                  </pre>
                                )}
                              </div>
                            </details>
                            </div>

                            {isVerified && (
                              <div className="vp-gate-dock">
                                <div className="vp-gate-dock-left">
                                  <span className="vp-gate-status">{lockHint}</span>
                                  <button
                                    type="button"
                                    className={`vp-gate-approve ${focused.human_decision === 'approved' ? 'is-done' : ''}`}
                                    disabled={mutationBusy}
                                    onClick={() => handleHitlDecision(focused.id, 'approved')}
                                  >
                                    {focused.human_decision === 'approved' ? '✓ Approved' : 'Approve'}
                                  </button>
                                  {focused.patch_diff && (
                                    <button
                                      type="button"
                                      className="vp-gate-secondary"
                                      disabled={mutationBusy || sandboxBusyId === focused.id}
                                      onClick={() => handleVerifySandbox(focused.id)}
                                    >
                                      {sandboxBusyId === focused.id
                                        ? 'Verifying in Docker…'
                                        : sbStatus === 'verified'
                                          ? '✓ Docker Verified (Re-run)'
                                          : 'Verify in Docker'}
                                    </button>
                                  )}
                                  <button
                                    type="button"
                                    className="ocr-btn ocr-btn-danger"
                                    style={{ height: 36 }}
                                    disabled={mutationBusy}
                                    onClick={() => handleHitlDecision(focused.id, 'rejected')}
                                  >
                                    Dismiss
                                  </button>
                                </div>
                                {focused.patch_diff && (
                                  <button
                                    type="button"
                                    className={`vp-gate-apply ${canApply ? 'is-ready' : ''}`}
                                    disabled={!canApply || mutationBusy}
                                    title={lockHint}
                                    onClick={() => handleApplyPatch(focused.id)}
                                  >
                                    {!canApply && (
                                      <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden="true">
                                        <rect x="3" y="11" width="18" height="11" rx="2" />
                                        <path d="M7 11V7a5 5 0 0 1 10 0v4" />
                                      </svg>
                                    )}
                                    <span>{focused.human_decision === 'applied' ? 'Patch Applied' : 'Apply Patch'}</span>
                                  </button>
                                )}
                              </div>
                            )}
                          </>
                        );
                      })()}
                    </section>
                  </div>
                )}

                {sessionTab === 'findings' && workbenchMode === 'files' && (
                  <div className={`vp-pr-workbench ${focusMode ? 'is-focus' : ''}`} style={{ marginTop: 14 }}>
                    {/* LEFT: Graphite File Tree */}
                    {!focusMode && (
                      <aside className="vp-file-tree" aria-label="Changed Files Tree">
                        <div className="vp-tree-header">
                          <span>Files ({fileTreeEntries.length})</span>
                          <span><span className="vp-kbd">J</span> <span className="vp-kbd">K</span></span>
                        </div>
                        <button
                          type="button"
                          className={`vp-tree-item ${selectedFile === '__all__' ? 'is-active' : ''}`}
                          onClick={() => setSelectedFile('__all__')}
                        >
                          <span className="vp-tree-dot all">*</span>
                          <span className="vp-tree-name">All changed files</span>
                          <span className={`vp-tree-count ${verifiedCount > 0 ? 'issues' : 'clean'}`}>
                            {verifiedCount > 0 ? verifiedCount : '✓'}
                          </span>
                        </button>
                        {fileTreeEntries.map((entry) => {
                          const { dir, base } = splitFilePath(entry.path);
                          const letter = entry.status === 'added' ? 'A' : entry.status === 'deleted' ? 'D' : 'M';
                          const dotCls = entry.status === 'added' ? 'added' : entry.status === 'deleted' ? 'deleted' : 'modified';
                          return (
                            <button
                              key={entry.path}
                              type="button"
                              className={`vp-tree-item ${selectedFile === entry.path ? 'is-active' : ''}`}
                              onClick={() => setSelectedFile(entry.path)}
                              title={entry.path}
                            >
                              <span className={`vp-tree-dot ${dotCls}`}>{letter}</span>
                              <span className="vp-tree-name">
                                {base}
                                {dir && <span className="vp-tree-dir">{dir}</span>}
                              </span>
                              {entry.verified > 0 ? (
                                <span className="vp-tree-count issues">{entry.verified}</span>
                              ) : entry.filtered > 0 ? (
                                <span className="vp-tree-count muted">{entry.filtered}</span>
                              ) : (
                                <span className="vp-tree-count clean">✓</span>
                              )}
                            </button>
                          );
                        })}
                      </aside>
                    )}

                    {/* RIGHT: Active File Diff + Finding Cards */}
                    <div className="vp-pr-pane">
                      <div className="vp-filter-bar">
                        <div className="vp-seg-tabs">
                          <button type="button" className={`vp-seg-tab ${gateFilter === 'verified' ? 'is-active' : ''}`} onClick={() => setGateFilter('verified')}>
                            Verified ({verifiedCount})
                          </button>
                          <button type="button" className={`vp-seg-tab ${gateFilter === 'quarantined' ? 'is-active' : ''}`} onClick={() => setGateFilter('quarantined')}>
                            Filtered ({filteredCount})
                          </button>
                          <button type="button" className={`vp-seg-tab ${gateFilter === 'all' ? 'is-active' : ''}`} onClick={() => setGateFilter('all')}>
                            All ({run.findings.length})
                          </button>
                        </div>
                        <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center' }}>
                          <select className="vp-filter-select" value={sevFilter} onChange={(e) => setSevFilter(e.target.value)}>
                            <option value="all">All severities</option>
                            <option value="critical">Critical</option>
                            <option value="high">High</option>
                            <option value="medium">Medium</option>
                            <option value="low">Low</option>
                          </select>
                          <select className="vp-filter-select" value={catFilter} onChange={(e) => setCatFilter(e.target.value)}>
                            <option value="all">All categories</option>
                            {Array.from(new Set(run.findings.map((f) => f.category))).map((c) => (
                              <option key={c} value={c}>{c}</option>
                            ))}
                          </select>
                          {activeFileEntry && activeFileEntry.rawDiff && (
                            <button type="button" className="ocr-btn" style={{ height: 32, fontSize: 12 }} onClick={() => setShowInlineDiff((v) => !v)}>
                              {showInlineDiff ? 'Hide diff' : 'Show diff'}
                            </button>
                          )}
                          <button type="button" className="ocr-btn" style={{ height: 32, fontSize: 12 }} onClick={() => setFocusMode((v) => !v)}>
                            {focusMode ? 'Show files' : 'Focus'} <span className="vp-kbd">F</span>
                          </button>
                        </div>
                      </div>

                      {activeFileEntry && showInlineDiff && activeFileEntry.rawDiff && (
                        <div className="vp-diff-block" style={{ marginBottom: 14 }}>
                          <div className="vp-diff-head">
                            <span style={{ color: '#f0f6fc', fontWeight: 600 }}>{activeFileEntry.path}</span>
                            <span>{activeFileEntry.status}</span>
                          </div>
                          <div className="vp-diff-lines" style={{ maxHeight: 280, overflowY: 'auto' }}>
                            {activeFileEntry.rawDiff.split('\n').map((ln, idx) => {
                              const cls = ln.startsWith('+') && !ln.startsWith('+++')
                                ? 'add'
                                : ln.startsWith('-') && !ln.startsWith('---')
                                  ? 'del'
                                  : 'ctx';
                              return <div key={idx} className={`vp-diff-line ${cls}`}><span>{ln}</span></div>;
                            })}
                          </div>
                        </div>
                      )}

                      {groupedByFile.length === 0 ? (
                        <div className="vp-card" style={{ textAlign: 'center', padding: 32, color: '#8b949e' }}>
                          {activeFileEntry
                            ? `No ${gateFilter === 'verified' ? 'verified' : gateFilter === 'quarantined' ? 'filtered' : ''} findings in ${activeFileEntry.path}.`
                            : 'No findings match this filter.'}
                          {gateFilter === 'verified' && filteredCount > 0 && !activeFileEntry && (
                            <div style={{ marginTop: 10 }}>
                              <button type="button" className="ocr-btn" onClick={() => setGateFilter('quarantined')}>
                                Inspect {filteredCount} filtered-out candidate(s)
                              </button>
                            </div>
                          )}
                        </div>
                      ) : (
                        groupedByFile.map(([path, items]) => (
                          <details key={path} open className="ocr-file-group" style={{ marginBottom: 14 }}>
                            <summary>
                              <span>{path}</span>
                              <span className="ocr-badge">{items.length} comment{items.length === 1 ? '' : 's'}</span>
                            </summary>
                            <div className="ocr-file-group-body">
                              {items.map((f) => renderFindingCard(f, true))}
                            </div>
                          </details>
                        ))
                      )}
                    </div>
                  </div>
                )}

                {sessionTab === 'files' && (
                  <div>
                    {run.diff_files.map((df, i) => {
                      const p = df.new_path && df.new_path !== '/dev/null' ? df.new_path : df.old_path;
                      return (
                        <details key={i} open={i < 3} className="vp-diff-block" style={{ marginBottom: 12 }}>
                          <summary className="vp-diff-head" style={{ cursor: 'pointer', listStyle: 'none' }}>
                            <span style={{ color: '#f0f6fc', fontWeight: 600 }}>{p}</span>
                            <span>{df.status} · {df.hunks.length} hunk{df.hunks.length === 1 ? '' : 's'}</span>
                          </summary>
                          <div className="vp-diff-lines">
                            {df.raw_diff.split('\n').map((ln, idx) => {
                              const cls = ln.startsWith('+') && !ln.startsWith('+++')
                                ? 'add'
                                : ln.startsWith('-') && !ln.startsWith('---')
                                  ? 'del'
                                  : 'ctx';
                              return (
                                <div key={idx} className={`vp-diff-line ${cls}`}>
                                  <span>{ln}</span>
                                </div>
                              );
                            })}
                          </div>
                        </details>
                      );
                    })}
                  </div>
                )}

                {sessionTab === 'verification' && (
                  <>
                    <div className="ocr-summary-block">
                      <h3>Anti-Hallucination Metrics &amp; Eval Usage</h3>
                      <div className="ocr-stat-grid">
                        <div><div className="ocr-stat-label">Verified</div><div className="ocr-stat-value accent">{verifiedCount}</div></div>
                        <div><div className="ocr-stat-label">Filtered Out</div><div className="ocr-stat-value danger">{filteredCount}</div></div>
                        <div><div className="ocr-stat-label">Avg Faithfulness</div><div className="ocr-stat-value">{Number(run.metrics.avg_faithfulness || 0).toFixed(2)}</div></div>
                        <div><div className="ocr-stat-label">Avg Groundedness</div><div className="ocr-stat-value">{Number(run.metrics.avg_groundedness || 0).toFixed(2)}</div></div>
                        <div><div className="ocr-stat-label">Total Tokens</div><div className="ocr-stat-value">{Number(run.metrics.total_tokens || 0).toLocaleString()}</div></div>
                        <div><div className="ocr-stat-label">LLM Calls</div><div className="ocr-stat-value">{Number(run.metrics.llm_calls || 0)}</div></div>
                        <div title={`${Number(run.metrics.cached_prompt_tokens || 0).toLocaleString()} cached / ${Number(run.metrics.prompt_tokens || 0).toLocaleString()} prompt tokens`}>
                          <div className="ocr-stat-label">KV Cache Hit</div>
                          <div className="ocr-stat-value">{Math.round(Number(run.metrics.prompt_cache_hit_ratio || 0) * 100)}%</div>
                        </div>
                        <div>
                          <div className="ocr-stat-label">Prefix Breaks</div>
                          <div className={`ocr-stat-value ${Number(run.metrics.cache_prefix_breaks || 0) > 0 ? 'danger' : 'accent'}`}>
                            {Number(run.metrics.cache_prefix_breaks || 0)}
                          </div>
                        </div>
                      </div>
                    </div>

                    <div className="vp-card">
                      <div className="vp-field-label">Executive Summary (Citations Valid: {run.summary_citations_valid ? 'Yes' : 'Flagged'})</div>
                      <pre style={{ margin: 0, whiteSpace: 'pre-wrap', fontSize: 13, color: '#c9d1d9', lineHeight: 1.55 }}>
                        {run.summary_markdown || 'No summary recorded.'}
                      </pre>
                    </div>

                    <div className="vp-card">
                      <div className="vp-field-label">Observation Ledger ({run.observations.length} verbatim evidence excerpts)</div>
                      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, marginBottom: 12 }}>
                        {run.observations.map((o) => (
                          <button
                            key={o.obs_id}
                            type="button"
                            className={`ocr-filter-chip ${selectedObs?.obs_id === o.obs_id ? 'is-active' : ''}`}
                            onClick={() => setSelectedObsId(o.obs_id)}
                          >
                            {o.obs_id} · {o.tool_name}
                          </button>
                        ))}
                      </div>
                      {selectedObs ? (
                        <div style={{ padding: 12, borderRadius: 8, border: '1px solid #262c36', background: '#07090b' }}>
                          <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 6 }}>
                            <strong>[[{selectedObs.obs_id}]] · {selectedObs.tool_name}</strong>
                            <span className={`ocr-badge ${selectedObs.ok ? 'verified' : 'quarantined'}`}>{selectedObs.ok ? 'OK' : 'Error'}</span>
                          </div>
                          <div className="vp-field-hint" style={{ marginTop: 0, marginBottom: 8 }}>{selectedObs.target} — {selectedObs.summary}</div>
                          <pre style={{ margin: 0, padding: 10, borderRadius: 6, background: '#0d1117', fontSize: 12, maxHeight: 280, overflow: 'auto' }}>
                            {selectedObs.excerpt || selectedObs.summary}
                          </pre>
                        </div>
                      ) : (
                        <p className="vp-field-hint">No observations recorded.</p>
                      )}
                    </div>

                    <div className="vp-card">
                      <div className="vp-field-label">OpenTelemetry &amp; Future AGI Trace Waterfall ({run.spans.length} spans)</div>
                      <div className="ocr-table-scroll">
                        <table className="ocr-table">
                          <thead><tr><th>Span</th><th>Duration</th><th>Status</th><th>Attributes</th></tr></thead>
                          <tbody>
                            {run.spans.map((sp) => (
                              <tr key={sp.span_id}>
                                <td style={{ color: '#f0f6fc', fontWeight: 500 }}>{sp.name}</td>
                                <td><span className="ocr-mono">{Number(sp.duration_ms || 0).toFixed(2)} ms</span></td>
                                <td><span className={`ocr-badge ${sp.status === 'OK' ? 'verified' : 'quarantined'}`}>{sp.status}</span></td>
                                <td><span className="ocr-mono" style={{ fontSize: 11 }}>{JSON.stringify(sp.attributes)}</span></td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </div>
                    </div>
                  </>
                )}

                {sessionTab === 'trajectory' && (
                  <TrajectoryExplorer
                    runId={run.run_id}
                    repoId={repoId}
                    repoPath={run.repo_path}
                    defaultModel={health?.model || run.model}
                    fallbackModel={health?.fallback_model}
                    onBranchCreated={loadRouteData}
                    onOpenRun={openRunById}
                  />
                )}
              </section>
            );
          })()}

          {/* COMPARE VIEW */}
          {!loading && isCompareRoute && compareData && (
            <section>
              <div className="vp-pr-header">
                <div className="vp-pr-title-row">
                  <Link className="ocr-back-link" to={`/studio/r/${encodeURIComponent(repoId || '')}`} aria-label="Back to sessions"><BackChevron /></Link>
                  <div>
                    <h1>Compare Sessions</h1>
                    <div className="vp-field-hint" style={{ margin: 0 }}>
                      <code>{trunc(compareData.before.run_id, 14)}</code> → <code>{trunc(compareData.after.run_id, 14)}</code>
                    </div>
                  </div>
                </div>
              </div>
              {compareData.warning && <div className="vp-alert warn">{compareData.warning}</div>}
              {compareData.buckets.map((b) => (
                <div key={b.key} className={`ocr-compare-bucket ${b.key}`}>
                  <h3 style={{ margin: '0 0 12px', fontSize: 15, color: '#f0f6fc' }}>{b.title} ({b.findings.length})</h3>
                  {b.findings.length === 0 ? (
                    <p style={{ color: '#8b949e', fontSize: 13 }}>No {b.title.toLowerCase()} findings.</p>
                  ) : (
                    b.findings.map((f) => renderFindingCard(f, false))
                  )}
                </div>
              ))}
            </section>
          )}
        </main>
      </div>

      {promptDialog && (
        <div className="vp-modal-backdrop" onClick={() => setPromptDialog(null)}>
          <form
            className="vp-modal"
            role="dialog"
            aria-modal="true"
            aria-labelledby="vp-prompt-title"
            onClick={(e) => e.stopPropagation()}
            onSubmit={(e) => {
              e.preventDefault();
              const dialog = promptDialog;
              setPromptDialog(null);
              if (dialog.kind === 'dismiss' && dialog.findingId) {
                void submitHitlDecision(dialog.findingId, 'rejected', dialog.value.trim() || 'Dismissed by reviewer');
              } else if (dialog.kind === 'github') {
                void submitGithubPost(dialog.value);
              } else if (dialog.kind === 'unlock') {
                void apiJson('/api/auth/ui-session', {
                  method: 'POST',
                  body: JSON.stringify({ unlock_code: dialog.value.trim() }),
                })
                  .then(() => {
                    notify('Interactive UI approval session unlocked.');
                    if (dialog.findingId) void requestApprovalModal(dialog.findingId);
                  })
                  .catch((err) => setErrorMsg(err instanceof Error ? err.message : 'Unlock failed'));
              }
            }}
          >
            <div className="vp-modal-head">
              <div>
                <h2 id="vp-prompt-title">
                  {promptDialog.kind === 'dismiss'
                    ? 'Dismiss finding'
                    : promptDialog.kind === 'unlock'
                      ? 'Unlock interactive approval session'
                      : 'Post to GitHub'}
                </h2>
                <p>
                  {promptDialog.kind === 'dismiss'
                    ? 'Optional note saved to repo memory so future reviews learn from this.'
                    : promptDialog.kind === 'unlock'
                      ? 'Paste the one-time local UI unlock code printed by `veripr serve` in your terminal.'
                      : 'GitHub PR to post approved findings to (owner/repo#123 or URL).'}
                </p>
              </div>
            </div>
            <label className="vp-field-label" htmlFor="vp-prompt-input">
              {promptDialog.kind === 'dismiss' ? 'Note' : promptDialog.kind === 'unlock' ? 'Unlock code' : 'Pull request'}
            </label>
            <input
              id="vp-prompt-input"
              className="vp-input"
              type={promptDialog.kind === 'unlock' ? 'password' : 'text'}
              value={promptDialog.value}
              onChange={(e) => setPromptDialog({ ...promptDialog, value: e.target.value })}
              autoFocus
            />
            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8, marginTop: 14 }}>
              <button type="button" className="ocr-btn" onClick={() => setPromptDialog(null)}>Cancel</button>
              <button
                type="submit"
                className="vp-btn-emerald"
                disabled={(promptDialog.kind === 'github' || promptDialog.kind === 'unlock') && !promptDialog.value.trim()}
              >
                {promptDialog.kind === 'dismiss' ? 'Dismiss' : promptDialog.kind === 'unlock' ? 'Unlock' : 'Post'}
              </button>
            </div>
          </form>
        </div>
      )}

      {approvalChallenge && (
        <div className="vp-modal-backdrop" onClick={() => setApprovalChallenge(null)}>
          <form
            className="vp-modal"
            role="dialog"
            aria-modal="true"
            aria-labelledby="vp-approve-title"
            onClick={(e) => e.stopPropagation()}
            onSubmit={(e) => {
              e.preventDefault();
              void confirmStepUpApproval();
            }}
          >
            <div className="vp-modal-head">
              <div>
                <h2 id="vp-approve-title">Step-up cryptographic approval</h2>
                <p>
                  Single-use authorization bound to <code>{approvalChallenge.path}</code> (patch SHA-256{' '}
                  <code>{approvalChallenge.patch_hash.slice(0, 12)}</code>).
                </p>
              </div>
            </div>
            {approvalChallenge.patch_diff && (
              <pre style={{ maxHeight: 160, overflow: 'auto', fontSize: 11, background: '#05080b', padding: 8, borderRadius: 6, border: '1px solid rgba(255,255,255,0.1)' }}>
                {approvalChallenge.patch_diff}
              </pre>
            )}
            <p style={{ fontSize: 12, color: '#9ca3af', margin: '8px 0' }}>
              Verify your presence using your enrolled WebAuthn passkey (<code>UV=1</code>; <code>fmt: none</code> / self-attested keys prove user verification, not hardware attestation). No approval code is echoed by the server.
            </p>
            <label className="vp-field-label" htmlFor="vp-approve-reason" style={{ marginTop: 10 }}>Reason (optional)</label>
            <input
              id="vp-approve-reason"
              className="vp-input"
              value={approvalChallenge.reason}
              onChange={(e) => setApprovalChallenge({ ...approvalChallenge, reason: e.target.value })}
            />
            <div style={{ display: 'flex', justifyContent: 'space-between', gap: 8, marginTop: 14 }}>
              <button type="button" className="ocr-btn" onClick={() => void registerPasskeyCredential()}>
                Enroll Passkey
              </button>
              <div style={{ display: 'flex', gap: 8 }}>
                <button type="button" className="ocr-btn" onClick={() => setApprovalChallenge(null)}>Cancel</button>
                <button
                  type="submit"
                  className="vp-btn-emerald"
                  disabled={approvalChallenge.signingBusy}
                >
                  {approvalChallenge.signingBusy ? 'Waiting for Authenticator…' : 'Sign & Approve'}
                </button>
              </div>
            </div>
          </form>
        </div>
      )}

      <SetupWizardModal
        open={setupWizardOpen}
        onClose={() => setSetupWizardOpen(false)}
        onSaved={() => {
          apiJson<HealthInfo>('/api/health').then(setHealth).catch(() => {});
        }}
      />
    </div>
  );
}
