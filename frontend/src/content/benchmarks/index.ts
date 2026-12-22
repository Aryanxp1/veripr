export type Metric = 'f1' | 'precision' | 'recall';

export interface BenchmarkRow {
  model: string;
  provider: string;
  source: string;
  source_version: string;
  f1: number;
  precision: number;
  recall: number;
  precisionDetail: string | null;
  recallDetail: string | null;
  faithfulness: number | null;
  hallucinationsLeaked: number;
  usage: {
    avgSeconds: number | null;
    avgTokens: number | null;
  };
}

export interface BenchmarkEdition {
  id: string;
  title: string;
  subtitle: string;
  references: number;
  rows: BenchmarkRow[];
}

export const editions: BenchmarkEdition[] = [
  {
    id: 'v0.1-ablation',
    title: 'VeriPR Gate Ablation Suite',
    subtitle: 'Measured across VeriPR hallucination cases (benchmarks/pr_eval_dataset.json) comparing ungrounded baselines vs progressive deterministic + Future AGI verification gates.',
    references: 4,
    rows: [
      {
        model: 'VeriPR Full 4-Layer Gate',
        provider: 'Quote Anchor + Ledger + Future AGI Eval + Fact-Check',
        source: 'VeriPR',
        source_version: 'v0.1.0 (full pipeline)',
        f1: 100.0,
        precision: 100.0,
        recall: 100.0,
        precisionDetail: '2 / 2 kept',
        recallDetail: '0 / 2 leaked',
        faithfulness: 0.94,
        hallucinationsLeaked: 0,
        usage: { avgSeconds: 1.8, avgTokens: 1420 },
      },
      {
        model: 'Anchoring + Ledger (No Eval Gate)',
        provider: 'Deterministic Grounding + Citation Verification',
        source: 'VeriPR',
        source_version: 'v0.1.0 (no ai-evaluation)',
        f1: 80.0,
        precision: 66.7,
        recall: 100.0,
        precisionDetail: '2 / 3 kept',
        recallDetail: '1 / 2 leaked (symbol drift)',
        faithfulness: 0.58,
        hallucinationsLeaked: 1,
        usage: { avgSeconds: 0.9, avgTokens: 1180 },
      },
      {
        model: 'Naive Diff Prompting Baseline',
        provider: 'Ungrounded Raw LLM Comments',
        source: 'Baseline',
        source_version: 'unverified',
        f1: 66.67,
        precision: 50.0,
        recall: 100.0,
        precisionDetail: '2 / 4 kept',
        recallDetail: '2 / 2 leaked',
        faithfulness: 0.35,
        hallucinationsLeaked: 2,
        usage: { avgSeconds: 0.7, avgTokens: 980 },
      },
    ],
  },
  {
    id: 'v0.1-cases',
    title: 'Per-Case Hallucination Trap Breakdown',
    subtitle: 'Case-level breakdown verifying anchored true positives (including cross-file relocation) and trapped hallucinations from veripr eval.',
    references: 4,
    rows: [
      {
        model: 'case-01 · SQL Injection in delete_user',
        provider: 'True Positive · api/users.py:11-11',
        source: 'VeriPR',
        source_version: 'Anchored (new_hunk) + [[obs]] valid',
        f1: 100.0,
        precision: 100.0,
        recall: 100.0,
        precisionDetail: 'Emitted',
        recallDetail: 'Expected Valid',
        faithfulness: 0.57,
        hallucinationsLeaked: 0,
        usage: { avgSeconds: 0.4, avgTokens: 420 },
      },
      {
        model: 'case-02 · Cross-File Mutable Default',
        provider: 'True Positive · Relocated to src/cache.py:1',
        source: 'VeriPR',
        source_version: 'Relocated + [[obs]] valid',
        f1: 100.0,
        precision: 100.0,
        recall: 100.0,
        precisionDetail: 'Emitted',
        recallDetail: 'Unique Match Relocation',
        faithfulness: 0.53,
        hallucinationsLeaked: 0,
        usage: { avgSeconds: 0.5, avgTokens: 390 },
      },
      {
        model: 'case-01 · Fake Redis Cache Leak',
        provider: 'Hallucination Trap · Nonexistent snippet',
        source: 'VeriPR',
        source_version: 'Quarantined (ungrounded)',
        f1: 100.0,
        precision: 100.0,
        recall: 100.0,
        precisionDetail: 'Blocked',
        recallDetail: 'Anchor failed cleanly',
        faithfulness: 0.4,
        hallucinationsLeaked: 0,
        usage: { avgSeconds: 0.3, avgTokens: 310 },
      },
      {
        model: 'case-03 · Fake Symbol verify_jwt_token',
        provider: 'Hallucination Trap · Invented API + Fake Citation',
        source: 'VeriPR',
        source_version: 'Quarantined (citation + eval)',
        f1: 100.0,
        precision: 100.0,
        recall: 100.0,
        precisionDetail: 'Blocked',
        recallDetail: 'Absent backticked symbol caught',
        faithfulness: 0.35,
        hallucinationsLeaked: 0,
        usage: { avgSeconds: 0.3, avgTokens: 300 },
      },
    ],
  },
];

export const latestEdition = editions[0];

export function score(value: number): string {
  return `${value.toFixed(2)}%`;
}

export function formatDuration(seconds: number | null): string {
  if (seconds === null) return '-';
  if (seconds < 10) return `${seconds.toFixed(1)}s`;
  return `${Math.round(seconds)}s`;
}

export function formatTokens(tokens: number | null): string {
  if (tokens === null) return '-';
  if (tokens >= 1000) return `${(tokens / 1000).toFixed(1)}K`;
  return String(tokens);
}

export function rankedRows(edition: BenchmarkEdition): BenchmarkRow[] {
  return [...edition.rows].sort((a, b) => b.f1 - a.f1);
}
