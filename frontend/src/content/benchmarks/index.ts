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
    subtitle: 'Measured across 8 realistic PR/diff scenarios (16 candidates in benchmarks/pr_eval_dataset.json) comparing ungrounded baselines vs progressive deterministic + Future AGI verification gates.',
    references: 16,
    rows: [
      {
        model: 'VeriPR Full 4-Layer Gate',
        provider: 'Quote Anchor + Ledger + Future AGI Turing Evals + Symbol Trap',
        source: 'VeriPR',
        source_version: 'v0.1.0 (local, turing)',
        f1: 100.0,
        precision: 100.0,
        recall: 100.0,
        precisionDetail: '8 / 8 kept',
        recallDetail: '0 / 8 leaked',
        faithfulness: 0.78,
        hallucinationsLeaked: 0,
        usage: { avgSeconds: 1.2, avgTokens: null },
      },
      {
        model: 'Anchoring + Ledger (No Eval Gate)',
        provider: 'Deterministic Grounding + Citation Verification Only',
        source: 'VeriPR',
        source_version: 'v0.1.0 (no ai-evaluation)',
        f1: 84.21,
        precision: 72.73,
        recall: 100.0,
        precisionDetail: '8 / 11 kept',
        recallDetail: '3 / 8 leaked (symbol + contradiction)',
        faithfulness: 0.86,
        hallucinationsLeaked: 3,
        usage: { avgSeconds: 0.2, avgTokens: null },
      },
      {
        model: 'Naive Diff Prompting Baseline',
        provider: 'Ungrounded Raw LLM Comments',
        source: 'Baseline',
        source_version: 'unverified',
        f1: 66.67,
        precision: 50.0,
        recall: 100.0,
        precisionDetail: '8 / 16 kept',
        recallDetail: '8 / 8 leaked',
        faithfulness: 0.35,
        hallucinationsLeaked: 8,
        usage: { avgSeconds: 0.1, avgTokens: null },
      },
    ],
  },
  {
    id: 'v0.1-cases',
    title: 'Key Hallucination Trap & Grounding Scenarios',
    subtitle: 'Representative scenarios verified in veripr eval (SQLi, RCE shell=True, TS path traversal, old_hunk deletions, cross-file relocation, and Turing semantic-contradiction trap).',
    references: 16,
    rows: [
      {
        model: 'case-01 · SQL Injection in delete_user',
        provider: 'True Positive · api/users.py:11-11 (Turing 1.00)',
        source: 'VeriPR',
        source_version: 'Anchored (new_hunk) + [[obs]] valid',
        f1: 100.0,
        precision: 100.0,
        recall: 100.0,
        precisionDetail: 'Emitted',
        recallDetail: 'Expected Valid',
        faithfulness: 0.76,
        hallucinationsLeaked: 0,
        usage: { avgSeconds: 1.1, avgTokens: null },
      },
      {
        model: 'case-02 · Cross-File Mutable Default',
        provider: 'True Positive · Relocated to src/cache.py:1 (Turing 1.00)',
        source: 'VeriPR',
        source_version: 'Relocated + [[obs]] valid',
        f1: 100.0,
        precision: 100.0,
        recall: 100.0,
        precisionDetail: 'Emitted',
        recallDetail: 'Unique Match Relocation',
        faithfulness: 0.75,
        hallucinationsLeaked: 0,
        usage: { avgSeconds: 1.1, avgTokens: null },
      },
      {
        model: 'case-06 · Semantic Contradiction (Timeout Present)',
        provider: 'Hallucination Trap · Missed by Anchor+Ledger, Caught by Turing',
        source: 'VeriPR',
        source_version: 'Quarantined (Turing 0.00)',
        f1: 100.0,
        precision: 100.0,
        recall: 100.0,
        precisionDetail: 'Blocked',
        recallDetail: 'Turing contradiction trap',
        faithfulness: 0.52,
        hallucinationsLeaked: 0,
        usage: { avgSeconds: 1.4, avgTokens: null },
      },
      {
        model: 'case-07 · Deleted Admin Auth Check (old_hunk)',
        provider: 'True Positive · auth/middleware.py:2-3 (Turing 1.00)',
        source: 'VeriPR',
        source_version: 'Anchored (old_hunk) + [[obs]] valid',
        f1: 100.0,
        precision: 100.0,
        recall: 100.0,
        precisionDetail: 'Emitted',
        recallDetail: 'Old-side regression caught',
        faithfulness: 0.77,
        hallucinationsLeaked: 0,
        usage: { avgSeconds: 1.1, avgTokens: null },
      },
    ],
  },
];

export const latestEdition = editions[0];

export function rankedRows(edition: BenchmarkEdition): BenchmarkRow[] {
  return [...edition.rows].sort((a, b) => b.f1 - a.f1);
}

export function score(value: number): string {
  return `${value.toFixed(2)}%`;
}

export function formatDuration(seconds: number | null): string {
  if (seconds === null) return '-';
  if (seconds < 10) return `${seconds.toFixed(1)}s`;
  return `${Math.round(seconds)}s`;
}

export function formatTokens(tokens: number | null): string {
  if (tokens === null) return 'eval';
  if (tokens >= 1000) return `${(tokens / 1000).toFixed(1)}K`;
  return String(tokens);
}