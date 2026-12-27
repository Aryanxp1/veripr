import React, { useCallback, useRef } from 'react';
import { useResponsive, useSectionTitleStyle } from '../hooks/useResponsive';

const UseCaseIcon: React.FC<{ index: number }> = ({ index }) => {
  const boxStyle: React.CSSProperties = {
    width: 56,
    height: 56,
    borderRadius: 12,
    border: '1px solid rgba(43, 222, 94, 0.28)',
    background: 'radial-gradient(circle at 30% 25%, rgba(43, 222, 94, 0.18), rgba(13, 17, 23, 0.92))',
    display: 'flex',
    alignItems: 'center',
    justifyContent: 'center',
    marginBottom: 22,
    position: 'relative',
    zIndex: 2,
  };

  if (index === 0) {
    return (
      <div style={boxStyle} aria-hidden="true">
        <svg width="26" height="26" viewBox="0 0 24 24" fill="none" stroke="#2BDE5E" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
          <polyline points="16 18 22 12 16 6" />
          <polyline points="8 6 2 12 8 18" />
          <line x1="14" y1="4" x2="10" y2="20" stroke="#ffffff" />
        </svg>
      </div>
    );
  }
  if (index === 1) {
    return (
      <div style={boxStyle} aria-hidden="true">
        <svg width="26" height="26" viewBox="0 0 24 24" fill="none" stroke="#2BDE5E" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
          <path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z" />
          <path d="m9 12 2 2 4-4" stroke="#ffffff" />
        </svg>
      </div>
    );
  }
  return (
    <div
      style={{
        ...boxStyle,
        border: '1px solid rgba(236, 72, 153, 0.36)',
        background: 'radial-gradient(circle at 30% 25%, rgba(236, 72, 153, 0.2), rgba(13, 17, 23, 0.92))',
      }}
      aria-hidden="true"
    >
      <svg width="26" height="26" viewBox="0 0 24 24" fill="none" stroke="#F472B6" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
        <line x1="6" y1="3" x2="6" y2="15" />
        <circle cx="18" cy="6" r="3" stroke="#ffffff" />
        <circle cx="6" cy="18" r="3" />
        <path d="M18 9a9 9 0 0 1-9 9" />
      </svg>
    </div>
  );
};

const UseCasesSection: React.FC = () => {
  const { isMobile, isTablet } = useResponsive();
  const titleStyle = useSectionTitleStyle();
  const cardRefs = useRef<(HTMLDivElement | null)[]>([]);

  const handleMouseMove = useCallback((e: React.MouseEvent<HTMLDivElement>, index: number) => {
    const card = cardRefs.current[index];
    if (!card) return;
    const rect = card.getBoundingClientRect();
    const cx = rect.left + rect.width / 2;
    const cy = rect.top + rect.height / 2;
    const angle = Math.atan2(e.clientY - cy, e.clientX - cx) * (180 / Math.PI) + 90;
    card.style.setProperty('--sweep-angle', `${angle}deg`);
  }, []);

  const handleMouseLeave = useCallback((index: number) => {
    const card = cardRefs.current[index];
    if (!card) return;
    card.style.setProperty('--sweep-angle', '0deg');
  }, []);

  const useCases = [
    {
      title: 'Software Engineers',
      desc: 'Run local workspace, staged, or GitHub PR reviews with verbatim code anchors, network-disabled Docker patch verification, and safe apply.',
    },
    {
      title: 'Enterprise Platform Teams',
      desc: 'Enforce repository rules in .veripr/rules.json, retain dismissal memory in SQLite, and gate every GitHub PR comment behind human sign-off.',
    },
    {
      title: 'AI Reliability & Eval Engineers',
      desc: 'Inspect Future AGI TraceAI waterfalls, query agent history in TrajectDB SQL/ATQL, and branch live counterfactual model or rule experiments.',
    },
  ];

  return (
    <section
      id="usecases"
      style={{
        width: '100%',
        display: 'flex',
        justifyContent: 'center',
        padding: isMobile ? '56px 20px' : isTablet ? '72px 40px' : '72px 0',
        overflow: 'hidden',
      }}
    >
      <div style={{ width: '100%', maxWidth: 1200, display: 'flex', flexDirection: 'column', gap: isMobile ? 28 : 44 }}>
        <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 12 }}>
          <span style={{ color: '#2BDE5E', fontSize: 14, fontWeight: 600, lineHeight: '20px', letterSpacing: '0.1em' }}>
            USE CASES
          </span>
          <h2
            style={{
              color: '#FFFFFF',
              fontSize: titleStyle.fontSize,
              fontWeight: 500,
              textAlign: 'center',
              lineHeight: titleStyle.lineHeight,
              letterSpacing: '0.6px',
              margin: 0,
            }}
          >
            Who Is VeriPR Built For?
          </h2>
        </div>

        <div style={{ display: 'flex', flexDirection: isMobile ? 'column' : 'row', gap: 16 }}>
          {useCases.map((item, i) => (
            <div
              key={i}
              ref={(el) => { cardRefs.current[i] = el; }}
              className="usecase-card"
              onMouseMove={(e) => handleMouseMove(e, i)}
              onMouseLeave={() => handleMouseLeave(i)}
              style={{
                flex: 1,
                display: 'flex',
                flexDirection: 'column',
                alignItems: 'center',
                padding: '40px 28px',
              }}
            >
              <UseCaseIcon index={i} />
              <div style={{ display: 'flex', flexDirection: 'column', gap: 8, position: 'relative', zIndex: 2, textAlign: 'center' }}>
                <p style={{ color: '#FFFFFF', fontSize: 18, fontWeight: 600, margin: 0 }}>{item.title}</p>
                <p style={{ color: 'rgba(255,255,255,0.58)', fontSize: 14, lineHeight: '21px', margin: 0 }}>{item.desc}</p>
              </div>
            </div>
          ))}
        </div>
      </div>
    </section>
  );
};

export default UseCasesSection;
