import React, { useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import githubIcon from '../assets/icons/icon-github.svg';
import sortIcon from '../assets/icons/icon-sort.svg';
import gold from '../assets/icons/trophy-gold.svg';
import silver from '../assets/icons/trophy-silver.svg';
import bronze from '../assets/icons/trophy-bronze.svg';
import veriprIcon from '../assets/images/icon-veripr-source.svg';
import Footer from '../components/Footer';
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

export default function BenchmarkPage() {
  const { editionId = latestEdition.id } = useParams();
  const [selectedId, setSelectedId] = useState(editions.some((e) => e.id === editionId) ? editionId : latestEdition.id);
  const baseEdition = editions.find((e) => e.id === selectedId) ?? latestEdition;
  const [liveResult, setLiveResult] = useState<LiveBenchResult | null>(null);
  const [runningLive, setRunningLive] = useState(false);
  const [liveError, setLiveError] = useState('');

  const edition: BenchmarkEdition = liveResult?.ablation && baseEdition.id === 'v0.1-ablation'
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
      const res = await fetch('/api/benchmark');
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();
      setLiveResult(data);
    } catch (err) {
      setLiveError(err instanceof Error ? err.message : 'Failed to run benchmark');
    } finally {
      setRunningLive(false);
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
