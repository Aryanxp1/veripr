import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { Link, useLocation, useNavigate, useParams, useSearchParams } from 'react-router-dom';
import Navbar from '../components/Navbar';
import Footer from '../components/Footer';
import '../styles/studio.css';

interface HealthInfo {
  ok: boolean;
  has_llm_key: boolean;
  has_future_agi_keys: boolean;
  model: string;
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
  metrics: Record<string, number>;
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
    reasons: string[];
  };
  status: string;
  human_decision: string;
  filter_reason: string;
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
  rules_matched: Record<string, string>;
  diff_files: DiffFileItem[];
  findings: FindingItem[];
  observations: ObservationItem[];
  spans: SpanItem[];
  summary_markdown: string;
  summary_citations_valid: boolean;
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

async function apiJson<T>(url: string, opts?: RequestInit): Promise<T> {
  const res = await fetch(url, { headers: { 'Content-Type': 'application/json' }, ...opts });
  const text = await res.text();
  let parsed: unknown = {};
  try { parsed = text ? JSON.parse(text) : {}; } catch { parsed = { detail: text }; }
  if (!res.ok) {
    const detail = (parsed as { detail?: string })?.detail || `HTTP ${res.status}`;
    throw new Error(detail);
  }
  return parsed as T;
}

function fmtDate(iso?: string) {
  if (!iso) return '-';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString(undefined, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' });
}

function fmtDuration(ms?: number) {
  const v = Number(ms || 0);
  if (!v) return '-';
  return v < 1000 ? `${Math.round(v)}ms` : `${(v / 1000).toFixed(2)}s`;
}

function trunc(s: string, n = 14) {
  return s.length > n ? s.slice(0, n) : s;
}

export default function StudioPage() {
  const { repoId, runId } = useParams<{ repoId?: string; runId?: string }>();
  const location = useLocation();
  const [searchParams, setSearchParams] = useSearchParams();
  const navigate = useNavigate();

  const isCompareRoute = Boolean(repoId && location.pathname.endsWith('/compare'));

  const [health, setHealth] = useState<HealthInfo | null>(null);
  const [launcherOpen, setLauncherOpen] = useState(false);
  const [repoInput, setRepoInput] = useState('');
  const [modeInput, setModeInput] = useState<'workspace' | 'staged' | 'range' | 'commit'>('workspace');
  const [baseRef, setBaseRef] = useState('');
  const [headRef, setHeadRef] = useState('');
  const [commitRef, setCommitRef] = useState('');
  const [prRef, setPrRef] = useState('');
  const [modelInput, setModelInput] = useState('');
  const [runningReview, setRunningReview] = useState(false);
  const [launcherStatus, setLauncherStatus] = useState('');
  const [launcherErr, setLauncherErr] = useState('');

  // Repositories view state
  const [repos, setRepos] = useState<RepoEntry[]>([]);
  const [repoSearch, setRepoSearch] = useState('');

  // Sessions view state
  const [currentRepo, setCurrentRepo] = useState<RepoEntry | null>(null);
  const [sessions, setSessions] = useState<SessionSummary[]>([]);

  // Session detail state
  const [run, setRun] = useState<ReviewRun | null>(null);
  const [gateFilter, setGateFilter] = useState<'all' | 'verified' | 'quarantined'>('verified');
  const [sevFilter, setSevFilter] = useState('all');
  const [catFilter, setCatFilter] = useState('all');
  const [hideMarked, setHideMarked] = useState(() => {
    try { return localStorage.getItem('veripr-viewer-hide-marked') === '1'; } catch { return false; }
  });
  const [marks, setMarks] = useState<Record<string, string>>({});
  const [selectedObsId, setSelectedObsId] = useState('');

  // Compare view state
  const [compareData, setCompareData] = useState<CompareResponse | null>(null);

  const [loading, setLoading] = useState(false);
  const [errorMsg, setErrorMsg] = useState('');

  const activeTab = searchParams.get('tab') === 'analysis' ? 'analysis' : 'review';

  useEffect(() => {
    apiJson<HealthInfo>('/api/health').then(setHealth).catch(() => setHealth(null));
  }, []);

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
        const requestedObs = searchParams.get('evidence');
        setSelectedObsId(requestedObs || runRes.observations[0]?.obs_id || '');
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

  async function handleStartReview() {
    setRunningReview(true);
    setLauncherErr('');
    setLauncherStatus('Running agent + quote anchor + Future AGI TraceAI & Evals…');
    try {
      const created = await apiJson<ReviewRun>('/api/review', {
        method: 'POST',
        body: JSON.stringify({
          repo_path: repoInput.trim() || '.',
          mode: modeInput,
          base_ref: baseRef.trim() || null,
          head_ref: headRef.trim() || null,
          commit: commitRef.trim() || null,
          pr_ref: prRef.trim() || null,
          model: modelInput.trim() || null,
        }),
      });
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
    const reason = decision === 'rejected'
      ? (window.prompt('Optional note saved to repo memory:') ?? 'Dismissed by reviewer')
      : 'Approved by reviewer';
    const updated = await apiJson<ReviewRun>(`/api/runs/${encodeURIComponent(run.run_id)}/findings/${encodeURIComponent(findingId)}/decision`, {
      method: 'POST',
      body: JSON.stringify({ decision, reason }),
    });
    setRun(updated);
  }

  async function handleApplyPatch(findingId: string) {
    if (!run) return;
    const res = await apiJson<{ ok: boolean; message: string; run: ReviewRun }>(`/api/runs/${encodeURIComponent(run.run_id)}/findings/${encodeURIComponent(findingId)}/apply`, {
      method: 'POST',
    });
    window.alert(res.message || 'Patch applied.');
    setRun(res.run);
  }

  async function handlePostGithub() {
    if (!run) return;
    const inferred = run.target_label.startsWith('github:') ? run.target_label.replace(/^github:/, '') : prRef.trim();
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

  function jumpToObservation(obsId: string) {
    setSelectedObsId(obsId);
    setSearchParams({ tab: 'analysis', evidence: obsId });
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
    return (
      <article key={f.id} className="s-comment-card">
        <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 6, marginBottom: 8 }}>
          <span className={`s-badge ${isVerified ? 'verified' : 'quarantined'}`}>{f.status}</span>
          <span className="s-badge">{f.severity}</span>
          <span className="s-badge">{f.category}</span>
          <span className="s-code-inline">
            {a.anchored ? `L${a.start_line}${a.end_line > a.start_line ? `–${a.end_line}` : ''} · ${a.anchor_side}` : `${f.path} (unanchored)`}
          </span>
          <span className="s-badge">rule: {f.rule_matched}</span>
          <span className="s-badge">faithfulness {Number(ev.faithfulness_score || 0).toFixed(2)}</span>
          {f.patch_valid !== null && <span className="s-badge">{f.patch_valid ? 'patch check OK' : 'patch invalid'}</span>}
          {isVerified && <span className="s-badge warn">HITL: {f.human_decision}</span>}
          {marks[f.id] && <span className="s-badge verified">{marks[f.id]}</span>}
        </div>

        <div style={{ fontSize: 15, fontWeight: 600, color: '#fff', marginBottom: 6, display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'center' }}>
          <span>{f.title}</span>
          {(f.citations || []).map((c) => (
            obsMap.has(c) && run ? (
              <button key={c} type="button" className="s-obs-cite" onClick={() => jumpToObservation(c)}>
                [[{c}]]
              </button>
            ) : (
              <span key={c} className="s-code-inline">[[{c}]]</span>
            )
          ))}
        </div>

        <p style={{ fontSize: 13.5, lineHeight: '22px', color: 'rgba(255,255,255,0.8)', whiteSpace: 'pre-wrap' }}>{f.content}</p>

        {!isVerified && f.filter_reason && (
          <div style={{ marginTop: 10, padding: '8px 12px', borderRadius: 6, background: 'rgba(248, 81, 73, 0.14)', color: '#fca5a5', fontSize: 12.5 }}>
            <strong>Blocked ({f.status}):</strong> {f.filter_reason}
          </div>
        )}

        {(f.existing_code || f.suggestion_code) && (
          <div className="s-code-panels">
            {f.existing_code && (
              <div className="s-code-box existing">
                <div className="s-code-box-head">Existing Code</div>
                <pre>
                  {f.existing_code.split('\n').map((line, idx) => (
                    <div key={idx} className="s-code-line">
                      <span className="s-line-no">{startLine + idx}</span>
                      <span>{line}</span>
                    </div>
                  ))}
                </pre>
              </div>
            )}
            {f.suggestion_code && (
              <div className="s-code-box suggestion">
                <div className="s-code-box-head">Suggested Change</div>
                <pre><code>{f.suggestion_code}</code></pre>
              </div>
            )}
          </div>
        )}

        {f.patch_diff && (
          <details style={{ marginTop: 10 }}>
            <summary style={{ fontSize: 12, color: '#2BDE5E', cursor: 'pointer' }}>
              View Unified Patch ({f.patch_valid ? 'git apply --check OK' : 'preview'})
            </summary>
            <pre style={{ marginTop: 6, padding: 10, borderRadius: 6, background: '#000', border: '1px solid rgba(255,255,255,0.1)', fontSize: 12, overflowX: 'auto' }}>
              {f.patch_diff}
            </pre>
          </details>
        )}

        {interactiveHitl && (
          <div style={{ display: 'flex', justifyContent: 'space-between', flexWrap: 'wrap', gap: 8, marginTop: 12 }}>
            <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
              {isVerified && (
                <>
                  <button type="button" className="s-btn" onClick={() => handleHitlDecision(f.id, 'approved')}>Approve</button>
                  <button type="button" className="s-btn danger" onClick={() => handleHitlDecision(f.id, 'rejected')}>Reject (Memory)</button>
                  {f.patch_diff && (
                    <button
                      type="button"
                      className="s-btn primary"
                      disabled={!(f.human_decision === 'approved' && f.patch_valid)}
                      onClick={() => handleApplyPatch(f.id)}
                    >
                      Apply Patch
                    </button>
                  )}
                </>
              )}
            </div>
            <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
              <button type="button" className="s-btn" onClick={() => updateMark(f.id, 'fixed')}>Mark fixed</button>
              <button type="button" className="s-btn" onClick={() => updateMark(f.id, 'ignored')}>Ignore</button>
              <button type="button" className="s-btn" onClick={() => updateMark(f.id, '')}>Clear</button>
            </div>
          </div>
        )}
      </article>
    );
  }

  return (
    <div className="studio-shell">
      <Navbar />
      <div className="studio-wrap">
        {/* Top Studio Breadcrumb & Actions */}
        <div className="studio-topbar">
          <div className="studio-crumbs">
            <Link to="/studio">VeriPR Studio</Link>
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

          <div className="studio-actions">
            <span className={`studio-pill ${health?.has_llm_key ? 'ok' : ''}`}>
              {health
                ? `${health.model} · ${health.has_llm_key ? 'LLM Ready' : 'Eval / Local'} · ${health.has_future_agi_keys ? 'TraceAI Cloud' : 'OTel Local'}`
                : 'Backend status unavailable'}
            </span>
            <button type="button" className="s-btn primary" onClick={() => setLauncherOpen((v) => !v)}>
              {launcherOpen ? 'Close Launcher' : '+ New Review'}
            </button>
          </div>
        </div>

        {/* Review Launcher Drawer */}
        {launcherOpen && (
          <section className="launcher-box" aria-label="Launch Grounded Review">
            <div className="launcher-grid">
              <div className="launcher-field">
                <label>Local Git Repo Path</label>
                <input value={repoInput} onChange={(e) => setRepoInput(e.target.value)} placeholder="C:\Users\...\repo" />
              </div>
              <div className="launcher-field">
                <label>Diff Mode</label>
                <select value={modeInput} onChange={(e) => setModeInput(e.target.value as typeof modeInput)}>
                  <option value="workspace">workspace (vs HEAD)</option>
                  <option value="staged">staged</option>
                  <option value="range">range (base..head)</option>
                  <option value="commit">commit</option>
                </select>
              </div>
              {modeInput === 'range' && (
                <>
                  <div className="launcher-field"><label>Base Ref</label><input value={baseRef} onChange={(e) => setBaseRef(e.target.value)} placeholder="main" /></div>
                  <div className="launcher-field"><label>Head Ref</label><input value={headRef} onChange={(e) => setHeadRef(e.target.value)} placeholder="HEAD" /></div>
                </>
              )}
              {modeInput === 'commit' && (
                <div className="launcher-field"><label>Commit SHA</label><input value={commitRef} onChange={(e) => setCommitRef(e.target.value)} placeholder="HEAD~1" /></div>
              )}
              <div className="launcher-field">
                <label>GitHub PR (optional)</label>
                <input value={prRef} onChange={(e) => setPrRef(e.target.value)} placeholder="owner/repo#123 or URL" />
              </div>
              <div className="launcher-field">
                <label>Model Override (optional)</label>
                <input value={modelInput} onChange={(e) => setModelInput(e.target.value)} placeholder="default from .env" />
              </div>
            </div>
            <div style={{ display: 'flex', alignItems: 'center', gap: 12, marginTop: 14, flexWrap: 'wrap' }}>
              <button type="button" className="s-btn primary" disabled={runningReview} onClick={handleStartReview}>
                {runningReview ? 'Running Verification Gate…' : 'Run Grounded Review'}
              </button>
              {launcherStatus && <span style={{ fontSize: 13, color: '#2BDE5E' }}>{launcherStatus}</span>}
              {launcherErr && <span style={{ fontSize: 13, color: '#fca5a5' }}>{launcherErr}</span>}
            </div>
          </section>
        )}

        {errorMsg && (
          <div style={{ padding: 16, borderRadius: 8, border: '1px solid rgba(248,81,73,0.45)', background: 'rgba(248,81,73,0.1)', color: '#fca5a5', marginBottom: 18 }}>
            {errorMsg}
          </div>
        )}

        {loading && (
          <div style={{ padding: '48px 0', textAlign: 'center', color: 'rgba(255,255,255,0.5)' }}>Loading…</div>
        )}

        {/* VIEW 1: REPOSITORIES */}
        {!loading && !repoId && (
          <section>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 12, marginBottom: 16, flexWrap: 'wrap' }}>
              <h1 style={{ fontSize: 22, fontWeight: 600, margin: 0 }}>Repositories</h1>
              <input
                className="s-input"
                style={{ maxWidth: 260 }}
                placeholder="Search repositories…"
                value={repoSearch}
                onChange={(e) => setRepoSearch(e.target.value)}
              />
            </div>
            <div className="s-table-wrap">
              <table className="s-table">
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
                    <tr><td colSpan={5} style={{ textAlign: 'center', padding: 32, color: 'rgba(255,255,255,0.45)' }}>No review runs yet. Use "+ New Review" above to start.</td></tr>
                  ) : filteredRepos.map((r) => (
                    <tr key={r.repo_id}>
                      <td>
                        <Link to={`/studio/r/${encodeURIComponent(r.repo_id)}`} style={{ fontWeight: 600, color: '#fff' }}>{r.repo_name}</Link>
                        <div style={{ fontSize: 12, color: 'rgba(255,255,255,0.45)', fontFamily: 'monospace' }}>{r.repo_path}</div>
                      </td>
                      <td>{r.session_count}</td>
                      <td>
                        <span className="s-badge verified">{r.verified_total} verified</span>{' '}
                        <span className="s-badge quarantined">{r.quarantined_total} caught</span>
                      </td>
                      <td>{fmtDate(r.last_modified)}</td>
                      <td><Link to={`/studio/r/${encodeURIComponent(r.repo_id)}/${encodeURIComponent(r.latest_run_id)}`} style={{ color: '#2BDE5E', fontWeight: 600 }}>Check</Link></td>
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
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 12, marginBottom: 16, flexWrap: 'wrap' }}>
              <h1 style={{ fontSize: 22, fontWeight: 600, margin: 0 }}>{currentRepo?.repo_name || 'Sessions'}</h1>
              <button type="button" className="s-btn primary" onClick={() => setLauncherOpen(true)}>
                Review {currentRepo?.repo_name}
              </button>
            </div>
            <div className="s-table-wrap">
              <table className="s-table">
                <thead>
                  <tr>
                    <th>Session ID</th>
                    <th>Target</th>
                    <th>Mode</th>
                    <th>Model</th>
                    <th>Files</th>
                    <th>Findings</th>
                    <th>Faithfulness</th>
                    <th>Duration</th>
                    <th>Started</th>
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
                        <td><Link to={`/studio/r/${encodeURIComponent(repoId)}/${encodeURIComponent(s.run_id)}`} style={{ color: '#2BDE5E', fontFamily: 'monospace' }}>{trunc(s.run_id, 16)}</Link></td>
                        <td><span className="s-code-inline">{s.target_label}</span></td>
                        <td>{s.mode}</td>
                        <td>{s.model}</td>
                        <td>{m.files_changed ?? 0}</td>
                        <td>
                          <span className="s-badge verified">{ver} verified</span>{' '}
                          {caught > 0 && <span className="s-badge quarantined">{caught} caught</span>}
                        </td>
                        <td>{Number(m.avg_faithfulness || 0).toFixed(2)}</td>
                        <td>{fmtDuration(m.duration_ms)}</td>
                        <td>{fmtDate(s.created_at)}</td>
                        <td>
                          {s.previous_run_id ? (
                            <Link to={`/studio/r/${encodeURIComponent(repoId)}/compare?before=${encodeURIComponent(s.previous_run_id)}&after=${encodeURIComponent(s.run_id)}`} style={{ color: '#2BDE5E', fontWeight: 600 }}>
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
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 12, flexWrap: 'wrap', marginBottom: 12 }}>
              <div>
                <h1 style={{ fontSize: 22, fontWeight: 600, margin: '0 0 6px 0' }}>Session {run.run_id}</h1>
                <div style={{ display: 'flex', flexWrap: 'wrap', gap: '8px 18px', fontSize: 13, color: 'rgba(255,255,255,0.65)' }}>
                  <span><strong>CWD:</strong> <span className="s-code-inline">{run.repo_path}</span></span>
                  <span><strong>Target:</strong> <span className="s-code-inline">{run.target_label}</span></span>
                  <span><strong>Model:</strong> <span className="s-code-inline">{run.model}</span></span>
                  <span><strong>Eval Engine:</strong> <span className="s-code-inline">{run.eval_engine}</span></span>
                  <span><strong>Trace:</strong> <span className="s-code-inline">{run.trace_id || '-'}</span></span>
                </div>
              </div>
              <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                <a className="s-btn" href={`/api/runs/${encodeURIComponent(run.run_id)}/export`} download>Export HTML</a>
                <button type="button" className="s-btn primary" onClick={handlePostGithub}>Post Approved to GitHub PR</button>
              </div>
            </div>

            <div className="s-tabs">
              <button type="button" className="s-tab" aria-current={activeTab === 'review' ? 'page' : undefined} onClick={() => setSearchParams({})}>
                Review
              </button>
              <button type="button" className="s-tab" aria-current={activeTab === 'analysis' ? 'page' : undefined} onClick={() => setSearchParams({ tab: 'analysis' })}>
                Analysis &amp; Traces ({run.observations.length} obs · {run.spans.length} spans)
              </button>
            </div>

            {activeTab === 'review' ? (
              <>
                <div className="s-stats-grid">
                  <div><div className="s-stat-label">Verified Findings</div><div className="s-stat-val green">{run.metrics.verified_count ?? 0}</div></div>
                  <div><div className="s-stat-label">Hallucinations Caught</div><div className="s-stat-val red">{Math.max(0, (run.metrics.total_candidates ?? 0) - (run.metrics.verified_count ?? 0))}</div></div>
                  <div><div className="s-stat-label">Avg Faithfulness</div><div className="s-stat-val">{Number(run.metrics.avg_faithfulness || 0).toFixed(2)}</div></div>
                  <div><div className="s-stat-label">Files Changed</div><div className="s-stat-val">{run.metrics.files_changed ?? 0}</div></div>
                  <div><div className="s-stat-label">Total Tokens</div><div className="s-stat-val">{Number(run.metrics.total_tokens || 0).toLocaleString()}</div></div>
                  <div><div className="s-stat-label">Duration</div><div className="s-stat-val">{fmtDuration(run.metrics.duration_ms)}</div></div>
                </div>

                <div className="s-section">
                  <h2 style={{ fontSize: 16, fontWeight: 600, margin: '0 0 14px 0' }}>
                    Review Comments ({run.metrics.verified_count ?? 0} verified · {Math.max(0, (run.metrics.total_candidates ?? 0) - (run.metrics.verified_count ?? 0))} quarantined)
                  </h2>

                  <div className="s-filter-row">
                    <span className="s-filter-label">Gate</span>
                    {(['all', 'verified', 'quarantined'] as const).map((g) => (
                      <button key={g} type="button" className={`s-chip ${gateFilter === g ? 'is-active' : ''}`} onClick={() => setGateFilter(g)}>
                        {g === 'all' ? 'All Candidates' : g === 'verified' ? 'Verified' : 'Quarantined Hallucinations'}
                      </button>
                    ))}
                  </div>

                  <div className="s-filter-row">
                    <span className="s-filter-label">Severity</span>
                    {['all', 'critical', 'high', 'medium', 'low'].map((s) => (
                      <button key={s} type="button" className={`s-chip ${sevFilter === s ? 'is-active' : ''}`} onClick={() => setSevFilter(s)}>
                        {s}
                      </button>
                    ))}
                  </div>

                  <div className="s-filter-row" style={{ marginBottom: 16 }}>
                    <span className="s-filter-label">Category</span>
                    {['all', ...Array.from(new Set(run.findings.map((f) => f.category)))].map((c) => (
                      <button key={c} type="button" className={`s-chip ${catFilter === c ? 'is-active' : ''}`} onClick={() => setCatFilter(c)}>
                        {c}
                      </button>
                    ))}
                    <label style={{ marginLeft: 'auto', fontSize: 12.5, display: 'inline-flex', alignItems: 'center', gap: 6, cursor: 'pointer', color: 'rgba(255,255,255,0.72)' }}>
                      <input
                        type="checkbox"
                        checked={hideMarked}
                        onChange={(e) => {
                          setHideMarked(e.target.checked);
                          try { localStorage.setItem('veripr-viewer-hide-marked', e.target.checked ? '1' : '0'); } catch {}
                        }}
                      />
                      Hide marked ({Object.keys(marks).length})
                    </label>
                  </div>

                  {groupedByFile.length === 0 ? (
                    <p style={{ color: 'rgba(255,255,255,0.45)', textAlign: 'center', padding: 24 }}>No comments match the selected filters.</p>
                  ) : groupedByFile.map(([path, items]) => (
                    <details key={path} open style={{ marginBottom: 14, border: '1px solid rgba(255,255,255,0.1)', borderRadius: 8, padding: 12, background: 'rgba(255,255,255,0.02)' }}>
                      <summary style={{ cursor: 'pointer', fontWeight: 600, fontFamily: 'monospace', fontSize: 13.5, marginBottom: 10 }}>
                        {path} <span style={{ color: 'rgba(255,255,255,0.45)', fontWeight: 400 }}>({items.length})</span>
                      </summary>
                      {items.map((f) => renderFindingCard(f, true))}
                    </details>
                  ))}
                </div>

                <div className="s-section">
                  <h2 style={{ fontSize: 16, fontWeight: 600, margin: '0 0 12px 0' }}>Files Reviewed ({run.diff_files.length})</h2>
                  {run.diff_files.map((df, i) => {
                    const p = df.new_path && df.new_path !== '/dev/null' ? df.new_path : df.old_path;
                    return (
                      <details key={i} style={{ marginBottom: 8, border: '1px solid rgba(255,255,255,0.1)', borderRadius: 8, padding: 10 }}>
                        <summary style={{ cursor: 'pointer', fontFamily: 'monospace', fontSize: 13 }}>
                          {p} <span className="s-badge">{df.status}</span> ({df.hunks.length} hunks)
                        </summary>
                        <pre style={{ marginTop: 8, padding: 10, borderRadius: 6, background: '#000', fontSize: 12, overflowX: 'auto' }}>{df.raw_diff}</pre>
                      </details>
                    );
                  })}
                </div>
              </>
            ) : (
              <>
                <div className="s-section">
                  <h2 style={{ fontSize: 16, fontWeight: 600, margin: '0 0 10px 0' }}>Summary Evaluation</h2>
                  <p style={{ fontSize: 13, color: 'rgba(255,255,255,0.6)', marginBottom: 12 }}>
                    Summary Citations Valid: <strong>{run.summary_citations_valid ? 'Yes' : 'Flagged'}</strong> · Trace ID: <span className="s-code-inline">{run.trace_id || '-'}</span>
                  </p>
                  <pre style={{ padding: 14, borderRadius: 8, background: '#000', border: '1px solid rgba(255,255,255,0.12)', whiteSpace: 'pre-wrap', fontSize: 13 }}>
                    {run.summary_markdown || 'No summary markdown generated.'}
                  </pre>
                </div>

                <div className="s-section">
                  <h2 style={{ fontSize: 16, fontWeight: 600, margin: '0 0 12px 0' }}>Evidence &amp; Observation Ledger ([[obs-xxxxxx]])</h2>
                  <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, marginBottom: 16 }}>
                    {run.observations.map((o) => (
                      <button
                        key={o.obs_id}
                        type="button"
                        className={`s-chip ${selectedObs?.obs_id === o.obs_id ? 'is-active' : ''}`}
                        onClick={() => setSelectedObsId(o.obs_id)}
                      >
                        {o.obs_id} · {o.tool_name}
                      </button>
                    ))}
                  </div>
                  {selectedObs ? (
                    <div style={{ padding: 14, borderRadius: 8, border: '1px solid rgba(255,255,255,0.14)', background: '#000' }}>
                      <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 8 }}>
                        <strong>[[{selectedObs.obs_id}]] · {selectedObs.tool_name}</strong>
                        <span className={`s-badge ${selectedObs.ok ? 'verified' : 'quarantined'}`}>{selectedObs.ok ? 'OK' : selectedObs.error_class || 'Error'}</span>
                      </div>
                      <p style={{ fontSize: 12.5, color: 'rgba(255,255,255,0.65)', marginBottom: 8 }}>
                        Target: <span className="s-code-inline">{selectedObs.target}</span> — {selectedObs.summary}
                      </p>
                      <pre style={{ margin: 0, padding: 10, borderRadius: 6, background: '#0d1117', fontSize: 12, maxHeight: 320, overflow: 'auto' }}>
                        {selectedObs.excerpt || selectedObs.summary}
                      </pre>
                    </div>
                  ) : <p style={{ color: 'rgba(255,255,255,0.45)' }}>No observations recorded.</p>}
                </div>

                <div className="s-section">
                  <h2 style={{ fontSize: 16, fontWeight: 600, margin: '0 0 12px 0' }}>Future AGI TraceAI &amp; OpenTelemetry Waterfall</h2>
                  <div className="s-table-wrap">
                    <table className="s-table">
                      <thead><tr><th>Span</th><th>Duration</th><th>Status</th><th>Attributes</th></tr></thead>
                      <tbody>
                        {run.spans.map((sp) => (
                          <tr key={sp.span_id}>
                            <td style={{ fontWeight: 600, color: '#fff' }}>{sp.name}</td>
                            <td style={{ fontFamily: 'monospace' }}>{Number(sp.duration_ms || 0).toFixed(2)} ms</td>
                            <td><span className={`s-badge ${sp.status === 'OK' ? 'verified' : 'quarantined'}`}>{sp.status}</span></td>
                            <td><span className="s-code-inline">{JSON.stringify(sp.attributes)}</span></td>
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
            <h1 style={{ fontSize: 22, fontWeight: 600, margin: '0 0 10px 0' }}>Compare Sessions</h1>
            <p style={{ fontSize: 13, color: 'rgba(255,255,255,0.6)', marginBottom: 16 }}>
              Before: <span className="s-code-inline">{trunc(compareData.before.run_id, 16)}</span> ({compareData.before.target_label}) vs After: <span className="s-code-inline">{trunc(compareData.after.run_id, 16)}</span> ({compareData.after.target_label})
            </p>
            {compareData.warning && (
              <div style={{ padding: '10px 14px', borderRadius: 6, background: 'rgba(245,158,11,0.14)', color: '#fcd34d', marginBottom: 16, fontSize: 13 }}>
                {compareData.warning}
              </div>
            )}
            {compareData.buckets.map((b) => (
              <div key={b.key} className={`s-compare-bucket ${b.key}`}>
                <h2 style={{ fontSize: 16, fontWeight: 600, margin: '0 0 12px 0' }}>{b.title} ({b.findings.length})</h2>
                {b.findings.length === 0 ? (
                  <p style={{ color: 'rgba(255,255,255,0.45)', fontSize: 13 }}>No {b.title.toLowerCase()} findings.</p>
                ) : b.findings.map((f) => renderFindingCard(f, false))}
              </div>
            ))}
          </section>
        )}
      </div>
      <Footer />
    </div>
  );
}
