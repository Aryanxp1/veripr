import React from 'react';
import { useResponsive, useSectionTitleStyle } from '../hooks/useResponsive';
import icon1 from '../assets/icons/icon-feature-architecture.svg';
import icon2 from '../assets/icons/icon-feature-positioning.svg';
import icon3 from '../assets/icons/icon-feature-multi-model.svg';
import icon4 from '../assets/icons/icon-feature-effort.svg';
import icon5 from '../assets/icons/icon-feature-compression.svg';
import icon6 from '../assets/icons/icon-feature-rules.svg';

const features = [
  {
    icon: icon1,
    title: 'Hybrid Architecture: Deterministic + Agent',
    desc: 'Separates semantic risk discovery (OpenAI-compatible tool agent) from deterministic Python grounding — quote anchoring, symbol verification, and patch checks run outside the LLM.',
  },
  {
    icon: icon2,
    title: 'Verbatim Quote Anchoring & Cross-File Relocation',
    desc: 'Models never guess line numbers. VeriPR deterministically resolves quoted existing_code across new hunks, full files, old hunks, and unique cross-file locations — or quarantines ungrounded findings.',
  },
  {
    icon: icon3,
    title: 'Immutable [[obs-xxxxxx]] Observation Ledger',
    desc: 'Every read_repo_file, search_codebase, and inspect_diff_hunks call mints a unique observation ID. Findings or summary prose citing missing or failed IDs are blocked before emission.',
  },
  {
    icon: icon4,
    title: 'Future AGI TraceAI + Evals Gate',
    desc: 'Full OpenTelemetry tracing via fi-instrumentation-otel & traceai-openai plus faithfulness, groundedness, and contradiction checks paired with deterministic backticked-symbol validation.',
  },
  {
    icon: icon5,
    title: 'TrajectDB Trajectory Explorer & Counterfactual Branching',
    desc: 'Streams OTLP spans & eval scores into TrajectDB for live SQL/ATQL history queries, Merkle-DAG trajectory diffs, and genuine step-level counterfactual re-execution across alternate models or rule sets.',
  },
  {
    icon: icon6,
    title: 'Docker Sandbox & WebAuthn Patch Gate',
    desc: 'Routes custom .veripr/rules/*.md guidelines via globs and security sniffing, verifies patches inside a hardened --network=none secret-free Docker container (Python, JS/TS, Go, Rust), and enforces WebAuthn (UV=1) human approval before apply or GitHub PR posting.',
  },
];

const FeaturesSection: React.FC = () => {
  const { isMobile, isTablet } = useResponsive();
  const titleStyle = useSectionTitleStyle();

  return (
    <section
      id="features"
      style={{
        width: '100%',
        display: 'flex',
        justifyContent: 'center',
        padding: isMobile ? '60px 20px' : isTablet ? '80px 40px' : '80px 0',
        overflow: 'hidden',
      }}
    >
      <div style={{ width: '100%', maxWidth: 1200, display: 'flex', flexDirection: 'column', gap: isMobile ? 32 : 48 }}>
        <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 12 }}>
          <span style={{ color: '#2BDE5E', fontSize: 16, fontWeight: 500, lineHeight: '22px', letterSpacing: '0.48px' }}>
            Core Features
          </span>
          <h2 style={{ color: '#FFFFFF', fontSize: titleStyle.fontSize, fontWeight: 500, textAlign: 'center', lineHeight: titleStyle.lineHeight, letterSpacing: '0.96px', margin: 0, maxWidth: 780 }}>
            An Agent System Purpose-Built for Grounded Code Review
          </h2>
          <p style={{ color: 'rgba(255,255,255,0.55)', fontSize: 16, textAlign: 'center', lineHeight: '24px', margin: 0, maxWidth: 660 }}>
            VeriPR reads real files, anchors verbatim quotes, quarantines hallucinations through Future AGI Evals, and keeps humans in control of every code edit.
          </p>
        </div>

        <div
          style={{
            display: 'grid',
            gridTemplateColumns: isMobile ? '1fr' : isTablet ? 'repeat(2, 1fr)' : 'repeat(3, 1fr)',
            border: '1px solid rgba(255,255,255,0.16)',
            borderRadius: 8,
          }}
        >
          {features.map((feat, i) => {
            const cols = isMobile ? 1 : isTablet ? 2 : 3;
            const isLastCol = (i % cols) === cols - 1;
            const isLastRow = i >= features.length - (features.length % cols || cols);
            return (
              <div
                key={i}
                style={{
                  padding: isMobile ? '24px 20px' : '32px 28px',
                  display: 'flex',
                  flexDirection: 'column',
                  gap: 16,
                  borderRight: isLastCol ? 'none' : '1px solid rgba(255,255,255,0.16)',
                  borderBottom: isLastRow ? 'none' : '1px solid rgba(255,255,255,0.16)',
                  minHeight: isMobile ? undefined : 272,
                }}
              >
                <div
                  style={{
                    width: 48,
                    height: 48,
                    display: 'flex',
                    justifyContent: 'center',
                    alignItems: 'center',
                    borderRadius: 8,
                    border: '1px solid rgba(255,255,255,0.16)',
                  }}
                >
                  <img src={feat.icon} alt="" style={{ width: 24, height: 24 }} />
                </div>
                <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                  <p style={{ color: '#FFFFFF', fontSize: 16, fontWeight: 500, margin: 0 }}>{feat.title}</p>
                  <p style={{ color: 'rgba(255,255,255,0.5)', fontSize: 14, lineHeight: '20px', margin: 0 }}>{feat.desc}</p>
                </div>
              </div>
            );
          })}
        </div>
      </div>
    </section>
  );
};

export default FeaturesSection;
