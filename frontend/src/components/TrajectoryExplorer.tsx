import React, { useCallback, useEffect, useRef, useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';

export interface TrajectStatus {
  url: string;
  otlp_endpoint: string;
  sdk_installed: boolean;
  binary_installed: boolean;
  binary_path: string;
  data_dir: string;
  reachable: boolean;
  engine: string;
  span_count: number;
  trace_count: number;
  score_count: number;
  branches: Array<{
    branch_id: string;
    name: string;
    parent_branch: string;
    fork_seq?: number;
    merkle_root_pin?: string;
    description?: string;
  }>;
  error: string;
  start_hint: string;
  sql_presets?: Array<{ id: string; label: string; sql: string }>;
}

interface TimelineStep {
  step_index: number;
  kind: string;
  name: string;
  label: string;
  obs_count: number;
  candidate_count: number;
  tokens: number;
  duration_ms: number;
  status: string;
  replayable: boolean;
  attributes: Record<string, unknown>;
}

interface LineageEntry {
  run_id: string;
  branch_name: string;
  model: string;
  parent_run_id: string | null;
  branch_from_step: number | null;
  verified_count: number;
  quarantined_total: number;
  avg_faithfulness: number;
  created_at: string;
}

interface TimelineData {
  run_id: string;
  trace_id: string;
  branch_name: string;
  parent_run_id: string | null;
  branch_from_step: number | null;
  branch_rule_override: string | null;
  trajectdb_live: boolean;
  trajectdb_error: string;
  local_steps: TimelineStep[];
  findings_summary: Array<{
    id: string;
    title: string;
    path: string;
    status: string;
    severity: string;
    rule_matched: string;
    faithfulness: number;
    groundedness: number;
    human_decision: string;
    citations: string[];
    filter_reason: string;
  }>;
  lineage: LineageEntry[];
  trajectdb_timeline: Array<Record<string, unknown>>;
  trajectdb_tree: Record<string, unknown>;
  trajectdb_scores: Array<Record<string, unknown>>;
  trajectdb_cache: Record<string, unknown>;
  sql_presets: Array<{ id: string; label: string; sql: string }>;
}

interface DiffSide {
  run_id: string;
  trace_id: string;
  branch_name: string;
  branch_from_step?: number | null;
  branch_rule_override?: string | null;
  model: string;
  verified_count: number;
  quarantined_total: number;
  avg_faithfulness: number;
  avg_groundedness: number;
  tokens: number;
  duration_ms: number;
  findings_count: number;
}

interface DiffFinding {
  id: string;
  title: string;
  path: string;
  status: string;
  severity: string;
  category: string;
  rule_matched: string;
  content: string;
  anchor?: { start_line?: number; anchored?: boolean };
  eval_verdict?: { faithfulness_score?: number; engine?: string };
}

interface TrajectoryDiffPayload {
  base: DiffSide;
  branch: DiffSide;
  deltas: {
    verified_delta: number;
    quarantined_delta: number;
    faithfulness_delta: number;
    tokens_delta: number;
    duration_ms_delta: number;
  };
  only_base: DiffFinding[];
  only_branch: DiffFinding[];
  status_changed: Array<{ base: DiffFinding; branch: DiffFinding }>;
  unchanged: DiffFinding[];
  merkle_diff?: { summary?: string; detail?: Record<string, unknown> };
}

interface QueryResultPayload {
  columns: string[];
  rows: Array<Record<string, unknown> | unknown[]>;
  row_count: number;
  elapsed_ms: number;
  segments_scanned?: number;
  segments_pruned?: number;
  text?: string;
}

interface Props {
  runId?: string;
  repoId?: string;
  repoPath?: string;
  defaultModel?: string;
  fallbackModel?: string;
  onBranchCreated?: () => void;
  onOpenRun?: (targetRunId: string) => void;
}

import { apiFetch, apiJson } from '../lib/api';

function kindBadgeClass(kind: string, status: string): string {
  if (status === 'ERROR') return 'quarantined';
  if (kind === 'EVAL' || kind === 'AGENT') return 'verified';
  if (kind === 'HUMAN' || kind === 'GUARDRAIL') return 'warn';
  return '';
}

export default function TrajectoryExplorer({
  runId,
  repoId,
  defaultModel,
  fallbackModel,
  onBranchCreated,
  onOpenRun,
}: Props) {
  const navigate = useNavigate();

  const [tdbStatus, setTdbStatus] = useState<TrajectStatus | null>(null);
  const [timeline, setTimeline] = useState<TimelineData | null>(null);
  const [loading, setLoading] = useState(false);
  const [errMsg, setErrMsg] = useState('');
  const [notice, setNotice] = useState('');

  // SQL Console state
  const [sqlText, setSqlText] = useState('');
  const [sqlResult, setSqlResult] = useState<QueryResultPayload | null>(null);
  const sqlResultRef = useRef<QueryResultPayload | null>(null);
  sqlResultRef.current = sqlResult;
  const [sqlErr, setSqlErr] = useState('');
  const [sqlBusy, setSqlBusy] = useState(false);

  // Branching / Counterfactual state
  const [fromStep, setFromStep] = useState(0);
  const [branchModel, setBranchModel] = useState(defaultModel || '');
  const [rulePreset, setRulePreset] = useState('');
  const [promptOverride, setPromptOverride] = useState('');
  const [branchBusy, setBranchBusy] = useState(false);
  const [branchLogs, setBranchLogs] = useState<string[]>([]);
  const [diffResult, setDiffResult] = useState<TrajectoryDiffPayload | null>(null);
  const [demoQuestion, setDemoQuestion] = useState('');

  const refreshSeq = useRef(0);
  const sqlSeqRef = useRef(0);
  const branchAbortRef = useRef<AbortController | null>(null);

  const refreshData = useCallback(async () => {
    const seq = ++refreshSeq.current;
    setLoading(true);
    setErrMsg('');
    try {
      const stPromise = apiJson<TrajectStatus>('/api/trajectdb/status');
      const tlPromise = runId ? apiJson<TimelineData>(`/api/trajectories/${encodeURIComponent(runId)}/timeline`) : Promise.resolve(null);
      const [st, tl] = await Promise.all([stPromise, tlPromise]);
      if (seq !== refreshSeq.current) return;
      setTdbStatus(st);
      setTimeline(tl);
      const presets = tl?.sql_presets || st.sql_presets || [];
      const initialSql = presets[0]?.sql || 'SELECT trace_id, model, conversation_id, status, duration_ms FROM spans LIMIT 25';
      setSqlText((prev) => prev || initialSql);
      if (st.reachable && !sqlResultRef.current) {
        try {
          const initialQueryRes = await apiJson<QueryResultPayload>('/api/trajectdb/query', {
            method: 'POST',
            body: JSON.stringify({ sql: initialSql }),
          });
          if (seq !== refreshSeq.current) return;
          setSqlResult(initialQueryRes);
        } catch {}
      }
      if (tl?.parent_run_id && runId) {
        try {
          const d = await apiJson<TrajectoryDiffPayload>(
            `/api/trajectories/diff?base=${encodeURIComponent(tl.parent_run_id)}&branch=${encodeURIComponent(runId)}`,
          );
          if (seq !== refreshSeq.current) return;
          setDiffResult(d);
        } catch {}
      }
    } catch (err) {
      if (seq !== refreshSeq.current) return;
      setErrMsg(err instanceof Error ? err.message : 'Failed to load TrajectDB explorer');
    } finally {
      if (seq === refreshSeq.current) setLoading(false);
    }
  }, [runId]);

  useEffect(() => {
    refreshData();
    return () => {
      branchAbortRef.current?.abort();
      branchAbortRef.current = null;
    };
  }, [refreshData]);

  useEffect(() => {
    if (defaultModel && !branchModel) setBranchModel(defaultModel);
  }, [defaultModel, branchModel]);

  async function handleStartTrajectDB() {
    setErrMsg('');
    setNotice('Starting local TrajectDB engine on 127.0.0.1:4318…');
    try {
      await apiJson('/api/trajectdb/start', { method: 'POST' });
      await apiJson('/api/trajectdb/sync', { method: 'POST' });
      setNotice('TrajectDB engine online and synced with SQLite review runs.');
      await refreshData();
    } catch (err) {
      setNotice('');
      setErrMsg(err instanceof Error ? err.message : 'Failed to start TrajectDB');
    }
  }

  async function handleSyncRuns() {
    setErrMsg('');
    try {
      const res = await apiJson<{ total: number; synced: number; failed: number }>('/api/trajectdb/sync', { method: 'POST' });
      setNotice(`Synced ${res.synced}/${res.total} runs into TrajectDB.`);
      await refreshData();
    } catch (err) {
      setErrMsg(err instanceof Error ? err.message : 'Sync failed');
    }
  }

  async function handleRunSql(customSql?: string) {
    const q = (customSql ?? sqlText).trim();
    if (!q) return;
    if (customSql) setSqlText(customSql);
    const seq = ++sqlSeqRef.current;
    setSqlBusy(true);
    setSqlErr('');
    try {
      const res = await apiJson<QueryResultPayload>('/api/trajectdb/query', {
        method: 'POST',
        body: JSON.stringify({ sql: q }),
      });
      if (seq !== sqlSeqRef.current) return;
      setSqlResult(res);
    } catch (err) {
      if (seq !== sqlSeqRef.current) return;
      setSqlResult(null);
      setSqlErr(err instanceof Error ? err.message : 'SQL query failed');
    } finally {
      if (seq === sqlSeqRef.current) setSqlBusy(false);
    }
  }

  async function handleBranchExecute(opts?: { step?: number; model?: string; rule?: string; prompt?: string }) {
    if (!runId) return;
    branchAbortRef.current?.abort();
    const ac = new AbortController();
    branchAbortRef.current = ac;

    const targetStep = opts?.step ?? fromStep;
    const targetModel = (opts?.model ?? branchModel).trim() || undefined;
    const targetRule = (opts?.rule ?? rulePreset).trim() || undefined;
    const targetPrompt = (opts?.prompt ?? promptOverride).trim() || undefined;

    setBranchBusy(true);
    setErrMsg('');
    setNotice('');
    setDemoQuestion('');
    setBranchLogs([`Forking trajectory at Step ${targetStep} (model=${targetModel || 'inherit'}, rule=${targetRule || 'inherit'})…`]);

    try {
      const res = await apiFetch(`/api/trajectories/${encodeURIComponent(runId)}/branch/stream`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          from_step: targetStep,
          model: targetModel,
          rule_preset: targetRule,
          prompt_override: targetPrompt,
        }),
        signal: ac.signal,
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
      let payloadOut: { run: Record<string, unknown>; diff: TrajectoryDiffPayload } | null = null;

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
          let evt = 'message';
          let dataStr = '';
          for (const ln of block.split('\n')) {
            if (ln.startsWith('event:')) evt = ln.slice(6).trim();
            else if (ln.startsWith('data:')) dataStr += ln.slice(5).trim();
          }
          if (!dataStr) continue;
          let obj: Record<string, unknown>;
          try {
            obj = JSON.parse(dataStr) as Record<string, unknown>;
          } catch {
            await reader.cancel();
            throw new Error('Malformed branch event received from stream.');
          }
          if (evt === 'step') {
            const st = String(obj.stage || '');
            const line = st === 'round'
              ? `llm.round #${obj.round}`
              : st === 'tool'
                ? `tool.${obj.name}(${obj.target || ''})`
                : st === 'eval'
                  ? `eval ${obj.finding_id} -> ${obj.status} (${Number(obj.faithfulness || 0).toFixed(2)})`
                  : JSON.stringify(obj);
            setBranchLogs((prev) => [...prev.slice(-10), line]);
          } else if (evt === 'complete') {
            payloadOut = obj as unknown as { run: Record<string, unknown>; diff: TrajectoryDiffPayload };
          } else if (evt === 'error') {
            throw new Error(String(obj.detail || 'Counterfactual branch failed'));
          }
        }
      }

      if (ac.signal.aborted) return;
      if (!payloadOut) throw new Error('Branch stream ended without completion payload.');
      setDiffResult(payloadOut.diff);
      setNotice(`Completed live counterfactual branch ${payloadOut.diff.branch.branch_name} (${payloadOut.diff.branch.run_id}).`);
      await refreshData();
      onBranchCreated?.();
    } catch (err) {
      if (ac.signal.aborted || (err instanceof DOMException && err.name === 'AbortError')) return;
      setErrMsg(err instanceof Error ? err.message : 'Counterfactual branch failed');
    } finally {
      if (branchAbortRef.current === ac) {
        branchAbortRef.current = null;
        setBranchBusy(false);
      }
    }
  }

  async function handleRunDemo(useCurrentRun: boolean) {
    setBranchBusy(true);
    setErrMsg('');
    setNotice('');
    setBranchLogs([
      useCurrentRun && runId
        ? 'Running real counterfactual experiment on current session (default vs strict security_api.md)…'
        : 'Running live standalone counterfactual PR experiment (Baseline default rules vs Strict security_api.md)…',
    ]);
    try {
      const res = await apiJson<{
        question: string;
        base_run: { run_id: string; repo_path: string };
        branch_run: { run_id: string; repo_path: string };
        diff: TrajectoryDiffPayload;
      }>('/api/trajectories/counterfactual-demo', {
        method: 'POST',
        body: JSON.stringify({
          run_id: useCurrentRun && runId ? runId : null,
          alt_model: branchModel.trim() || null,
          rule_preset: 'security_api.md',
        }),
      });
      setDemoQuestion(res.question);
      setDiffResult(res.diff);
      setNotice(`Counterfactual demo finished: baseline ${res.diff.base.run_id} vs branch ${res.diff.branch.run_id}.`);
      await refreshData();
      onBranchCreated?.();
    } catch (err) {
      setErrMsg(err instanceof Error ? err.message : 'Counterfactual demo failed');
    } finally {
      setBranchBusy(false);
    }
  }

  async function handleCompareLineage(otherRunId: string) {
    if (!runId) return;
    try {
      const d = await apiJson<TrajectoryDiffPayload>(
        `/api/trajectories/diff?base=${encodeURIComponent(runId)}&branch=${encodeURIComponent(otherRunId)}`,
      );
      setDiffResult(d);
    } catch (err) {
      setErrMsg(err instanceof Error ? err.message : 'Diff failed');
    }
  }

  const presets = timeline?.sql_presets || tdbStatus?.sql_presets || [];
  const treeText = typeof timeline?.trajectdb_tree?.text === 'string'
    ? timeline.trajectdb_tree.text
    : '';

  return (
    <div className="ocr-tdb-wrap">
      {/* Honest TrajectDB Status Banner */}
      <div className="ocr-tdb-banner">
        <div className="ocr-tdb-status-left">
          <span className={`ocr-status-dot ${tdbStatus?.reachable ? 'ready' : ''}`} />
          <div>
            <div style={{ fontSize: 13.5, fontWeight: 600, color: '#f0f6fc' }}>
              TrajectDB Trajectory Layer ·{' '}
              {tdbStatus === null
                ? 'Checking…'
                : tdbStatus.reachable
                  ? `Connected (${tdbStatus.engine || 'trajectdb'})`
                  : 'Offline (Degraded to SQLite History)'}
            </div>
            <div style={{ fontSize: 12, color: '#8b949e', marginTop: 2 }}>
              {tdbStatus?.reachable ? (
                <>
                  OTLP <span className="ocr-mono">{tdbStatus.otlp_endpoint}</span> ·{' '}
                  {tdbStatus.span_count} spans · {tdbStatus.trace_count} traces · {tdbStatus.score_count} eval/HITL scores · {tdbStatus.branches.length} CoW branches
                </>
              ) : (
                tdbStatus?.error || tdbStatus?.start_hint || 'Server unreachable'
              )}
            </div>
          </div>
        </div>

        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
          {!tdbStatus?.reachable && tdbStatus?.binary_installed && (
            <button type="button" className="ocr-btn ocr-btn-primary" onClick={handleStartTrajectDB}>
              Start Local TrajectDB
            </button>
          )}
          {tdbStatus?.reachable && (
            <button type="button" className="ocr-btn" onClick={handleSyncRuns}>
              Sync SQLite Runs
            </button>
          )}
          <button type="button" className="ocr-btn" onClick={refreshData} disabled={loading}>
            Refresh
          </button>
        </div>
      </div>

      {notice && (
        <div className="ocr-tdb-alert ok">{notice}</div>
      )}
      {errMsg && (
        <div className="ocr-tdb-alert err">{errMsg}</div>
      )}

      {/* Counterfactual Demo Banner */}
      <div className="ocr-comments-section">
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', flexWrap: 'wrap', gap: 12 }}>
          <div>
            <h3 style={{ marginBottom: 4 }}>Counterfactual Experiment</h3>
            <p style={{ margin: 0, fontSize: 13, color: '#9da7b3' }}>
              &ldquo;What would VeriPR have concluded using a different model or rule set?&rdquo; — executes real VeriPR runs, forks checkpoints on TrajectDB CoW branches, and diffs verified findings side-by-side.
            </p>
          </div>
          <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
            {runId && (
              <button
                type="button"
                className="ocr-btn"
                disabled={branchBusy}
                onClick={() => handleRunDemo(true)}
              >
                {branchBusy ? 'Running Live Branch…' : 'What If: Strict Security Rules (This PR)'}
              </button>
            )}
            <button
              type="button"
              className="ocr-btn ocr-btn-primary"
              disabled={branchBusy}
              onClick={() => handleRunDemo(false)}
            >
              {branchBusy ? 'Running Live Demo…' : 'Run Counterfactual Demo'}
            </button>
          </div>
        </div>

        {branchLogs.length > 0 && (
          <div className="ocr-stream-box">
            {branchLogs.map((ln, idx) => (
              <div key={idx} className="ocr-stream-line">
                <span className="ocr-stream-idx">{idx + 1}.</span> {ln}
              </div>
            ))}
          </div>
        )}
      </div>

      {/* Session Timeline + Live Forking Workbench */}
      {runId && timeline && (
        <div className="ocr-tdb-grid">
          <div className="ocr-comments-section" style={{ marginBottom: 0 }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 12, gap: 8, flexWrap: 'wrap' }}>
              <h3 style={{ margin: 0 }}>Lifecycle Timeline · <span className="ocr-mono">{timeline.branch_name}</span></h3>
              {timeline.parent_run_id && repoId && (
                <Link
                  className="ocr-btn"
                  to={`/studio/r/${encodeURIComponent(repoId)}/${encodeURIComponent(timeline.parent_run_id)}?tab=trajectory`}
                >
                  Parent ({timeline.parent_run_id.slice(0, 10)})
                </Link>
              )}
            </div>

            {timeline.lineage.length > 0 && (
              <div style={{ marginBottom: 14, display: 'flex', flexWrap: 'wrap', gap: 6, alignItems: 'center' }}>
                <span style={{ fontSize: 11.5, color: '#8b949e', fontWeight: 600 }}>Lineage:</span>
                {timeline.lineage.map((ln) => (
                  <div key={ln.run_id} style={{ display: 'inline-flex', gap: 4, alignItems: 'center' }}>
                    {repoId ? (
                      <Link
                        className="ocr-filter-chip"
                        to={`/studio/r/${encodeURIComponent(repoId)}/${encodeURIComponent(ln.run_id)}?tab=trajectory`}
                      >
                        {ln.branch_name} ({ln.verified_count} verified · {ln.model})
                      </Link>
                    ) : (
                      <span className="ocr-filter-chip">{ln.branch_name}</span>
                    )}
                    <button
                      type="button"
                      className="ocr-btn"
                      style={{ height: 24, fontSize: 11, padding: '0 8px' }}
                      onClick={() => handleCompareLineage(ln.run_id)}
                    >
                      Diff
                    </button>
                  </div>
                ))}
              </div>
            )}

            <div className="ocr-timeline-list">
              {timeline.local_steps.map((st) => (
                <div key={`${st.step_index}-${st.name}`} className={`ocr-timeline-row ${fromStep === st.step_index ? 'is-selected' : ''}`}>
                  <div className="ocr-timeline-step">#{st.step_index}</div>
                  <div className="ocr-timeline-body">
                    <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, alignItems: 'center' }}>
                      <span className={`ocr-badge ${kindBadgeClass(st.kind, st.status)}`}>{st.kind}</span>
                      <span className="ocr-mono">{st.name}</span>
                      {st.duration_ms > 0 && <span className="ocr-mono">{st.duration_ms.toFixed(1)}ms</span>}
                      {st.tokens > 0 && <span className="ocr-mono">{st.tokens} tok</span>}
                      {st.obs_count > 0 && <span className="ocr-mono">{st.obs_count} obs</span>}
                    </div>
                    <div style={{ fontSize: 12.5, color: '#c9d1d9', marginTop: 4 }}>{st.label}</div>
                  </div>
                  {st.replayable && (
                    <button
                      type="button"
                      className={`ocr-btn ${fromStep === st.step_index ? 'ocr-btn-primary' : ''}`}
                      style={{ height: 28, fontSize: 11.5 }}
                      onClick={() => setFromStep(st.step_index)}
                    >
                      {fromStep === st.step_index ? 'Selected' : 'Fork Here'}
                    </button>
                  )}
                </div>
              ))}
            </div>

            {treeText && (
              <details style={{ marginTop: 12 }}>
                <summary style={{ fontSize: 12, color: '#3fb950', cursor: 'pointer' }}>
                  TrajectDB ATQL Call Tree (trace {timeline.trace_id.slice(0, 12)})
                </summary>
                <pre style={{ marginTop: 6, padding: 10, borderRadius: 6, background: '#000', border: '1px solid #21262d', fontSize: 11.5, overflowX: 'auto' }}>
                  {treeText}
                </pre>
              </details>
            )}
          </div>

          {/* Right Panel: Real Counterfactual Fork Workbench */}
          <div className="ocr-comments-section" style={{ marginBottom: 0 }}>
            <h3>Branch &amp; Re-Run from Step #{fromStep}</h3>
            <p style={{ fontSize: 12.5, color: '#8b949e', marginTop: -6, marginBottom: 12 }}>
              Step {fromStep === 0 ? '0 re-runs from rule resolution across the full diff' : `${fromStep} preserves exact observations up to checkpoint #${fromStep} and executes remaining agent turns live`}.
            </p>

            <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
              <div className="ocr-field">
                <label>Checkpoint Step Index</label>
                <input
                  type="number"
                  min={0}
                  value={fromStep}
                  onChange={(e) => setFromStep(Math.max(0, Number(e.target.value || 0)))}
                />
              </div>

              <div className="ocr-field">
                <label>Counterfactual Model</label>
                <input
                  value={branchModel}
                  onChange={(e) => setBranchModel(e.target.value)}
                  placeholder={defaultModel || 'gemini-3.5-flash-lite'}
                />
                <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, marginTop: 6 }}>
                  {[defaultModel, fallbackModel, 'gemini-3.5-flash', 'gemini-3.5-flash-lite', 'openrouter/free']
                    .filter((m, idx, arr): m is string => Boolean(m && arr.indexOf(m) === idx))
                    .map((m) => (
                      <button
                        key={m}
                        type="button"
                        className={`ocr-filter-chip ${branchModel === m ? 'is-active' : ''}`}
                        onClick={() => setBranchModel(m)}
                      >
                        {m}
                      </button>
                    ))}
                </div>
              </div>

              <div className="ocr-field">
                <label>Team Rule Set Override</label>
                <select value={rulePreset} onChange={(e) => setRulePreset(e.target.value)}>
                  <option value="">Keep original path rules</option>
                  <option value="security_api.md">security_api.md (Strict OWASP &amp; API Audit)</option>
                  <option value="python.md">python.md (Python correctness &amp; resource safety)</option>
                  <option value="typescript.md">typescript.md (TypeScript strict checks)</option>
                  <option value="default.md">default.md (General lightweight review)</option>
                </select>
              </div>

              <div className="ocr-field">
                <label>Counterfactual Review Focus (Optional)</label>
                <textarea
                  rows={3}
                  className="ocr-textarea"
                  value={promptOverride}
                  onChange={(e) => setPromptOverride(e.target.value)}
                  placeholder="e.g. Check strictly for auth bypasses, SQL injection, and error leaks."
                />
              </div>

              <div style={{ display: 'flex', gap: 8 }}>
                <button
                  type="button"
                  className="ocr-btn ocr-btn-primary"
                  style={{ height: 36, flex: 1 }}
                  disabled={branchBusy}
                  onClick={() => handleBranchExecute()}
                >
                  {branchBusy ? 'Executing Live Counterfactual Re-Run…' : `Execute Live Branch from Step #${fromStep}`}
                </button>
                {branchBusy && (
                  <button
                    type="button"
                    className="ocr-btn ocr-btn-danger"
                    style={{ height: 36 }}
                    onClick={() => {
                      branchAbortRef.current?.abort();
                      branchAbortRef.current = null;
                      setBranchBusy(false);
                      setNotice('Cancelled counterfactual branch.');
                    }}
                  >
                    Cancel
                  </button>
                )}
              </div>
            </div>

            {timeline.trajectdb_scores.length > 0 && (
              <div style={{ marginTop: 16, paddingTop: 14, borderTop: '1px solid #21262d' }}>
                <div style={{ fontSize: 12, fontWeight: 600, color: '#f0f6fc', marginBottom: 8 }}>
                  Recorded TrajectDB Scores ({timeline.trajectdb_scores.length})
                </div>
                <div style={{ maxHeight: 170, overflowY: 'auto', fontSize: 12 }}>
                  {timeline.trajectdb_scores.map((sc, idx) => (
                    <div key={idx} style={{ display: 'flex', justifyContent: 'space-between', padding: '4px 0', borderBottom: '1px solid #21262d' }}>
                      <span className="ocr-mono">{String(sc.name || '')}</span>
                      <span>
                        <strong style={{ color: '#3fb950' }}>{String(sc.score ?? '')}</strong>{' '}
                        <span style={{ color: '#8b949e' }}>({String(sc.source || '')})</span>
                      </span>
                    </div>
                  ))}
                </div>
              </div>
            )}
          </div>
        </div>
      )}

      {/* Side-by-Side Counterfactual Branch Diff */}
      {diffResult && (
        <div className="ocr-comments-section" style={{ marginTop: 20 }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 10, marginBottom: 12 }}>
            <div>
              <h3 style={{ margin: 0 }}>Side-by-Side Branch Diff</h3>
              {demoQuestion && <div style={{ fontSize: 13, color: '#3fb950', marginTop: 4 }}>{demoQuestion}</div>}
            </div>
            <button
              type="button"
              className="ocr-btn"
              onClick={() => {
                if (onOpenRun) {
                  onOpenRun(diffResult.branch.run_id);
                } else if (repoId) {
                  navigate(`/studio/r/${encodeURIComponent(repoId)}/${encodeURIComponent(diffResult.branch.run_id)}?tab=trajectory`);
                }
              }}
              disabled={!repoId && !onOpenRun}
            >
              Inspect Branch Session ({diffResult.branch.run_id.slice(0, 12)})
            </button>
          </div>

          <div className="ocr-stat-grid" style={{ marginBottom: 14 }}>
            <div>
              <div className="ocr-stat-label">Baseline ({diffResult.base.branch_name})</div>
              <div className="ocr-stat-value">{diffResult.base.verified_count} verified</div>
              <div style={{ fontSize: 11.5, color: '#8b949e', marginTop: 4 }}>{diffResult.base.model}</div>
            </div>
            <div>
              <div className="ocr-stat-label">Counterfactual ({diffResult.branch.branch_name})</div>
              <div className="ocr-stat-value accent">{diffResult.branch.verified_count} verified</div>
              <div style={{ fontSize: 11.5, color: '#8b949e', marginTop: 4 }}>{diffResult.branch.model}</div>
            </div>
            <div>
              <div className="ocr-stat-label">Verified Delta</div>
              <div className={`ocr-stat-value ${diffResult.deltas.verified_delta > 0 ? 'accent' : ''}`}>
                {diffResult.deltas.verified_delta >= 0 ? `+${diffResult.deltas.verified_delta}` : diffResult.deltas.verified_delta}
              </div>
            </div>
            <div>
              <div className="ocr-stat-label">Avg Faithfulness Delta</div>
              <div className="ocr-stat-value">
                {diffResult.deltas.faithfulness_delta >= 0 ? `+${diffResult.deltas.faithfulness_delta.toFixed(2)}` : diffResult.deltas.faithfulness_delta.toFixed(2)}
              </div>
            </div>
            <div>
              <div className="ocr-stat-label">Token Delta</div>
              <div className="ocr-stat-value">
                {diffResult.deltas.tokens_delta >= 0 ? `+${diffResult.deltas.tokens_delta}` : diffResult.deltas.tokens_delta}
              </div>
            </div>
          </div>

          {diffResult.merkle_diff?.summary && (
            <div style={{ marginBottom: 14, padding: '8px 12px', borderRadius: 6, background: '#000', border: '1px solid #21262d', fontSize: 12, fontFamily: 'ui-monospace, Menlo, monospace', color: '#9da7b3' }}>
              {diffResult.merkle_diff.summary}
            </div>
          )}

          <div className="ocr-tdb-grid">
            <div className="ocr-compare-bucket new" style={{ marginBottom: 0 }}>
              <h4 style={{ margin: '0 0 10px', color: '#f0f6fc', fontSize: 14 }}>
                New Conclusions on Counterfactual Branch ({diffResult.only_branch.length})
              </h4>
              {diffResult.only_branch.length === 0 ? (
                <p style={{ fontSize: 12.5, color: '#8b949e', margin: 0 }}>No additional findings added on this branch.</p>
              ) : diffResult.only_branch.map((f) => (
                <div key={f.id} className="ocr-comment-card">
                  <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', marginBottom: 6 }}>
                    <span className={`ocr-badge ${f.status === 'verified' ? 'verified' : 'quarantined'}`}>{f.status}</span>
                    <span className="ocr-badge">{f.severity}</span>
                    <span className="ocr-mono">{f.path}{f.anchor?.start_line ? `:L${f.anchor.start_line}` : ''}</span>
                    <span className="ocr-badge">rule: {f.rule_matched}</span>
                  </div>
                  <div style={{ fontWeight: 600, color: '#f0f6fc', fontSize: 13.5, marginBottom: 4 }}>{f.title}</div>
                  <p style={{ margin: 0, fontSize: 12.5, color: '#c9d1d9' }}>{f.content}</p>
                </div>
              ))}
            </div>

            <div className="ocr-compare-bucket resolved" style={{ marginBottom: 0 }}>
              <h4 style={{ margin: '0 0 10px', color: '#f0f6fc', fontSize: 14 }}>
                Only on Baseline ({diffResult.only_base.length}) · Status Changed ({diffResult.status_changed.length})
              </h4>
              {diffResult.only_base.length === 0 && diffResult.status_changed.length === 0 ? (
                <p style={{ fontSize: 12.5, color: '#8b949e', margin: 0 }}>All baseline conclusions persisted cleanly.</p>
              ) : (
                <>
                  {diffResult.only_base.map((f) => (
                    <div key={f.id} className="ocr-comment-card">
                      <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', marginBottom: 6 }}>
                        <span className="ocr-badge warn">dropped on branch</span>
                        <span className="ocr-mono">{f.path}{f.anchor?.start_line ? `:L${f.anchor.start_line}` : ''}</span>
                      </div>
                      <div style={{ fontWeight: 600, color: '#f0f6fc', fontSize: 13.5 }}>{f.title}</div>
                    </div>
                  ))}
                  {diffResult.status_changed.map((pair, idx) => (
                    <div key={idx} className="ocr-comment-card">
                      <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', marginBottom: 6 }}>
                        <span className="ocr-badge">{pair.base.status} -&gt; {pair.branch.status}</span>
                        <span className="ocr-mono">{pair.branch.path}</span>
                      </div>
                      <div style={{ fontWeight: 600, color: '#f0f6fc', fontSize: 13.5 }}>{pair.branch.title}</div>
                    </div>
                  ))}
                </>
              )}
            </div>
          </div>
        </div>
      )}

      {/* Live TrajectDB SQL / ATQL Query Console */}
      <div className="ocr-comments-section" style={{ marginTop: 20 }}>
        <h3>Live TrajectDB SQL &amp; ATQL History Console</h3>
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, marginBottom: 10 }}>
          {presets.map((p) => (
            <button
              key={p.id}
              type="button"
              disabled={sqlBusy}
              className={`ocr-filter-chip ${sqlText.trim() === p.sql.trim() ? 'is-active' : ''}`}
              onClick={() => handleRunSql(p.sql)}
            >
              {p.label}
            </button>
          ))}
        </div>

        <textarea
          rows={3}
          className="ocr-textarea"
          value={sqlText}
          onChange={(e) => setSqlText(e.target.value)}
          placeholder="SELECT step_index, kind, name, model, status, duration_ms FROM spans ORDER BY start_ns DESC LIMIT 25"
        />

        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginTop: 10, gap: 10, flexWrap: 'wrap' }}>
          <button
            type="button"
            className="ocr-btn ocr-btn-primary"
            disabled={sqlBusy || !tdbStatus?.reachable}
            onClick={() => handleRunSql()}
          >
            {sqlBusy ? 'Querying TrajectDB…' : 'Execute SQL / ATQL'}
          </button>
          {sqlResult && (
            <span style={{ fontSize: 12, color: '#8b949e', fontFamily: 'ui-monospace, Menlo, monospace' }}>
              {sqlResult.row_count} row(s) in {Number(sqlResult.elapsed_ms || 0).toFixed(2)}ms · segments scanned: {sqlResult.segments_scanned ?? 0}
            </span>
          )}
        </div>

        {sqlErr && (
          <div className="ocr-tdb-alert err" style={{ marginTop: 10 }}>{sqlErr}</div>
        )}

        {sqlResult?.text && (
          <pre style={{ marginTop: 12, padding: 12, borderRadius: 6, background: '#000', border: '1px solid #21262d', fontSize: 12, overflowX: 'auto' }}>
            {sqlResult.text}
          </pre>
        )}

        {sqlResult && sqlResult.rows.length > 0 && (
          <div className="ocr-table-scroll" style={{ marginTop: 12 }}>
            <table className="ocr-table">
              <thead>
                <tr>
                  {sqlResult.columns.map((c) => <th key={c}>{c}</th>)}
                </tr>
              </thead>
              <tbody>
                {sqlResult.rows.map((row, idx) => (
                  <tr key={idx}>
                    {sqlResult.columns.map((col, colIdx) => {
                      const val = Array.isArray(row) ? row[colIdx] : (row as Record<string, unknown>)[col];
                      const rendered = typeof val === 'object' && val !== null ? JSON.stringify(val) : String(val ?? '');
                      return <td key={`${col}-${colIdx}`}><span className="ocr-mono">{rendered}</span></td>;
                    })}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}
