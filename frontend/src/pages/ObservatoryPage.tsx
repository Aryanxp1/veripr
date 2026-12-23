import React, { useCallback, useEffect, useState } from 'react';
import Navbar from '../components/Navbar';
import Footer from '../components/Footer';
import { apiFetch } from '../lib/api';
import '../styles/studio.css';

interface ObservatoryStats {
  total_traces: number;
  total_spans: number;
  columnar_segments: number;
  merkle_dedup_savings_ratio?: number;
  merkle_unique_chunks: number;
  merkle_dedup_message_refs: number;
  eval_scores_count: number;
  experiments_count: number;
  datasets_count: number;
  fulltext_terms: number;
  vector_nodes: number;
  last_lsn: number;
  flushed_lsn: number;
  pii_redactions_total: number;
}

interface AutocompletePayload {
  tables?: string[];
  columns?: Array<{ name: string; type: string }>;
  attributes?: Array<{ key: string; non_null_rows: number }>;
  terms?: Array<{ term: string; doc_freq: number }>;
}

interface QueryPayload {
  columns: string[];
  rows: Array<Record<string, unknown> | unknown[]>;
  row_count: number;
  elapsed_ms: number;
  segments_scanned?: number;
  segments_pruned?: number;
  text?: string;
  error?: string;
}

interface BranchSummary {
  branch_id: string;
  name: string;
  parent_branch: string;
  fork_seq?: number;
  merkle_root_pin?: string;
  description?: string;
}

type ObsSection = 'console' | 'traces' | 'branches' | 'clusters' | 'connect';
type TraceSubTab = 'tree' | 'cache' | 'replay';

const SQL_PRESETS = [
  {
    label: 'VeriPR Spans',
    sql: "SELECT trace_id, step_index, kind, name, model, conversation_id AS branch, status, ROUND(duration_ms, 2) AS ms FROM spans WHERE name NOT LIKE 'fastapi.%' AND name NOT LIKE 'GET %' AND name NOT LIKE 'POST %' ORDER BY start_ns DESC LIMIT 30",
  },
  {
    label: 'Traces',
    sql: 'SELECT trace_id, agent_name, experiment_id, span_count, ROUND(duration_ms, 2) AS duration_ms, cost_usd, error_count FROM traces ORDER BY duration_ms DESC LIMIT 25',
  },
  {
    label: 'Cost by Model',
    sql: "SELECT model, COUNT(*) AS calls, SUM(cost_usd) AS total_cost, ROUND(P95(duration_ms), 2) AS p95_ms FROM spans WHERE kind = 'LLM' GROUP BY model ORDER BY calls DESC",
  },
  {
    label: 'Eval & HITL Scores',
    sql: 'SELECT trace_id, name, ROUND(value_num, 4) AS score, source, rationale, experiment_id FROM scores LIMIT 30',
  },
  {
    label: 'Prompt Cache',
    sql: 'SELECT trace_id, turns, total_tokens, reusable_tokens, reuse_pct, cache_busts FROM prompt_cache_stats ORDER BY total_tokens DESC',
  },
  {
    label: 'Conversations',
    sql: 'SELECT conversation_id, user_id, trace_count, span_count, cost_usd, avg_score FROM conversations ORDER BY span_count DESC LIMIT 25',
  },
  {
    label: 'RL Lineage',
    sql: 'SHOW LINEAGE',
  },
  {
    label: 'Mine DPO',
    sql: 'MINE DPO PAIRS MIN_MARGIN 0.3',
  },
  {
    label: 'Show Tables',
    sql: 'SHOW TABLES',
  },
  {
    label: 'Engine Stats',
    sql: 'STATS',
  },
];

const CONNECT_CARDS = [
  {
    id: 'otlp',
    title: 'OTLP / HTTP Traces',
    desc: 'Zero-SDK OpenTelemetry ingestion (JSON or Protobuf).',
    cmd: 'export OTEL_EXPORTER_OTLP_ENDPOINT="http://127.0.0.1:4318"',
  },
  {
    id: 'pg',
    title: 'PostgreSQL Wire',
    desc: 'Connect psql, DBeaver, Grafana, or psycopg directly.',
    cmd: 'psql "host=127.0.0.1 port=5432 dbname=trajectdb user=admin"',
  },
  {
    id: 'ch',
    title: 'ClickHouse HTTP',
    desc: 'Drop-in HTTP SQL endpoint for scripts and dashboards.',
    cmd: 'curl "http://127.0.0.1:4318/?query=SELECT+model,COUNT(*)+FROM+spans+GROUP+BY+model"',
  },
  {
    id: 'auto',
    title: 'Autocomplete Catalog',
    desc: 'Live schema, attribute keys, and full-text term discovery.',
    cmd: 'curl "http://127.0.0.1:4318/api/v1/autocomplete?prefix=model"',
  },
  {
    id: 'mcp',
    title: 'Streamable MCP Server',
    desc: 'Connect coding agents directly to trajectory memory.',
    cmd: 'POST http://127.0.0.1:4318/mcp',
  },
];

async function apiReq<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await apiFetch(url, init);
  const text = await res.text();
  let parsed: unknown = {};
  try {
    parsed = text ? JSON.parse(text) : {};
  } catch {
    parsed = { error: text };
  }
  const errObj = parsed as { error?: string; detail?: string };
  if (!res.ok || errObj?.error) {
    throw new Error(errObj?.error || errObj?.detail || `HTTP ${res.status}`);
  }
  return parsed as T;
}

function sqlSingleQuote(val: string): string {
  return `'${val.replace(/'/g, "''")}'`;
}

export default function ObservatoryPage({ standalonePort4318 = false }: { standalonePort4318?: boolean }) {
  const [section, setSection] = useState<ObsSection>('console');
  const [traceSubTab, setTraceSubTab] = useState<TraceSubTab>('tree');
  const [stats, setStats] = useState<ObservatoryStats | null>(null);
  const [offlineErr, setOfflineErr] = useState('');
  const [notice, setNotice] = useState('');
  const [busyAction, setBusyAction] = useState('');

  // Console state
  const [acInput, setAcInput] = useState('');
  const [acData, setAcData] = useState<AutocompletePayload | null>(null);
  const [sqlText, setSqlText] = useState(SQL_PRESETS[0].sql);
  const [sqlRes, setSqlRes] = useState<QueryPayload | null>(null);
  const [sqlErr, setSqlErr] = useState('');
  const [sqlBusy, setSqlBusy] = useState(false);

  // Trace Inspector state
  const [traceIdInput, setTraceIdInput] = useState('');
  const [replayStep, setReplayStep] = useState(1);
  const [traceTreeOut, setTraceTreeOut] = useState<Record<string, unknown> | null>(null);
  const [traceCacheOut, setTraceCacheOut] = useState<Record<string, unknown> | null>(null);
  const [replayOut, setReplayOut] = useState<Record<string, unknown> | null>(null);
  const [traceErr, setTraceErr] = useState('');

  // Branches & Diffs state
  const [branches, setBranches] = useState<BranchSummary[]>([]);
  const [diffBaseBranch, setDiffBaseBranch] = useState('main');
  const [diffTargetBranch, setDiffTargetBranch] = useState('');
  const [branchDiffOut, setBranchDiffOut] = useState<Record<string, unknown> | null>(null);
  const [expA, setExpA] = useState('main');
  const [expB, setExpB] = useState('');
  const [expMetric, setExpMetric] = useState('avg_faithfulness');
  const [expDiffOut, setExpDiffOut] = useState<Record<string, unknown> | null>(null);
  const [branchErr, setBranchErr] = useState('');

  // Search & Clusters state
  const [hybridInput, setHybridInput] = useState('SQL injection security');
  const [clusterOut, setClusterOut] = useState<unknown>(null);
  const [clusterTitle, setClusterTitle] = useState('');
  const [clusterErr, setClusterErr] = useState('');

  const refreshStats = useCallback(async () => {
    setOfflineErr('');
    try {
      const [s, ac, br] = await Promise.all([
        apiReq<ObservatoryStats>('/api/v1/stats'),
        apiReq<AutocompletePayload>(`/api/v1/autocomplete?prefix=${encodeURIComponent(acInput.trim())}&limit=8`).catch(() => null),
        apiReq<{ branches?: BranchSummary[] }>('/api/v1/branches').catch(() => ({ branches: [] })),
      ]);
      setStats(s);
      if (ac) setAcData(ac);
      const list = br.branches || [];
      setBranches(list);
      if (list.length > 0 && !diffTargetBranch) {
        setDiffTargetBranch(list[0].name);
        setExpB(list[0].name);
      }
    } catch (err) {
      setStats(null);
      setOfflineErr(err instanceof Error ? err.message : 'TrajectDB unreachable');
    }
  }, [acInput, diffTargetBranch]);

  const executeSql = useCallback(async (queryToRun?: string) => {
    const q = (queryToRun ?? sqlText).trim();
    if (!q) return;
    if (queryToRun) setSqlText(queryToRun);
    setSqlBusy(true);
    setSqlErr('');
    try {
      const res = await apiReq<QueryPayload>('/api/v1/query', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ query: q }),
      });
      setSqlRes(res);
      const firstRow = res.rows?.[0];
      if (!traceIdInput && firstRow && !Array.isArray(firstRow) && typeof firstRow.trace_id === 'string') {
        setTraceIdInput(firstRow.trace_id);
      }
    } catch (err) {
      setSqlRes(null);
      setSqlErr(err instanceof Error ? err.message : 'Query failed');
    } finally {
      setSqlBusy(false);
    }
  }, [sqlText, traceIdInput]);

  useEffect(() => {
    refreshStats();
    executeSql(SQL_PRESETS[0].sql);
    // Load initial live stats and spans on mount.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      apiReq<AutocompletePayload>(`/api/v1/autocomplete?prefix=${encodeURIComponent(acInput.trim())}&limit=8`)
        .then(setAcData)
        .catch(() => {});
    }, 150);
    return () => window.clearTimeout(timer);
  }, [acInput]);

  function showNotice(msg: string) {
    setNotice(msg);
    window.setTimeout(() => setNotice((curr) => (curr === msg ? '' : curr)), 4000);
  }

  async function copyText(text: string, label: string) {
    try {
      await navigator.clipboard.writeText(text);
      showNotice(`${label} copied.`);
    } catch {
      setOfflineErr(`Could not copy ${label}.`);
    }
  }

  async function handleStartTrajectDB() {
    setBusyAction('start');
    setOfflineErr('');
    try {
      await apiReq('/api/trajectdb/start', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' });
      showNotice('TrajectDB started on 127.0.0.1:4318.');
      await refreshStats();
      await executeSql(SQL_PRESETS[0].sql);
    } catch (err) {
      setOfflineErr(err instanceof Error ? err.message : 'Could not start TrajectDB');
    } finally {
      setBusyAction('');
    }
  }

  async function handleSyncRuns() {
    setBusyAction('sync');
    setOfflineErr('');
    try {
      const res = await apiReq<{ synced?: number; message?: string }>('/api/trajectdb/sync', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: '{}',
      });
      showNotice(res.message || `Synced ${res.synced ?? 0} run(s) into TrajectDB.`);
      await refreshStats();
      await executeSql(SQL_PRESETS[0].sql);
    } catch (err) {
      setOfflineErr(err instanceof Error ? err.message : 'Could not sync SQLite runs');
    } finally {
      setBusyAction('');
    }
  }

  async function handleCompact() {
    setBusyAction('compact');
    try {
      await apiReq('/api/v1/admin/compact', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' });
      showNotice('Compacted columnar segments & Merkle index.');
      await refreshStats();
    } catch (err) {
      setOfflineErr(err instanceof Error ? err.message : 'Compaction failed');
    } finally {
      setBusyAction('');
    }
  }

  async function inspectTrace(overrideTid?: string) {
    const tid = (overrideTid ?? traceIdInput).trim();
    if (!tid) return;
    if (overrideTid) setTraceIdInput(overrideTid);
    setSection('traces');
    setTraceSubTab('tree');
    setTraceErr('');
    setReplayOut(null);
    try {
      const enc = encodeURIComponent(tid);
      const [tr, ca] = await Promise.all([
        apiReq<Record<string, unknown>>(`/api/v1/traces/${enc}/tree`),
        apiReq<Record<string, unknown>>(`/api/v1/traces/${enc}/cache`),
      ]);
      setTraceTreeOut(tr);
      setTraceCacheOut(ca);
    } catch (err) {
      setTraceTreeOut(null);
      setTraceCacheOut(null);
      setTraceErr(err instanceof Error ? err.message : 'Trace lookup failed');
    }
  }

  async function handleCreateReplay() {
    const tid = traceIdInput.trim();
    if (!tid) return;
    setTraceErr('');
    try {
      const plan = await apiReq<Record<string, unknown>>(
        `/api/v1/replay/${encodeURIComponent(tid)}/${encodeURIComponent(String(replayStep))}`,
        { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' },
      );
      setReplayOut(plan);
      setTraceSubTab('replay');
    } catch (err) {
      setTraceErr(err instanceof Error ? err.message : 'Replay plan creation failed');
    }
  }

  async function handleBranchDiff() {
    if (!diffTargetBranch.trim()) return;
    setBranchErr('');
    try {
      const d = await apiReq<Record<string, unknown>>('/api/v1/branches/diff', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ base: diffBaseBranch.trim() || 'main', target: diffTargetBranch.trim() }),
      });
      setBranchDiffOut(d);
    } catch (err) {
      setBranchErr(err instanceof Error ? err.message : 'Branch diff failed');
    }
  }

  async function handleExperimentDiff() {
    if (!expA.trim() || !expB.trim()) return;
    setBranchErr('');
    try {
      const d = await apiReq<Record<string, unknown>>('/api/v1/experiments/diff', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ exp_a: expA.trim(), exp_b: expB.trim(), metric: expMetric.trim() || 'avg_faithfulness' }),
      });
      setExpDiffOut(d);
    } catch (err) {
      setBranchErr(err instanceof Error ? err.message : 'Experiment diff failed');
    }
  }

  async function handleHybridSearch() {
    if (!hybridInput.trim()) return;
    setClusterErr('');
    try {
      const res = await apiReq<unknown>('/api/v1/search/hybrid', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ query: hybridInput.trim(), limit: 15 }),
      });
      setClusterTitle('Hybrid BM25 + HNSW Search Results');
      setClusterOut(res);
    } catch (err) {
      setClusterErr(err instanceof Error ? err.message : 'Hybrid search failed');
    }
  }

  async function handleClusterFailures() {
    setClusterErr('');
    try {
      const res = await apiReq<unknown>('/api/v1/failures/cluster', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ k: 3 }),
      });
      setClusterTitle('Semantic Failure Clusters (k = 3)');
      setClusterOut(res);
    } catch (err) {
      setClusterErr(err instanceof Error ? err.message : 'Failure clustering failed');
    }
  }

  const isOnline = Boolean(stats);
  const startCliCmd = 'python -m veripr.cli trajectdb start';

  return (
    <div className="vp-shell vp-obs-theme ocr-theme-inverted">
      <Navbar variant="magenta" standaloneObservatory={standalonePort4318} />
      <div className="vp-layout">
        {/* LEFT PANEL */}
        <aside className="vp-sidebar" aria-label="TrajectDB Navigation">
          {!isOnline && !standalonePort4318 ? (
            <button
              type="button"
              className="vp-sidebar-cta"
              disabled={busyAction === 'start'}
              onClick={handleStartTrajectDB}
            >
              {busyAction === 'start' ? 'Starting…' : 'Start TrajectDB'}
            </button>
          ) : (
            <button
              type="button"
              className="vp-sidebar-cta"
              disabled={sqlBusy}
              onClick={() => {
                setSection('console');
                executeSql();
              }}
            >
              {sqlBusy ? 'Running…' : 'Run SQL Query'}
            </button>
          )}

          <nav className="vp-sidebar-nav">
            <button
              type="button"
              className={`vp-nav-item ${section === 'console' ? 'is-active' : ''}`}
              onClick={() => setSection('console')}
            >
              <span>SQL Console</span>
            </button>
            <button
              type="button"
              className={`vp-nav-item ${section === 'traces' ? 'is-active' : ''}`}
              onClick={() => setSection('traces')}
            >
              <span>Trace Inspector</span>
            </button>
            <button
              type="button"
              className={`vp-nav-item ${section === 'branches' ? 'is-active' : ''}`}
              onClick={() => setSection('branches')}
            >
              <span>Branches &amp; Diffs</span>
              <span className="vp-nav-count">{branches.length}</span>
            </button>
            <button
              type="button"
              className={`vp-nav-item ${section === 'clusters' ? 'is-active' : ''}`}
              onClick={() => setSection('clusters')}
            >
              <span>Search &amp; Clusters</span>
            </button>
            <button
              type="button"
              className={`vp-nav-item ${section === 'connect' ? 'is-active' : ''}`}
              onClick={() => setSection('connect')}
            >
              <span>Connect</span>
            </button>
          </nav>

          <div className="vp-health-foot">
            <div className="vp-health-row">
              <span>
                <span className={`vp-health-dot ${isOnline ? 'ok' : 'warn'}`} />
                Engine
              </span>
              <span>{isOnline ? 'Online' : 'Offline'}</span>
            </div>
            <div className="vp-health-row">
              <span>Traces / Spans</span>
              <code style={{ fontSize: 11, color: '#f0f6fc' }}>{stats ? `${stats.total_traces} / ${stats.total_spans}` : '—'}</code>
            </div>
            <div className="vp-health-row">
              <span>Merkle Dedup</span>
              <code style={{ fontSize: 11, color: '#f0f6fc' }}>
                {stats ? `${Number(stats.merkle_dedup_savings_ratio || 1).toFixed(2)}x` : '—'}
              </code>
            </div>
            <div className="vp-health-row">
              <span>WAL LSN</span>
              <code style={{ fontSize: 11, color: '#f0f6fc' }}>{stats ? stats.last_lsn : '—'}</code>
            </div>
            {!standalonePort4318 && (
              <button
                type="button"
                className="ocr-btn"
                style={{ width: '100%', height: 30, fontSize: 12, marginTop: 4 }}
                disabled={busyAction === 'sync'}
                onClick={handleSyncRuns}
              >
                {busyAction === 'sync' ? 'Syncing…' : 'Sync SQLite Runs'}
              </button>
            )}
            <button
              type="button"
              className="ocr-btn"
              style={{ width: '100%', height: 30, fontSize: 12 }}
              disabled={busyAction === 'compact' || !isOnline}
              onClick={handleCompact}
            >
              {busyAction === 'compact' ? 'Compacting…' : 'Compact DB'}
            </button>
          </div>
        </aside>

        {/* RIGHT PANEL */}
        <main className="vp-main">
          <div className="vp-section-head">
            <div>
              <h1>
                {section === 'console' && 'SQL Console'}
                {section === 'traces' && 'Trace Inspector'}
                {section === 'branches' && 'Branches & Diffs'}
                {section === 'clusters' && 'Search & Clusters'}
                {section === 'connect' && 'Connect'}
              </h1>
              <p className="vp-section-sub">
                {section === 'console' && 'Query agent spans, costs, eval scores, and prompt-cache history in SQL / ATQL.'}
                {section === 'traces' && 'Inspect a trace call tree, Merkle prompt-cache reuse, and forkable replay checkpoints.'}
                {section === 'branches' && 'Compare copy-on-write data branches and statistical experiment metrics.'}
                {section === 'clusters' && 'Run hybrid BM25 + HNSW search and semantic failure clustering.'}
                {section === 'connect' && 'Copy-ready endpoints for OTLP, PostgreSQL Wire, ClickHouse HTTP, and MCP.'}
              </p>
            </div>
            <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
              <button type="button" className="ocr-btn" onClick={refreshStats}>Refresh</button>
              <button type="button" className="ocr-btn" disabled={!isOnline || busyAction === 'compact'} onClick={handleCompact}>
                Compact
              </button>
            </div>
          </div>

          {notice && <div className="vp-alert ok">{notice}</div>}

          {!isOnline && (
            <div className="vp-card" style={{ borderColor: 'rgba(236, 72, 153, 0.35)' }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 12 }}>
                <div>
                  <div style={{ fontSize: 15, fontWeight: 700, color: '#f0f6fc' }}>TrajectDB server is offline</div>
                  <div className="vp-field-hint" style={{ marginTop: 4 }}>
                    {offlineErr || 'Start the local TrajectDB engine on 127.0.0.1:4318 to run live SQL queries and inspect traces.'}
                  </div>
                </div>
                <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                  {!standalonePort4318 && (
                    <>
                      <button type="button" className="vp-btn-emerald" disabled={busyAction === 'start'} onClick={handleStartTrajectDB}>
                        {busyAction === 'start' ? 'Starting…' : 'Start TrajectDB'}
                      </button>
                      <button type="button" className="ocr-btn" style={{ height: 36 }} disabled={busyAction === 'sync'} onClick={handleSyncRuns}>
                        {busyAction === 'sync' ? 'Syncing…' : 'Sync Runs'}
                      </button>
                    </>
                  )}
                  <button type="button" className="ocr-btn" style={{ height: 36 }} onClick={() => copyText(startCliCmd, 'CLI command')}>
                    Copy CLI
                  </button>
                </div>
              </div>
              <pre className="vp-connect-code" style={{ marginTop: 12 }}>{startCliCmd}</pre>
            </div>
          )}

          {stats && (
            <div className="vp-verdict-strip">
              <span className="vp-verdict-main">
                <span className="vp-verdict-pill clean">{stats.total_traces} traces</span>
              </span>
              <span><strong>{stats.total_spans}</strong> spans</span>
              <span><strong>{stats.columnar_segments}</strong> segments</span>
              <span><strong>{stats.eval_scores_count}</strong> eval scores</span>
              <span><strong>{branches.length}</strong> branches</span>
              <span>WAL LSN <code>{stats.last_lsn}</code></span>
            </div>
          )}

          {/* VIEW 1: SQL CONSOLE */}
          {section === 'console' && (
            <>
              <div className="vp-card">
                <div className="vp-presets" style={{ marginTop: 0, marginBottom: 12 }}>
                  {SQL_PRESETS.map((p) => (
                    <button
                      key={p.label}
                      type="button"
                      className={`vp-preset-pill ${sqlText.trim() === p.sql.trim() ? 'accent' : ''}`}
                      onClick={() => executeSql(p.sql)}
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
                  placeholder="SELECT * FROM spans LIMIT 25"
                />

                <div className="vp-composer-foot" style={{ marginTop: 12, paddingTop: 12 }}>
                  <div style={{ fontSize: 12, color: '#9da7b3', fontFamily: 'ui-monospace, Menlo, monospace' }}>
                    {sqlRes
                      ? `${sqlRes.row_count} row(s) in ${Number(sqlRes.elapsed_ms || 0).toFixed(2)} ms · scanned=${sqlRes.segments_scanned ?? 0}, pruned=${sqlRes.segments_pruned ?? 0}`
                      : 'Click a preset or write SQL / ATQL above.'}
                  </div>
                  <button type="button" className="vp-btn-emerald" disabled={sqlBusy} onClick={() => executeSql()}>
                    {sqlBusy ? 'Running…' : 'Execute Query'}
                  </button>
                </div>

                <details className="vp-adv-details">
                  <summary>Schema &amp; autocomplete helper</summary>
                  <div style={{ marginTop: 10 }}>
                    <div className="vp-input-row" style={{ marginBottom: 10 }}>
                      <input
                        className="vp-input"
                        style={{ flex: 1, minWidth: 220, height: 34 }}
                        value={acInput}
                        onChange={(e) => setAcInput(e.target.value)}
                        placeholder="Filter tables, columns, attributes, or search terms…"
                      />
                      <button
                        type="button"
                        className="ocr-btn"
                        style={{ height: 34 }}
                        onClick={() => executeSql('SELECT attr_key, value_type, non_null_rows, min_num, max_num FROM attribute_catalog ORDER BY non_null_rows DESC')}
                      >
                        Attribute Catalog
                      </button>
                      <button type="button" className="ocr-btn" style={{ height: 34 }} onClick={() => executeSql('DESCRIBE observations')}>
                        Describe Columns
                      </button>
                    </div>
                    {acData && (
                      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
                        {(acData.tables || []).slice(0, 5).map((t) => (
                          <button key={`t-${t}`} type="button" className="ocr-filter-chip" onClick={() => setSqlText((s) => `${s.trim()} ${t}`)}>
                            table: {t}
                          </button>
                        ))}
                        {(acData.columns || []).slice(0, 6).map((c) => (
                          <button key={`c-${c.name}`} type="button" className="ocr-filter-chip" onClick={() => setSqlText((s) => `${s.trim()} ${c.name}`)}>
                            {c.name} ({c.type})
                          </button>
                        ))}
                        {(acData.attributes || []).slice(0, 4).map((a) => (
                          <button key={`a-${a.key}`} type="button" className="ocr-filter-chip" onClick={() => setSqlText((s) => `${s.trim()} attributes->${sqlSingleQuote(a.key)}`)}>
                            attr: {a.key}
                          </button>
                        ))}
                        {(acData.terms || []).slice(0, 4).map((tm) => (
                          <button
                            key={`m-${tm.term}`}
                            type="button"
                            className="ocr-filter-chip"
                            onClick={() => executeSql(`SELECT trace_id, name, model FROM spans WHERE SEARCH_TEXT(${sqlSingleQuote(tm.term)}) LIMIT 25`)}
                          >
                            term: {tm.term}
                          </button>
                        ))}
                      </div>
                    )}
                  </div>
                </details>
              </div>

              {sqlErr && <div className="vp-alert err">{sqlErr}</div>}

              {sqlRes?.text && (
                <div className="vp-card">
                  <pre className="vp-connect-code">{sqlRes.text}</pre>
                </div>
              )}

              {sqlRes && !sqlRes.text && sqlRes.columns && (
                <div className="ocr-table-scroll">
                  <table className="ocr-table">
                    <thead>
                      <tr>{sqlRes.columns.map((c) => <th key={c}>{c}</th>)}</tr>
                    </thead>
                    <tbody>
                      {sqlRes.rows.length === 0 ? (
                        <tr>
                          <td colSpan={sqlRes.columns.length || 1} style={{ textAlign: 'center', padding: 28, color: '#8b949e' }}>
                            No rows matched.
                          </td>
                        </tr>
                      ) : sqlRes.rows.map((row, idx) => (
                        <tr key={idx}>
                          {sqlRes.columns.map((col, colIdx) => {
                            const raw = Array.isArray(row) ? row[colIdx] : (row as Record<string, unknown>)[col];
                            const val = raw === null || raw === undefined
                              ? ''
                              : (typeof raw === 'number' && !Number.isInteger(raw)
                                ? raw.toFixed(4)
                                : (typeof raw === 'object' ? JSON.stringify(raw) : String(raw)));
                            if (!val) {
                              return <td key={`${col}-${colIdx}`} style={{ color: '#484f58' }}>—</td>;
                            }
                            if (col === 'trace_id' && val.length >= 16) {
                              return (
                                <td key={`${col}-${colIdx}`}>
                                  <button type="button" className="ocr-btn" style={{ height: 24, padding: '0 8px', fontSize: 11.5, color: '#f472b6' }} onClick={() => inspectTrace(val)}>
                                    {val.slice(0, 14)}…
                                  </button>
                                </td>
                              );
                            }
                            if (col === 'status') {
                              const badgeCls = val === 'OK' ? 'verified' : val === 'ERROR' ? 'quarantined' : '';
                              return <td key={`${col}-${colIdx}`}><span className={`ocr-badge ${badgeCls}`}>{val}</span></td>;
                            }
                            return <td key={`${col}-${colIdx}`}><span className="ocr-mono">{val}</span></td>;
                          })}
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </>
          )}

          {/* VIEW 2: TRACE INSPECTOR */}
          {section === 'traces' && (
            <>
              <div className="vp-card">
                <div className="vp-input-row">
                  <input
                    className="vp-input"
                    style={{ flex: '1 1 280px', fontFamily: 'ui-monospace, Menlo, monospace', fontSize: 12.5 }}
                    value={traceIdInput}
                    onChange={(e) => setTraceIdInput(e.target.value)}
                    placeholder="Paste trace_id (or click any trace_id in SQL Console)"
                  />
                  <button type="button" className="vp-btn-emerald" style={{ height: 38 }} onClick={() => inspectTrace()}>
                    Inspect Trace
                  </button>
                  <input
                    type="number"
                    min={0}
                    className="vp-input"
                    style={{ width: 84, height: 38 }}
                    value={replayStep}
                    onChange={(e) => setReplayStep(Math.max(0, Number(e.target.value || 0)))}
                    aria-label="Replay step index"
                  />
                  <button type="button" className="ocr-btn" style={{ height: 38 }} onClick={handleCreateReplay}>
                    Create Replay Plan
                  </button>
                </div>
              </div>

              {traceErr && <div className="vp-alert err">{traceErr}</div>}

              <div className="ocr-tabs" style={{ marginTop: 0 }}>
                <button type="button" className="ocr-tab" aria-current={traceSubTab === 'tree' ? 'page' : undefined} onClick={() => setTraceSubTab('tree')}>
                  Execution Tree
                </button>
                <button type="button" className="ocr-tab" aria-current={traceSubTab === 'cache' ? 'page' : undefined} onClick={() => setTraceSubTab('cache')}>
                  Prompt Cache
                </button>
                <button type="button" className="ocr-tab" aria-current={traceSubTab === 'replay' ? 'page' : undefined} onClick={() => setTraceSubTab('replay')}>
                  Replay Plan
                </button>
              </div>

              <div className="vp-card">
                {traceSubTab === 'tree' && (
                  traceTreeOut
                    ? <pre className="vp-connect-code" style={{ maxHeight: 520, overflow: 'auto' }}>{JSON.stringify(traceTreeOut, null, 2)}</pre>
                    : <p className="vp-field-hint" style={{ margin: 0 }}>Select a trace from SQL Console or paste a trace ID above and click <strong>Inspect Trace</strong>.</p>
                )}
                {traceSubTab === 'cache' && (
                  traceCacheOut
                    ? <pre className="vp-connect-code" style={{ maxHeight: 520, overflow: 'auto' }}>{JSON.stringify(traceCacheOut, null, 2)}</pre>
                    : <p className="vp-field-hint" style={{ margin: 0 }}>Inspect a trace first to view its Merkle-DAG prompt-cache reuse report.</p>
                )}
                {traceSubTab === 'replay' && (
                  replayOut
                    ? <pre className="vp-connect-code" style={{ maxHeight: 520, overflow: 'auto' }}>{JSON.stringify(replayOut, null, 2)}</pre>
                    : <p className="vp-field-hint" style={{ margin: 0 }}>Enter a step number and click <strong>Create Replay Plan</strong> to inspect a forkable checkpoint.</p>
                )}
              </div>
            </>
          )}

          {/* VIEW 3: BRANCHES & DIFFS */}
          {section === 'branches' && (
            <>
              {branchErr && <div className="vp-alert err">{branchErr}</div>}

              <div className="ocr-table-scroll" style={{ marginBottom: 16 }}>
                <table className="ocr-table">
                  <thead>
                    <tr><th>Branch</th><th>Parent</th><th>Fork Seq</th><th>Merkle Pin</th><th>Description</th></tr>
                  </thead>
                  <tbody>
                    {branches.length === 0 ? (
                      <tr><td colSpan={5} style={{ textAlign: 'center', padding: 28, color: '#8b949e' }}>No branches created yet. Run a counterfactual branch from VeriPR Studio to see it here.</td></tr>
                    ) : branches.map((b) => (
                      <tr
                        key={b.branch_id}
                        style={{ cursor: 'pointer' }}
                        onClick={() => {
                          setDiffTargetBranch(b.name);
                          setExpB(b.name);
                        }}
                      >
                        <td><span className="ocr-badge verified">{b.name}</span></td>
                        <td><span className="ocr-mono">{b.parent_branch}</span></td>
                        <td>{b.fork_seq ?? '-'}</td>
                        <td><span className="ocr-mono">{(b.merkle_root_pin || '').slice(0, 14)}…</span></td>
                        <td>{b.description || '—'}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>

              <div className="vp-two-col">
                <div className="vp-card" style={{ marginBottom: 0 }}>
                  <div className="vp-field-label">CoW Branch Structural Diff</div>
                  <div className="vp-input-row" style={{ marginBottom: 10 }}>
                    <input className="vp-input" style={{ flex: 1, minWidth: 110, height: 34 }} value={diffBaseBranch} onChange={(e) => setDiffBaseBranch(e.target.value)} placeholder="main" />
                    <input className="vp-input" style={{ flex: 1, minWidth: 110, height: 34 }} value={diffTargetBranch} onChange={(e) => setDiffTargetBranch(e.target.value)} placeholder="branch" />
                    <button type="button" className="vp-btn-emerald" style={{ height: 34 }} onClick={handleBranchDiff}>Diff</button>
                  </div>
                  {branchDiffOut && <pre className="vp-connect-code" style={{ maxHeight: 360, overflow: 'auto' }}>{JSON.stringify(branchDiffOut, null, 2)}</pre>}
                </div>

                <div className="vp-card" style={{ marginBottom: 0 }}>
                  <div className="vp-field-label">Statistical Experiment Diff</div>
                  <div className="vp-input-row" style={{ marginBottom: 10 }}>
                    <input className="vp-input" style={{ flex: 1, minWidth: 90, height: 34 }} value={expA} onChange={(e) => setExpA(e.target.value)} placeholder="exp A" />
                    <input className="vp-input" style={{ flex: 1, minWidth: 90, height: 34 }} value={expB} onChange={(e) => setExpB(e.target.value)} placeholder="exp B" />
                    <input className="vp-input" style={{ width: 130, height: 34 }} value={expMetric} onChange={(e) => setExpMetric(e.target.value)} placeholder="metric" />
                    <button type="button" className="vp-btn-emerald" style={{ height: 34 }} onClick={handleExperimentDiff}>Compare</button>
                  </div>
                  {expDiffOut && <pre className="vp-connect-code" style={{ maxHeight: 360, overflow: 'auto' }}>{JSON.stringify(expDiffOut, null, 2)}</pre>}
                </div>
              </div>
            </>
          )}

          {/* VIEW 4: SEARCH & CLUSTERS */}
          {section === 'clusters' && (
            <>
              <div className="vp-card">
                <div className="vp-input-row">
                  <input
                    className="vp-input"
                    style={{ flex: '1 1 280px' }}
                    value={hybridInput}
                    onChange={(e) => setHybridInput(e.target.value)}
                    placeholder="Search spans by keyword or semantic meaning (e.g. SQL injection, timeout)"
                  />
                  <button type="button" className="vp-btn-emerald" style={{ height: 38 }} onClick={handleHybridSearch}>
                    Hybrid Search
                  </button>
                  <button type="button" className="ocr-btn" style={{ height: 38 }} onClick={handleClusterFailures}>
                    Cluster Failures (k=3)
                  </button>
                </div>
              </div>
              {clusterErr && <div className="vp-alert err">{clusterErr}</div>}
              {clusterOut !== null && (
                <div className="vp-card">
                  <div className="vp-field-label">{clusterTitle}</div>
                  <pre className="vp-connect-code" style={{ maxHeight: 460, overflow: 'auto' }}>
                    {JSON.stringify(clusterOut, null, 2)}
                  </pre>
                </div>
              )}
            </>
          )}

          {/* VIEW 5: CONNECT */}
          {section === 'connect' && (
            <div className="vp-connect-grid">
              {CONNECT_CARDS.map((card) => (
                <div key={card.id} className="vp-connect-card">
                  <div className="vp-connect-head">
                    <strong style={{ color: '#f0f6fc', fontSize: 14.5 }}>{card.title}</strong>
                    <button type="button" className="ocr-btn" style={{ height: 28, fontSize: 12 }} onClick={() => copyText(card.cmd, card.title)}>
                      Copy
                    </button>
                  </div>
                  <div style={{ fontSize: 12.5, color: '#9da7b3' }}>{card.desc}</div>
                  <pre className="vp-connect-code">{card.cmd}</pre>
                </div>
              ))}
            </div>
          )}
        </main>
      </div>
      <Footer variant="magenta" />
    </div>
  );
}
