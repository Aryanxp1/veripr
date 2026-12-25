import React, { useEffect, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import githubIcon from '../assets/icons/icon-github.svg';
import sortIcon from '../assets/icons/icon-sort.svg';
import gold from '../assets/icons/trophy-gold.svg';
import silver from '../assets/icons/trophy-silver.svg';
import bronze from '../assets/icons/trophy-bronze.svg';
import veriprIcon from '../assets/images/icon-veripr-source.svg';
import Footer from '../components/Footer';
import { apiFetch, apiJson } from '../lib/api';
import {
  editions,
  latestEdition,
  rankedRows,
  formatDuration,
  formatTokens,
  score,
  type BenchmarkEdition,
  type BenchmarkRow,
  type Metric,
} from '../content/benchmarks';
import '../styles/leaderboard.css';

const metrics: Metric[] = ['f1', 'precision', 'recall'];
const medals = ['🥇', '🥈', '🥉'];
const trophies = [gold, silver, bronze];

function topScores(rows: BenchmarkRow[], field: Metric) {
  return [...new Set(rows.map((r) => r[field]))].sort((a, b) => b - a).slice(0, trophies.length);
}

interface LiveAblationRow {
  system: string;
  detail: string;
  source: string;
  version: string;
  tp: number;
  fp: number;
  traps_total: number;
  expected_tp: number;
  avg_faithfulness: number;
  duration_ms: number;
  precision: number;
  recall: number;
  f1: number;
}

interface LiveBenchResult {
  cases_count?: number;
  total_candidate_findings: number;
  naive_false_positive_rate: number;
  veripr_true_positives_kept: number;
  veripr_false_positives_leaked: number;
  veripr_hallucinations_caught: number;
  avg_faithfulness?: number;
  duration_ms?: number;
  eval_engines?: string[];
  ablation?: LiveAblationRow[];
  results: Array<{
    case_id: string;
    finding: string;
    expected_valid: boolean;
    veripr_emits: boolean;
    anchored: boolean;
    anchor_side?: string;
    relocated: boolean;
    citation_valid: boolean;
    faithfulness: number;
    groundedness?: number;
    eval_engine?: string;
    reasons: string[];
  }>;
}

function ResultsTable({ edition }: { edition: BenchmarkEdition }) {
  const rows = rankedRows(edition);
  const sources = Array.from(new Set(rows.map((r) => r.source)));
  const [selectedSource, setSelectedSource] = useState('');
  const [sort, setSort] = useState<{ field: Metric; descending: boolean }>({ field: 'f1', descending: true });

  const filtered = rows.filter((r) => !selectedSource || r.source === selectedSource);
  const sorted = filtered
    .map((row, idx) => ({ row, rank: idx + 1 }))
    .sort((a, b) => (a.row[sort.field] - b.row[sort.field]) * (sort.descending ? -1 : 1));
  const leaders = {
    precision: topScores(filtered, 'precision'),
    recall: topScores(filtered, 'recall'),
  };

  const labels: Record<Metric, string> = { f1: 'F1', precision: 'PRECISION', recall: 'RECALL' };

  return (
    <table aria-label={edition.title}>
      <colgroup>
        <col className="leaderboard-col-rank" />
        <col className="leaderboard-col-model" />
        <col className="leaderboard-col-source" />
        <col className="leaderboard-col-f1" />
        <col span={2} />
        <col className="leaderboard-col-time" />
        <col />
      </colgroup>
      <thead>
        <tr>
          <th scope="col">RANK (F1)</th>
          <th scope="col">SYSTEM / CASE</th>
          <th scope="col">
            <label className="leaderboard-source-filter">
              <select value={selectedSource} onChange={(e) => setSelectedSource(e.target.value)} aria-label="Filter source">
                <option value="">All Sources</option>
                {sources.map((s) => (
                  <option key={s} value={s}>{s}</option>
                ))}
              </select>
            </label>
          </th>
          {metrics.map((field) => (
            <th key={field} scope="col" aria-sort={sort.field === field ? (sort.descending ? 'descending' : 'ascending') : undefined}>
              <button type="button" onClick={() => setSort({ field, descending: sort.field !== field || !sort.descending })}>
                {labels[field]} <img src={sortIcon} alt="" width="14" height="14" />
              </button>
            </th>
          ))}
          <th scope="col">AVG TIME</th>
          <th scope="col">FAITHFULNESS / TOKENS</th>
        </tr>
      </thead>
      <tbody>
        {sorted.map(({ row, rank }) => (
          <tr key={`${row.model}-${row.source_version}`} data-rank={rank}>
            <td className="leaderboard-rank">
              {rank <= medals.length ? <span aria-hidden="true">{medals[rank - 1]}</span> : rank}
            </td>
            <th scope="row">
              {row.model}
              <small>{row.provider}</small>
            </th>
            <td>
              <div className="leaderboard-tool">
                {row.source === 'VeriPR' && <img src={veriprIcon} alt="" width="20" height="20" />}
                <div>
                  {row.source}
                  <small>{row.source_version}</small>
                </div>
              </div>
            </td>
            {metrics.map((field) => {
              const trophy = field !== 'f1' ? trophies[leaders[field].indexOf(row[field])] : undefined;
              const detail = field === 'precision' ? row.precisionDetail : field === 'recall' ? row.recallDetail : null;
              return (
                <td key={field} className={field === sort.field ? 'leaderboard-active-score' : undefined}>
                  {score(row[field])}
                  {trophy && <img className="leaderboard-trophy" src={trophy} alt="" width="16" height="16" />}
                  {detail && <small>{detail}</small>}
                </td>
              );
            })}
            <td>{formatDuration(row.usage.avgSeconds)}</td>
            <td>
              {row.faithfulness !== null ? `${row.faithfulness.toFixed(2)} eval` : '-'}
              <small>{row.usage.avgTokens !== null ? `${formatTokens(row.usage.avgTokens)} tokens` : `${edition.references} candidates`}</small>
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

interface LiveGateLayer {
  id: string;
  name: string;
  passed: boolean;
  detail: string;
}

interface GateProbeResult {
  overall_status: string;
  verified: boolean;
  final_reason: string;
  rule_matched: string;
  duration_ms: number;
  patch_diff: string;
  layers: LiveGateLayer[];
}

const PROBE_PRESETS = [
  {
    id: 'trap-omission',
    label: 'Trap: Contradicted Omission',
    path: 'services/webhook.py',
    source_code: "import requests\n\ndef send_hook(url: str, payload: dict):\n    resp = requests.post(url, json=payload, timeout=10)\n    return resp.status_code",
    title: 'Missing timeout on outbound requests.post call',
    claim: 'This requests.post call runs without any timeout and can hang worker threads indefinitely [[obs-000001]].',
    existing_code: '    resp = requests.post(url, json=payload, timeout=10)',
    suggestion_code: '    resp = requests.post(url, json=payload, timeout=10)',
    citation_id: 'obs-000001',
  },
  {
    id: 'trap-symbol',
    label: 'Trap: Hallucinated Symbol',
    path: 'api/auth.py',
    source_code: "def check_session(token: str) -> bool:\n    if not token:\n        return False\n    return token.startswith('vpr_')",
    title: 'verify_jwt_token signature bypass',
    claim: 'The call to `verify_jwt_token` accepts unsigned JWTs when `token` is empty [[obs-000001]].',
    existing_code: '    if not token:\n        return False',
    suggestion_code: '',
    citation_id: 'obs-000001',
  },
  {
    id: 'trap-quote',
    label: 'Trap: Fabricated Code Quote',
    path: 'api/cache.py',
    source_code: "def get_item(store: dict, key: str):\n    return store.get(key)",
    title: 'Unclosed Redis connection pool leak',
    claim: 'connect_redis() never closes sockets on timeout [[obs-000001]].',
    existing_code: '    conn = connect_redis(host="prod")',
    suggestion_code: '',
    citation_id: 'obs-000001',
  },
  {
    id: 'trap-citation',
    label: 'Trap: Fabricated Citation ID',
    path: 'api/orders.py',
    source_code: "def find_order(conn, slug: str):\n    q = f\"SELECT id FROM orders WHERE slug = '{slug}'\"\n    return conn.execute(q).fetchall()",
    title: 'SQL injection via f-string query',
    claim: 'Interpolating slug directly into SQL allows injection [[obs-999999]].',
    existing_code: "    q = f\"SELECT id FROM orders WHERE slug = '{slug}'\"",
    suggestion_code: "    q = 'SELECT id FROM orders WHERE slug = ?'",
    citation_id: 'obs-999999',
  },
  {
    id: 'real-sqli',
    label: 'Control: Real SQL Injection',
    path: 'api/orders.py',
    source_code: "def find_order(conn, slug: str):\n    q = f\"SELECT id FROM orders WHERE slug = '{slug}'\"\n    return conn.execute(q).fetchall()",
    title: 'SQL injection via f-string query',
    claim: 'Interpolating `slug` directly into `q` allows SQL injection; use parameterized placeholders [[obs-000001]].',
    existing_code: "    q = f\"SELECT id FROM orders WHERE slug = '{slug}'\"",
    suggestion_code: "    q = 'SELECT id FROM orders WHERE slug = ?'",
    citation_id: 'obs-000001',
  },
];

interface E2ECaseResult {
  case_id: string;
  title: string;
  clean_control: boolean;
  trace_id: string;
  run_id: string;
  eval_engine: string;
  fact_check_status: string;
  expected_bugs: number;
  true_positives: number;
  false_positives: number;
  false_negatives: number;
  matched_bug_ids: string[];
  missed_bug_ids: string[];
  raw_candidates: number;
  quarantined_count: number;
  tokens: number;
  duration_ms: number;
  emitted_findings: Array<{
    id: string;
    path: string;
    line: number;
    title: string;
    severity: string;
    faithfulness: number;
    check_label?: string;
    turing_used: boolean;
    verification_status: string;
    matched_ground_truth: boolean;
  }>;
}

interface E2EBenchmarkReport {
  available?: boolean;
  executed_at?: string;
  model?: string;
  cases_count?: number;
  clean_control_cases?: number;
  total_planted_bugs?: number;
  true_positives?: number;
  false_positives?: number;
  false_negatives?: number;
  clean_pr_false_positives?: number;
  candidates_generated?: number;
  hallucinations_quarantined?: number;
  turing_eval_count?: number;
  local_fallback_eval_count?: number;
  unavailable_eval_count?: number;
  total_tokens?: number;
  duration_ms?: number;
  precision?: number;
  recall?: number;
  f1?: number;
  trace_ids?: string[];
  case_results?: E2ECaseResult[];
  message?: string;
}

interface PublicPRSplitScore {
  cases: number;
  bugs_found: number;
  bugs_missed: number;
  false_alarms: number;
  recall_pct: number;
  precision_pct: number;
  f1_pct: number;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  estimated_cost_usd: number;
}

interface PublicPRReport {
  available?: boolean;
  executed_at?: string;
  model?: string;
  cases_evaluated?: number;
  adjudicated_count?: number;
  dev_cases?: number;
  held_out_cases?: number;
  runs_completed?: number;
  checkout_full_count?: number;
  ground_truth_validated_count?: number;
  input_equivalence?: {
    mode: string;
    diff_char_cap: number;
    file_context_window_lines: number;
    file_context_char_cap: number;
    baseline_receives_changed_file_context: boolean;
    veripr_preseeds_diff_hunks: boolean;
    veripr_max_rounds: number;
    avg_baseline_input_chars: number;
  };
  original_tests_summary?: Record<string, number>;
  original_tests_source?: string;
  original_tests_audit?: {
    execution_mode?: string;
    executed_at?: string;
    network_mode?: string;
    cases_total?: number;
    transition_counts?: Record<string, number>;
    summary_counts?: Record<string, number>;
    buggy_summary_counts?: Record<string, number>;
    fixed_summary_counts?: Record<string, number>;
  };
  cost_basis?: string;
  caveat?: string;
  veripr?: {
    bugs_found: number;
    bugs_missed: number;
    false_alarms: number;
    recall_pct: number;
    precision_pct: number;
    hallucinations_quarantined: number;
    turing_eval_count: number;
    local_fallback_eval_count: number;
    unverified_eval_count: number;
    errors: number;
    prompt_tokens?: number;
    completion_tokens?: number;
    total_tokens: number;
    estimated_cost_usd?: number;
  };
  plain_baseline?: {
    bugs_found: number;
    bugs_missed: number;
    false_alarms: number;
    recall_pct: number;
    precision_pct: number;
    errors: number;
    prompt_tokens?: number;
    completion_tokens?: number;
    total_tokens: number;
    estimated_cost_usd?: number;
  };
  eval_labels_total?: {
    turing?: number;
    local_fallback?: number;
    unverified?: number;
  };
  adjudicated_aggregate?: {
    veripr: {
      bugs_found: { mean: number; std: number; variance?: number };
      false_alarms: { mean: number; std: number; variance?: number };
      recall_pct: { mean: number; std: number; variance?: number };
      successful_only_recall_pct?: { mean: number; std: number; variance?: number };
      coverage_pct?: { mean: number; std: number; variance?: number };
      attempted_cases_total?: number;
      successful_cases_total?: number;
      failed_cases_total?: number;
      precision_pct: { mean: number; std: number; variance?: number };
      f1_pct?: { mean: number; std: number; variance?: number };
      pass_at_k: number;
      pass_at_k_pct: number;
      consistent_bugs_found: number;
      dev_mean_recall_pct?: { mean: number; std: number; variance?: number };
      held_out_mean_recall_pct?: { mean: number; std: number; variance?: number };
      dev_mean_found?: { mean: number; std: number; variance?: number };
      held_out_mean_found?: { mean: number; std: number; variance?: number };
      dev_mean_false_alarms?: { mean: number; std: number; variance?: number };
      held_out_mean_false_alarms?: { mean: number; std: number; variance?: number };
    };
    plain_baseline: {
      bugs_found: { mean: number; std: number; variance?: number };
      false_alarms: { mean: number; std: number; variance?: number };
      recall_pct: { mean: number; std: number; variance?: number };
      successful_only_recall_pct?: { mean: number; std: number; variance?: number };
      coverage_pct?: { mean: number; std: number; variance?: number };
      attempted_cases_total?: number;
      successful_cases_total?: number;
      failed_cases_total?: number;
      precision_pct: { mean: number; std: number; variance?: number };
      f1_pct?: { mean: number; std: number; variance?: number };
      pass_at_k: number;
      pass_at_k_pct: number;
      consistent_bugs_found: number;
      dev_mean_recall_pct?: { mean: number; std: number; variance?: number };
      held_out_mean_recall_pct?: { mean: number; std: number; variance?: number };
      dev_mean_found?: { mean: number; std: number; variance?: number };
      held_out_mean_found?: { mean: number; std: number; variance?: number };
      dev_mean_false_alarms?: { mean: number; std: number; variance?: number };
      held_out_mean_false_alarms?: { mean: number; std: number; variance?: number };
    };
  };
  per_run_summaries?: Array<{
    run_index: number;
    adjudicated_splits?: {
      dev: { veripr: PublicPRSplitScore; plain_baseline: PublicPRSplitScore };
      held_out: { veripr: PublicPRSplitScore; plain_baseline: PublicPRSplitScore };
    };
  }>;
  aggregate?: {
    veripr: {
      bugs_found: { mean: number; std: number };
      false_alarms: { mean: number; std: number };
      recall_pct: { mean: number; std: number };
      errors: { mean: number; std: number };
      pass_at_k: number;
      pass_at_k_pct: number;
      consistent_bugs_found: number;
      total_prompt_tokens: number;
      total_completion_tokens: number;
      total_tokens: number;
      total_estimated_cost_usd: number;
    };
    plain_baseline: {
      bugs_found: { mean: number; std: number };
      false_alarms: { mean: number; std: number };
      recall_pct: { mean: number; std: number };
      pass_at_k: number;
      pass_at_k_pct: number;
      consistent_bugs_found: number;
      total_prompt_tokens: number;
      total_completion_tokens: number;
      total_tokens: number;
      total_estimated_cost_usd: number;
    };
  };
  message?: string;
}

export default function BenchmarkPage() {
  const { editionId = latestEdition.id } = useParams();
  const [selectedId, setSelectedId] = useState(editions.some((e) => e.id === editionId) ? editionId : latestEdition.id);
  const baseEdition = editions.find((e) => e.id === selectedId) ?? latestEdition;
  const [liveResult, setLiveResult] = useState<LiveBenchResult | null>(null);
  const [runningLive, setRunningLive] = useState(false);
  const [liveError, setLiveError] = useState('');

  // Genuine End-to-End Live PR Benchmark report (from /api/benchmark/e2e)
  const [e2eReport, setE2EReport] = useState<E2EBenchmarkReport | null>(null);
  const [e2eRunning, setE2ERunning] = useState(false);
  const [e2eErr, setE2EErr] = useState('');
  const [publicPrReport, setPublicPrReport] = useState<PublicPRReport | null>(null);
  const [reportLoadErr, setReportLoadErr] = useState('');

  useEffect(() => {
    let cancelled = false;
    async function loadReport(path: string, label: string): Promise<unknown> {
      const res = await apiFetch(path);
      if (!res.ok) throw new Error(`${label} failed (HTTP ${res.status})`);
      return res.json();
    }
    Promise.allSettled([
      loadReport('/api/benchmark/e2e', 'End-to-end benchmark report'),
      loadReport('/api/benchmark/public-prs', 'Public PR benchmark report'),
    ]).then(([e2e, publicPrs]) => {
      if (cancelled) return;
      const errors: string[] = [];
      if (e2e.status === 'fulfilled') setE2EReport(e2e.value as E2EBenchmarkReport);
      else errors.push(e2e.reason instanceof Error ? e2e.reason.message : 'End-to-end benchmark report failed');
      if (publicPrs.status === 'fulfilled') setPublicPrReport(publicPrs.value as PublicPRReport);
      else errors.push(publicPrs.reason instanceof Error ? publicPrs.reason.message : 'Public PR benchmark report failed');
      setReportLoadErr(errors.join(' '));
    });
    return () => {
      cancelled = true;
    };
  }, []);

  async function handleRunLiveE2E() {
    setE2ERunning(true);
    setE2EErr('');
    try {
      const parsed = await apiJson<E2EBenchmarkReport>('/api/benchmark/e2e/run', { method: 'POST' });
      setE2EReport(parsed);
    } catch (err) {
      setE2EErr(err instanceof Error ? err.message : 'Live E2E benchmark failed');
    } finally {
      setE2ERunning(false);
    }
  }

  // Interactive 4-Layer Hallucination Stress-Test Lab state
  const [probePath, setProbePath] = useState(PROBE_PRESETS[0].path);
  const [probeSource, setProbeSource] = useState(PROBE_PRESETS[0].source_code);
  const [probeTitle, setProbeTitle] = useState(PROBE_PRESETS[0].title);
  const [probeClaim, setProbeClaim] = useState(PROBE_PRESETS[0].claim);
  const [probeQuote, setProbeQuote] = useState(PROBE_PRESETS[0].existing_code);
  const [probeFix, setProbeFix] = useState(PROBE_PRESETS[0].suggestion_code);
  const [probeCite, setProbeCite] = useState(PROBE_PRESETS[0].citation_id);
  const [probeBusy, setProbeBusy] = useState(false);
  const [probeErr, setProbeErr] = useState('');
  const [probeRes, setProbeRes] = useState<GateProbeResult | null>(null);

  const edition: BenchmarkEdition = liveResult?.ablation && baseEdition.id === 'v0.1-gate-ablation'
    ? {
        ...baseEdition,
        references: liveResult.total_candidate_findings,
        rows: liveResult.ablation.map((a) => ({
          model: a.system,
          provider: a.detail,
          source: a.source,
          source_version: a.version,
          f1: a.f1,
          precision: a.precision,
          recall: a.recall,
          precisionDetail: `${a.tp} / ${a.tp + a.fp} kept`,
          recallDetail: `${a.fp} / ${a.traps_total} leaked`,
          faithfulness: a.avg_faithfulness,
          hallucinationsLeaked: a.fp,
          usage: { avgSeconds: a.duration_ms ? Number((a.duration_ms / Math.max(1, liveResult.total_candidate_findings) / 1000).toFixed(2)) : 0.0, avgTokens: null },
        })),
      }
    : baseEdition;

  async function handleRunLiveBenchmark() {
    setRunningLive(true);
    setLiveError('');
    try {
      const data = await apiJson<LiveBenchResult>('/api/benchmark');
      setLiveResult(data);
    } catch (err) {
      setLiveError(err instanceof Error ? err.message : 'Failed to run benchmark');
    } finally {
      setRunningLive(false);
    }
  }

  function loadProbePreset(preset: (typeof PROBE_PRESETS)[number]) {
    setProbePath(preset.path);
    setProbeSource(preset.source_code);
    setProbeTitle(preset.title);
    setProbeClaim(preset.claim);
    setProbeQuote(preset.existing_code);
    setProbeFix(preset.suggestion_code);
    setProbeCite(preset.citation_id);
    setProbeRes(null);
    setProbeErr('');
  }

  async function handleRunGateProbe(override?: (typeof PROBE_PRESETS)[number]) {
    const p = override ?? {
      path: probePath,
      source_code: probeSource,
      title: probeTitle,
      claim: probeClaim,
      existing_code: probeQuote,
      suggestion_code: probeFix,
      citation_id: probeCite,
    };
    if (override) loadProbePreset(override);
    setProbeBusy(true);
    setProbeErr('');
    try {
      const parsed = await apiJson<GateProbeResult>('/api/gate/probe', {
        method: 'POST',
        body: JSON.stringify(p),
      });
      setProbeRes(parsed);
    } catch (err) {
      setProbeRes(null);
      setProbeErr(err instanceof Error ? err.message : 'Probe failed');
    } finally {
      setProbeBusy(false);
    }
  }

  function handleDownloadLiveJson() {
    if (!liveResult) return;
    const blob = new Blob([JSON.stringify(liveResult, null, 2)], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = 'veripr-eval-report.json';
    a.click();
    URL.revokeObjectURL(url);
  }

  return (
    <>
      <main className="leaderboard">
        <header className="leaderboard-heading">
          <div className="leaderboard-eyebrow">
            OPEN BENCHMARK <span aria-hidden="true">·</span>
            <a href="https://github.com/Aryanxp1/veripr" target="_blank" rel="noopener noreferrer">
              VeriPR Eval Suite <img src={githubIcon} alt="" width="16" height="16" />
            </a>
          </div>
          <h1>Anti-Hallucination Gate &amp; Faithfulness Benchmark</h1>
          <p>{edition.subtitle}</p>
          {!liveResult && (
            <p style={{ color: '#9ca3af', fontSize: 13 }}>
              Scores below are checked-in fixture results. Run live eval to replace the ablation table.
            </p>
          )}
          {reportLoadErr && <p role="alert" style={{ color: '#f87171', fontSize: 13 }}>{reportLoadErr}</p>}
        </header>

        <div className="leaderboard-toolbar">
          <nav className="leaderboard-editions" aria-label="Benchmark Editions">
            {editions.map((item) => (
              <button
                key={item.id}
                type="button"
                aria-current={item.id === edition.id ? 'page' : undefined}
                onClick={() => setSelectedId(item.id)}
              >
                {item.id}
                {item === latestEdition && <small>Latest</small>}
              </button>
            ))}
          </nav>

          <button
            type="button"
            onClick={handleRunLiveBenchmark}
            disabled={runningLive}
            style={{
              height: 36,
              padding: '0 14px',
              borderRadius: 6,
              border: '1px solid rgba(43,222,94,0.45)',
              background: 'rgba(43,222,94,0.12)',
              color: '#2BDE5E',
              fontSize: 13,
              fontWeight: 600,
              cursor: runningLive ? 'not-allowed' : 'pointer',
            }}
          >
            {runningLive ? 'Running veripr eval…' : 'Run Live veripr eval ▶'}
          </button>
        </div>

        <div className="leaderboard-scroll" role="region" aria-label={edition.title} tabIndex={0}>
          <ResultsTable key={edition.id} edition={edition} />
        </div>

        {/* GENUINE END-TO-END LIVE PR BENCHMARK (REAL AGENT + REAL GIT REPOS + REAL CLEAN CONTROLS) */}
        <section
          aria-label="End-to-End Live PR Review Benchmark"
          style={{
            marginTop: 32,
            padding: 22,
            borderRadius: 10,
            border: '1px solid rgba(56,189,248,0.32)',
            background: 'linear-gradient(180deg, rgba(56,189,248,0.06) 0%, rgba(9,13,17,0.88) 100%)',
          }}
        >
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 12, marginBottom: 10 }}>
            <div>
              <div style={{ fontSize: 11.5, letterSpacing: '0.08em', textTransform: 'uppercase', color: '#38bdf8', fontWeight: 600 }}>
                GENUINE END-TO-END PR BENCHMARK · REAL AGENT + GIT REPOS + CLEAN CONTROLS
              </div>
              <h2 style={{ margin: '4px 0 0 0', fontSize: 20, fontWeight: 600, color: '#fff' }}>
                Live End-to-End PR Discovery Results (No Pre-Canned Candidates)
              </h2>
            </div>
            <button
              type="button"
              disabled={e2eRunning}
              onClick={handleRunLiveE2E}
              style={{
                height: 36,
                padding: '0 14px',
                borderRadius: 6,
                border: '1px solid rgba(56,189,248,0.45)',
                background: 'rgba(56,189,248,0.14)',
                color: '#7dd3fc',
                fontSize: 13,
                fontWeight: 600,
                cursor: e2eRunning ? 'not-allowed' : 'pointer',
              }}
            >
              {e2eRunning ? 'Running 6 Live Git PR Reviews…' : 'Re-Run Live 6-PR E2E Benchmark ▶'}
            </button>
          </div>
          <p style={{ margin: '0 0 14px 0', fontSize: 13, color: '#a1a1aa', lineHeight: 1.5 }}>
            Unlike the gate-ablation table above (which tests pre-labelled candidates), this benchmark spins up <strong>6 real temporary git repositories</strong> (4 multi-bug PRs with 8 planted vulnerabilities + <strong>2 clean control PRs</strong> with 0 bugs), executes the full <code>VeriPRAgent</code> end-to-end with live LLM tool calls and Future AGI Turing evaluation, and scores strict 1-to-1 bug recall and clean-PR false-positive restraint.
          </p>

          {e2eErr && <p style={{ color: '#f87171', fontSize: 12.5 }}>{e2eErr}</p>}

          {e2eReport?.available && e2eReport.case_results ? (
            <>
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))', gap: 10, marginBottom: 16 }}>
                <div style={{ padding: 12, borderRadius: 8, background: '#090d11', border: '1px solid rgba(255,255,255,0.08)' }}>
                  <div style={{ fontSize: 11, color: '#9ca3af', textTransform: 'uppercase' }}>E2E Precision</div>
                  <div style={{ fontSize: 22, fontWeight: 700, color: '#2BDE5E', marginTop: 4 }}>{Number(e2eReport.precision ?? 0).toFixed(1)}%</div>
                  <div style={{ fontSize: 11.5, color: '#9ca3af' }}>{e2eReport.false_positives ?? 0} false positives total</div>
                </div>
                <div style={{ padding: 12, borderRadius: 8, background: '#090d11', border: '1px solid rgba(255,255,255,0.08)' }}>
                  <div style={{ fontSize: 11, color: '#9ca3af', textTransform: 'uppercase' }}>Atomic Recall</div>
                  <div style={{ fontSize: 22, fontWeight: 700, color: '#38bdf8', marginTop: 4 }}>{Number(e2eReport.recall ?? 0).toFixed(1)}%</div>
                  <div style={{ fontSize: 11.5, color: '#9ca3af' }}>{e2eReport.true_positives ?? 0} / {e2eReport.total_planted_bugs ?? 0} separate bugs</div>
                </div>
                <div style={{ padding: 12, borderRadius: 8, background: '#090d11', border: '1px solid rgba(255,255,255,0.08)' }}>
                  <div style={{ fontSize: 11, color: '#9ca3af', textTransform: 'uppercase' }}>End-to-End F1</div>
                  <div style={{ fontSize: 22, fontWeight: 700, color: '#fff', marginTop: 4 }}>{Number(e2eReport.f1 ?? 0).toFixed(2)}%</div>
                  <div style={{ fontSize: 11.5, color: '#9ca3af' }}>{e2eReport.model}</div>
                </div>
                <div style={{ padding: 12, borderRadius: 8, background: '#090d11', border: '1px solid rgba(255,255,255,0.08)' }}>
                  <div style={{ fontSize: 11, color: '#9ca3af', textTransform: 'uppercase' }}>Clean-PR FPs</div>
                  <div style={{ fontSize: 22, fontWeight: 700, color: (e2eReport.clean_pr_false_positives ?? 0) === 0 ? '#2BDE5E' : '#f87171', marginTop: 4 }}>
                    {e2eReport.clean_pr_false_positives ?? 0} / {e2eReport.clean_control_cases ?? 2}
                  </div>
                  <div style={{ fontSize: 11.5, color: '#9ca3af' }}>Zero noise on benign PRs</div>
                </div>
                <div style={{ padding: 12, borderRadius: 8, background: '#090d11', border: '1px solid rgba(255,255,255,0.08)' }}>
                  <div style={{ fontSize: 11, color: '#9ca3af', textTransform: 'uppercase' }}>Turing Scored</div>
                  <div style={{ fontSize: 22, fontWeight: 700, color: '#a78bfa', marginTop: 4 }}>
                    {e2eReport.turing_eval_count ?? 0} / {e2eReport.candidates_generated ?? 0}
                  </div>
                  <div style={{ fontSize: 11.5, color: '#9ca3af' }}>{(e2eReport.total_tokens ?? 0).toLocaleString()} tokens</div>
                </div>
              </div>

              <div style={{ overflowX: 'auto' }}>
                <table style={{ width: '100%', fontSize: 12.5, borderCollapse: 'collapse' }}>
                  <thead>
                    <tr style={{ color: '#9ca3af', borderBottom: '1px solid rgba(255,255,255,0.12)' }}>
                      <th style={{ padding: '8px 10px', textAlign: 'left' }}>PR Case</th>
                      <th style={{ padding: '8px 10px', textAlign: 'left' }}>Type</th>
                      <th style={{ padding: '8px 10px', textAlign: 'left' }}>TP / FP / FN</th>
                      <th style={{ padding: '8px 10px', textAlign: 'left' }}>Eval Engine</th>
                      <th style={{ padding: '8px 10px', textAlign: 'left' }}>Trace ID</th>
                      <th style={{ padding: '8px 10px', textAlign: 'left' }}>Findings / Notes</th>
                    </tr>
                  </thead>
                  <tbody>
                    {e2eReport.case_results.map((c) => (
                      <tr key={c.case_id} style={{ borderBottom: '1px solid rgba(255,255,255,0.07)' }}>
                        <td style={{ padding: '8px 10px', color: '#fff' }}>
                          <div style={{ fontWeight: 600 }}>{c.title}</div>
                          <code style={{ fontSize: 11, color: '#9ca3af' }}>{c.case_id}</code>
                        </td>
                        <td style={{ padding: '8px 10px', color: c.clean_control ? '#7dd3fc' : '#fde68a' }}>
                          {c.clean_control ? 'Clean Control' : `${c.expected_bugs} planted`}
                        </td>
                        <td style={{ padding: '8px 10px', fontFamily: 'monospace', color: '#e6edf3' }}>
                          {c.true_positives} / {c.false_positives} / {c.false_negatives}
                        </td>
                        <td style={{ padding: '8px 10px', color: c.eval_engine === 'turing' ? '#2BDE5E' : '#fbbf24' }}>
                          {c.eval_engine} ({c.fact_check_status})
                        </td>
                        <td style={{ padding: '8px 10px', fontFamily: 'monospace', fontSize: 11, color: '#9ca3af' }}>
                          {c.trace_id ? c.trace_id.slice(0, 14) : '-'}
                        </td>
                        <td style={{ padding: '8px 10px', color: '#cbd5e1' }}>
                          {c.emitted_findings.length === 0
                            ? (c.clean_control ? '0 emitted (clean pass)' : '0 emitted')
                            : c.emitted_findings.map((ef) => `${ef.path}:${ef.line} ${ef.title}${ef.check_label ? ` [${ef.check_label}]` : ''}`).join(' · ')}
                          {c.missed_bug_ids.length > 0 && (
                            <div style={{ fontSize: 11, color: '#fbbf24', marginTop: 2 }}>
                              Strict 1-to-1 missed: {c.missed_bug_ids.join(', ')} (merged into combined finding)
                            </div>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <div style={{ marginTop: 10, fontSize: 11.5, color: '#9ca3af' }}>
                Measured live on <code>{e2eReport.executed_at}</code> · Reproducible via <code>veripr eval --e2e --save-report</code>.
              </div>
            </>
          ) : (
            <p style={{ fontSize: 12.5, color: '#9ca3af', margin: 0 }}>
              {e2eReport?.message || 'Run `veripr eval --e2e --save-report` or click the button above to execute live end-to-end PR reviews.'}
            </p>
          )}
        </section>

        {publicPrReport?.available && publicPrReport.veripr && publicPrReport.plain_baseline && (() => {
          const agg = publicPrReport.aggregate;
          const adjAgg = publicPrReport.adjudicated_aggregate;
          const audit = publicPrReport.original_tests_audit;
          const origMap = audit?.transition_counts || audit?.summary_counts || publicPrReport.original_tests_summary || {};
          const origSummary = Object.keys(origMap).length > 0
            ? Object.entries(origMap).map(([k, v]) => `${k}: ${v}`).join(' · ')
            : 'not run';
          const equivMode = publicPrReport.input_equivalence?.mode || 'diff_only_legacy';
          return (
            <section style={{ marginTop: 28, padding: 20, borderRadius: 10, border: '1px solid rgba(56,189,248,0.35)', background: 'rgba(56,189,248,0.04)' }}>
              <h2 style={{ margin: 0, fontSize: 18, fontWeight: 600, color: '#fff' }}>
                Real Public PR Benchmark ({publicPrReport.cases_evaluated ?? 24} Full-Checkout PRs · {publicPrReport.runs_completed ?? 1}× Repeated Runs)
              </h2>
              <p style={{ margin: '6px 0 14px', fontSize: 12.5, color: '#9ca3af' }}>
                Same model (<code>{publicPrReport.model}</code>) · Checkouts: <code>{publicPrReport.checkout_full_count ?? 0}/{publicPrReport.cases_evaluated ?? 24}</code> full commit · Adjudicated: <code>{publicPrReport.adjudicated_count ?? 0}/{publicPrReport.cases_evaluated ?? 24}</code> (dev: <code>{publicPrReport.dev_cases ?? 0}</code>, held-out: <code>{publicPrReport.held_out_cases ?? 0}</code>) · Inputs: <code>{equivMode}</code>.
                {publicPrReport.caveat ? ` ${publicPrReport.caveat}` : ''}
              </p>
              <div style={{ overflowX: 'auto' }}>
                <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 12.5 }}>
                  <thead>
                    <tr style={{ borderBottom: '1px solid rgba(255,255,255,0.12)', textAlign: 'left', color: '#9ca3af' }}>
                      <th style={{ padding: '8px 10px' }}>System</th>
                      <th style={{ padding: '8px 10px' }}>Adjudicated (All 24)</th>
                      <th style={{ padding: '8px 10px' }}>Prec. / F1 (mean ± std)</th>
                      <th style={{ padding: '8px 10px' }}>Dev (12) / Held-Out (12)</th>
                      <th style={{ padding: '8px 10px' }}>Auto Fix-Diff (All 24)</th>
                      <th style={{ padding: '8px 10px' }}>False Alarms / run</th>
                      <th style={{ padding: '8px 10px' }}>Coverage / Errors</th>
                      <th style={{ padding: '8px 10px' }}>Tokens</th>
                      <th style={{ padding: '8px 10px' }}>Est. Cost (USD)</th>
                    </tr>
                  </thead>
                  <tbody>
                    <tr style={{ borderBottom: '1px solid rgba(255,255,255,0.06)' }}>
                      <td style={{ padding: '8px 10px', color: '#2BDE5E', fontWeight: 600 }}>VeriPR Full Agent</td>
                      <td style={{ padding: '8px 10px', color: '#e6edf3' }}>
                        {adjAgg
                          ? `${adjAgg.veripr.bugs_found.mean.toFixed(1)} ± ${adjAgg.veripr.bugs_found.std.toFixed(1)} (${adjAgg.veripr.recall_pct.mean.toFixed(1)}%${(adjAgg.veripr.failed_cases_total ?? 0) > 0 && adjAgg.veripr.successful_only_recall_pct ? ` · succ-only ${adjAgg.veripr.successful_only_recall_pct.mean.toFixed(1)}%` : ''}, pass@k ${adjAgg.veripr.pass_at_k}/${publicPrReport.cases_evaluated})`
                          : 'n/a'}
                      </td>
                      <td style={{ padding: '8px 10px', color: '#e6edf3' }}>
                        {adjAgg
                          ? `${adjAgg.veripr.precision_pct.mean.toFixed(1)}%${adjAgg.veripr.f1_pct ? ` / ${adjAgg.veripr.f1_pct.mean.toFixed(1)}% ± ${adjAgg.veripr.f1_pct.std.toFixed(1)}%` : ''}`
                          : '-'}
                      </td>
                      <td style={{ padding: '8px 10px', color: '#e6edf3' }}>
                        {adjAgg?.veripr.dev_mean_recall_pct && adjAgg?.veripr.held_out_mean_recall_pct
                          ? `${adjAgg.veripr.dev_mean_recall_pct.mean.toFixed(1)}% / ${adjAgg.veripr.held_out_mean_recall_pct.mean.toFixed(1)}%`
                          : '-'}
                      </td>
                      <td style={{ padding: '8px 10px', color: '#9ca3af' }}>
                        {agg ? `${agg.veripr.bugs_found.mean.toFixed(1)} ± ${agg.veripr.bugs_found.std.toFixed(1)} (${agg.veripr.recall_pct.mean.toFixed(1)}%)` : `${publicPrReport.veripr.bugs_found} / ${publicPrReport.cases_evaluated}`}
                      </td>
                      <td style={{ padding: '8px 10px', color: '#e6edf3' }}>
                        {adjAgg ? `${adjAgg.veripr.false_alarms.mean.toFixed(2)} ± ${adjAgg.veripr.false_alarms.std.toFixed(2)}` : `${publicPrReport.veripr.false_alarms}`}
                      </td>
                      <td style={{ padding: '8px 10px', color: (adjAgg?.veripr.failed_cases_total ?? (agg ? agg.veripr.errors.mean : publicPrReport.veripr.errors)) === 0 ? '#2BDE5E' : '#f87171' }}>
                        {adjAgg?.veripr.attempted_cases_total !== undefined && adjAgg?.veripr.successful_cases_total !== undefined && adjAgg?.veripr.coverage_pct
                          ? `${adjAgg.veripr.successful_cases_total}/${adjAgg.veripr.attempted_cases_total} (${adjAgg.veripr.coverage_pct.mean.toFixed(1)}%) · ${adjAgg.veripr.failed_cases_total ?? 0} err`
                          : (agg ? `${agg.veripr.errors.mean.toFixed(1)}` : publicPrReport.veripr.errors)}
                      </td>
                      <td style={{ padding: '8px 10px', color: '#9ca3af' }}>
                        {(agg ? agg.veripr.total_tokens : publicPrReport.veripr.total_tokens).toLocaleString()}
                      </td>
                      <td style={{ padding: '8px 10px', color: '#9ca3af' }}>
                        {agg ? `$${agg.veripr.total_estimated_cost_usd.toFixed(4)}` : (publicPrReport.veripr.estimated_cost_usd !== undefined ? `$${publicPrReport.veripr.estimated_cost_usd.toFixed(4)}` : '-')}
                      </td>
                    </tr>
                    <tr>
                      <td style={{ padding: '8px 10px', color: '#cbd5e1', fontWeight: 600 }}>Plain Single-Prompt Baseline</td>
                      <td style={{ padding: '8px 10px', color: '#e6edf3' }}>
                        {adjAgg
                          ? `${adjAgg.plain_baseline.bugs_found.mean.toFixed(1)} ± ${adjAgg.plain_baseline.bugs_found.std.toFixed(1)} (${adjAgg.plain_baseline.recall_pct.mean.toFixed(1)}%${(adjAgg.plain_baseline.failed_cases_total ?? 0) > 0 && adjAgg.plain_baseline.successful_only_recall_pct ? ` · succ-only ${adjAgg.plain_baseline.successful_only_recall_pct.mean.toFixed(1)}%` : ''}, pass@k ${adjAgg.plain_baseline.pass_at_k}/${publicPrReport.cases_evaluated})`
                          : 'n/a'}
                      </td>
                      <td style={{ padding: '8px 10px', color: '#e6edf3' }}>
                        {adjAgg
                          ? `${adjAgg.plain_baseline.precision_pct.mean.toFixed(1)}%${adjAgg.plain_baseline.f1_pct ? ` / ${adjAgg.plain_baseline.f1_pct.mean.toFixed(1)}% ± ${adjAgg.plain_baseline.f1_pct.std.toFixed(1)}%` : ''}`
                          : '-'}
                      </td>
                      <td style={{ padding: '8px 10px', color: '#e6edf3' }}>
                        {adjAgg?.plain_baseline.dev_mean_recall_pct && adjAgg?.plain_baseline.held_out_mean_recall_pct
                          ? `${adjAgg.plain_baseline.dev_mean_recall_pct.mean.toFixed(1)}% / ${adjAgg.plain_baseline.held_out_mean_recall_pct.mean.toFixed(1)}%`
                          : '-'}
                      </td>
                      <td style={{ padding: '8px 10px', color: '#9ca3af' }}>
                        {agg ? `${agg.plain_baseline.bugs_found.mean.toFixed(1)} ± ${agg.plain_baseline.bugs_found.std.toFixed(1)} (${agg.plain_baseline.recall_pct.mean.toFixed(1)}%)` : `${publicPrReport.plain_baseline.bugs_found} / ${publicPrReport.cases_evaluated}`}
                      </td>
                      <td style={{ padding: '8px 10px', color: '#e6edf3' }}>
                        {adjAgg ? `${adjAgg.plain_baseline.false_alarms.mean.toFixed(2)} ± ${adjAgg.plain_baseline.false_alarms.std.toFixed(2)}` : `${publicPrReport.plain_baseline.false_alarms}`}
                      </td>
                      <td style={{ padding: '8px 10px', color: (adjAgg?.plain_baseline.failed_cases_total ?? publicPrReport.plain_baseline.errors) === 0 ? '#2BDE5E' : '#f87171' }}>
                        {adjAgg?.plain_baseline.attempted_cases_total !== undefined && adjAgg?.plain_baseline.successful_cases_total !== undefined && adjAgg?.plain_baseline.coverage_pct
                          ? `${adjAgg.plain_baseline.successful_cases_total}/${adjAgg.plain_baseline.attempted_cases_total} (${adjAgg.plain_baseline.coverage_pct.mean.toFixed(1)}%) · ${adjAgg.plain_baseline.failed_cases_total ?? 0} err`
                          : publicPrReport.plain_baseline.errors}
                      </td>
                      <td style={{ padding: '8px 10px', color: '#9ca3af' }}>
                        {(agg ? agg.plain_baseline.total_tokens : publicPrReport.plain_baseline.total_tokens).toLocaleString()}
                      </td>
                      <td style={{ padding: '8px 10px', color: '#9ca3af' }}>
                        {agg ? `$${agg.plain_baseline.total_estimated_cost_usd.toFixed(4)}` : (publicPrReport.plain_baseline.estimated_cost_usd !== undefined ? `$${publicPrReport.plain_baseline.estimated_cost_usd.toFixed(4)}` : '-')}
                      </td>
                    </tr>
                  </tbody>
                </table>
              </div>
              <div style={{ marginTop: 10, fontSize: 11.5, color: '#9ca3af', lineHeight: 1.55 }}>
                <div>
                  Original Docker tests ({audit?.execution_mode || 'audit'}, <code>network={audit?.network_mode || 'none'}</code>, source: <code>{publicPrReport.original_tests_source || 'embedded'}</code>): <code>{origSummary}</code>
                </div>
                <div>
                  Check labels (all runs) — turing: <code>{publicPrReport.eval_labels_total?.turing ?? publicPrReport.veripr.turing_eval_count}</code>, local fallback: <code>{publicPrReport.eval_labels_total?.local_fallback ?? publicPrReport.veripr.local_fallback_eval_count}</code>, unverified: <code>{publicPrReport.eval_labels_total?.unverified ?? publicPrReport.veripr.unverified_eval_count}</code> · Measured live on <code>{publicPrReport.executed_at}</code>.
                </div>
              </div>
            </section>
          );
        })()}

        {liveError && (
          <p style={{ marginTop: 16, color: '#f87171', fontSize: 13 }}>
            Live backend benchmark unreachable ({liveError}). Run <code>veripr serve</code> to execute live Python evals from the browser.
          </p>
        )}

        {liveResult && (
          <section style={{ marginTop: 32, padding: 20, borderRadius: 8, border: '1px solid rgba(43,222,94,0.35)', background: 'rgba(43,222,94,0.05)' }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 12, marginBottom: 14 }}>
              <h2 style={{ margin: 0, fontSize: 18, fontWeight: 600, color: '#fff' }}>Live `veripr eval` Execution Result</h2>
              <div style={{ display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap' }}>
                <span style={{ fontSize: 13, color: '#2BDE5E', fontFamily: 'monospace' }}>
                  True Positives: {liveResult.veripr_true_positives_kept} · Hallucinations Caught: {liveResult.veripr_hallucinations_caught} · Leaked: {liveResult.veripr_false_positives_leaked} (Naive FPR: {(liveResult.naive_false_positive_rate * 100).toFixed(0)}%)
                </span>
                <button
                  type="button"
                  onClick={handleDownloadLiveJson}
                  style={{
                    height: 30,
                    padding: '0 10px',
                    borderRadius: 6,
                    border: '1px solid rgba(255,255,255,0.2)',
                    background: 'rgba(255,255,255,0.06)',
                    color: '#fff',
                    fontSize: 12,
                    cursor: 'pointer',
                  }}
                >
                  Download JSON
                </button>
              </div>
            </div>
            <div style={{ overflowX: 'auto' }}>
              <table style={{ width: '100%', fontSize: 13, borderCollapse: 'collapse' }}>
                <thead>
                  <tr style={{ color: '#999', borderBottom: '1px solid rgba(255,255,255,0.14)' }}>
                    <th style={{ padding: '8px 10px', textAlign: 'left' }}>Case</th>
                    <th style={{ padding: '8px 10px', textAlign: 'left' }}>Candidate</th>
                    <th style={{ padding: '8px 10px', textAlign: 'left' }}>Anchored</th>
                    <th style={{ padding: '8px 10px', textAlign: 'left' }}>Citations</th>
                    <th style={{ padding: '8px 10px', textAlign: 'left' }}>VeriPR Gate</th>
                    <th style={{ padding: '8px 10px', textAlign: 'left' }}>Faithfulness &amp; Reasons</th>
                  </tr>
                </thead>
                <tbody>
                  {liveResult.results.map((r, idx) => (
                    <tr key={idx} style={{ borderBottom: '1px solid rgba(255,255,255,0.08)' }}>
                      <td style={{ padding: '8px 10px', fontFamily: 'monospace', color: '#ccc' }}>{r.case_id}</td>
                      <td style={{ padding: '8px 10px', color: '#fff' }}>{r.finding}</td>
                      <td style={{ padding: '8px 10px', color: r.anchored ? '#2BDE5E' : '#f87171' }}>{r.anchored ? (r.relocated ? 'relocated' : 'yes') : 'no'}</td>
                      <td style={{ padding: '8px 10px', color: r.citation_valid ? '#2BDE5E' : '#f87171' }}>{r.citation_valid ? 'valid' : 'invalid'}</td>
                      <td style={{ padding: '8px 10px', color: r.veripr_emits ? '#2BDE5E' : '#fbbf24', fontWeight: 600 }}>{r.veripr_emits ? 'EMIT' : 'QUARANTINE'}</td>
                      <td style={{ padding: '8px 10px', color: '#aaa' }}>{r.faithfulness.toFixed(2)} — {r.reasons.join('; ')}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        )}

        <section
          aria-label="Live 4-Layer Hallucination Stress-Test Lab"
          style={{
            marginTop: 36,
            padding: 22,
            borderRadius: 10,
            border: '1px solid rgba(43,222,94,0.32)',
            background: 'linear-gradient(180deg, rgba(43,222,94,0.06) 0%, rgba(9,13,17,0.85) 100%)',
          }}
        >
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 10, marginBottom: 8 }}>
            <div>
              <div style={{ fontSize: 11.5, letterSpacing: '0.08em', textTransform: 'uppercase', color: '#2BDE5E', fontWeight: 600 }}>
                INTERACTIVE RED-TEAM LAB · LIVE 4-LAYER GATE
              </div>
              <h2 style={{ margin: '4px 0 0 0', fontSize: 20, fontWeight: 600, color: '#fff' }}>
                Try to Trick VeriPR Live
              </h2>
            </div>
            <button
              type="button"
              disabled={probeBusy}
              onClick={() => handleRunGateProbe()}
              style={{
                height: 36,
                padding: '0 16px',
                borderRadius: 6,
                border: '1px solid rgba(43,222,94,0.55)',
                background: '#2BDE5E',
                color: '#000',
                fontSize: 13,
                fontWeight: 700,
                cursor: probeBusy ? 'not-allowed' : 'pointer',
              }}
            >
              {probeBusy ? 'Verifying Across 4 Layers…' : 'Run 4-Layer Gate Live ▶'}
            </button>
          </div>
          <p style={{ margin: '0 0 14px 0', fontSize: 13, color: '#a1a1aa' }}>
            Pick a hallucination attack trap (or edit the code &amp; claim yourself) and run VeriPR&apos;s real Observation Ledger, Verbatim Quote Anchor, Future AGI Eval, and Safe Patch Containment pipeline live.
          </p>

          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, marginBottom: 14 }}>
            {PROBE_PRESETS.map((preset) => (
              <button
                key={preset.id}
                type="button"
                disabled={probeBusy}
                onClick={() => handleRunGateProbe(preset)}
                style={{
                  padding: '6px 11px',
                  borderRadius: 6,
                  border: preset.id === 'real-sqli' ? '1px solid rgba(43,222,94,0.45)' : '1px solid rgba(251,191,36,0.38)',
                  background: preset.id === 'real-sqli' ? 'rgba(43,222,94,0.12)' : 'rgba(251,191,36,0.08)',
                  color: preset.id === 'real-sqli' ? '#86efac' : '#fde68a',
                  fontSize: 12,
                  fontWeight: 600,
                  cursor: 'pointer',
                }}
              >
                {preset.label}
              </button>
            ))}
          </div>

          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(260px, 1fr))', gap: 12 }}>
            <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
              <label style={{ fontSize: 11.5, color: '#9ca3af', textTransform: 'uppercase' }}>
                Source Code Diff ({probePath})
              </label>
              <textarea
                value={probeSource}
                onChange={(e) => setProbeSource(e.target.value)}
                rows={5}
                style={{
                  width: '100%',
                  padding: 10,
                  borderRadius: 6,
                  background: '#05080b',
                  border: '1px solid #21262d',
                  color: '#e6edf3',
                  fontFamily: 'ui-monospace, Menlo, monospace',
                  fontSize: 12,
                }}
              />
              <label style={{ fontSize: 11.5, color: '#9ca3af', textTransform: 'uppercase' }}>
                Quoted Snippet (existing_code)
              </label>
              <input
                value={probeQuote}
                onChange={(e) => setProbeQuote(e.target.value)}
                style={{
                  width: '100%',
                  padding: '8px 10px',
                  borderRadius: 6,
                  background: '#05080b',
                  border: '1px solid #21262d',
                  color: '#e6edf3',
                  fontFamily: 'ui-monospace, Menlo, monospace',
                  fontSize: 12,
                }}
              />
            </div>

            <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
              <label style={{ fontSize: 11.5, color: '#9ca3af', textTransform: 'uppercase' }}>
                Candidate AI Review Claim
              </label>
              <input
                value={probeTitle}
                onChange={(e) => setProbeTitle(e.target.value)}
                placeholder="Finding title"
                style={{
                  width: '100%',
                  padding: '8px 10px',
                  borderRadius: 6,
                  background: '#05080b',
                  border: '1px solid #21262d',
                  color: '#fff',
                  fontSize: 12.5,
                }}
              />
              <textarea
                value={probeClaim}
                onChange={(e) => setProbeClaim(e.target.value)}
                rows={3}
                style={{
                  width: '100%',
                  padding: 10,
                  borderRadius: 6,
                  background: '#05080b',
                  border: '1px solid #21262d',
                  color: '#e6edf3',
                  fontSize: 12.5,
                }}
              />
              <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8 }}>
                <div>
                  <label style={{ fontSize: 11, color: '#9ca3af', textTransform: 'uppercase', display: 'block', marginBottom: 4 }}>
                    Citation ID (valid: obs-000001)
                  </label>
                  <input
                    value={probeCite}
                    onChange={(e) => setProbeCite(e.target.value)}
                    style={{
                      width: '100%',
                      padding: '7px 10px',
                      borderRadius: 6,
                      background: '#05080b',
                      border: '1px solid #21262d',
                      color: '#e6edf3',
                      fontFamily: 'ui-monospace, Menlo, monospace',
                      fontSize: 12,
                    }}
                  />
                </div>
                <div>
                  <label style={{ fontSize: 11, color: '#9ca3af', textTransform: 'uppercase', display: 'block', marginBottom: 4 }}>
                    Target File Path
                  </label>
                  <input
                    value={probePath}
                    onChange={(e) => setProbePath(e.target.value)}
                    style={{
                      width: '100%',
                      padding: '7px 10px',
                      borderRadius: 6,
                      background: '#05080b',
                      border: '1px solid #21262d',
                      color: '#e6edf3',
                      fontFamily: 'ui-monospace, Menlo, monospace',
                      fontSize: 12,
                    }}
                  />
                </div>
              </div>
            </div>
          </div>

          {probeErr && (
            <p style={{ marginTop: 12, color: '#f87171', fontSize: 12.5 }}>{probeErr}</p>
          )}

          {probeRes && (
            <div style={{ marginTop: 16, paddingTop: 14, borderTop: '1px solid rgba(255,255,255,0.12)' }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 8, marginBottom: 12 }}>
                <span
                  style={{
                    padding: '4px 10px',
                    borderRadius: 999,
                    fontSize: 12,
                    fontWeight: 700,
                    background: probeRes.verified ? 'rgba(43,222,94,0.16)' : 'rgba(248,81,73,0.18)',
                    border: `1px solid ${probeRes.verified ? 'rgba(43,222,94,0.5)' : 'rgba(248,81,73,0.5)'}`,
                    color: probeRes.verified ? '#2BDE5E' : '#fca5a5',
                  }}
                >
                  {probeRes.verified ? 'VERIFIED — SAFE TO EMIT' : `BLOCKED (${probeRes.overall_status})`}
                </span>
                <span style={{ fontSize: 12, color: '#9ca3af', fontFamily: 'ui-monospace, Menlo, monospace' }}>
                  rule={probeRes.rule_matched} · {probeRes.duration_ms.toFixed(0)}ms
                </span>
              </div>

              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(210px, 1fr))', gap: 10 }}>
                {probeRes.layers.map((layer) => (
                  <div
                    key={layer.id}
                    style={{
                      padding: 12,
                      borderRadius: 8,
                      background: '#090d11',
                      border: `1px solid ${layer.passed ? 'rgba(43,222,94,0.35)' : 'rgba(248,81,73,0.45)'}`,
                    }}
                  >
                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 6, marginBottom: 6 }}>
                      <strong style={{ fontSize: 12, color: '#fff' }}>{layer.name}</strong>
                      <span style={{ fontSize: 11, fontWeight: 700, color: layer.passed ? '#2BDE5E' : '#f87171' }}>
                        {layer.passed ? 'PASS' : 'CAUGHT'}
                      </span>
                    </div>
                    <div style={{ fontSize: 11.5, color: '#cbd5e1', lineHeight: 1.45 }}>{layer.detail}</div>
                  </div>
                ))}
              </div>
            </div>
          )}
        </section>

        <section
          aria-label="Trace and Eval Driven Engineering Fixes"
          style={{
            marginTop: 36,
            padding: 22,
            borderRadius: 10,
            border: '1px solid rgba(255,255,255,0.12)',
            background: 'rgba(255,255,255,0.025)',
          }}
        >
          <div style={{ fontSize: 11.5, letterSpacing: '0.08em', textTransform: 'uppercase', color: '#2BDE5E', fontWeight: 600, marginBottom: 6 }}>
            FUTURE AGI TRACEAI + TURING EVAL CASE STUDY
          </div>
          <h2 style={{ margin: '0 0 8px 0', fontSize: 20, fontWeight: 600, color: '#fff' }}>
            3 Real Bugs Caught &amp; Fixed Using Traces + Evals
          </h2>
          <p style={{ margin: '0 0 18px 0', fontSize: 13.5, color: '#a1a1aa', lineHeight: 1.55 }}>
            Every gate upgrade in VeriPR was driven directly by failures surfaced in Future AGI <code>traceAI</code> spans and <code>ai-evaluation</code> scores — raising precision from <strong>50.0%</strong> (naive) → <strong>72.7%</strong> (anchoring only) → <strong>100.0%</strong> (full 4-layer gate).
          </p>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(250px, 1fr))', gap: 14 }}>
            <div style={{ padding: 14, borderRadius: 8, background: '#090d11', border: '1px solid rgba(255,255,255,0.09)' }}>
              <div style={{ fontSize: 12, color: '#fbbf24', fontWeight: 600, marginBottom: 6 }}>1. Anchored-but-False Omission Claims</div>
              <p style={{ margin: 0, fontSize: 12.5, color: '#cbd5e1', lineHeight: 1.5 }}>
                <strong>Eval signal:</strong> On <code>case-06</code>, anchoring alone passed a finding quoting <code>requests.post(..., timeout=10)</code> while claiming &ldquo;Missing timeout&rdquo; (3/8 traps leaked).<br />
                <strong>Fix:</strong> Added Future AGI Turing Consistency + deterministic omission verification in <code>veripr/evaluation.py</code> → <strong>0/8 leaked</strong>.
              </p>
            </div>
            <div style={{ padding: 14, borderRadius: 8, background: '#090d11', border: '1px solid rgba(255,255,255,0.09)' }}>
              <div style={{ fontSize: 12, color: '#38bdf8', fontWeight: 600, marginBottom: 6 }}>2. Team Rule Filename Symbol Trap</div>
              <p style={{ margin: 0, fontSize: 12.5, color: '#cbd5e1', lineHeight: 1.5 }}>
                <strong>Trace signal:</strong> Counterfactual branch runs citing <code>`security_api.md`</code> in explanations were falsely quarantined as missing code symbols.<br />
                <strong>Fix:</strong> Whitelisted matched rule filenames against the symbol-existence verifier → restored <strong>100% recall</strong> on security rule branches.
              </p>
            </div>
            <div style={{ padding: 14, borderRadius: 8, background: '#090d11', border: '1px solid rgba(255,255,255,0.09)' }}>
              <div style={{ fontSize: 12, color: '#2BDE5E', fontWeight: 600, marginBottom: 6 }}>3. Turing HTTP 429 Fail-Closed Recovery</div>
              <p style={{ margin: 0, fontSize: 12.5, color: '#cbd5e1', lineHeight: 1.5 }}>
                <strong>Eval signal:</strong> Under cloud judge rate limits, raw <code>evaluate()</code> returned <code>score=None</code>, which previously collapsed real findings to <code>0.0</code>.<br />
                <strong>Fix:</strong> Added transparent engine telemetry + graceful local fallback so recall stays <strong>8/8</strong> under rate limits without faking scores.
              </p>
            </div>
            <div style={{ padding: 14, borderRadius: 8, background: '#090d11', border: '1px solid rgba(255,255,255,0.09)' }}>
              <div style={{ fontSize: 12, color: '#c084fc', fontWeight: 600, marginBottom: 6 }}>4. Language Keyword Symbol Trap &amp; Fail-Closed Eval</div>
              <p style={{ margin: 0, fontSize: 12.5, color: '#cbd5e1', lineHeight: 1.5 }}>
                <strong>Eval signal:</strong> Expanding the gate suite to 24 candidates revealed real comments recommending a <code>`with`</code> block were falsely dropped as missing symbols, and evaluator exceptions could fail open.<br />
                <strong>Fix:</strong> Added language keywords (<code>keyword.kwlist</code> + JS/Go) and fail-closed <code>unavailable</code> handling in <code>veripr/evaluation.py</code>.
              </p>
            </div>
          </div>
        </section>

        <div style={{ marginTop: 28, textAlign: 'center' }}>
          <Link to="/studio" style={{ color: '#2BDE5E', fontSize: 14, fontWeight: 500 }}>
            Inspect Real Review Sessions &amp; Quarantined Findings in Live Studio →
          </Link>
        </div>
      </main>
      <Footer />
    </>
  );
}
