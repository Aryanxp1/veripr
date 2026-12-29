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
    id: 'v0.1-gate-ablation',
    title: 'Verification Gate Ablation Suite (Pre-Labelled Candidates)',
    subtitle:
      'Measures VeriPR’s 4-layer verification gate across 12 multi-language PR scenarios (24 pre-labelled candidates: 12 true bugs + 12 hallucination/contradiction traps in Python, TypeScript, and Go). For full LLM bug-discovery accuracy, see the Real 24 Public PR Benchmark & Paired Offline Docker Proofs below.',
    references: 24,
    rows: [
      {
        model: 'VeriPR Full 4-Layer Gate',
        provider: 'Quote Anchor + Ledger + Future AGI Turing Evals + Symbol/Omission Traps',
        source: 'VeriPR',
        "source_version": "v0.4.2 (local, turing)",
        f1: 100.0,
        precision: 100.0,
        recall: 100.0,
        precisionDetail: '12 / 12 kept',
        recallDetail: '0 / 12 traps leaked',
        faithfulness: 0.57,
        hallucinationsLeaked: 0,
        usage: { avgSeconds: 0.7, avgTokens: null },
      },
      {
        model: 'Anchoring + Ledger (No Eval Gate)',
        provider: 'Deterministic Grounding + Citation Verification Only',
        source: 'VeriPR',
        "source_version": "v0.4.2 (no ai-evaluation)",
        f1: 77.42,
        precision: 63.16,
        recall: 100.0,
        precisionDetail: '12 / 19 kept',
        recallDetail: '7 / 12 traps leaked (symbol + contradiction)',
        faithfulness: 0.82,
        hallucinationsLeaked: 7,
        usage: { avgSeconds: 0.18, avgTokens: null },
      },
      {
        model: 'Naive Diff Prompting Baseline',
        provider: 'Ungrounded Raw LLM Comments (No Verification Gate)',
        source: 'Baseline',
        source_version: 'unverified',
        f1: 66.67,
        precision: 50.0,
        recall: 100.0,
        precisionDetail: '12 / 24 kept',
        recallDetail: '12 / 12 traps leaked',
        faithfulness: 0.35,
        hallucinationsLeaked: 12,
        usage: { avgSeconds: 0.0, avgTokens: null },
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
  if (tokens === null) return 'gate eval';
  if (tokens >= 1000) return `${(tokens / 1000).toFixed(1)}K`;
  return String(tokens);
}
