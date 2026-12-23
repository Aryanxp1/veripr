import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { Link, useLocation, useNavigate, useParams, useSearchParams } from 'react-router-dom';
import Navbar from '../components/Navbar';
import Footer from '../components/Footer';
import TrajectoryExplorer from '../components/TrajectoryExplorer';
import SetupWizardModal from '../components/SetupWizardModal';
import { apiFetch, isTauriDesktop } from '../lib/api';
import { loginWithToken, logoutSession } from '../lib/auth';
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
    contradiction_score: number;
    citation_valid: boolean;
    engine: string;
    passed: boolean;
    verification_status?: 'verified' | 'partially_verified' | 'unverified' | 'unavailable' | 'failed';
    check_label?: 'turing' | 'local fallback' | 'unverified';
    turing_used?: boolean;
    fallback_reason?: string;
    reasons: string[];
    details?: Record<string, { score?: number; reason?: string } | unknown>;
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
  trace_id: string;
  span_id: string;
  parent_span_id: string | null;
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
  trace_id: string;
  parent_run_id?: string | null;
  branch_name?: string;
  branch_from_step?: number | null;
  branch_rule_override?: string | null;
  trajectdb_synced?: boolean;
  trajectdb_error?: string;
  rules_matched: Record<string, string>;
  diff_files: DiffFileItem[];
  findings: FindingItem[];
  observations: ObservationItem[];
  spans: SpanItem[];
  checkpoints?: Array<unknown>;
  summary_markdown: string;
  summary_citations_valid: boolean;
  warnings: string[];
  metrics: Record<string, number>;
}

interface CompareResponse {
  repo_id: string;
  repo_name: string;
  repo_path: string;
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

async function apiJson<T>(url: string, opts?: RequestInit): Promise<T> {
  const res = await apiFetch(url, { credentials: 'same-origin', headers: { 'Content-Type': 'application/json' }, ...opts });
  const text = await res.text();
  let parsed: unknown = {};
  try { parsed = text ? JSON.parse(text) : {}; } catch { parsed = { detail: text }; }
  if (!res.ok) {
    throw new Error((parsed as { detail?: string })?.detail || `HTTP ${res.status}`);
  }
  return parsed as T;
}

function fmtDate(iso?: string) {
  if (!iso) return '-';
  const d = new Date(iso);
  return Number.isNaN(d.getTime())
    ? iso
    : d.toLocaleString(undefined, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' });
}

function fmtDuration(ms?: number) {
  const v = Number(ms || 0);
  if (!v) return '-';
  return v < 1000 ? `${Math.round(v)}ms` : `${(v / 1000).toFixed(2)}s`;
}

function trunc(s: string, n = 14) {
  return s.length > n ? s.slice(0, n) : s;
}

const BackChevron = () => (
  <svg width="16" height="16" viewBox="0 0 1024 1024" fill="currentColor" aria-hidden="true">
    <path d="M724 218.3V141c0-6.7-7.7-10.4-12.9-6.3L260.3 486.8a31.86 31.86 0 0 0 0 50.3l450.8 352.1c5.3 4.1 12.9.4 12.9-6.3v-77.3c0-4.9-2.3-9.6-6.1-12.6l-360-281 360-281.1c3.8-3 6.1-7.7 6.1-12.6z" />
  </svg>
);

export default function StudioPage() {
  const { repoId, runId } = useParams<{ repoId?: string; runId?: string }>();
  const location = useLocation();
  const [searchParams, setSearchParams] = useSearchParams();
  const navigate = useNavigate();

  const isCompareRoute = Boolean(repoId && location.pathname.endsWith('/compare'));

  const [health, setHealth] = useState<HealthInfo | null>(null);
  const [authTokenInput, setAuthTokenInput] = useState('');
  const [authBusy, setAuthBusy] = useState(false);
  const [authErr, setAuthErr] = useState('');
  const [launcherOpen, setLauncherOpen] = useState(false);
  const [repoInput, setRepoInput] = useState('.');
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
  const [lineDiffMap, setLineDiffMap] = useState<
    Record<string, Array<{ type?: string; content?: string; kind?: string; text?: string }>>
  >({});

  const [repos, setRepos] = useState<RepoEntry[]>([]);
  const [repoSearch, setRepoSearch] = useState('');
  const [currentRepo, setCurrentRepo] = useState<RepoEntry | null>(null);
  const [sessions, setSessions] = useState<SessionSummary[]>([]);

  const [run, setRun] = useState<ReviewRun | null>(null);
  const [gateFilter, setGateFilter] = useState<'all' | 'verified' | 'quarantined'>('all');
  const [sevFilter, setSevFilter] = useState('all');
  const [catFilter, setCatFilter] = useState('all');
  const [hideMarked, setHideMarked] = useState(() => {
    try { return localStorage.getItem('veripr-viewer-hide-marked') === '1'; } catch { return false; }
  });
  const [marks, setMarks] = useState<Record<string, string>>({});
  const [selectedObsId, setSelectedObsId] = useState('');
  const [compareData, setCompareData] = useState<CompareResponse | null>(null);

  const [loading, setLoading] = useState(false);
  const [errorMsg, setErrorMsg] = useState('');
  const [globalExplorerOpen, setGlobalExplorerOpen] = useState(false);
  const [rulesDrawerOpen, setRulesDrawerOpen] = useState(false);
  const [setupWizardOpen, setSetupWizardOpen] = useState(false);
  const [rulesData, setRulesData] = useState<RulesPayload | null>(null);
  const [feedbackItems, setFeedbackItems] = useState<FeedbackItem[]>([]);
  const [quickDemoBusy, setQuickDemoBusy] = useState(false);

  const tabParam = searchParams.get('tab');
  const activeTab = tabParam === 'analysis' ? 'analysis' : tabParam === 'trajectory' ? 'trajectory' : 'review';

  useEffect(() => {
    apiJson<HealthInfo>('/api/health')
      .then((h) => {
        setHealth(h);
        if (h.cloud_restricted) {
          setRepoInput((prev) => (prev === '.' ? 'https://github.com/Aryanxp1/veripr' : prev));
        }
        if (isTauriDesktop() && !h.has_llm_key) {
          setSetupWizardOpen(true);
        }
      })
      .catch(() => setHealth(null));
  }, []);

  useEffect(() => {
    if (!rulesDrawerOpen) return;
    const qs = repoId ? `?repo_id=${encodeURIComponent(repoId)}` : '';
    Promise.all([
      apiJson<RulesPayload>(`/api/rules${qs}`).catch(() => null),
      apiJson<{ items: FeedbackItem[] }>(`/api/memory/feedback${qs}`).catch(() => ({ items: [] })),
    ]).then(([rData, fData]) => {
      if (rData) setRulesData(rData);
      setFeedbackItems(fData.items || []);
    });
  }, [rulesDrawerOpen, repoId]);

  async function handleRunQuickDemo() {
    setQuickDemoBusy(true);
    setErrorMsg('');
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
        const match = repoList.find((r) => r.latest_run_id === targetRunId) || repoList[0];
        if (match) {
          navigate(`/studio/r/${encodeURIComponent(match.repo_id)}/${encodeURIComponent(targetRunId)}?tab=trajectory`);
          return;
        }
      }
      await loadRouteData();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'Counterfactual demo failed');
    } finally {
      setQuickDemoBusy(false);
    }
  }

  const loadRouteData = useCallback(async () => {
    setLoading(true);
    setErrorMsg('');
    try {
      if (isCompareRoute && repoId) {
        const before = searchParams.get('before') || '';
        const after = searchParams.get('after') || '';
        const [sessRes, cmpRes] = await Promise.all([
          apiJson<{ repo: RepoEntry; sessions: SessionSummary[] }>(`/api/repos/${encodeURIComponent(repoId)}/sessions`),
          apiJson<CompareResponse>(`/api/compare?before=${encodeURIComponent(before)}&after=${encodeURIComponent(after)}`),
        ]);
        setCurrentRepo(sessRes.repo);
        setSessions(sessRes.sessions);
        setCompareData(cmpRes);
      } else if (repoId && runId) {
        const [sessRes, runRes] = await Promise.all([
          apiJson<{ repo: RepoEntry; sessions: SessionSummary[] }>(`/api/repos/${encodeURIComponent(repoId)}/sessions`),
          apiJson<ReviewRun>(`/api/runs/${encodeURIComponent(runId)}`),
        ]);
        setCurrentRepo(sessRes.repo);
        setSessions(sessRes.sessions);
        setRun(runRes);
        setRepoInput(runRes.repo_path);
        const hasVerified = runRes.findings.some((f) => f.status === 'verified');
        setGateFilter(hasVerified || runRes.findings.length === 0 ? 'verified' : 'all');
        setSelectedObsId(searchParams.get('evidence') || runRes.observations[0]?.obs_id || '');
        try {
          const raw = localStorage.getItem(`veripr-viewer-marks:${runRes.run_id}`);
          setMarks(raw ? JSON.parse(raw) : {});
        } catch {
          setMarks({});
        }
      } else if (repoId) {
        const sessRes = await apiJson<{ repo: RepoEntry; sessions: SessionSummary[] }>(`/api/repos/${encodeURIComponent(repoId)}/sessions`);
        setCurrentRepo(sessRes.repo);
        setSessions(sessRes.sessions);
        setRepoInput(sessRes.repo.repo_path);
      } else {
        const list = await apiJson<RepoEntry[]>('/api/repos');
        setRepos(list);
        if (list.length === 0) setLauncherOpen(true);
      }
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'Failed to load Studio data');
    } finally {
      setLoading(false);
    }
  }, [isCompareRoute, repoId, runId, searchParams]);

  useEffect(() => {
    loadRouteData();
  }, [loadRouteData]);

  function buildReviewBody() {
    return {
      repo_path: repoInput.trim() || '.',
      mode: modeInput,
      base_ref: baseRef.trim() || null,
      head_ref: headRef.trim() || null,
      commit: commitRef.trim() || null,
      pr_ref: prRef.trim() || null,
      model: modelInput.trim() || null,
    };
  }

  async function handleDryRun() {
    setLauncherErr('');
    setPreviewData(null);
    setLauncherStatus('Inspecting target files (no LLM calls)…');
    try {
      const data = await apiJson<PreviewResponse>('/api/review/preview', {
        method: 'POST',
        body: JSON.stringify(buildReviewBody()),
      });
      setPreviewData(data);
      setLauncherStatus(`Preview: ${data.files_count} file(s) in ${data.target_label}.`);
    } catch (err) {
      setLauncherErr(err instanceof Error ? err.message : 'Preview failed');
      setLauncherStatus('');
    }
  }

  function formatStreamStep(ev: Record<string, unknown>): string {
    const stage = String(ev.stage || '');
    if (stage === 'rules') return `rules.match -> ${ev.files ?? 0} file(s), ${ev.rules ?? 0} rule set(s)`;
    if (stage === 'round') return `llm.agent_round #${ev.round}${ev.grace ? ' (final grace)' : ''}`;
    if (stage === 'tool') return `tool.${ev.name}(${ev.target || ''})`;
    if (stage === 'eval') return `eval ${ev.finding_id}: ${ev.status} (faith=${Number(ev.faithfulness || 0).toFixed(2)}, ${ev.engine})`;
    if (stage === 'fact_check') return `fact_check -> checked ${ev.checked}, dropped ${ev.dropped}`;
    return JSON.stringify(ev);
  }

  async function handleStartReview() {
    setRunningReview(true);
    setLauncherErr('');
    setPreviewData(null);
    setStreamLogs([]);
    setLauncherStatus('Connecting to VeriPR verification stream…');
    try {
      const res = await apiFetch('/api/review/stream', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(buildReviewBody()),
      });
      if (!res.ok || !res.body) {
        const text = await res.text();
        let detail = `HTTP ${res.status}`;
        try { detail = JSON.parse(text).detail || detail; } catch {}
        throw new Error(detail);
      }

      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buffer = '';
      let created: ReviewRun | null = null;

      while (true) {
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
          const payload = JSON.parse(dataRaw);
          if (evtName === 'step') {
            const formatted = formatStreamStep(payload);
            setLauncherStatus(formatted);
            setStreamLogs((prev) => [...prev.slice(-14), formatted]);
          } else if (evtName === 'complete') {
            created = payload as ReviewRun;
          } else if (evtName === 'error') {
            throw new Error(payload.detail || 'Review failed');
          }
        }
      }

      if (!created) throw new Error('Review stream ended without result payload.');
      setLauncherStatus(`Done: ${created.metrics.verified_count ?? 0} verified findings.`);
      setLauncherOpen(false);
      const repoList = await apiJson<RepoEntry[]>('/api/repos');
      const found = repoList.find((r) => r.latest_run_id === created.run_id) || repoList[0];
      if (found) {
        navigate(`/studio/r/${encodeURIComponent(found.repo_id)}/${encodeURIComponent(created.run_id)}`);
      } else {
        await loadRouteData();
      }
    } catch (err) {
      setLauncherErr(err instanceof Error ? err.message : 'Review failed');
      setLauncherStatus('');
    } finally {
      setRunningReview(false);
    }
  }

  function updateMark(findingId: string, state: string) {
    if (!run) return;
    const next = { ...marks };
    if (state) next[findingId] = state;
    else delete next[findingId];
    setMarks(next);
    try {
      if (Object.keys(next).length === 0) localStorage.removeItem(`veripr-viewer-marks:${run.run_id}`);
      else localStorage.setItem(`veripr-viewer-marks:${run.run_id}`, JSON.stringify(next));
    } catch {}
  }

  async function handleHitlDecision(findingId: string, decision: 'approved' | 'rejected') {
    if (!run) return;
    setErrorMsg('');
    const reason = decision === 'rejected'
      ? (window.prompt('Optional note saved to repo memory:') ?? 'Dismissed by reviewer')
      : 'Approved by reviewer';
    try {
      const updated = await apiJson<ReviewRun>(`/api/runs/${encodeURIComponent(run.run_id)}/findings/${encodeURIComponent(findingId)}/decision`, {
        method: 'POST',
        body: JSON.stringify({ decision, reason }),
      });
      setRun(updated);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'Failed to save reviewer decision');
    }
  }

  async function handleApplyPatch(findingId: string) {
    if (!run) return;
    setErrorMsg('');
    try {
      const res = await apiJson<{ ok: boolean; message: string; run: ReviewRun }>(`/api/runs/${encodeURIComponent(run.run_id)}/findings/${encodeURIComponent(findingId)}/apply`, {
        method: 'POST',
      });
      window.alert(res.message || 'Patch applied.');
      setRun(res.run);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'Patch apply failed');
    }
  }

  async function handleVerifySandbox(findingId: string) {
    if (!run) return;
    setErrorMsg('');
    setSandboxBusyId(findingId);
    try {
      const res = await apiJson<{ ok: boolean; result: SandboxVerificationResult; run: ReviewRun }>(
        `/api/runs/${encodeURIComponent(run.run_id)}/findings/${encodeURIComponent(findingId)}/verify-sandbox`,
        { method: 'POST' },
      );
      setRun(res.run);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'Sandbox verification failed');
    } finally {
      setSandboxBusyId('');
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

  async function handlePostGithub() {
    if (!run) return;
    const inferred = run.target_label.startsWith('PR ') ? run.target_label.replace(/^PR /, '') : prRef.trim();
    const target = window.prompt('Enter GitHub PR (owner/repo#123 or URL):', inferred);
    if (!target) return;
    try {
      const res = await apiJson<{ ok: boolean; message: string }>(`/api/runs/${encodeURIComponent(run.run_id)}/post-github`, {
        method: 'POST',
        body: JSON.stringify({ pr_ref: target.trim() }),
      });
      window.alert(res.message || 'Posted approved findings to GitHub PR.');
    } catch (err) {
      window.alert(err instanceof Error ? err.message : 'GitHub post failed');
    }
  }

  async function openRunById(targetRunId: string) {
    try {
      const targetRun = await apiJson<ReviewRun>(`/api/runs/${encodeURIComponent(targetRunId)}`);
      const repoList = await apiJson<RepoEntry[]>('/api/repos');
      const matched = repoList.find((r) => r.repo_path === targetRun.repo_path) || repoList[0];
      if (matched) {
        setGlobalExplorerOpen(false);
        navigate(`/studio/r/${encodeURIComponent(matched.repo_id)}/${encodeURIComponent(targetRunId)}?tab=trajectory`);
      }
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'Could not open run');
    }
  }

  const filteredRepos = useMemo(() => {
    const q = repoSearch.trim().toLowerCase();
    if (!q) return repos;
    return repos.filter((r) => r.repo_name.toLowerCase().includes(q) || r.repo_path.toLowerCase().includes(q));
  }, [repos, repoSearch]);

  const findingsFiltered = useMemo(() => {
    if (!run) return [];
    return run.findings.filter((f) => {
      if (hideMarked && marks[f.id]) return false;
      if (gateFilter === 'verified' && f.status !== 'verified') return false;
      if (gateFilter === 'quarantined' && f.status === 'verified') return false;
      if (sevFilter !== 'all' && f.severity !== sevFilter) return false;
      if (catFilter !== 'all' && f.category !== catFilter) return false;
      return true;
    });
  }, [run, hideMarked, marks, gateFilter, sevFilter, catFilter]);

  const groupedByFile = useMemo(() => {
    const map = new Map<string, FindingItem[]>();
    for (const f of findingsFiltered) {
      if (!map.has(f.path)) map.set(f.path, []);
      map.get(f.path)!.push(f);
    }
    return Array.from(map.entries());
  }, [findingsFiltered]);

  const obsMap = useMemo(() => new Map((run?.observations || []).map((o) => [o.obs_id, o])), [run]);
  const selectedObs = obsMap.get(selectedObsId) || run?.observations[0] || null;

  function renderFindingCard(f: FindingItem, interactiveHitl: boolean) {
    const a = f.anchor || {};
    const ev = f.eval_verdict || {};
    const startLine = a.start_line > 0 ? a.start_line : 1;
    const isVerified = f.status === 'verified';
    const checkLabel = ev.check_label || (ev.turing_used ? 'turing' : ev.verification_status === 'unavailable' ? 'unverified' : 'local fallback');
    const checkBadgeStyle: React.CSSProperties =
      checkLabel === 'turing'
        ? { background: 'rgba(43, 222, 94, 0.14)', border: '1px solid rgba(43, 222, 94, 0.45)', color: '#86efac' }
        : checkLabel === 'local fallback'
          ? { background: 'rgba(245, 158, 11, 0.14)', border: '1px solid rgba(245, 158, 11, 0.45)', color: '#fcd34d' }
          : { background: 'rgba(248, 81, 73, 0.14)', border: '1px solid rgba(248, 81, 73, 0.45)', color: '#fca5a5' };
    return (
      <article key={f.id} className="ocr-comment-card">
        <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 6, marginBottom: 8 }}>
          <span className={`ocr-badge ${isVerified ? 'verified' : 'quarantined'}`}>{f.status}</span>
          <span className="ocr-badge" style={checkBadgeStyle}>check: {checkLabel}</span>
          <span className="ocr-badge">{f.severity}</span>
          <span className="ocr-badge">{f.category}</span>
          <span className="ocr-mono">
            {a.anchored ? `L${a.start_line}${a.end_line > a.start_line ? `–${a.end_line}` : ''} · ${a.anchor_side}` : `${f.path} (unanchored)`}
          </span>
          <span className="ocr-badge">rule: {f.rule_matched}</span>
          <span className="ocr-badge">faithfulness {Number(ev.faithfulness_score || 0).toFixed(2)}</span>
          {f.patch_valid !== null && <span className="ocr-badge">{f.patch_valid ? 'patch OK' : 'patch invalid'}</span>}
          {isVerified && <span className="ocr-badge warn">HITL: {f.human_decision}</span>}
          {marks[f.id] && <span className="ocr-badge verified">{marks[f.id]}</span>}
        </div>

        <div style={{ fontSize: 14.5, fontWeight: 600, color: '#f0f6fc', marginBottom: 6, display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'center' }}>
          <span>{f.title}</span>
          {(f.citations || []).map((c) => (
            obsMap.has(c) && run ? (
              <button key={c} type="button" className="ocr-cite-btn" onClick={() => { setSelectedObsId(c); setSearchParams({ tab: 'analysis', evidence: c }); }}>
                [[{c}]]
              </button>
            ) : (
              <span key={c} className="ocr-mono">[[{c}]]</span>
            )
          ))}
        </div>

        <p style={{ fontSize: 13.5, lineHeight: '22px', color: '#c9d1d9', whiteSpace: 'pre-wrap' }}>{f.content}</p>

        {ev.details && (
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, marginTop: 8 }}>
            <span className="ocr-mono">
              eval: {ev.engine}{ev.verification_status ? ` (${ev.verification_status})` : ''}
            </span>
            {ev.fallback_reason && (
              <span className="ocr-mono" style={{ color: '#fcd34d' }}>
                note: {ev.fallback_reason}
              </span>
            )}
            {(ev.details as Record<string, { score?: number }>).fi_groundedness?.score !== undefined && (
              <span className="ocr-mono">
                grounded={Number((ev.details as Record<string, { score?: number }>).fi_groundedness.score).toFixed(2)}
              </span>
            )}
            {(ev.details as Record<string, { score?: number }>).fi_turing_consistent?.score !== undefined && (
              <span className="ocr-mono">
                turing_consistent={Number((ev.details as Record<string, { score?: number }>).fi_turing_consistent.score).toFixed(2)}
              </span>
            )}
            {(ev.details as Record<string, { score?: number }>).fi_contradiction?.score !== undefined && (
              <span className="ocr-mono">
                contradiction_ok={Number((ev.details as Record<string, { score?: number }>).fi_contradiction.score).toFixed(2)}
              </span>
            )}
          </div>
        )}

        {!isVerified && f.filter_reason && (
          <div style={{ marginTop: 10, padding: '8px 12px', borderRadius: 6, background: 'rgba(248, 81, 73, 0.14)', color: '#fca5a5', fontSize: 12.5 }}>
            <strong>Blocked ({f.status}):</strong> {f.filter_reason}
          </div>
        )}

        {f.sandbox_verification && (f.sandbox_verification.ran || f.sandbox_verification.verification_status === 'unavailable' || f.sandbox_verification.verification_status === 'unverified') && (() => {
          const sb = f.sandbox_verification;
          const st = sb.verification_status || (sb.ok ? 'verified' : 'failed');
          const bg = st === 'verified'
            ? 'rgba(43, 222, 94, 0.1)'
            : st === 'partially_verified'
              ? 'rgba(245, 158, 11, 0.12)'
              : (st === 'unavailable' || st === 'unverified')
                ? 'rgba(148, 163, 184, 0.12)'
                : 'rgba(248, 81, 73, 0.14)';
          const bd = st === 'verified'
            ? 'rgba(43, 222, 94, 0.35)'
            : st === 'partially_verified'
              ? 'rgba(245, 158, 11, 0.4)'
              : (st === 'unavailable' || st === 'unverified')
                ? 'rgba(148, 163, 184, 0.35)'
                : 'rgba(248, 81, 73, 0.4)';
          const fg = st === 'verified'
            ? '#86efac'
            : st === 'partially_verified'
              ? '#fcd34d'
              : (st === 'unavailable' || st === 'unverified')
                ? '#cbd5e1'
                : '#fca5a5';
          const heading = st === 'verified'
            ? 'Sandbox Verified (Docker · No Net · No Secrets):'
            : st === 'partially_verified'
              ? 'Sandbox Partially Verified:'
              : st === 'unverified'
                ? (sb.sandbox_mode === 'disabled_public' ? 'Sandbox Unverified (Disabled on Public Deploy):' : 'Sandbox Unverified (Docker Unavailable):')
                : st === 'unavailable'
                  ? 'Sandbox Unavailable:'
                  : 'Sandbox Failed:';
          return (
            <div style={{ marginTop: 10, padding: '8px 12px', borderRadius: 6, background: bg, border: `1px solid ${bd}`, color: fg, fontSize: 12.5 }}>
              <strong>{heading}</strong> {sb.summary} {sb.duration_ms ? `(${fmtDuration(sb.duration_ms)})` : ''}
              {sb.checks_run && sb.checks_run.length > 0 && (
                <div style={{ marginTop: 4, fontSize: 11.5 }}>Checks run: <code>{sb.checks_run.join(', ')}</code></div>
              )}
              {sb.checks_skipped && sb.checks_skipped.length > 0 && (
                <div style={{ marginTop: 2, fontSize: 11.5, opacity: 0.9 }}>Checks skipped: <code>{sb.checks_skipped.join(', ')}</code></div>
              )}
              {f.sandbox_verification && f.patch_override_audit?.used && (
                <div style={{ marginTop: 6, fontSize: 11.5, color: '#fcd34d' }}>
                  Applied via audited override by <code>{f.patch_override_audit.actor}</code>: {f.patch_override_audit.reason}
                </div>
              )}
              {sb.output && (
                <pre style={{ marginTop: 6, marginBottom: 0, padding: 8, borderRadius: 4, background: '#000', color: '#c9d1d9', fontSize: 11.5, overflowX: 'auto' }}>
                  {sb.output}
                </pre>
              )}
            </div>
          );
        })()}

        {lineDiffMap[f.id] && (
          <div className="ocr-code-panel" style={{ marginTop: 10 }}>
            <div className="ocr-code-panel-label">LCS Line-Level Diff</div>
            <pre style={{ margin: 0, padding: 10, background: '#000', fontSize: 12, overflowX: 'auto' }}>
              {lineDiffMap[f.id].length === 0 ? (
                <div style={{ color: '#8b949e', padding: '1px 4px' }}>(no textual line delta)</div>
              ) : (
                lineDiffMap[f.id].map((row, idx) => {
                  const rawType = row.type || row.kind || 'context';
                  const isDel = rawType === 'deleted' || rawType === 'del';
                  const isAdd = rawType === 'added' || rawType === 'add';
                  const text = row.content ?? row.text ?? '';
                  return (
                    <div
                      key={idx}
                      style={{
                        color: isDel ? '#fca5a5' : isAdd ? '#86efac' : '#8b949e',
                        background: isDel ? 'rgba(248,81,73,0.12)' : isAdd ? 'rgba(43,222,94,0.12)' : 'transparent',
                        padding: '1px 4px',
                      }}
                    >
                      {isDel ? '- ' : isAdd ? '+ ' : '  '}{text}
                    </div>
                  );
                })
              )}
            </pre>
          </div>
        )}

        {(f.existing_code || f.suggestion_code) && (
          <div className="ocr-code-diff">
            {f.existing_code && (
              <div className="ocr-code-panel existing">
                <div className="ocr-code-panel-label">Existing Code</div>
                <pre>
                  {f.existing_code.split('\n').map((line, idx) => (
                    <div key={idx} className="ocr-code-line">
                      <span className="ocr-line-no">{startLine + idx}</span>
                      <span>{line}</span>
                    </div>
                  ))}
                </pre>
              </div>
            )}
            {f.suggestion_code && (
              <div className="ocr-code-panel suggestion">
                <div className="ocr-code-panel-label">Suggested Change</div>
                <pre><code>{f.suggestion_code}</code></pre>
              </div>
            )}
          </div>
        )}

        {f.patch_diff && (
          <details style={{ marginTop: 10 }}>
            <summary style={{ fontSize: 12, color: '#3fb950', cursor: 'pointer' }}>
              Unified Patch ({f.patch_valid ? 'git apply --check OK' : 'preview'})
            </summary>
            <pre style={{ marginTop: 6, padding: 10, borderRadius: 6, background: '#000', border: '1px solid #21262d', fontSize: 12, overflowX: 'auto' }}>
              {f.patch_diff}
            </pre>
          </details>
        )}

        {interactiveHitl && (
          <div style={{ display: 'flex', justifyContent: 'space-between', flexWrap: 'wrap', gap: 8, marginTop: 12 }}>
            <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
              {isVerified && (
                <>
                  <button type="button" className="ocr-btn" onClick={() => handleHitlDecision(f.id, 'approved')}>Approve</button>
                  <button type="button" className="ocr-btn ocr-btn-danger" onClick={() => handleHitlDecision(f.id, 'rejected')}>Reject (Memory)</button>
                  {f.patch_diff && (
                    <>
                      <button
                        type="button"
                        className="ocr-btn"
                        disabled={sandboxBusyId === f.id}
                        onClick={() => handleVerifySandbox(f.id)}
                      >
                        {sandboxBusyId === f.id ? 'Testing in Worktree…' : 'Verify in Sandbox'}
                      </button>
                      <button
                        type="button"
                        className="ocr-btn"
                        onClick={() => handleToggleLineDiff(f.id)}
                      >
                        {lineDiffMap[f.id] ? 'Hide Line Diff' : 'Line Diff'}
                      </button>
                      <button
                        type="button"
                        className="ocr-btn ocr-btn-primary"
                        disabled={
                          !(
                            f.human_decision === 'approved'
                            && f.patch_valid === true
                            && f.sandbox_verification?.sandbox_mode === 'docker'
                            && f.sandbox_verification?.ran === true
                            && f.sandbox_verification?.ok === true
                            && f.sandbox_verification?.verification_status === 'verified'
                          )
                        }
                        title={
                          f.human_decision !== 'approved'
                            ? 'Approve finding first'
                            : f.sandbox_verification?.verification_status !== 'verified'
                              ? 'Requires verified Docker sandbox run (ran=true, ok=true, verified)'
                              : 'Apply verified patch'
                        }
                        onClick={() => handleApplyPatch(f.id)}
                      >
                        Apply Patch
                      </button>
                    </>
                  )}
                </>
              )}
            </div>
            <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
              <button type="button" className="ocr-btn" onClick={() => updateMark(f.id, 'fixed')}>Mark fixed</button>
              <button type="button" className="ocr-btn" onClick={() => updateMark(f.id, 'ignored')}>Ignore</button>
              <button type="button" className="ocr-btn" onClick={() => updateMark(f.id, '')}>Clear</button>
            </div>
          </div>
        )}
      </article>
    );
  }

  return (
    <div className="ocr-shell">
      <Navbar />
      <main className="ocr-main">
        {/* OpenCodeReview-style clean breadcrumb + action bar */}
        <div className="ocr-subbar">
          <div className="ocr-crumbs">
            <Link to="/studio">VeriPR Viewer</Link>
            {repoId && currentRepo && (
              <>
                <span className="sep">/</span>
                <Link to={`/studio/r/${encodeURIComponent(repoId)}`}>{currentRepo.repo_name}</Link>
              </>
            )}
            {runId && (
              <>
                <span className="sep">/</span>
                <span className="cur">{trunc(runId, 16)}</span>
              </>
            )}
            {isCompareRoute && (
              <>
                <span className="sep">/</span>
                <span className="cur">Compare</span>
              </>
            )}
          </div>

          <div className="ocr-subbar-right">
            <span className="ocr-status-text">
              <span className={`ocr-status-dot ${health?.has_llm_key ? 'ready' : ''}`} />
              {health
                ? `${health.model} · ${health.has_future_agi_keys ? 'TraceAI Cloud' : 'OTel Local'} · ${health.trajectdb_reachable ? 'TrajectDB Live' : 'TrajectDB Offline'}`
                : 'Connecting…'}
            </span>
            {!health?.public_deploy && (
              <button
                type="button"
                className="ocr-btn"
                onClick={() => setSetupWizardOpen(true)}
              >
                Setup &amp; Pairing
              </button>
            )}
            <button
              type="button"
              className="ocr-btn"
              onClick={() => setRulesDrawerOpen((v) => !v)}
            >
              {rulesDrawerOpen ? 'Hide Rules & Memory' : 'Rules & Memory'}
            </button>
            {!repoId && (
              <button
                type="button"
                className="ocr-btn"
                onClick={() => setGlobalExplorerOpen((v) => !v)}
              >
                {globalExplorerOpen ? 'Hide Trajectory Lab' : 'Trajectory Lab & Demo'}
              </button>
            )}
            <button
              type="button"
              className={`ocr-btn ${launcherOpen ? '' : 'ocr-btn-primary'}`}
              onClick={() => setLauncherOpen((v) => !v)}
            >
              {launcherOpen ? 'Close' : '+ New Review'}
            </button>
          </div>
        </div>

        {health?.auth_required && (
          <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', justifyContent: 'space-between', gap: 10, padding: '8px 14px', marginBottom: 14, borderRadius: 6, border: `1px solid ${health.authenticated ? 'rgba(43,222,94,0.35)' : 'rgba(245,158,11,0.45)'}`, background: health.authenticated ? 'rgba(43,222,94,0.06)' : 'rgba(245,158,11,0.08)', fontSize: 12.5 }}>
            {health.authenticated ? (
              <>
                <span style={{ color: '#86efac' }}>Signed in as <code>{health.user_id}</code>{health.host_mutations_disabled ? ' · public deploy (host mutations disabled)' : ''}</span>
                <button
                  type="button"
                  className="ocr-btn"
                  onClick={async () => {
                    await logoutSession();
                    window.location.reload();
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
                <span style={{ color: '#fcd34d' }}>Authentication required to access user-scoped sessions and mutations:</span>
                <input
                  type="password"
                  value={authTokenInput}
                  onChange={(e) => setAuthTokenInput(e.target.value)}
                  placeholder="Enter API token"
                  style={{ flex: '1 1 220px', maxWidth: 320, background: '#0d1117', border: '1px solid #30363d', borderRadius: 5, color: '#f0f6fc', padding: '4px 8px', fontSize: 12 }}
                />
                <button type="submit" className="ocr-btn ocr-btn-primary" disabled={authBusy || !authTokenInput.trim()}>
                  {authBusy ? 'Signing in…' : 'Sign in'}
                </button>
                {authErr && <span style={{ color: '#fca5a5' }}>{authErr}</span>}
              </form>
            )}
          </div>
        )}

        {/* Review Launcher Drawer */}
        {launcherOpen && (
          <section className="ocr-launcher" aria-label="Launch Grounded Review">
            <div className="ocr-launcher-grid">
              <div className="ocr-field ocr-field-wide">
                <label>Repository Path or GitHub URL / PR</label>
                <input
                  value={repoInput}
                  onChange={(e) => setRepoInput(e.target.value)}
                  placeholder="https://github.com/owner/repo, owner/repo#123, or C:\path\to\repo"
                />
              </div>
              <div className="ocr-field">
                <label>Mode</label>
                <select value={modeInput} onChange={(e) => setModeInput(e.target.value as typeof modeInput)}>
                  <option value="auto">auto (diff / PR / scan)</option>
                  <option value="scan">scan (full repo audit)</option>
                  <option value="workspace">workspace (vs HEAD)</option>
                  <option value="staged">staged</option>
                  <option value="range">range (base..head)</option>
                  <option value="commit">commit</option>
                </select>
              </div>
              {modeInput === 'range' && (
                <>
                  <div className="ocr-field"><label>Base Ref</label><input value={baseRef} onChange={(e) => setBaseRef(e.target.value)} placeholder="main" /></div>
                  <div className="ocr-field"><label>Head Ref</label><input value={headRef} onChange={(e) => setHeadRef(e.target.value)} placeholder="HEAD" /></div>
                </>
              )}
              {modeInput === 'commit' && (
                <div className="ocr-field"><label>Commit SHA</label><input value={commitRef} onChange={(e) => setCommitRef(e.target.value)} placeholder="HEAD" /></div>
              )}
              <div className="ocr-field">
                <label>GitHub PR (optional)</label>
                <input value={prRef} onChange={(e) => setPrRef(e.target.value)} placeholder="owner/repo#123 or URL" />
              </div>
              <div className="ocr-field">
                <label>Model Override</label>
                <input value={modelInput} onChange={(e) => setModelInput(e.target.value)} placeholder={health?.model || 'from .env'} />
              </div>
            </div>

            <div className="ocr-launcher-foot">
              <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
                <button type="button" className="ocr-btn ocr-btn-primary" disabled={runningReview} onClick={handleStartReview}>
                  {runningReview ? 'Running Verification Gate…' : 'Run Grounded Review'}
                </button>
                <button type="button" className="ocr-btn" disabled={runningReview} onClick={handleDryRun}>
                  Preview Files (Dry-Run)
                </button>
                <button
                  type="button"
                  className="ocr-btn"
                  disabled={runningReview || quickDemoBusy}
                  onClick={() => {
                    setRepoInput('https://github.com/Aryanxp1/veripr');
                    setModeInput('scan');
                    setPrRef('');
                  }}
                >
                  Preset: GitHub VeriPR
                </button>
                <button
                  type="button"
                  className="ocr-btn"
                  disabled={runningReview || quickDemoBusy}
                  onClick={handleRunQuickDemo}
                >
                  {quickDemoBusy ? 'Running Demo…' : '1-Click Vulnerable PR Demo'}
                </button>
              </div>
              <div style={{ fontSize: 12.5 }}>
                {launcherStatus && <span style={{ color: '#3fb950' }}>{launcherStatus}</span>}
                {launcherErr && <span style={{ color: '#fca5a5' }}>{launcherErr}</span>}
              </div>
            </div>

            {streamLogs.length > 0 && (
              <div className="ocr-stream-box">
                {streamLogs.map((ln, idx) => (
                  <div key={idx} className="ocr-stream-line">
                    <span className="ocr-stream-idx">{idx + 1}.</span> {ln}
                  </div>
                ))}
              </div>
            )}

            {previewData && (
              <div style={{ marginTop: 12, paddingTop: 12, borderTop: '1px solid #21262d', fontSize: 12.5 }}>
                <strong style={{ color: '#f0f6fc' }}>Target:</strong> <span className="ocr-mono">{previewData.repo_path}</span>{' '}
                · <span>{previewData.target_label}</span>
                <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, marginTop: 8 }}>
                  {previewData.files.map((f, i) => (
                    <span key={i} className="ocr-mono">{f.path} ({f.status})</span>
                  ))}
                  {previewData.files.length === 0 && <span style={{ color: '#8b949e' }}>No changed files in this mode. Switch mode to <code>scan</code> or <code>auto</code>.</span>}
                </div>
              </div>
            )}
          </section>
        )}

        {rulesDrawerOpen && (
          <section className="ocr-summary-block" style={{ marginBottom: 20 }} aria-label="Team Rules and Repo Feedback Memory">
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 8, marginBottom: 12 }}>
              <h3 style={{ margin: 0 }}>
                Active Team Rules ({rulesData?.is_repo_custom ? 'Repo Custom .veripr/' : 'Built-In Presets'}) &amp; Learned Memory
              </h3>
              <span className="ocr-mono" style={{ fontSize: 11.5 }}>
                CLI scaffold: veripr init --repo .
              </span>
            </div>

            {rulesData && (
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(260px, 1fr))', gap: 12, marginBottom: 14 }}>
                <div style={{ padding: 12, borderRadius: 6, background: '#090d11', border: '1px solid #21262d' }}>
                  <div className="ocr-stat-label" style={{ marginBottom: 6 }}>Path Glob Routing ({rulesData.path_rule_map.length})</div>
                  {rulesData.path_rule_map.map((m, idx) => (
                    <div key={idx} style={{ fontSize: 12, marginBottom: 4, display: 'flex', justifyContent: 'space-between', gap: 8 }}>
                      <code style={{ color: '#c9d1d9' }}>{m.pattern}</code>
                      <span className="ocr-badge verified">{m.rule}</span>
                    </div>
                  ))}
                  <div style={{ fontSize: 11.5, color: '#8b949e', marginTop: 8 }}>
                    Content sniffer auto-elevates to <code>security_api.md</code> on: {rulesData.content_sniffer_triggers.join(', ')}
                  </div>
                </div>

                <div style={{ padding: 12, borderRadius: 6, background: '#090d11', border: '1px solid #21262d' }}>
                  <div className="ocr-stat-label" style={{ marginBottom: 6 }}>Rule Documents ({rulesData.rules.length})</div>
                  {rulesData.rules.map((rd) => (
                    <details key={rd.name} style={{ marginBottom: 6 }}>
                      <summary style={{ cursor: 'pointer', fontSize: 12.5, color: '#f0f6fc' }}>
                        <code>{rd.name}</code> {rd.is_default ? <span className="ocr-badge">default</span> : null} · {rd.line_count} lines
                      </summary>
                      <pre style={{ marginTop: 6, padding: 8, background: '#000', borderRadius: 4, fontSize: 11.5, whiteSpace: 'pre-wrap', color: '#c9d1d9', maxHeight: 180, overflowY: 'auto' }}>
                        {rd.content}
                      </pre>
                    </details>
                  ))}
                </div>
              </div>
            )}

            <div style={{ padding: 12, borderRadius: 6, background: '#090d11', border: '1px solid #21262d' }}>
              <div className="ocr-stat-label" style={{ marginBottom: 6 }}>
                Human-in-the-Loop Feedback Memory ({feedbackItems.length} recorded decision{feedbackItems.length === 1 ? '' : 's'})
              </div>
              {feedbackItems.length === 0 ? (
                <div style={{ fontSize: 12.5, color: '#8b949e' }}>
                  No reviewer decisions recorded yet. Approving or rejecting any verified finding feeds repo-scoped memory and logs a HUMAN score in TrajectDB.
                </div>
              ) : (
                <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                  {feedbackItems.slice(0, 8).map((fb) => (
                    <div key={fb.id} style={{ fontSize: 12, display: 'flex', justifyContent: 'space-between', flexWrap: 'wrap', gap: 8, borderBottom: '1px solid #161b22', paddingBottom: 4 }}>
                      <span>
                        <span className={`ocr-badge ${fb.decision === 'rejected' ? 'quarantined' : 'verified'}`}>{fb.decision}</span>{' '}
                        <strong style={{ color: '#f0f6fc' }}>{fb.title}</strong>{' '}
                        <span style={{ color: '#8b949e' }}>({fb.repo_name} · {fb.rule_matched})</span>
                      </span>
                      <span style={{ color: '#8b949e' }}>{fb.reason || 'no note'}</span>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </section>
        )}

        {errorMsg && (
          <div style={{ padding: '10px 14px', borderRadius: 6, border: '1px solid rgba(248,81,73,0.45)', background: 'rgba(248,81,73,0.12)', color: '#fca5a5', marginBottom: 16, fontSize: 13 }}>
            {errorMsg}
          </div>
        )}

        {loading && <div style={{ padding: '48px 0', textAlign: 'center', color: '#8b949e' }}>Loading…</div>}

        {/* VIEW 1: REPOSITORIES */}
        {!loading && !repoId && (
          <section>
            <div className="ocr-summary-block" style={{ marginBottom: 22 }}>
              <div className="ocr-stat-grid">
                <div>
                  <div className="ocr-stat-label">Tracked Repositories</div>
                  <div className="ocr-stat-value">{repos.length}</div>
                </div>
                <div>
                  <div className="ocr-stat-label">Review Sessions</div>
                  <div className="ocr-stat-value">{repos.reduce((acc, r) => acc + r.session_count, 0)}</div>
                </div>
                <div>
                  <div className="ocr-stat-label">Verified Findings</div>
                  <div className="ocr-stat-value accent">{repos.reduce((acc, r) => acc + r.verified_total, 0)}</div>
                </div>
                <div>
                  <div className="ocr-stat-label">Hallucinations Quarantined</div>
                  <div className="ocr-stat-value danger">{repos.reduce((acc, r) => acc + r.quarantined_total, 0)}</div>
                </div>
                <div>
                  <div className="ocr-stat-label">TrajectDB Layer</div>
                  <div className="ocr-stat-value" style={{ fontSize: 16, marginTop: 4 }}>
                    <span className={`ocr-badge ${health?.trajectdb_reachable ? 'verified' : 'warn'}`}>
                      {health?.trajectdb_reachable ? 'OTLP + SQL Live' : 'SQLite Fallback'}
                    </span>
                  </div>
                </div>
              </div>
            </div>

            {globalExplorerOpen && (
              <div style={{ marginBottom: 24 }}>
                <TrajectoryExplorer
                  defaultModel={health?.model}
                  fallbackModel={health?.fallback_model}
                  onBranchCreated={loadRouteData}
                  onOpenRun={openRunById}
                />
              </div>
            )}
            <div className="ocr-page-heading">
              <h1>Repositories</h1>
              <div className="ocr-search-field">
                <input
                  type="search"
                  placeholder="Search repositories…"
                  value={repoSearch}
                  onChange={(e) => setRepoSearch(e.target.value)}
                />
                <img src={searchIcon} alt="" className="ocr-search-icon" />
              </div>
            </div>
            <div className="ocr-table-scroll">
              <table className="ocr-table">
                <thead>
                  <tr>
                    <th>Repository</th>
                    <th>Sessions</th>
                    <th>Anti-Hallucination</th>
                    <th>Last Modified</th>
                    <th>Action</th>
                  </tr>
                </thead>
                <tbody>
                  {filteredRepos.length === 0 ? (
                    <tr>
                      <td colSpan={5} style={{ textAlign: 'center', padding: 36, color: '#8b949e' }}>
                        <div style={{ marginBottom: 14, fontSize: 14, color: '#e6edf3', fontWeight: 500 }}>
                          Ready for a live zero-hallucination review demo?
                        </div>
                        <div style={{ marginBottom: 18, fontSize: 12.5, color: '#8b949e' }}>
                          Run the built-in counterfactual vulnerable PR demo (populates Studio + TrajectDB Observatory in seconds) or inspect any public GitHub repo/PR.
                        </div>
                        <div style={{ display: 'flex', justifyContent: 'center', gap: 10, flexWrap: 'wrap' }}>
                          <button
                            type="button"
                            className="ocr-btn ocr-btn-primary"
                            disabled={quickDemoBusy}
                            onClick={handleRunQuickDemo}
                          >
                            {quickDemoBusy ? 'Running Counterfactual Demo…' : 'Run Live Vulnerable PR Demo ▶'}
                          </button>
                          <button
                            type="button"
                            className="ocr-btn"
                            onClick={() => {
                              setRepoInput('https://github.com/Aryanxp1/veripr');
                              setModeInput('scan');
                              setLauncherOpen(true);
                            }}
                          >
                            Review Public GitHub Repo / PR
                          </button>
                        </div>
                      </td>
                    </tr>
                  ) : filteredRepos.map((r) => (
                    <tr key={r.repo_id}>
                      <td>
                        <Link className="row-link" to={`/studio/r/${encodeURIComponent(r.repo_id)}`}>{r.repo_name}</Link>
                        <div style={{ fontSize: 12, color: '#6e7681', fontFamily: 'ui-monospace, Menlo, monospace', marginTop: 2 }}>{r.repo_path}</div>
                      </td>
                      <td>{r.session_count}</td>
                      <td>
                        <span className="ocr-badge verified">{r.verified_total} verified</span>{' '}
                        <span className="ocr-badge quarantined">{r.quarantined_total} caught</span>
                      </td>
                      <td>{fmtDate(r.last_modified)}</td>
                      <td><Link className="check-link" to={`/studio/r/${encodeURIComponent(r.repo_id)}/${encodeURIComponent(r.latest_run_id)}`}>Check</Link></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        )}

        {/* VIEW 2: SESSIONS FOR A REPO */}
        {!loading && repoId && !runId && !isCompareRoute && (
          <section>
            <div className="ocr-page-heading">
              <Link className="ocr-back-link" to="/studio" aria-label="Back to repositories"><BackChevron /></Link>
              <h1>{currentRepo?.repo_name || 'Sessions'}</h1>
              <button type="button" className="ocr-btn ocr-btn-primary" onClick={() => setLauncherOpen(true)}>
                New Review
              </button>
            </div>
            <div className="ocr-table-scroll">
              <table className="ocr-table">
                <thead>
                  <tr>
                    <th>Session ID</th>
                    <th>Target</th>
                    <th>Mode</th>
                    <th>Model</th>
                    <th>Files</th>
                    <th>Comments</th>
                    <th>Faithfulness</th>
                    <th>Duration</th>
                    <th>Started At</th>
                    <th>Action</th>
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
                          <Link className="row-link" to={`/studio/r/${encodeURIComponent(repoId)}/${encodeURIComponent(s.run_id)}`}><span className="ocr-mono">{trunc(s.run_id, 14)}</span></Link>
                          {s.branch_name && s.branch_name !== 'main' && (
                            <span className="ocr-badge warn" style={{ marginLeft: 6 }}>{s.branch_name}</span>
                          )}
                        </td>
                        <td><span className="ocr-mono">{s.target_label}</span></td>
                        <td>{s.mode}</td>
                        <td>{s.model}</td>
                        <td>{m.files_changed ?? 0}</td>
                        <td>
                          <span className="ocr-badge verified">{ver} verified</span>{' '}
                          {caught > 0 && <span className="ocr-badge quarantined">{caught} caught</span>}
                        </td>
                        <td>{Number(m.avg_faithfulness || 0).toFixed(2)}</td>
                        <td>{fmtDuration(m.duration_ms)}</td>
                        <td>{fmtDate(s.created_at)}</td>
                        <td>
                          {s.previous_run_id ? (
                            <Link className="check-link" to={`/studio/r/${encodeURIComponent(repoId)}/compare?before=${encodeURIComponent(s.previous_run_id)}&after=${encodeURIComponent(s.run_id)}`}>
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

        {/* VIEW 3: SESSION DETAIL */}
        {!loading && repoId && runId && run && (
          <section>
            <div className="ocr-page-heading">
              <Link className="ocr-back-link" to={`/studio/r/${encodeURIComponent(repoId)}`} aria-label="Back to sessions"><BackChevron /></Link>
              <h1>Session {trunc(run.run_id, 16)}</h1>
              <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                <a className="ocr-btn" href={`/api/runs/${encodeURIComponent(run.run_id)}/export`} download>Export HTML</a>
                <a className="ocr-btn" href={`/api/runs/${encodeURIComponent(run.run_id)}/export.sarif`} download>Export SARIF 2.1</a>
                <button type="button" className="ocr-btn ocr-btn-primary" onClick={handlePostGithub}>Post to GitHub PR</button>
              </div>
            </div>

            <div className="ocr-meta">
              <span><strong>CWD</strong> <span className="ocr-mono">{run.repo_path}</span></span>
              <span><strong>Target</strong> <span className="ocr-mono">{run.target_label}</span></span>
              <span><strong>Model</strong> <span className="ocr-mono">{run.model}</span></span>
              <span><strong>Branch</strong> <span className="ocr-mono">{run.branch_name || 'main'}</span></span>
              <span><strong>Eval</strong> <span className="ocr-mono">{run.eval_engine}</span></span>
              <span><strong>Trace</strong> <span className="ocr-mono">{run.trace_id || '-'}</span></span>
              <span>
                <strong>TrajectDB</strong>{' '}
                <span className={`ocr-badge ${run.trajectdb_synced ? 'verified' : 'warn'}`}>
                  {run.trajectdb_synced ? 'synced' : 'local-only'}
                </span>
              </span>
            </div>

            <div className="ocr-tabs">
              <button type="button" className="ocr-tab" aria-current={activeTab === 'review' ? 'page' : undefined} onClick={() => setSearchParams({})}>
                Review
              </button>
              <button type="button" className="ocr-tab" aria-current={activeTab === 'analysis' ? 'page' : undefined} onClick={() => setSearchParams({ tab: 'analysis' })}>
                Analysis &amp; Traces ({run.observations.length} obs · {run.spans.length} spans)
              </button>
              <button type="button" className="ocr-tab" aria-current={activeTab === 'trajectory' ? 'page' : undefined} onClick={() => setSearchParams({ tab: 'trajectory' })}>
                Trajectory Explorer ({run.checkpoints?.length || run.observations.length} steps)
              </button>
            </div>

            {activeTab === 'trajectory' ? (
              <TrajectoryExplorer
                runId={run.run_id}
                repoId={repoId}
                repoPath={run.repo_path}
                defaultModel={health?.model || run.model}
                fallbackModel={health?.fallback_model}
                onBranchCreated={loadRouteData}
                onOpenRun={openRunById}
              />
            ) : activeTab === 'review' ? (
              <>
                <div className="ocr-outcome-bar">
                  <span><strong>Status:</strong> <span style={{ color: '#3fb950', fontWeight: 600 }}>complete</span></span>
                  <span><strong>Files:</strong> {run.metrics.files_changed ?? 0}</span>
                  <span><strong>Verified:</strong> {run.metrics.verified_count ?? 0}</span>
                  <span><strong>Quarantined:</strong> {Math.max(0, (run.metrics.total_candidates ?? 0) - (run.metrics.verified_count ?? 0))}</span>
                  <span><strong>Duration:</strong> {fmtDuration(run.metrics.duration_ms)}</span>
                </div>

                {run.warnings.length > 0 && (
                  <div style={{ padding: '10px 14px', borderRadius: 6, background: 'rgba(245,158,11,0.12)', border: '1px solid rgba(245,158,11,0.3)', color: '#fcd34d', marginBottom: 16, fontSize: 13 }}>
                    {run.warnings.join(' · ')}
                  </div>
                )}

                <div className="ocr-summary-block">
                  <h3>Coverage &amp; Anti-Hallucination Gate</h3>
                  <div className="ocr-stat-grid">
                    <div><div className="ocr-stat-label">Verified Findings</div><div className="ocr-stat-value accent">{run.metrics.verified_count ?? 0}</div></div>
                    <div><div className="ocr-stat-label">Hallucinations Caught</div><div className="ocr-stat-value danger">{Math.max(0, (run.metrics.total_candidates ?? 0) - (run.metrics.verified_count ?? 0))}</div></div>
                    <div><div className="ocr-stat-label">Ungrounded</div><div className="ocr-stat-value">{run.metrics.quarantined_ungrounded ?? 0}</div></div>
                    <div><div className="ocr-stat-label">Citation Drops</div><div className="ocr-stat-value">{run.metrics.quarantined_citation ?? 0}</div></div>
                    <div><div className="ocr-stat-label">Eval / Fact Drops</div><div className="ocr-stat-value">{(run.metrics.quarantined_eval ?? 0) + (run.metrics.quarantined_fact_check ?? 0)}</div></div>
                    <div><div className="ocr-stat-label">Memory Suppressed</div><div className="ocr-stat-value">{run.metrics.suppressed_memory ?? 0}</div></div>
                  </div>
                </div>

                <div className="ocr-summary-block">
                  <h3>Token Usage &amp; Evals</h3>
                  <div className="ocr-stat-grid">
                    <div><div className="ocr-stat-label">Total Tokens</div><div className="ocr-stat-value">{Number(run.metrics.total_tokens || 0).toLocaleString()}</div></div>
                    <div><div className="ocr-stat-label">LLM Calls</div><div className="ocr-stat-value">{Number(run.metrics.llm_calls || 0)}</div></div>
                    <div><div className="ocr-stat-label">Avg Faithfulness</div><div className="ocr-stat-value">{Number(run.metrics.avg_faithfulness || 0).toFixed(2)}</div></div>
                    <div><div className="ocr-stat-label">Avg Groundedness</div><div className="ocr-stat-value">{Number(run.metrics.avg_groundedness || 0).toFixed(2)}</div></div>
                    <div><div className="ocr-stat-label">Observations</div><div className="ocr-stat-value">{run.observations.length}</div></div>
                    <div><div className="ocr-stat-label">OTel Spans</div><div className="ocr-stat-value">{run.spans.length}</div></div>
                  </div>
                </div>

                <div className="ocr-comments-section">
                  <h3>Review Comments ({run.metrics.verified_count ?? 0} verified · {Math.max(0, (run.metrics.total_candidates ?? 0) - (run.metrics.verified_count ?? 0))} quarantined)</h3>

                  <div className="ocr-filter-row">
                    <span className="ocr-filter-label">Gate</span>
                    {(['all', 'verified', 'quarantined'] as const).map((g) => (
                      <button key={g} type="button" className={`ocr-filter-chip ${gateFilter === g ? 'is-active' : ''}`} onClick={() => setGateFilter(g)}>
                        {g === 'all' ? `All (${run.findings.length})` : g === 'verified' ? `Verified (${run.metrics.verified_count ?? 0})` : 'Quarantined'}
                      </button>
                    ))}
                  </div>
                  <div className="ocr-filter-row">
                    <span className="ocr-filter-label">Severity</span>
                    {['all', 'critical', 'high', 'medium', 'low'].map((s) => (
                      <button key={s} type="button" className={`ocr-filter-chip ${sevFilter === s ? 'is-active' : ''}`} onClick={() => setSevFilter(s)}>
                        {s}
                      </button>
                    ))}
                  </div>
                  <div className="ocr-filter-row">
                    <span className="ocr-filter-label">Category</span>
                    {['all', ...Array.from(new Set(run.findings.map((f) => f.category)))].map((c) => (
                      <button key={c} type="button" className={`ocr-filter-chip ${catFilter === c ? 'is-active' : ''}`} onClick={() => setCatFilter(c)}>
                        {c}
                      </button>
                    ))}
                  </div>

                  <div className="ocr-marks-row">
                    <span>{Object.keys(marks).length} marked</span>
                    <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6, cursor: 'pointer' }}>
                      <input
                        type="checkbox"
                        checked={hideMarked}
                        onChange={(e) => {
                          setHideMarked(e.target.checked);
                          try { localStorage.setItem('veripr-viewer-hide-marked', e.target.checked ? '1' : '0'); } catch {}
                        }}
                      />
                      Hide marked
                    </label>
                  </div>

                  {groupedByFile.length === 0 ? (
                    <p style={{ color: '#8b949e', textAlign: 'center', padding: 20 }}>No findings match the current filter.</p>
                  ) : groupedByFile.map(([path, items]) => (
                    <details key={path} open className="ocr-file-group">
                      <summary>
                        <span>{path}</span>
                        <span className="ocr-badge">{items.length} comment{items.length === 1 ? '' : 's'}</span>
                      </summary>
                      <div className="ocr-file-group-body">
                        {items.map((f) => renderFindingCard(f, true))}
                      </div>
                    </details>
                  ))}
                </div>

                <div className="ocr-comments-section">
                  <h3>Files Reviewed ({run.diff_files.length})</h3>
                  {run.diff_files.map((df, i) => {
                    const p = df.new_path && df.new_path !== '/dev/null' ? df.new_path : df.old_path;
                    return (
                      <details key={i} className="ocr-file-group">
                        <summary>
                          <span>{p}</span>
                          <span className="ocr-badge">{df.status} · {df.hunks.length} hunk{df.hunks.length === 1 ? '' : 's'}</span>
                        </summary>
                        <div className="ocr-file-group-body">
                          <pre style={{ margin: 0, padding: 10, borderRadius: 6, background: '#000', fontSize: 12, overflowX: 'auto' }}>{df.raw_diff}</pre>
                        </div>
                      </details>
                    );
                  })}
                </div>
              </>
            ) : (
              <>
                <div className="ocr-comments-section">
                  <h3>Summary &amp; Citation Validation</h3>
                  <p style={{ fontSize: 13, color: '#9da7b3', marginBottom: 10 }}>
                    Summary Citations Valid: <strong>{run.summary_citations_valid ? 'Yes' : 'Flagged'}</strong> · Trace ID: <span className="ocr-mono">{run.trace_id || '-'}</span>
                  </p>
                  <pre style={{ margin: 0, padding: 14, borderRadius: 6, background: '#000', border: '1px solid #21262d', whiteSpace: 'pre-wrap', fontSize: 13 }}>
                    {run.summary_markdown || 'No summary markdown recorded.'}
                  </pre>
                </div>

                <div className="ocr-comments-section">
                  <h3>Evidence &amp; Observation Ledger</h3>
                  <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, marginBottom: 14 }}>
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
                    <div style={{ padding: 14, borderRadius: 6, border: '1px solid #30363d', background: '#000' }}>
                      <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 8 }}>
                        <strong>[[{selectedObs.obs_id}]] · {selectedObs.tool_name}</strong>
                        <span className={`ocr-badge ${selectedObs.ok ? 'verified' : 'quarantined'}`}>{selectedObs.ok ? 'OK' : selectedObs.error_class || 'Error'}</span>
                      </div>
                      <p style={{ fontSize: 12.5, color: '#9da7b3', marginBottom: 8 }}>
                        Target: <span className="ocr-mono">{selectedObs.target}</span> — {selectedObs.summary}
                      </p>
                      <pre style={{ margin: 0, padding: 10, borderRadius: 6, background: '#0d1117', fontSize: 12, maxHeight: 320, overflow: 'auto' }}>
                        {selectedObs.excerpt || selectedObs.summary}
                      </pre>
                    </div>
                  ) : <p style={{ color: '#8b949e' }}>No observations recorded.</p>}
                </div>

                <div className="ocr-comments-section">
                  <h3>OpenTelemetry &amp; Future AGI Trace Waterfall</h3>
                  <div className="ocr-table-scroll">
                    <table className="ocr-table">
                      <thead><tr><th>Span</th><th>Duration</th><th>Status</th><th>Attributes</th></tr></thead>
                      <tbody>
                        {run.spans.map((sp) => (
                          <tr key={sp.span_id}>
                            <td style={{ color: '#f0f6fc', fontWeight: 500 }}>{sp.name}</td>
                            <td><span className="ocr-mono">{Number(sp.duration_ms || 0).toFixed(2)} ms</span></td>
                            <td><span className={`ocr-badge ${sp.status === 'OK' ? 'verified' : 'quarantined'}`}>{sp.status}</span></td>
                            <td><span className="ocr-mono">{JSON.stringify(sp.attributes)}</span></td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>
              </>
            )}
          </section>
        )}

        {/* VIEW 4: SESSION COMPARE */}
        {!loading && isCompareRoute && compareData && (
          <section>
            <div className="ocr-page-heading">
              <Link className="ocr-back-link" to={`/studio/r/${encodeURIComponent(repoId || '')}`} aria-label="Back to sessions"><BackChevron /></Link>
              <h1>Compare Sessions</h1>
            </div>
            <div className="ocr-meta" style={{ marginBottom: 18 }}>
              <span><strong>Before</strong> <span className="ocr-mono">{trunc(compareData.before.run_id, 14)}</span> ({compareData.before.target_label})</span>
              <span><strong>After</strong> <span className="ocr-mono">{trunc(compareData.after.run_id, 14)}</span> ({compareData.after.target_label})</span>
              <span><strong>Mode</strong> <span className="ocr-mono">{compareData.after.mode}</span></span>
            </div>
            {compareData.warning && (
              <div style={{ padding: '10px 14px', borderRadius: 6, background: 'rgba(245,158,11,0.14)', color: '#fcd34d', marginBottom: 16, fontSize: 13 }}>
                {compareData.warning}
              </div>
            )}
            {compareData.buckets.map((b) => (
              <div key={b.key} className={`ocr-compare-bucket ${b.key}`}>
                <h3 style={{ margin: '0 0 12px', fontSize: 15, color: '#f0f6fc' }}>{b.title} ({b.findings.length})</h3>
                {b.findings.length === 0 ? (
                  <p style={{ color: '#8b949e', fontSize: 13 }}>No {b.title.toLowerCase()} findings.</p>
                ) : b.findings.map((f) => renderFindingCard(f, false))}
              </div>
            ))}
          </section>
        )}
        <SetupWizardModal
          open={setupWizardOpen}
          onClose={() => setSetupWizardOpen(false)}
          onSaved={() => {
            apiJson<HealthInfo>('/api/health').then(setHealth).catch(() => {});
          }}
        />
      </main>
      <Footer />
    </div>
  );
}
