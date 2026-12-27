import React, { useRef, useEffect, useState } from 'react';
import { useResponsive } from '../hooks/useResponsive';

function parseStatValue(value: string): { prefix: string; number: number; suffix: string } {
  const match = value.match(/^([^\d]*?)(\d+)(.*)$/);
  if (match) return { prefix: match[1], number: parseInt(match[2], 10), suffix: match[3] };
  return { prefix: '', number: 0, suffix: value };
}

function useCountUp(target: number, duration = 1200, isActive: boolean) {
  const [current, setCurrent] = useState(0);
  const rafRef = useRef<number>(0);
  const startTimeRef = useRef<number>(0);

  useEffect(() => {
    if (!isActive) return;
    startTimeRef.current = performance.now();
    const animate = (now: number) => {
      const elapsed = now - startTimeRef.current;
      const progress = Math.min(elapsed / duration, 1);
      const eased = progress === 1 ? 1 : 1 - Math.pow(2, -10 * progress);
      setCurrent(Math.round(eased * target));
      if (progress < 1) rafRef.current = requestAnimationFrame(animate);
    };
    rafRef.current = requestAnimationFrame(animate);
    return () => cancelAnimationFrame(rafRef.current);
  }, [isActive, target, duration]);

  return current;
}

const CountUpValue: React.FC<{ value: string; isVisible: boolean }> = ({ value, isVisible }) => {
  const { prefix, number, suffix } = parseStatValue(value);
  const count = useCountUp(number, 850, isVisible);
  if (number === 0 && !value.startsWith('0')) return <>{value}</>;
  return <>{prefix}{isVisible ? count : number}{suffix}</>;
};

const HighlightsSection: React.FC = () => {
  const { isMobile, isTablet } = useResponsive();
  const sectionRef = useRef<HTMLDivElement>(null);
  const [isVisible, setIsVisible] = useState(false);

  useEffect(() => {
    const el = sectionRef.current;
    if (!el) return;
    const rect = el.getBoundingClientRect();
    if (rect.top < window.innerHeight && rect.bottom > 0) {
      setIsVisible(true);
      return;
    }
    const observer = new IntersectionObserver(
      ([entry]) => {
        if (entry.isIntersecting) {
          setIsVisible(true);
          observer.unobserve(entry.target);
        }
      },
      { threshold: 0.05 }
    );
    observer.observe(el);
    return () => observer.disconnect();
  }, []);

  const stats = [
    { value: '4-Layer', label: 'VERIFICATION PIPELINE', caption: 'Ledger · Anchor · Eval · Sandbox', static: true },
    { value: '100%', label: 'HALLUCINATION TRAP', caption: '12 / 12 traps blocked (veripr eval)' },
    { value: '0%', label: 'FALSE POSITIVES LEAKED', caption: 'Down from 50% naive baseline', static: true },
    { value: '100%', label: 'TRACEAI OTEL SPANS', caption: 'Full tool & eval provenance' },
    { value: 'HITL', label: 'SANDBOX PATCH GATE', caption: 'Docker --network=none + WebAuthn UV', static: true },
  ];

  return (
    <section
      id="highlights"
      ref={sectionRef}
      style={{
        width: '100%',
        display: 'flex',
        justifyContent: 'center',
        padding: isMobile ? '60px 20px' : isTablet ? '80px 40px' : '80px 120px',
      }}
    >
      <div
        style={{
          width: '100%',
          maxWidth: 1200,
          display: 'flex',
          justifyContent: isMobile ? 'center' : 'space-between',
          alignItems: 'flex-start',
          flexWrap: 'wrap',
          gap: isMobile ? 32 : isTablet ? 24 : 0,
        }}
      >
        {stats.map((stat, i) => (
          <div key={i} style={{ width: isMobile ? '45%' : 185, display: 'flex', flexDirection: 'column', alignItems: 'center' }}>
            <span style={{ color: '#FFFFFF', fontSize: 38, fontWeight: 600, lineHeight: '46px' }}>
              {stat.static ? stat.value : <CountUpValue value={stat.value} isVisible={isVisible} />}
            </span>
            <div style={{ width: '100%', display: 'flex', flexDirection: 'column', alignItems: 'center', marginTop: 8 }}>
              <p style={{ color: 'rgba(255,255,255,0.82)', fontSize: 12, fontWeight: 500, letterSpacing: '0.5px', textTransform: 'uppercase', textAlign: 'center', lineHeight: '16px', minHeight: 32, margin: 0 }}>
                {stat.label}
              </p>
              <p style={{ color: 'rgba(255,255,255,0.45)', fontSize: 12, textAlign: 'center', lineHeight: '16px', marginTop: 4 }}>
                {stat.caption}
              </p>
            </div>
          </div>
        ))}
      </div>
    </section>
  );
};

export default HighlightsSection;
