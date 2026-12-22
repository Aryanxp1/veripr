import type { SearchResult } from '../../hooks/useCommandSearch';

export type BlogSlug = 'introducing-veripr' | 'calibrating-future-agi-evals';

export interface BlogMeta {
  slug: BlogSlug;
  title: string;
  date: string;
  author: string;
  tags: string[];
  summary: string;
  content: string;
}

export const BLOG_POSTS: BlogMeta[] = [
  {
    slug: 'introducing-veripr',
    title: 'Introducing VeriPR: Why We Built a 4-Layer Anti-Hallucination Gate for Code Review',
    date: '2026-12-22',
    author: 'VeriPR Engineering',
    tags: ['Architecture', 'Anti-Hallucination', 'Future AGI'],
    summary: 'How deterministic quote anchoring, immutable [[obs-xxxxxx]] tool citations, Future AGI TraceAI & Evals, and human-gated patch application cut leaked hallucinations to zero.',
    content: `
AI code reviewers rarely fail because models are bad at reading Python or TypeScript. They fail at the **trust boundary**: citing functions that do not exist, guessing line 42 when the hunk sits on line 18, or quietly emitting patches that break \`git apply\`.

While dissecting \`alibaba/open-code-review\` with **REA (Reverse Engineer Anything)**, we uncovered two load-bearing engineering choices worth preserving and extending:

1. **Deterministic Quote Anchoring:** Never ask an LLM for exact line numbers directly. Have the agent quote \`existing_code\` verbatim and locate those bytes deterministically against new-side diff hunks, full files, old-side hunks, and unique cross-file matches.
2. **Observation Provenance (\`[[obs-xxxxxx]]\`):** Mint an immutable ID for every tool invocation so every claim links directly to inspected repository bytes.

## What VeriPR Adds On Top

Where generic review bots stop at heuristics, VeriPR layers a verifiable 4-stage pipeline:

- **Strict Observation Ledger Gate:** Findings or summary prose citing missing or failed observation IDs are immediately quarantined (\`quarantined_citation\`).
- **Hard Quarantine on Ungrounded Quotes:** OpenCodeReview allowed unanchored comments to fall back to line 0; VeriPR traps unlocatable findings cleanly as \`quarantined_ungrounded\`.
- **Future AGI TraceAI + Evals Gate:** Every tool call, anchor step, and evaluation executes inside OpenTelemetry spans via \`fi-instrumentation-otel\` and \`traceai-openai\`, scored for faithfulness and contradiction consistency alongside deterministic backticked-symbol checking.
- **Human-in-the-Loop Safe Patching & SQLite Memory:** Every patch passes \`git apply --check\`, stays blocked until human approval, and records dismissals back into SQLite repo memory so teams stop seeing repeated noise.

Try the interactive pipeline locally right inside **Live Studio** (\`/studio\`) or run \`veripr eval\`.
`,
  },
  {
    slug: 'calibrating-future-agi-evals',
    title: 'Calibrating Future AGI Evals on Code Diffs: Catching Polarity Inversions & Symbol Hallucinations',
    date: '2026-12-22',
    author: 'VeriPR Engineering',
    tags: ['Future AGI', 'Evals', 'Reliability'],
    summary: 'Real bugs surfaced and resolved using veripr eval: fixing ContradictionDetection polarity inversion, backticked API verification, and CLI OpenTelemetry flushing.',
    content: `
Shipping an anti-hallucination agent means benchmarking your verifier with the same rigor you apply to application code. Here are three real failures our benchmark suite (\`veripr eval\`) caught during development:

## 1. ContradictionDetection Score Polarity Inversion

On our initial benchmark run, valid true-positive findings dropped to \`0 / 2\` recall. Inspecting the raw \`ai-evaluation\` verdict revealed why: \`ContradictionDetection\` assigns \`1.0\` when **no contradictions are detected**, and \`0.0\` when contradicted — the exact inverse of a "contradiction probability". Inverting the gate condition (\`fi_contra < 0.5\`) immediately restored \`2 / 2\` true-positive recall with \`0\` leaked hallucinations.

## 2. Valid Line Numbers, Fabricated API Symbols

One subtle LLM failure quotes a real modified line accurately (passing quote anchoring) while inventing an API identifier in prose (such as mentioning \`verify_jwt_token\` when no such function exists anywhere in the observed repo context). Pure prose NLI scores can miss single fabricated tokens inside plausible code commentary. Adding deterministic **backticked-symbol grounding** (\`missing_backticked_symbols\`) trapped invented symbol hallucinations cleanly with zero false negatives.

## 3. Flushing OTel Spans on Short CLI Invocations

Standard \`BatchSpanProcessor\` defaults flush periodically in background threads, which means a 2-second CLI invocation can exit before spans reach OpenTelemetry collectors. Wiring explicit \`force_flush()\` and \`atexit\` shutdown hooks inside \`veripr/telemetry.py\` ensures every CLI run and benchmark case exports full TraceAI telemetry.
`,
  },
];

export function getAllTags(): string[] {
  const tags = new Set<string>();
  for (const p of BLOG_POSTS) p.tags.forEach(t => tags.add(t));
  return Array.from(tags);
}

export function searchBlog(query: string): SearchResult<BlogSlug>[] {
  const q = query.trim().toLowerCase();
  if (!q) return [];
  return BLOG_POSTS.filter(
    p => p.title.toLowerCase().includes(q) || p.summary.toLowerCase().includes(q) || p.content.toLowerCase().includes(q),
  ).map(p => ({ slug: p.slug, title: p.title, snippet: p.summary }));
}
