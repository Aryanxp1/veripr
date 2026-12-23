import React, { useCallback, useEffect, useState } from 'react';
import Navbar from '../components/Navbar';
import Footer from '../components/Footer';
import NeuralMatrixCanvas from '../components/NeuralMatrixCanvas';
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

type ObsTab = 'console' | 'traces' | 'branches' | 'clusters' | 'connect';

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
    label: 'All Raw Spans',
    sql: 'SELECT trace_id, step_index, kind, name, model, conversation_id AS branch, status, ROUND(duration_ms, 2) AS ms FROM spans ORDER BY start_ns DESC LIMIT 30',
  },
  {
    label: 'Conversations',
    sql: 'SELECT conversation_id, user_id, trace_count, span_count, cost_usd, avg_score FROM conversations ORDER BY span_count DESC LIMIT 25',
  },
  {
    label: 'Prompt Cache',
    sql: 'SELECT trace_id, turns, total_tokens, reusable_tokens, reuse_pct, cache_busts FROM prompt_cache_stats ORDER BY total_tokens DESC',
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
    label: 'Query Log',
    sql: 'SHOW QUERIES LIMIT 20',
  },
  {
    label: 'Engine Stats',
    sql: 'STATS',
  },
];

import { apiFetch } from '../lib/api';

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
  const [activeTab, setActiveTab] = useState<ObsTab>('console');
  const [stats, setStats] = useState<ObservatoryStats | null>(null);
  const [offlineErr, setOfflineErr] = useState('');
  const [statusNotice, setStatusNotice] = useState('');

  // Console state
  const [acInput, setAcInput] = useState('');
  const [acData, setAcData] = useState<AutocompletePayload | null>(null);
  const [sqlText, setSqlText] = useState(SQL_PRESETS[0].sql);
  const [sqlRes, setSqlRes] = useState<QueryPayload | null>(null);
  const [sqlErr, setSqlErr] = useState('');
  const [sqlBusy, setSqlBusy] = useState(false);

  // Trace & Replay state
  const [traceIdInput, setTraceIdInput] = useState('');
  const [replayStep, setReplayStep] = useState(1);
  const [traceTreeOut, setTraceTreeOut] = useState<Record<string, unknown> | null>(null);
  const [traceCacheOut, setTraceCacheOut] = useState<Record<string, unknown> | null>(null);
  const [replayOut, setReplayOut] = useState<Record<string, unknown> | null>(null);
  const [traceErr, setTraceErr] = useState('');

  // Branches & Experiment Diff state
  const [branches, setBranches] = useState<BranchSummary[]>([]);
  const [diffBaseBranch, setDiffBaseBranch] = useState('main');
  const [diffTargetBranch, setDiffTargetBranch] = useState('');
  const [branchDiffOut, setBranchDiffOut] = useState<Record<string, unknown> | null>(null);
  const [expA, setExpA] = useState('main');
  const [expB, setExpB] = useState('');
  const [expMetric, setExpMetric] = useState('avg_faithfulness');
  const [expDiffOut, setExpDiffOut] = useState<Record<string, unknown> | null>(null);
  const [branchErr, setBranchErr] = useState('');

  // Failure Clusters & Hybrid Search state
  const [hybridInput, setHybridInput] = useState('SQL injection security');
  const [clusterOut, setClusterOut] = useState<unknown>(null);
  const [clusterTitle, setClusterTitle] = useState('');
  const [clusterErr, setClusterErr] = useState('');

  const refreshStatsAndAutocomplete = useCallback(async () => {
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
      // Pre-fill trace input smoothly from first returned trace_id if empty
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
    refreshStatsAndAutocomplete();
    executeSql(SQL_PRESETS[0].sql);
    // Intentionally load initial stats & table on mount cleanly.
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

  async function handleCompact() {
    setStatusNotice('');
    try {
      await apiReq('/api/v1/admin/compact', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' });
      setStatusNotice('Compacted columnar segments & Merkle index.');
      await refreshStatsAndAutocomplete();
    } catch (err) {
      const msg = err instanceof Error ? err.message : 'Compaction failed';
      setStatusNotice(`Compact unavailable: ${msg}`);
    }
  }

  async function inspectTrace(overrideTid?: string) {
    const tid = (overrideTid ?? traceIdInput).trim();
    if (!tid) return;
    if (overrideTid) setTraceIdInput(overrideTid);
    setActiveTab('traces');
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
      setClusterTitle('Hybrid BM25 + HNSW RRF Results');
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
      setClusterTitle('Semantic Failure Clusters (k-means++ over HNSW / Sketch Embeddings)');
      setClusterOut(res);
    } catch (err) {
      setClusterErr(err instanceof Error ? err.message : 'Failure clustering failed');
    }
  }

  return (
    <div className="ocr-shell ocr-theme-inverted">
      <Navbar variant="magenta" standaloneObservatory={standalonePort4318} />
      <main className="ocr-main">
        {/* Subbar matching VeriPR Studio */}
        <div className="ocr-subbar">
          <div className="ocr-crumbs">
            <span>TrajectDB Observatory</span>
            <span className="sep">/</span>
            <span className="cur">{standalonePort4318 ? '127.0.0.1:4318' : 'veripr:8787'}</span>
          </div>
          <div className="ocr-subbar-right">
            <span className="ocr-status-text">
              <span className={`ocr-status-dot ${stats ? 'ready' : ''}`} />
              {stats
                ? `${stats.total_traces} traces · ${stats.total_spans} spans · WAL LSN ${stats.last_lsn}`
                : 'Offline'}
            </span>
            <button type="button" className="ocr-btn" onClick={refreshStatsAndAutocomplete}>Refresh</button>
            <button type="button" className="ocr-btn ocr-btn-primary" onClick={handleCompact}>Compact DB</button>
          </div>
        </div>

        {/* Inverted Crimson-Magenta Hero Banner reusing VeriPR NeuralMatrixCanvas */}
        <section className="ocr-obs-hero" aria-label="TrajectDB Observatory Header">
          <div className="ocr-obs-hero-canvas">
            <NeuralMatrixCanvas variant="magenta" />
          </div>
          <div className="ocr-obs-hero-inner">
            <div>
              <h1>TrajectDB Observatory</h1>
              <p>
                Zero-dependency Rust telemetry, Merkle-DAG deduplication, CoW counterfactual branching, and real-time ATQL analytics backing VeriPR.
              </p>
            </div>
            <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', padding: '8px 12px', borderRadius: 8, background: 'rgba(0,0,0,0.72)', border: '1px solid rgba(236, 72, 153, 0.3)', backdropFilter: 'blur(6px)' }}>
              <span className="ocr-mono">OTLP /v1/traces</span>
              <span className="ocr-mono">ATQL + SQL</span>
              <span className="ocr-mono">CoW Branches: {branches.length}</span>
            </div>
          </div>
        </section>

        {offlineErr && <div className="ocr-tdb-alert err">{offlineErr}</div>}
        {statusNotice && <div className="ocr-tdb-alert ok">{statusNotice}</div>}

        {/* 5 Live Telemetry Summary Cards */}
        {stats && (
          <div className="ocr-summary-block">
            <div className="ocr-stat-grid">
              <div>
                <div className="ocr-stat-label">Traces / Spans</div>
                <div className="ocr-stat-value accent">{stats.total_traces} / {stats.total_spans}</div>
                <div style={{ fontSize: 11.5, color: '#8b949e', marginTop: 4 }}>{stats.columnar_segments} .tseg segments</div>
              </div>
              <div>
                <div className="ocr-stat-label">Merkle-DAG Dedup</div>
                <div className="ocr-stat-value">{Number(stats.merkle_dedup_savings_ratio || 1).toFixed(2)}x</div>
                <div style={{ fontSize: 11.5, color: '#8b949e', marginTop: 4 }}>
                  {stats.merkle_unique_chunks} chunks ({stats.merkle_dedup_message_refs} refs)
                </div>
              </div>
              <div>
                <div className="ocr-stat-label">Eval LSM Overlay</div>
                <div className="ocr-stat-value accent">{stats.eval_scores_count} scores</div>
                <div style={{ fontSize: 11.5, color: '#8b949e', marginTop: 4 }}>
                  {stats.experiments_count} exps · {stats.datasets_count} datasets
                </div>
              </div>
              <div>
                <div className="ocr-stat-label">BM25 + HNSW</div>
                <div className="ocr-stat-value">{stats.fulltext_terms} terms</div>
                <div style={{ fontSize: 11.5, color: '#8b949e', marginTop: 4 }}>{stats.vector_nodes} HNSW vectors</div>
              </div>
              <div>
                <div className="ocr-stat-label">WAL Watermark</div>
                <div className="ocr-stat-value">LSN {stats.last_lsn}</div>
                <div style={{ fontSize: 11.5, color: '#8b949e', marginTop: 4 }}>
                  flushed={stats.flushed_lsn} · PII={stats.pii_redactions_total}
                </div>
              </div>
            </div>
          </div>
        )}

        {/* Observatory Underline Tabs */}
        <div className="ocr-tabs">
          <button type="button" className="ocr-tab" aria-current={activeTab === 'console' ? 'page' : undefined} onClick={() => setActiveTab('console')}>
            SQL / ATQL Console
          </button>
          <button type="button" className="ocr-tab" aria-current={activeTab === 'traces' ? 'page' : undefined} onClick={() => setActiveTab('traces')}>
            Trace Waterfall &amp; Replay
          </button>
          <button type="button" className="ocr-tab" aria-current={activeTab === 'branches' ? 'page' : undefined} onClick={() => setActiveTab('branches')}>
            CoW Branches &amp; Experiment Diff ({branches.length})
          </button>
          <button type="button" className="ocr-tab" aria-current={activeTab === 'clusters' ? 'page' : undefined} onClick={() => setActiveTab('clusters')}>
            Failure Clusters &amp; Hybrid Search
          </button>
          <button type="button" className="ocr-tab" aria-current={activeTab === 'connect' ? 'page' : undefined} onClick={() => setActiveTab('connect')}>
            Zero-SDK Connect
          </button>
        </div>

        {/* TAB 1: SQL / ATQL CONSOLE */}
        {activeTab === 'console' && (
          <section className="ocr-comments-section">
            <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', marginBottom: 10 }}>
              <input
                value={acInput}
                onChange={(e) => setAcInput(e.target.value)}
                placeholder="Live Autocomplete: table, column, attribute key, or full-text term…"
                style={{ flex: '1 1 280px', height: 34, padding: '5px 10px', borderRadius: 6, border: '1px solid #30363d', background: '#000', color: '#e6edf3', fontSize: 13 }}
              />
              <button type="button" className="ocr-btn" onClick={() => executeSql('SELECT attr_key, value_type, non_null_rows, min_num, max_num FROM attribute_catalog ORDER BY non_null_rows DESC')}>
                Attribute Catalog
              </button>
              <button type="button" className="ocr-btn" onClick={() => executeSql('DESCRIBE observations')}>
                Describe Columns
              </button>
            </div>

            {acData && (
              <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, marginBottom: 12 }}>
                {(acData.tables || []).slice(0, 4).map((t) => (
                  <button key={`t-${t}`} type="button" className="ocr-filter-chip" onClick={() => setSqlText((s) => `${s.trim()} ${t}`)}>
                    table: {t}
                  </button>
                ))}
                {(acData.columns || []).slice(0, 5).map((c) => (
                  <button key={`c-${c.name}`} type="button" className="ocr-filter-chip" onClick={() => setSqlText((s) => `${s.trim()} ${c.name}`)}>
                    col: {c.name} ({c.type})
                  </button>
                ))}
                {(acData.attributes || []).slice(0, 4).map((a) => (
                  <button key={`a-${a.key}`} type="button" className="ocr-filter-chip" onClick={() => setSqlText((s) => `${s.trim()} attributes->${sqlSingleQuote(a.key)}`)}>
                    attr: {a.key} ({a.non_null_rows})
                  </button>
                ))}
                {(acData.terms || []).slice(0, 4).map((tm) => (
                  <button
                    key={`m-${tm.term}`}
                    type="button"
                    className="ocr-filter-chip"
                    onClick={() => executeSql(`SELECT trace_id, name, model FROM spans WHERE SEARCH_TEXT(${sqlSingleQuote(tm.term)}) LIMIT 25`)}
                  >
                    term: {tm.term} ({tm.doc_freq})
                  </button>
                ))}
              </div>
            )}

            <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, marginBottom: 10 }}>
              {SQL_PRESETS.map((p) => (
                <button
                  key={p.label}
                  type="button"
                  className={`ocr-filter-chip ${sqlText.trim() === p.sql.trim() ? 'is-active' : ''}`}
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
            />

            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginTop: 10, gap: 10, flexWrap: 'wrap' }}>
              <button type="button" className="ocr-btn ocr-btn-primary" disabled={sqlBusy} onClick={() => executeSql()}>
                {sqlBusy ? 'Executing Query…' : 'Execute Query'}
              </button>
              {sqlRes && (
                <span style={{ fontSize: 12, color: '#8b949e', fontFamily: 'ui-monospace, Menlo, monospace' }}>
                  {sqlRes.row_count} row(s) in {Number(sqlRes.elapsed_ms || 0).toFixed(2)} ms · scanned={sqlRes.segments_scanned ?? 0}, pruned={sqlRes.segments_pruned ?? 0}
                </span>
              )}
            </div>

            {sqlErr && <div className="ocr-tdb-alert err" style={{ marginTop: 12 }}>{sqlErr}</div>}

            {sqlRes?.text && (
              <pre style={{ marginTop: 14, padding: 12, borderRadius: 6, background: '#000', border: '1px solid #21262d', fontSize: 12, overflowX: 'auto' }}>
                {sqlRes.text}
              </pre>
            )}

            {sqlRes && !sqlRes.text && sqlRes.columns && (
              <div className="ocr-table-scroll" style={{ marginTop: 14 }}>
                <table className="ocr-table">
                  <thead>
                    <tr>{sqlRes.columns.map((c) => <th key={c}>{c}</th>)}</tr>
                  </thead>
                  <tbody>
                    {sqlRes.rows.map((row, idx) => (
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
                                  {val.slice(0, 16)}…
                                </button>
                              </td>
                            );
                          }
                          if (col === 'status') {
                            const badgeCls = val === 'OK' ? 'verified' : val === 'ERROR' ? 'quarantined' : '';
                            return <td key={`${col}-${colIdx}`}><span className={`ocr-badge ${badgeCls}`}>{val}</span></td>;
                          }
                          return (
                            <td key={`${col}-${colIdx}`}>
                              <span className="ocr-mono">{val}</span>
                            </td>
                          );
                        })}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>
        )}

        {/* TAB 2: TRACE WATERFALL & REPLAY */}
        {activeTab === 'traces' && (
          <section className="ocr-comments-section">
            <h3>Trace Call Tree, Prompt-Cache Analysis &amp; Checkpoint Replay</h3>
            <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center', marginBottom: 14 }}>
              <input
                value={traceIdInput}
                onChange={(e) => setTraceIdInput(e.target.value)}
                placeholder="Enter 32-hex trace_id (or click any trace_id in SQL Console)"
                style={{ flex: '1 1 320px', height: 34, padding: '5px 10px', borderRadius: 6, border: '1px solid #30363d', background: '#000', color: '#e6edf3', fontFamily: 'ui-monospace, Menlo, monospace', fontSize: 12.5 }}
              />
              <button type="button" className="ocr-btn ocr-btn-primary" onClick={() => inspectTrace()}>
                Inspect Tree + Cache
              </button>
              <input
                type="number"
                min={0}
                value={replayStep}
                onChange={(e) => setReplayStep(Math.max(0, Number(e.target.value || 0)))}
                style={{ width: 84, height: 34, padding: '5px 10px', borderRadius: 6, border: '1px solid #30363d', background: '#000', color: '#e6edf3', fontSize: 13 }}
              />
              <button type="button" className="ocr-btn" onClick={handleCreateReplay}>
                Create Replay Plan
              </button>
            </div>

            {traceErr && <div className="ocr-tdb-alert err">{traceErr}</div>}

            {replayOut && (
              <div style={{ marginBottom: 16 }}>
                <h4 style={{ margin: '0 0 8px', color: '#f472b6', fontSize: 13.5 }}>Forkable Replay Plan (Step {replayStep})</h4>
                <pre style={{ margin: 0, padding: 12, borderRadius: 6, background: '#000', border: '1px solid #21262d', fontSize: 12, overflowX: 'auto' }}>
                  {JSON.stringify(replayOut, null, 2)}
                </pre>
              </div>
            )}

            {traceTreeOut && (
              <div style={{ marginBottom: 16 }}>
                <h4 style={{ margin: '0 0 8px', color: '#f0f6fc', fontSize: 13.5 }}>Execution Tree &amp; Critical Path</h4>
                <pre style={{ margin: 0, padding: 12, borderRadius: 6, background: '#000', border: '1px solid #21262d', fontSize: 12, maxHeight: 420, overflow: 'auto' }}>
                  {JSON.stringify(traceTreeOut, null, 2)}
                </pre>
              </div>
            )}

            {traceCacheOut && (
              <div>
                <h4 style={{ margin: '0 0 8px', color: '#f0f6fc', fontSize: 13.5 }}>Merkle-DAG Prompt-Cache Report</h4>
                <pre style={{ margin: 0, padding: 12, borderRadius: 6, background: '#000', border: '1px solid #21262d', fontSize: 12, overflowX: 'auto' }}>
                  {JSON.stringify(traceCacheOut, null, 2)}
                </pre>
              </div>
            )}
          </section>
        )}

        {/* TAB 3: COW BRANCHES & EXPERIMENT DIFF */}
        {activeTab === 'branches' && (
          <section className="ocr-comments-section">
            <h3>Active CoW Data Branches &amp; Experiment Comparison</h3>
            {branchErr && <div className="ocr-tdb-alert err">{branchErr}</div>}

            <div className="ocr-table-scroll" style={{ marginBottom: 18 }}>
              <table className="ocr-table">
                <thead>
                  <tr><th>Branch</th><th>Parent</th><th>Fork Seq</th><th>Merkle Pin</th><th>Description</th></tr>
                </thead>
                <tbody>
                  {branches.length === 0 ? (
                    <tr><td colSpan={5} style={{ textAlign: 'center', padding: 24, color: '#8b949e' }}>No CoW branches created yet. Run counterfactual branching in VeriPR Studio!</td></tr>
                  ) : branches.map((b) => (
                    <tr key={b.branch_id}>
                      <td><span className="ocr-badge verified">{b.name}</span></td>
                      <td><span className="ocr-mono">{b.parent_branch}</span></td>
                      <td>{b.fork_seq ?? '-'}</td>
                      <td><span className="ocr-mono">{(b.merkle_root_pin || '').slice(0, 16)}…</span></td>
                      <td>{b.description || '-'}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            <div className="ocr-tdb-grid">
              <div className="ocr-comment-card" style={{ marginBottom: 0 }}>
                <div style={{ fontWeight: 600, marginBottom: 10, color: '#f0f6fc' }}>CoW Branch Structural Diff</div>
                <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', marginBottom: 10 }}>
                  <input value={diffBaseBranch} onChange={(e) => setDiffBaseBranch(e.target.value)} placeholder="base (main)" style={{ flex: 1, height: 34, padding: '5px 10px', borderRadius: 6, border: '1px solid #30363d', background: '#000', color: '#e6edf3' }} />
                  <input value={diffTargetBranch} onChange={(e) => setDiffTargetBranch(e.target.value)} placeholder="target branch" style={{ flex: 1, height: 34, padding: '5px 10px', borderRadius: 6, border: '1px solid #30363d', background: '#000', color: '#e6edf3' }} />
                  <button type="button" className="ocr-btn ocr-btn-primary" onClick={handleBranchDiff}>Diff Branches</button>
                </div>
                {branchDiffOut && (
                  <pre style={{ margin: 0, padding: 10, borderRadius: 6, background: '#000', border: '1px solid #21262d', fontSize: 12, overflowX: 'auto' }}>
                    {JSON.stringify(branchDiffOut, null, 2)}
                  </pre>
                )}
              </div>

              <div className="ocr-comment-card" style={{ marginBottom: 0 }}>
                <div style={{ fontWeight: 600, marginBottom: 10, color: '#f0f6fc' }}>Statistical Experiment Diff</div>
                <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', marginBottom: 10 }}>
                  <input value={expA} onChange={(e) => setExpA(e.target.value)} placeholder="experiment A" style={{ flex: 1, height: 34, padding: '5px 10px', borderRadius: 6, border: '1px solid #30363d', background: '#000', color: '#e6edf3' }} />
                  <input value={expB} onChange={(e) => setExpB(e.target.value)} placeholder="experiment B" style={{ flex: 1, height: 34, padding: '5px 10px', borderRadius: 6, border: '1px solid #30363d', background: '#000', color: '#e6edf3' }} />
                  <input value={expMetric} onChange={(e) => setExpMetric(e.target.value)} placeholder="metric" style={{ width: 130, height: 34, padding: '5px 10px', borderRadius: 6, border: '1px solid #30363d', background: '#000', color: '#e6edf3' }} />
                  <button type="button" className="ocr-btn ocr-btn-primary" onClick={handleExperimentDiff}>Compare</button>
                </div>
                {expDiffOut && (
                  <pre style={{ margin: 0, padding: 10, borderRadius: 6, background: '#000', border: '1px solid #21262d', fontSize: 12, overflowX: 'auto' }}>
                    {JSON.stringify(expDiffOut, null, 2)}
                  </pre>
                )}
              </div>
            </div>
          </section>
        )}

        {/* TAB 4: FAILURE CLUSTERS & HYBRID SEARCH */}
        {activeTab === 'clusters' && (
          <section className="ocr-comments-section">
            <h3>Hybrid BM25 + HNSW Search &amp; Semantic Failure Clustering</h3>
            <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', marginBottom: 14 }}>
              <input
                value={hybridInput}
                onChange={(e) => setHybridInput(e.target.value)}
                placeholder="Hybrid search query (e.g. SQL injection, timeout, quarantined)"
                style={{ flex: '1 1 300px', height: 34, padding: '5px 10px', borderRadius: 6, border: '1px solid #30363d', background: '#000', color: '#e6edf3' }}
              />
              <button type="button" className="ocr-btn ocr-btn-primary" onClick={handleHybridSearch}>Hybrid Search</button>
              <button type="button" className="ocr-btn" onClick={handleClusterFailures}>Cluster Failures (k=3)</button>
            </div>
            {clusterErr && <div className="ocr-tdb-alert err">{clusterErr}</div>}
            {clusterOut !== null && (
              <>
                <h4 style={{ margin: '0 0 8px', color: '#f472b6', fontSize: 13.5 }}>{clusterTitle}</h4>
                <pre style={{ margin: 0, padding: 12, borderRadius: 6, background: '#000', border: '1px solid #21262d', fontSize: 12, maxHeight: 440, overflow: 'auto' }}>
                  {JSON.stringify(clusterOut, null, 2)}
                </pre>
              </>
            )}
          </section>
        )}

        {/* TAB 5: ZERO-SDK CONNECT */}
        {activeTab === 'connect' && (
          <section className="ocr-comments-section">
            <h3>Wire Protocol Endpoints (OTLP, PostgreSQL Wire, ClickHouse HTTP &amp; MCP)</h3>
            <pre style={{ margin: 0, padding: 14, borderRadius: 6, background: '#000', border: '1px solid #21262d', fontSize: 12.5, lineHeight: '22px', overflowX: 'auto' }}>
{`# 1. OpenTelemetry Zero-SDK OTLP/HTTP (JSON or Protobuf)
export OTEL_EXPORTER_OTLP_ENDPOINT="http://127.0.0.1:4318"

# 2. PostgreSQL Wire (psql / DBeaver / Grafana / psycopg)
psql "host=127.0.0.1 port=5432 dbname=trajectdb user=admin"

# 3. ClickHouse HTTP Drop-In
curl "http://127.0.0.1:4318/?query=SELECT+model,COUNT(*)+FROM+spans+GROUP+BY+model"

# 4. Autocomplete Catalog API
curl "http://127.0.0.1:4318/api/v1/autocomplete?prefix=model"

# 5. Native Streamable MCP Server
# POST http://127.0.0.1:4318/mcp`}
            </pre>
          </section>
        )}
      </main>
      <Footer variant="magenta" />
    </div>
  );
}
