import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { StudioIcon } from '../components/StudioIcon';
import StudioHeader from '../components/StudioHeader';
import { apiFetch, readJsonBody, studioHref } from '../lib/api';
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

interface OwnedTrace {
  trace_id: string;
  run_id: string;
}

function tracePresets(tid: string) {
  if (!/^[a-f0-9]{32}$/.test(tid)) return [];
  return [
    { label: 'Trace spans', sql: "SELECT trace_id, step_index, name, status, duration_ms FROM spans WHERE trace_id = '" + tid + "' ORDER BY step_index" },
    { label: 'Scores', sql: "SELECT trace_id, name, value_num, source, rationale FROM scores WHERE trace_id = '" + tid + "'" },
    { label: 'Timeline', sql: "SHOW TIMELINE '" + tid + "'" },
    { label: 'Tree', sql: "SHOW TREE '" + tid + "'" },
    { label: 'Cache', sql: "ANALYZE CACHE '" + tid + "'" },
  ];
}

interface RecentTraceRow {
  trace_id: string;
  agent_name: string;
  span_count: number;
  duration_ms: number;
  error_count: number;
}

interface NormalizedSpan {
  id: string;
  depth: number;
  name: string;
  kind: string;
  status: string;
  durationMs: number;
  startOffsetMs: number;
  stepIndex: number;
  model: string;
  attributes: Record<string, unknown>;
  raw: Record<string, unknown>;
}

type ObsSection = 'console' | 'traces' | 'branches' | 'clusters' | 'connect';
type TraceViewMode = 'waterfall' | 'tree';
type InspectorTab = 'span' | 'cache' | 'replay' | 'raw';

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
  const parsed = await readJsonBody(res);
  const errObj = parsed as { error?: string; detail?: string; columns?: unknown; rows?: unknown };
  const hasResult = Array.isArray(errObj?.columns) || Array.isArray(errObj?.rows);
  if (!res.ok || (errObj?.error && !hasResult)) {
    throw new Error(errObj?.error || errObj?.detail || `HTTP ${res.status}`);
  }
  return parsed as T;
}

function sqlSingleQuote(val: string): string {
  return `'${val.replace(/'/g, "''")}'`;
}

function kindClass(kind: string, status: string): string {
  if (status.toUpperCase() === 'ERROR') return 'error';
  const k = kind.toLowerCase();
  if (k.includes('llm')) return 'llm';
  if (k.includes('tool')) return 'tool';
  if (k.includes('eval') || k.includes('guard')) return 'eval';
  if (k.includes('agent')) return 'agent';
  return '';
}

function normalizeTraceNodes(payload: Record<string, unknown> | null): NormalizedSpan[] {
  if (!payload) return [];
  const rawList: Array<{ node: Record<string, unknown>; depth: number }> = [];

  function walk(item: unknown, depth: number) {
    if (!item || typeof item !== 'object') return;
    const obj = item as Record<string, unknown>;
    const nested = obj.span && typeof obj.span === 'object' && !Array.isArray(obj.span)
      ? obj.span as Record<string, unknown>
      : null;
    const node = nested ? { ...nested, children: obj.children, depth: obj.depth ?? depth } : obj;
    rawList.push({ node, depth });
    const kids = obj.children;
    if (Array.isArray(kids)) {
      for (const k of kids) walk(k, depth + 1);
    }
  }

  const candidateRoot = payload.tree || payload.root;
  const candidateArr = payload.spans || payload.nodes || payload.roots || payload.items;
  if (Array.isArray(candidateArr)) {
    for (const item of candidateArr) walk(item, 0);
  } else if (Array.isArray(candidateRoot)) {
    for (const item of candidateRoot) walk(item, 0);
  } else if (candidateRoot && typeof candidateRoot === 'object') {
    walk(candidateRoot, 0);
  }

  let runningOffset = 0;
  const minStartNs = rawList.reduce((acc, { node }) => {
    const ns = Number(node.start_ns ?? node.start_time_ns ?? 0);
    return ns > 0 && (acc === 0 || ns < acc) ? ns : acc;
  }, 0);

  return rawList.map(({ node, depth }, idx) => {
    const dur = Number(node.duration_ms ?? node.latency_ms ?? 0) || 0;
    const startNs = Number(node.start_ns ?? node.start_time_ns ?? 0);
    const offsetMs = minStartNs > 0 && startNs >= minStartNs ? (startNs - minStartNs) / 1_000_000 : runningOffset;
    runningOffset += dur * 0.4;
    const attrs = (node.attributes && typeof node.attributes === 'object' ? node.attributes : {}) as Record<string, unknown>;
    return {
      id: String(node.span_id ?? node.id ?? `span-${idx}`),
      depth,
      name: String(node.name ?? node.operation ?? node.tool_name ?? `span-${idx}`),
      kind: String(node.kind ?? node.span_kind ?? node.type ?? 'SPAN'),
      status: String(node.status ?? 'OK'),
      durationMs: dur,
      startOffsetMs: Math.max(0, offsetMs),
      stepIndex: Number(node.step_index ?? idx),
      model: String(node.model ?? attrs['llm.model_name'] ?? ''),
      attributes: attrs,
      raw: node,
    };
  });
}

function rowToRecentTrace(columns: string[], row: Record<string, unknown> | unknown[]): RecentTraceRow {
  const get = (key: string) => {
    if (Array.isArray(row)) {
      const i = columns.indexOf(key);
      return i >= 0 ? row[i] : undefined;
    }
    return row[key];
  };
  return {
    trace_id: String(get('trace_id') ?? ''),
    agent_name: String(get('agent_name') ?? 'agent'),
    span_count: Number(get('span_count') ?? 0),
    duration_ms: Number(get('duration_ms') ?? 0),
    error_count: Number(get('error_count') ?? 0),
  };
}

export default function ObservatoryPage({ standalonePort4318 = false }: { standalonePort4318?: boolean }) {
  const [workspaceMenuOpen, setWorkspaceMenuOpen] = useState(false);
  const [section, setSection] = useState<ObsSection>('traces');
  const [stats, setStats] = useState<ObservatoryStats | null>(null);
  const [ownedTraces, setOwnedTraces] = useState<OwnedTrace[] | null>(null);
  const [ownerOnline, setOwnerOnline] = useState(false);
  const scoped = ownedTraces !== null;
  const [offlineErr, setOfflineErr] = useState('');
  const [notice, setNotice] = useState('');
  const [busyAction, setBusyAction] = useState('');

  // Console state
  const [acInput, setAcInput] = useState('');
  const [acData, setAcData] = useState<AutocompletePayload | null>(null);
  const [sqlText, setSqlText] = useState('');
  const [sqlRes, setSqlRes] = useState<QueryPayload | null>(null);
  const [sqlErr, setSqlErr] = useState('');
  const [sqlBusy, setSqlBusy] = useState(false);
  const sqlSeq = useRef(0);
  const acSeq = useRef(0);
  const statsSeq = useRef(0);
  const tracesSeq = useRef(0);
  const inspectSeq = useRef(0);
  const autoInspectedTrace = useRef('');
  const inspectingTrace = useRef('');
  const traceIdInputRef = useRef('');
  const [sortCol, setSortCol] = useState<string>('');
  const [sortDir, setSortDir] = useState<'asc' | 'desc'>('asc');

  // Langfuse-style Trace inspector state
  const [recentTraces, setRecentTraces] = useState<RecentTraceRow[]>([]);
  const [traceIdInput, setTraceIdInputState] = useState('');
  const setTraceIdInput = (value: string) => {
    traceIdInputRef.current = value;
    setTraceIdInputState(value);
  };
  const [traceViewMode, setTraceViewMode] = useState<TraceViewMode>('waterfall');
  const [inspectorTab, setInspectorTab] = useState<InspectorTab>('span');
  const [selectedSpanId, setSelectedSpanId] = useState('');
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

  const normalizedSpans = useMemo(() => normalizeTraceNodes(traceTreeOut), [traceTreeOut]);
  const totalTraceMs = useMemo(() => {
    const mx = normalizedSpans.reduce((acc, s) => Math.max(acc, s.startOffsetMs + s.durationMs), 0);
    return Math.max(mx, 1);
  }, [normalizedSpans]);
  const selectedSpan = useMemo(
    () => normalizedSpans.find((s) => s.id === selectedSpanId) || normalizedSpans[0] || null,
    [normalizedSpans, selectedSpanId],
  );

  const loadRecentTraces = useCallback(async () => {
    const seq = ++tracesSeq.current;
    try {
      const res = await apiReq<QueryPayload>('/api/v1/query', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          query: 'SELECT trace_id, agent_name, span_count, ROUND(duration_ms, 2) AS duration_ms, error_count FROM traces ORDER BY duration_ms DESC LIMIT 15',
        }),
      });
      if (seq !== tracesSeq.current) return;
      if (res.columns && Array.isArray(res.rows)) {
        const list = res.rows
          .map((r) => rowToRecentTrace(res.columns, r))
          .filter((t) => Boolean(t.trace_id));
        setRecentTraces(list);
        if (!traceIdInputRef.current && list[0]) {
          setTraceIdInput(list[0].trace_id);
        }
      }
    } catch {
      // Leave empty cleanly when offline.
    }
  }, []);

  const refreshStats = useCallback(async () => {
    setOfflineErr('');
    const seq = ++statsSeq.current;
    const acRequestSeq = acSeq.current;
    try {
      if (!standalonePort4318) {
        const status = await apiReq<{ reachable: boolean; owned_traces?: OwnedTrace[] }>('/api/trajectdb/status');
        if (seq !== statsSeq.current) return;
        if (status.owned_traces) {
          setStats(null);
          setOwnedTraces(status.owned_traces);
          setOwnerOnline(status.reachable);
          const tid = traceIdInputRef.current || status.owned_traces[0]?.trace_id || '';
          setTraceIdInput(tid);
          return tracePresets(tid)[0]?.sql;
        }
      }
      const [s, ac, br] = await Promise.all([
        apiReq<ObservatoryStats>('/api/v1/stats'),
        apiReq<AutocompletePayload>(`/api/v1/autocomplete?prefix=${encodeURIComponent(acInput.trim())}&limit=8`).catch(() => null),
        apiReq<{ branches?: BranchSummary[] }>('/api/v1/branches').catch(() => ({ branches: [] })),
      ]);
      if (seq !== statsSeq.current) return;
      setOwnedTraces(null);
      setStats(s);
      if (ac && acRequestSeq === acSeq.current) setAcData(ac);
      const list = br.branches || [];
      setBranches(list);
      if (list.length > 0 && !diffTargetBranch) {
        setDiffTargetBranch(list[0].name);
        setExpB(list[0].name);
      }
      await loadRecentTraces();
      return SQL_PRESETS[0].sql;
    } catch (err) {
      if (seq !== statsSeq.current) return;
      setStats(null);
      setOwnerOnline(false);
      setOfflineErr(err instanceof Error ? err.message : 'TrajectDB unreachable');
    }
  }, [acInput, diffTargetBranch, loadRecentTraces, standalonePort4318]);

  const executeSql = useCallback(async (queryToRun?: string) => {
    const q = (queryToRun ?? sqlText).trim();
    if (!q) return;
    const seq = ++sqlSeq.current;
    if (queryToRun) setSqlText(queryToRun);
    setSqlBusy(true);
    setSqlErr('');
    try {
      const res = await apiReq<QueryPayload>('/api/v1/query', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ query: q }),
      });
      if (seq !== sqlSeq.current) return;
      setSqlRes(res);
      const firstRow = res.rows?.[0];
      if (!traceIdInputRef.current && firstRow && !Array.isArray(firstRow) && typeof firstRow.trace_id === 'string') {
        setTraceIdInput(firstRow.trace_id);
      }
    } catch (err) {
      if (seq !== sqlSeq.current) return;
      setSqlRes(null);
      setSqlErr(err instanceof Error ? err.message : 'Query failed');
    } finally {
      if (seq === sqlSeq.current) setSqlBusy(false);
    }
  }, [sqlText]);

  useEffect(() => {
    refreshStats().then((sql) => { if (sql) executeSql(sql); });
    // Load live stats, recent traces, and spans on mount.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    if (scoped || !stats) return;
    const seq = ++acSeq.current;
    const timer = window.setTimeout(() => {
      apiReq<AutocompletePayload>(`/api/v1/autocomplete?prefix=${encodeURIComponent(acInput.trim())}&limit=8`)
        .then((data) => {
          if (seq === acSeq.current) setAcData(data);
        })
        .catch(() => {});
    }, 150);
    return () => window.clearTimeout(timer);
  }, [acInput, scoped, stats]);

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

  async function inspectTrace(overrideTid?: string): Promise<boolean> {
    const tid = (overrideTid ?? traceIdInput).trim();
    if (!tid) return false;
    const seq = ++inspectSeq.current;
    inspectingTrace.current = tid;
    if (autoInspectedTrace.current !== tid) autoInspectedTrace.current = '';
    if (overrideTid) setTraceIdInput(overrideTid);
    setSection('traces');
    setInspectorTab('span');
    setTraceErr('');
    setReplayOut(null);
    setSelectedSpanId('');
    setTraceTreeOut(null);
    setTraceCacheOut(null);
    try {
      const enc = encodeURIComponent(tid);
      const run = ownedTraces?.find((r) => r.trace_id === tid);
      const cachePath = run ? '/api/trajectories/' + encodeURIComponent(run.run_id) + '/cache'
        : scoped ? null : '/api/v1/traces/' + enc + '/cache';
      const [tr, ca] = await Promise.all([
        apiReq<Record<string, unknown>>(`/api/v1/traces/${enc}/tree`),
        cachePath ? apiReq<Record<string, unknown>>(cachePath).catch(() => null) : null,
      ]);
      if (seq !== inspectSeq.current) return false;
      inspectingTrace.current = '';
      setTraceTreeOut(tr);
      setTraceCacheOut(ca);
      autoInspectedTrace.current = tid;
      const nodes = normalizeTraceNodes(tr);
      if (nodes[0]) {
        setSelectedSpanId(nodes[0].id);
        setReplayStep(nodes[0].stepIndex);
      }
      return true;
    } catch (err) {
      if (seq !== inspectSeq.current) return false;
      inspectingTrace.current = '';
      setTraceTreeOut(null);
      setTraceCacheOut(null);
      setTraceErr(err instanceof Error ? err.message : 'Trace lookup failed');
      autoInspectedTrace.current = '';
      return false;
    }
  }

  async function handleCreateReplay(explicitStep?: number) {
    const tid = traceIdInput.trim();
    const step = explicitStep ?? replayStep;
    if (!tid) return;
    const seq = inspectSeq.current;
    setReplayStep(step);
    setTraceErr('');
    try {
      const plan = await apiReq<Record<string, unknown>>(
        `/api/v1/replay/${encodeURIComponent(tid)}/${encodeURIComponent(String(step))}`,
        { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' },
      );
      if (seq !== inspectSeq.current) return;
      setReplayOut(plan);
      setInspectorTab('replay');
    } catch (err) {
      if (seq !== inspectSeq.current) return;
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

  const isOnline = scoped ? ownerOnline : Boolean(stats);
  const [traceReload, setTraceReload] = useState(0);
  useEffect(() => {
    const tid = traceIdInput.trim();
    if (section !== 'traces' || !isOnline || !/^[0-9a-f]{32}$/i.test(tid)) return;
    if (autoInspectedTrace.current === tid || inspectingTrace.current === tid) return;
    void inspectTrace(tid);
    // Load a complete trace id only. Partial typing stays in the input until Inspect.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [section, isOnline, traceIdInput, traceReload]);
  const presets = scoped ? tracePresets(traceIdInput) : SQL_PRESETS;
  const startCliCmd = 'python -m veripr.cli trajectdb start';

  const sqlLineCount = Math.max(4, sqlText.split('\n').length);

  const sortedSqlRows = useMemo(() => {
    if (!sqlRes || !sqlRes.rows || !sqlRes.columns) return [];
    if (!sortCol) return sqlRes.rows;
    const colIdx = sqlRes.columns.indexOf(sortCol);
    if (colIdx < 0) return sqlRes.rows;
    const copy = [...sqlRes.rows];
    copy.sort((a, b) => {
      const va = Array.isArray(a) ? a[colIdx] : (a as Record<string, unknown>)[sortCol];
      const vb = Array.isArray(b) ? b[colIdx] : (b as Record<string, unknown>)[sortCol];
      const na = typeof va === 'number' ? va : Number(va);
      const nb = typeof vb === 'number' ? vb : Number(vb);
      let cmp = 0;
      if (Number.isFinite(na) && Number.isFinite(nb) && va !== '' && vb !== '' && va !== null && vb !== null) {
        cmp = na - nb;
      } else {
        cmp = String(va ?? '').localeCompare(String(vb ?? ''));
      }
      return sortDir === 'asc' ? cmp : -cmp;
    });
    return copy;
  }, [sqlRes, sortCol, sortDir]);

  function handleSortColumn(col: string) {
    if (sortCol === col) {
      setSortDir((d) => (d === 'asc' ? 'desc' : 'asc'));
    } else {
      setSortCol(col);
      setSortDir('asc');
    }
  }

  function handleExportCsv() {
    if (!sqlRes || !sqlRes.columns || sqlRes.columns.length === 0) {
      showNotice('Run a SQL query first to export CSV.');
      return;
    }
    const esc = (v: unknown) => {
      const s = v === null || v === undefined ? '' : typeof v === 'object' ? JSON.stringify(v) : String(v);
      return /[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
    };
    const lines = [sqlRes.columns.map(esc).join(',')];
    for (const row of sortedSqlRows) {
      lines.push(
        sqlRes.columns
          .map((c, i) => esc(Array.isArray(row) ? row[i] : (row as Record<string, unknown>)[c]))
          .join(','),
      );
    }
    const blob = new Blob([lines.join('\n')], { type: 'text/csv;charset=utf-8;' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `trajectdb-query-${Date.now()}.csv`;
    a.click();
    URL.revokeObjectURL(url);
    showNotice(`Exported ${sortedSqlRows.length} row(s) to CSV.`);
  }

  const queryModeBadge = useMemo(() => {
    const head = (sqlText.trim().split(/\s+/)[0] || 'SELECT').toUpperCase();
    return head === 'SELECT' || head === 'WITH' ? 'SQL · SELECT only' : `ATQL · ${head}`;
  }, [sqlText]);

  const merkleDedupDisplay = useMemo(() => {
    if (!stats) return '—';
    const r = Number(stats.merkle_dedup_savings_ratio || 0);
    if (!Number.isFinite(r) || r <= 0) return '1.00x';
    if (r <= 1) return `${(r * 100).toFixed(1)}%`;
    return `${r.toFixed(2)}x`;
  }, [stats]);

  const cacheReusePct = (() => {
    if (!traceCacheOut) return 0;
    const raw = Number(traceCacheOut.reuse_pct ?? traceCacheOut.hit_rate ?? traceCacheOut.prompt_cache_hit_ratio ?? 0);
    return Number.isFinite(raw) ? Math.max(0, Math.min(100, raw <= 1 ? raw * 100 : raw)) : 0;
  })();

  const searchHits: Array<Record<string, unknown>> = useMemo(() => {
    if (!clusterOut) return [];
    if (Array.isArray(clusterOut)) return clusterOut.filter((x): x is Record<string, unknown> => Boolean(x && typeof x === 'object'));
    if (typeof clusterOut === 'object') {
      const obj = clusterOut as Record<string, unknown>;
      const arr = obj.results || obj.hits || obj.clusters;
      if (Array.isArray(arr)) return arr.filter((x): x is Record<string, unknown> => Boolean(x && typeof x === 'object'));
    }
    return [];
  }, [clusterOut]);

  return (
    <div className="vp-shell vp-obs-theme ocr-theme-inverted">
      <StudioHeader observatory standalone={standalonePort4318} />
      <div className="vp-layout">
        {/* Observatory workspace navigation */}
        <aside className="vp-sidebar" aria-label="TrajectDB Navigation">
          <button type="button" className="studio-workspace-toggle"
            aria-expanded={workspaceMenuOpen} aria-controls="obs-workspace-nav"
            onClick={() => setWorkspaceMenuOpen(open => !open)}>
            Observatory <StudioIcon name="chevron" />
          </button>
          <div className="vp-obs-brand-head">
            <div>
              <div style={{ fontSize: 14, fontWeight: 700, color: '#f0f6fc', lineHeight: 1.2 }}>TrajectDB</div>
              <div style={{ fontSize: 11, fontFamily: 'ui-monospace, Menlo, monospace', color: '#fda4af' }}>Observatory</div>
            </div>
            <span className="vp-obs-port-pill">
              <span className={`vp-health-dot ${isOnline ? 'ok' : 'warn'}`} style={{ marginRight: 0 }} /> {isOnline ? 'Online' : 'Offline'}
            </span>
          </div>

          {scoped ? <div className="vp-field-hint">Your review traces</div> : !isOnline && !standalonePort4318 ? (
            <button type="button" className="vp-obs-sync-btn" disabled={busyAction === 'start'} onClick={handleStartTrajectDB}>
              {busyAction === 'start' ? 'Starting…' : 'Start TrajectDB'}
            </button>
          ) : !standalonePort4318 ? (
            <button type="button" className="vp-obs-sync-btn" disabled={busyAction === 'sync'} onClick={handleSyncRuns}>
              {busyAction === 'sync' ? 'Syncing…' : 'Sync SQLite → TrajectDB'}
            </button>
          ) : (
            <button
              type="button"
              className="vp-obs-sync-btn"
              disabled={sqlBusy}
              onClick={() => {
                setSection('console');
                executeSql();
              }}
            >
              {sqlBusy ? 'Running…' : 'Run SQL Query'}
            </button>
          )}

          {standalonePort4318 ? (
            <a className="vp-obs-back-btn" href={studioHref('/studio')}>
              <span className="studio-back-arrow"><StudioIcon name="arrow" /></span> Back to VeriPR Studio
            </a>
          ) : (
            <Link className="vp-obs-back-btn" to="/studio">
              <span className="studio-back-arrow"><StudioIcon name="arrow" /></span> Back to VeriPR Studio
            </Link>
          )}

          <div className="studio-sidebar-label">Navigation</div>
          <nav id="obs-workspace-nav" className={`vp-sidebar-nav ${workspaceMenuOpen ? 'is-open' : ''}`}
            aria-label="Observatory workspace" onClick={() => setWorkspaceMenuOpen(false)}>
            <button type="button" className={`vp-nav-item ${section === 'traces' ? 'is-active' : ''}`} onClick={() => setSection('traces')}>
              <StudioIcon name="trace" /><span>Trace Inspector</span>
              <span className="vp-nav-count">{ownedTraces?.length ?? recentTraces.length}</span>
            </button>
            <button type="button" className={`vp-nav-item ${section === 'console' ? 'is-active' : ''}`} onClick={() => setSection('console')}>
              <StudioIcon name="terminal" /><span>SQL &amp; ATQL Console</span>
            </button>
            {!scoped && <>
            <button type="button" className={`vp-nav-item ${section === 'branches' ? 'is-active' : ''}`} onClick={() => setSection('branches')}>
              <StudioIcon name="graph" /><span>Branches &amp; Merkle</span>
              <span className="vp-nav-count">{branches.length}</span>
            </button>
            <button type="button" className={`vp-nav-item ${section === 'clusters' ? 'is-active' : ''}`} onClick={() => setSection('clusters')}>
              <StudioIcon name="search" /><span>Search &amp; Clusters</span>
            </button>
            <button type="button" className={`vp-nav-item ${section === 'connect' ? 'is-active' : ''}`} onClick={() => setSection('connect')}>
              <StudioIcon name="connect" /><span>Connect (OTLP / PG)</span>
            </button>
            </>}
          </nav>

          {!scoped && <>
          <div className="vp-health-foot">
            <div className="vp-obs-kpi-head">
              <span>Engine KPIs</span>
              <span style={{ color: '#fda4af', fontFamily: 'ui-monospace, Menlo, monospace' }}>:4319</span>
            </div>
            <div className="vp-health-row">
              <span>Total Traces</span>
              <code style={{ fontSize: 11.5, color: '#e6edf3' }}>{stats ? stats.total_traces.toLocaleString() : '—'}</code>
            </div>
            <div className="vp-health-row">
              <span>Spans</span>
              <code style={{ fontSize: 11.5, color: '#e6edf3' }}>{stats ? stats.total_spans.toLocaleString() : '—'}</code>
            </div>
            <div className="vp-health-row">
              <span>Eval Scores</span>
              <code style={{ fontSize: 11.5, color: '#e6edf3' }}>{stats ? stats.eval_scores_count.toLocaleString() : '—'}</code>
            </div>
            <div className="vp-health-row">
              <span>Merkle Dedup</span>
              <code style={{ fontSize: 11.5, color: '#2bde5e' }}>{merkleDedupDisplay}</code>
            </div>
            <div className="vp-health-row">
              <span>PII Redactions</span>
              <code style={{ fontSize: 11.5, color: '#f2cc60' }}>{stats ? stats.pii_redactions_total : '—'}</code>
            </div>
            <button type="button" className="ocr-btn" style={{ width: '100%', height: 28, fontSize: 11.5, marginTop: 6 }} disabled={busyAction === 'compact' || !isOnline} onClick={handleCompact}>
              {busyAction === 'compact' ? 'Compacting…' : 'Compact DB'}
            </button>
          </div>
          </>}
        </aside>

        {/* RIGHT PANEL */}
        <main className="vp-main">
          {/* Restored Animated Neural-Matrix Observatory Banner */}
          <header className="observatory-heading">
            <div>
              <h1>
                {section === 'console' && 'SQL & ATQL console'}
                {section === 'traces' && 'Trace timeline'}
                {section === 'branches' && 'Branches'}
                {section === 'clusters' && 'Search'}
                {section === 'connect' && 'Connect'}
              </h1>
              <p>
                {section === 'console' && 'Read-only SQL and ATQL. Queries cannot write to TrajectDB.'}
                {section === 'traces' && 'The selected trace loads automatically. Open SQL only if you need a custom query.'}
                {section === 'branches' && 'Compare copy-on-write branches of recorded traces.'}
                {section === 'clusters' && 'Search traces by text or similarity.'}
                {section === 'connect' && 'Connection details for this TrajectDB instance.'}
              </p>
            </div>
            <span>{isOnline ? 'Connected' : 'Offline'}</span>
          </header>

          <div className="vp-obs-topbar">
            <div style={{ display: 'flex', alignItems: 'center', flexWrap: 'wrap', gap: 8 }}>
              <span className="vp-obs-ro-badge">READ-ONLY · CoW Snapshot</span>
            </div>
            <div style={{ display: 'flex', alignItems: 'center', flexWrap: 'wrap', gap: 8 }}>
              <span style={{ fontFamily: 'ui-monospace, Menlo, monospace', fontSize: 11.5, color: '#8b949e' }}>
                PG Wire :5432 · ClickHouse HTTP
              </span>
              {section === 'console' && (
                <button type="button" className="ocr-btn" style={{ height: 28, fontSize: 12 }} onClick={handleExportCsv}>
                  Export CSV
                </button>
              )}
              <button
                type="button"
                className="ocr-btn"
                style={{ height: 28, fontSize: 12 }}
                onClick={() => {
                  if (!traceTreeOut) {
                    autoInspectedTrace.current = '';
                    setTraceReload((n) => n + 1);
                  }
                  void refreshStats();
                }}
              >
                Refresh
              </button>
            </div>
          </div>

          {notice && <div className="vp-alert ok">{notice}</div>}

          {!isOnline && (
            <div className="vp-card" style={{ borderColor: 'rgba(225, 29, 72, 0.35)' }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 12 }}>
                <div>
                  <div style={{ fontSize: 15, fontWeight: 700, color: '#f0f6fc' }}>TrajectDB server is offline</div>
                  <div className="vp-field-hint" style={{ marginTop: 4 }}>
                    {offlineErr || 'The local TrajectDB engine is not running. Start it to inspect traces and run read-only queries.'}
                  </div>
                </div>
                <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                  {!standalonePort4318 && !scoped && (
                    <>
                      <button type="button" className="vp-obs-run-btn" style={{ height: 34 }} disabled={busyAction === 'start'} onClick={handleStartTrajectDB}>
                        {busyAction === 'start' ? 'Starting…' : 'Start TrajectDB'}
                      </button>
                      <button type="button" className="ocr-btn" style={{ height: 34 }} disabled={busyAction === 'sync'} onClick={handleSyncRuns}>
                        {busyAction === 'sync' ? 'Syncing…' : 'Sync Runs'}
                      </button>
                    </>
                  )}
                  <button type="button" className="ocr-btn" style={{ height: 34 }} onClick={() => copyText(startCliCmd, 'CLI command')}>Copy CLI</button>
                </div>
              </div>
              <pre className="vp-connect-code" style={{ marginTop: 12 }}>{startCliCmd}</pre>
            </div>
          )}

          {/* VIEW 1: STITCH SQL & ATQL CONSOLE */}
          {section === 'console' && (
            <>
              {scoped && (
                <p className="vp-field-hint">
                  {ownedTraces.length ? 'Choose a trace in Trace Inspector, then select a preset to query it.' : 'Run a review in Studio to create your first trace.'}
                </p>
              )}
              <div className="vp-presets" style={{ marginTop: 0, marginBottom: 14, alignItems: 'center' }}>
                <span style={{ fontSize: 12, color: '#8b949e', fontWeight: 500, marginRight: 4 }}>Presets:</span>
                {presets.map((p) => {
                  const active = sqlText.trim() === p.sql.trim();
                  return (
                    <button
                      key={p.label}
                      type="button"
                      className={`vp-preset-pill ${active ? 'accent' : ''}`}
                      style={active ? { background: '#2d0b16', borderColor: '#e11d48', color: '#fda4af' } : undefined}
                      onClick={() => executeSql(p.sql)}
                    >
                      {p.label}
                    </button>
                  );
                })}
              </div>

              <section className="vp-obs-editor-card">
                <div className="vp-obs-editor-head">
                  <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                    <span style={{ color: '#e11d48', fontFamily: 'ui-monospace, Menlo, monospace', fontWeight: 700 }}>&lt;&gt;</span>
                    <span style={{ fontSize: 13, fontWeight: 600, color: '#f0f6fc' }}>Query Editor</span>
                    <span style={{ padding: '2px 8px', borderRadius: 4, background: '#0d1117', border: '1px solid #21262d', fontFamily: 'ui-monospace, Menlo, monospace', fontSize: 11, color: '#8b949e' }}>
                      {queryModeBadge}
                    </span>
                  </div>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                    <button
                      type="button"
                      className="ocr-btn"
                      style={{ height: 30, fontSize: 12 }}
                      onClick={() => setSqlText(presets[0]?.sql || '')}
                    >
                      Reset
                    </button>
                    <button
                      type="button"
                      className="vp-obs-run-btn"
                      disabled={sqlBusy}
                      onClick={() => executeSql()}
                    >
                      <span>▶ {sqlBusy ? 'Running…' : 'Run Query'}</span>
                      <span className="vp-obs-kbd">Ctrl+Enter</span>
                    </button>
                  </div>
                </div>

                <div className="vp-obs-editor-body">
                  <div className="vp-obs-line-gutter" aria-hidden="true">
                    {Array.from({ length: sqlLineCount }, (_, i) => (
                      <div key={i}>{i + 1}</div>
                    ))}
                  </div>
                  <textarea
                    rows={Math.min(10, sqlLineCount)}
                    className="vp-obs-sql-input"
                    aria-label="TrajectDB SQL query"
                    spellCheck={false}
                    value={sqlText}
                    onChange={(e) => setSqlText(e.target.value)}
                    onKeyDown={(e) => {
                      if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') {
                        e.preventDefault();
                        executeSql();
                      }
                    }}
                    placeholder="SELECT * FROM spans LIMIT 25"
                  />
                </div>

                <div className="vp-obs-editor-foot">
                  <div style={{ display: 'flex', flexWrap: 'wrap', gap: 16, alignItems: 'center' }}>
                    {sqlRes ? (
                      <>
                        <span style={{ color: '#2bde5e', display: 'inline-flex', alignItems: 'center', gap: 6 }}>
                          <span className="vp-health-dot ok" style={{ marginRight: 0 }} />
                          Executed in {Number(sqlRes.elapsed_ms || 0).toFixed(2)} ms
                        </span>
                        <span>
                          {sqlRes.segments_pruned ?? 0} / {(sqlRes.segments_scanned ?? 0) + (sqlRes.segments_pruned ?? 0)} segments pruned
                        </span>
                        <span>{sqlRes.row_count} row{sqlRes.row_count === 1 ? '' : 's'} returned</span>
                      </>
                    ) : (
                      <span>Select a preset or press Ctrl+Enter to query TrajectDB.</span>
                    )}
                  </div>
                  <span>WAL LSN: {stats ? stats.last_lsn : '—'}</span>
                </div>
              </section>

              {!scoped && <>
              <details className="vp-adv-details" style={{ marginTop: 0, marginBottom: 14 }}>
                <summary>Schema &amp; autocomplete helper</summary>
                <div style={{ marginTop: 10 }}>
                  <div className="vp-input-row" style={{ marginBottom: 10 }}>
                    <input className="vp-input" style={{ flex: 1, minWidth: 220, height: 34 }} value={acInput} onChange={(e) => setAcInput(e.target.value)} placeholder="Filter tables, columns, attributes, or search terms…" />
                    <button type="button" className="ocr-btn" style={{ height: 34 }} onClick={() => executeSql('SELECT attr_key, value_type, non_null_rows, min_num, max_num FROM attribute_catalog ORDER BY non_null_rows DESC')}>
                      Attribute Catalog
                    </button>
                    <button type="button" className="ocr-btn" style={{ height: 34 }} onClick={() => executeSql('DESCRIBE observations')}>
                      Describe Columns
                    </button>
                  </div>
                  {acData && (
                    <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
                      {(acData.tables || []).slice(0, 5).map((t) => (
                        <button key={`t-${t}`} type="button" className="ocr-filter-chip" onClick={() => setSqlText((s) => `${s.trim()} ${t}`)}>table: {t}</button>
                      ))}
                      {(acData.columns || []).slice(0, 6).map((c) => (
                        <button key={`c-${c.name}`} type="button" className="ocr-filter-chip" onClick={() => setSqlText((s) => `${s.trim()} ${c.name}`)}>{c.name} ({c.type})</button>
                      ))}
                      {(acData.attributes || []).slice(0, 4).map((a) => (
                        <button key={`a-${a.key}`} type="button" className="ocr-filter-chip" onClick={() => setSqlText((s) => `${s.trim()} attributes->${sqlSingleQuote(a.key)}`)}>attr: {a.key}</button>
                      ))}
                      {(acData.terms || []).slice(0, 4).map((tm) => (
                        <button key={`m-${tm.term}`} type="button" className="ocr-filter-chip" onClick={() => executeSql(`SELECT trace_id, name, model FROM spans WHERE SEARCH_TEXT(${sqlSingleQuote(tm.term)}) LIMIT 25`)}>term: {tm.term}</button>
                      ))}
                    </div>
                  )}
                </div>
              </details>
              </>}

              {sqlErr && <div className="vp-alert err">{sqlErr}</div>}
              {sqlRes?.text && <div className="vp-card"><pre className="vp-connect-code">{sqlRes.text}</pre></div>}

              {sqlRes && !sqlRes.text && sqlRes.columns && (
                <section className="vp-obs-results-card">
                  <div className="vp-obs-results-head">
                    <strong style={{ fontSize: 13, color: '#f0f6fc' }}>Query Results ({sortedSqlRows.length})</strong>
                    <span style={{ fontFamily: 'ui-monospace, Menlo, monospace', fontSize: 11.5, color: '#8b949e' }}>
                      Click any column header to sort
                    </span>
                  </div>
                  <div className="ocr-table-scroll vp-obs-results-scroll" role="region" aria-label="Query results" tabIndex={0} style={{ border: 'none', borderRadius: 0 }}>
                    <table className="ocr-table">
                      <thead>
                        <tr>
                          {sqlRes.columns.map((c) => (
                            <th key={c} aria-sort={sortCol === c ? (sortDir === 'asc' ? 'ascending' : 'descending') : 'none'}>
                              <button type="button" className="vp-obs-th-btn" onClick={() => handleSortColumn(c)}>
                                <span>{c}</span>
                                {sortCol === c && <span style={{ color: '#fda4af' }}>{sortDir === 'asc' ? '▲' : '▼'}</span>}
                              </button>
                            </th>
                          ))}
                        </tr>
                      </thead>
                      <tbody>
                        {sortedSqlRows.length === 0 ? (
                          <tr><td colSpan={sqlRes.columns.length || 1} style={{ textAlign: 'center', padding: 28, color: '#8b949e' }}>No rows matched.</td></tr>
                        ) : sortedSqlRows.map((row, idx) => (
                          <tr key={idx}>
                            {sqlRes.columns.map((col, colIdx) => {
                              const raw = Array.isArray(row) ? row[colIdx] : (row as Record<string, unknown>)[col];
                              const val = raw === null || raw === undefined ? '' : (typeof raw === 'number' && !Number.isInteger(raw) ? raw.toFixed(4) : (typeof raw === 'object' ? JSON.stringify(raw) : String(raw)));
                              if (!val) return <td key={`${col}-${colIdx}`} style={{ color: '#484f58' }}>—</td>;
                              if (col === 'trace_id' && val.length >= 16) {
                                return (
                                  <td key={`${col}-${colIdx}`}>
                                    <button type="button" className="ocr-btn" style={{ height: 24, padding: '0 8px', fontSize: 11.5, color: '#fda4af', borderColor: 'rgba(225,29,72,0.3)' }} onClick={() => inspectTrace(val)}>
                                      {val.slice(0, 14)}…
                                    </button>
                                  </td>
                                );
                              }
                              if (col === 'kind') {
                                const kCls = val.toUpperCase();
                                return (
                                  <td key={`${col}-${colIdx}`}>
                                    <span className={`vp-kind-pill ${kCls}`}>{kCls}</span>
                                  </td>
                                );
                              }
                              if (col === 'status') {
                                const ok = val.toUpperCase() === 'OK';
                                const err = val.toUpperCase().includes('ERR') || val.toUpperCase().includes('FAIL') || val.toUpperCase().includes('429');
                                return (
                                  <td key={`${col}-${colIdx}`}>
                                    <span style={{ display: 'inline-flex', alignItems: 'center', gap: 5, fontFamily: 'ui-monospace, Menlo, monospace', fontSize: 11.5, color: ok ? '#2bde5e' : err ? '#ffa198' : '#e6edf3' }}>
                                      <span className={`vp-health-dot ${ok ? 'ok' : 'warn'}`} style={{ marginRight: 0, background: err ? '#f85149' : undefined }} />
                                      {val}
                                    </span>
                                  </td>
                                );
                              }
                              return <td key={`${col}-${colIdx}`}><span className="ocr-mono" title={val}>{val}</span></td>;
                            })}
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </section>
              )}
            </>
          )}

          {/* VIEW 2: LANGFUSE-STYLE MASTER-DETAIL TRACE INSPECTOR */}
          {section === 'traces' && (
            <>
              <div className="vp-card" style={{ padding: '12px 14px' }}>
                <div className="vp-input-row">
                  {ownedTraces && (
                    <select className="vp-input" style={{ flex: '1 1 220px' }} aria-label="Your recent traces" value={traceIdInput}
                      onChange={(e) => { if (e.target.value) inspectTrace(e.target.value); }}>
                      <option value="">Your recent traces ({ownedTraces.length})</option>
                      {ownedTraces.map((t) => <option key={t.trace_id} value={t.trace_id}>{t.run_id} · {t.trace_id.slice(0, 10)}</option>)}
                    </select>
                  )}
                  {recentTraces.length > 0 && (
                    <select
                      className="vp-filter-select"
                      style={{ height: 38, maxWidth: 260 }}
                      value={recentTraces.some((t) => t.trace_id === traceIdInput) ? traceIdInput : ''}
                      onChange={(e) => {
                        if (e.target.value) inspectTrace(e.target.value);
                      }}
                    >
                      <option value="">Recent traces ({recentTraces.length})…</option>
                      {recentTraces.map((t) => (
                        <option key={t.trace_id} value={t.trace_id}>
                          {t.agent_name} · {t.trace_id.slice(0, 10)} ({t.span_count} spans, {t.duration_ms.toFixed(0)}ms)
                        </option>
                      ))}
                    </select>
                  )}
                  <input
                    className="vp-input"
                    style={{ flex: '1 1 220px', fontFamily: 'ui-monospace, Menlo, monospace', fontSize: 12.5 }}
                    value={traceIdInput}
                    onChange={(e) => setTraceIdInput(e.target.value)}
                    placeholder="Trace ID (or pick from dropdown)"
                  />
                  <button type="button" className="vp-btn-emerald" style={{ height: 38 }} onClick={() => inspectTrace()}>
                    Inspect
                  </button>
                </div>
              </div>

              {traceErr && <div className="vp-alert err">{traceErr}</div>}

              <div className="vp-trace-split">
                {/* LEFT: TREE / WATERFALL */}
                <div className="vp-trace-tree-pane">
                  <div className="vp-pane-head">
                    <span className="vp-pane-title">Execution ({normalizedSpans.length} spans)</span>
                    <div className="vp-seg-tabs" style={{ padding: 2 }}>
                      <button type="button" className={`vp-seg-tab ${traceViewMode === 'waterfall' ? 'is-active' : ''}`} style={{ padding: '4px 10px', fontSize: 11.5 }} onClick={() => setTraceViewMode('waterfall')}>
                        Waterfall
                      </button>
                      <button type="button" className={`vp-seg-tab ${traceViewMode === 'tree' ? 'is-active' : ''}`} style={{ padding: '4px 10px', fontSize: 11.5 }} onClick={() => setTraceViewMode('tree')}>
                        Tree
                      </button>
                    </div>
                  </div>
                  <div className="vp-trace-list">
                    {normalizedSpans.length === 0 ? (
                      <div style={{ padding: 24, textAlign: 'center', fontSize: 12.5, color: '#8b949e' }}>
                        Pick a trace above and click <strong>Inspect</strong> to load the span waterfall.
                      </div>
                    ) : normalizedSpans.map((sp) => {
                      const kc = kindClass(sp.kind, sp.status);
                      const leftPct = Math.min(96, (sp.startOffsetMs / totalTraceMs) * 100);
                      const widthPct = Math.max(2, Math.min(100 - leftPct, (sp.durationMs / totalTraceMs) * 100));
                      const isSel = selectedSpan?.id === sp.id;
                      return (
                        <button
                          key={sp.id}
                          type="button"
                          className={`vp-span-row ${isSel ? 'is-selected' : ''}`}
                          style={{ paddingLeft: 9 + (traceViewMode === 'tree' ? Math.min(sp.depth, 5) * 16 : 0) }}
                          onClick={() => {
                            setSelectedSpanId(sp.id);
                            setReplayStep(sp.stepIndex);
                            setInspectorTab('span');
                          }}
                        >
                          <div className="vp-span-top">
                            <div style={{ display: 'flex', alignItems: 'center', gap: 6, minWidth: 0 }}>
                              <span className={`vp-kind-pill ${kc}`}>{sp.kind}</span>
                              <span className="vp-span-name">{sp.name}</span>
                            </div>
                            <span className="vp-span-meta">{sp.durationMs.toFixed(1)}ms</span>
                          </div>
                          {traceViewMode === 'waterfall' && (
                            <div className="vp-waterfall-track">
                              <div className={`vp-waterfall-bar ${kc}`} style={{ left: `${leftPct}%`, width: `${widthPct}%` }} />
                            </div>
                          )}
                        </button>
                      );
                    })}
                  </div>
                </div>

                {/* RIGHT: SPAN INSPECTOR */}
                <div className="vp-inspector-pane">
                  <div className="vp-pane-head">
                    <div className="vp-seg-tabs" style={{ padding: 2 }}>
                      <button type="button" className={`vp-seg-tab ${inspectorTab === 'span' ? 'is-active' : ''}`} style={{ padding: '4px 10px', fontSize: 11.5 }} onClick={() => setInspectorTab('span')}>
                        Span Details
                      </button>
                      <button type="button" className={`vp-seg-tab ${inspectorTab === 'cache' ? 'is-active' : ''}`} style={{ padding: '4px 10px', fontSize: 11.5 }} onClick={() => setInspectorTab('cache')}>
                        Prompt Cache
                      </button>
                      {!scoped && <>
                      <button type="button" className={`vp-seg-tab ${inspectorTab === 'replay' ? 'is-active' : ''}`} style={{ padding: '4px 10px', fontSize: 11.5 }} onClick={() => setInspectorTab('replay')}>
                        Replay Plan
                      </button>
                      </>}
                      <button type="button" className={`vp-seg-tab ${inspectorTab === 'raw' ? 'is-active' : ''}`} style={{ padding: '4px 10px', fontSize: 11.5 }} onClick={() => setInspectorTab('raw')}>
                        Raw JSON
                      </button>
                    </div>
                  </div>
                  <div className="vp-inspector-body">
                    {inspectorTab === 'span' && (
                      selectedSpan ? (
                        <>
                          <div>
                            <div style={{ fontSize: 16, fontWeight: 700, color: '#f0f6fc' }}>{selectedSpan.name}</div>
                            <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, marginTop: 8 }}>
                              <span className={`vp-kind-pill ${kindClass(selectedSpan.kind, selectedSpan.status)}`}>{selectedSpan.kind}</span>
                              <span className={`ocr-badge ${selectedSpan.status === 'OK' ? 'verified' : 'quarantined'}`}>{selectedSpan.status}</span>
                              <span className="ocr-mono">{selectedSpan.durationMs.toFixed(2)} ms</span>
                              <span className="ocr-mono">step #{selectedSpan.stepIndex}</span>
                              {selectedSpan.model && <span className="ocr-mono">{selectedSpan.model}</span>}
                            </div>
                          </div>

                          <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                            {!scoped && <>
                            <button type="button" className="vp-btn-emerald" style={{ height: 32, padding: '0 12px', fontSize: 12.5 }} onClick={() => handleCreateReplay(selectedSpan.stepIndex)}>
                              Replay from Step {selectedSpan.stepIndex}
                            </button>
                            </>}
                            <button type="button" className="ocr-btn" style={{ height: 32, fontSize: 12 }} onClick={() => copyText(JSON.stringify(selectedSpan.raw, null, 2), 'Span JSON')}>
                              Copy JSON
                            </button>
                          </div>

                          <div>
                            <div className="vp-field-label">Attributes</div>
                            {Object.keys(selectedSpan.attributes).length === 0 ? (
                              <div className="vp-field-hint" style={{ marginTop: 0 }}>No attributes recorded on this span.</div>
                            ) : (
                              <table className="vp-kv-table">
                                <tbody>
                                  {Object.entries(selectedSpan.attributes).map(([k, v]) => (
                                    <tr key={k}>
                                      <td className="vp-kv-key">{k}</td>
                                      <td className="vp-kv-val">{typeof v === 'object' ? JSON.stringify(v, null, 2) : String(v)}</td>
                                    </tr>
                                  ))}
                                </tbody>
                              </table>
                            )}
                          </div>
                        </>
                      ) : (
                        <div className="vp-field-hint" style={{ marginTop: 0 }}>Select a span from the left panel to inspect its details.</div>
                      )
                    )}

                    {inspectorTab === 'cache' && (
                      traceCacheOut ? (
                        <>
                          <div>
                            <div className="vp-field-label">Merkle-DAG Prompt-Cache Reuse ({cacheReusePct.toFixed(1)}%)</div>
                            <div className="vp-cache-bar"><div className="vp-cache-fill" style={{ width: `${cacheReusePct}%` }} /></div>
                          </div>
                          <table className="vp-kv-table">
                            <tbody>
                              {Object.entries(traceCacheOut).map(([k, v]) => (
                                <tr key={k}>
                                  <td className="vp-kv-key">{k}</td>
                                  <td className="vp-kv-val">{typeof v === 'object' ? JSON.stringify(v, null, 2) : String(v)}</td>
                                </tr>
                              ))}
                            </tbody>
                          </table>
                        </>
                      ) : (
                        <div className="vp-field-hint" style={{ marginTop: 0 }}>Inspect a trace first to view its prompt-cache analysis.</div>
                      )
                    )}

                    {inspectorTab === 'replay' && (
                      <>
                        <div className="vp-input-row">
                          <input type="number" min={0} className="vp-input" style={{ width: 96, height: 34 }} value={replayStep} onChange={(e) => setReplayStep(Math.max(0, Number(e.target.value || 0)))} />
                          <button type="button" className="vp-btn-emerald" style={{ height: 34 }} onClick={() => handleCreateReplay()}>
                            Create Replay Plan
                          </button>
                        </div>
                        {replayOut ? (
                          <pre className="vp-connect-code">{JSON.stringify(replayOut, null, 2)}</pre>
                        ) : (
                          <div className="vp-field-hint" style={{ marginTop: 0 }}>Click <strong>Replay from Step N</strong> on any span to build a forkable replay plan.</div>
                        )}
                      </>
                    )}

                    {inspectorTab === 'raw' && (
                      <pre className="vp-connect-code">
                        {JSON.stringify(traceTreeOut || selectedSpan?.raw || {}, null, 2)}
                      </pre>
                    )}
                  </div>
                </div>
              </div>
            </>
          )}

          {/* VIEW 3: BRANCHES & DIFFS */}
          {section === 'branches' && (
            <>
              {branchErr && <div className="vp-alert err">{branchErr}</div>}
              <div className="ocr-table-scroll" style={{ marginBottom: 16 }}>
                <table className="ocr-table">
                  <thead><tr><th>Branch</th><th>Parent</th><th>Fork Seq</th><th>Merkle Pin</th><th>Description</th></tr></thead>
                  <tbody>
                    {branches.length === 0 ? (
                      <tr><td colSpan={5} style={{ textAlign: 'center', padding: 28, color: '#8b949e' }}>No branches created yet. Run a counterfactual branch from VeriPR Studio to see it here.</td></tr>
                    ) : branches.map((b) => (
                      <tr key={b.branch_id} style={{ cursor: 'pointer' }} onClick={() => { setDiffTargetBranch(b.name); setExpB(b.name); }}>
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

          {/* VIEW 4: SEARCH & CLUSTERS (Card View + Raw Toggle) */}
          {section === 'clusters' && (
            <>
              <div className="vp-card">
                <div className="vp-input-row">
                  <input className="vp-input" style={{ flex: '1 1 280px' }} value={hybridInput} onChange={(e) => setHybridInput(e.target.value)} placeholder="Search spans by keyword or semantic meaning (e.g. SQL injection, timeout)" />
                  <button type="button" className="vp-btn-emerald" style={{ height: 38 }} onClick={handleHybridSearch}>Hybrid Search</button>
                  <button type="button" className="ocr-btn" style={{ height: 38 }} onClick={handleClusterFailures}>Cluster Failures (k=3)</button>
                </div>
              </div>
              {clusterErr && <div className="vp-alert err">{clusterErr}</div>}
              {clusterOut !== null && (
                <div>
                  <div className="vp-field-label" style={{ marginBottom: 10 }}>{clusterTitle}</div>
                  {searchHits.length > 0 && searchHits.map((hit, idx) => {
                    const tid = typeof hit.trace_id === 'string' ? hit.trace_id : '';
                    const title = String(hit.name ?? hit.label ?? hit.cluster_id ?? `Result #${idx + 1}`);
                    const score = hit.score ?? hit.rrf_score;
                    const snippet = String(hit.summary ?? hit.snippet ?? hit.description ?? '');
                    return (
                      <div key={idx} className="vp-search-hit-card">
                        <div className="vp-search-hit-head">
                          <strong style={{ color: '#f0f6fc', fontSize: 14 }}>{title}</strong>
                          <div style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
                            {score !== undefined && <span className="ocr-badge verified">score {Number(score).toFixed(3)}</span>}
                            {tid && (
                              <button type="button" className="ocr-btn" style={{ height: 26, fontSize: 11.5, color: '#f472b6' }} onClick={() => inspectTrace(tid)}>
                                Inspect Trace →
                              </button>
                            )}
                          </div>
                        </div>
                        {snippet && <div style={{ fontSize: 12.5, color: '#9da7b3' }}>{snippet}</div>}
                      </div>
                    );
                  })}
                  <details className="vp-proof-accordion">
                    <summary><span>Raw JSON response</span></summary>
                    <div className="vp-proof-body">
                      <pre className="vp-connect-code" style={{ maxHeight: 420, overflow: 'auto' }}>{JSON.stringify(clusterOut, null, 2)}</pre>
                    </div>
                  </details>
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
                    <button type="button" className="ocr-btn" style={{ height: 28, fontSize: 12 }} onClick={() => copyText(card.cmd, card.title)}>Copy</button>
                  </div>
                  <div style={{ fontSize: 12.5, color: '#9da7b3' }}>{card.desc}</div>
                  <pre className="vp-connect-code">{card.cmd}</pre>
                </div>
              ))}
            </div>
          )}
        </main>
      </div>
    </div>
  );
}
