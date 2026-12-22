import React, { useState, useEffect, useRef } from 'react';
import { Link } from 'react-router-dom';
import { useResponsive } from '../hooks/useResponsive';
import { useCopyToast } from '../hooks/useCopyToast';
import CopyToast from './CopyToast';
import ErrorBoundary from './ErrorBoundary';
import NeuralMatrixCanvas from './NeuralMatrixCanvas';
import { BrandMarkSvg } from './BrandLogo';
import appleIcon from '../assets/icons/apple.svg';
import linuxIcon from '../assets/icons/linux.svg';
import windowsIcon from '../assets/icons/windows.svg';
import copyIcon from '../assets/icons/icon-copy.svg';
import chevronDownIcon from '../assets/icons/icon-chevron-down.svg';

const ChannelIcon: React.FC<{ kind: string; imgSrc?: string; active: boolean }> = ({ kind, imgSrc, active }) => {
  const opacity = active ? 1 : 0.55;
  if (imgSrc) {
    return <img src={imgSrc} alt="" style={{ width: 14, height: 14, flexShrink: 0, opacity }} />;
  }
  if (kind === 'pip') {
    return (
      <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" style={{ opacity, flexShrink: 0 }} aria-hidden="true">
        <path d="M21 8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16Z" />
        <path d="m3.3 7 8.7 5 8.7-5" />
        <path d="M12 22V12" />
      </svg>
    );
  }
  if (kind === 'trajectdb') {
    return (
      <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="#f472b6" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" style={{ opacity, flexShrink: 0 }} aria-hidden="true">
        <line x1="6" y1="3" x2="6" y2="15" />
        <circle cx="18" cy="6" r="3" />
        <circle cx="6" cy="18" r="3" />
        <path d="M18 9a9 9 0 0 1-9 9" />
      </svg>
    );
  }
  return (
    <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" style={{ opacity, flexShrink: 0 }} aria-hidden="true">
      <polyline points="4 17 10 11 4 5" />
      <line x1="12" y1="19" x2="20" y2="19" />
    </svg>
  );
};

const TC = {
  brand: '#756BFF',
  cmd: '#E2BA64',
  path: '#67BAFA',
  success: '#48AA84',
  danger: '#f87171',
  action: '#D553F6',
  text: '#e4e4e7',
  dim: 'rgba(255,255,255,0.48)',
};

const terminalLines = [
  {
    num: 1,
    content: (
      <span>
        <span style={{ color: TC.success }}>$ veripr review --mode workspace</span>
      </span>
    ),
  },
  {
    num: 2,
    content: (
      <span>
        <span style={{ color: TC.brand }}>[veripr]</span>
        <span style={{ color: TC.text }}> Reviewing </span>
        <span style={{ color: TC.path }}>4</span>
        <span style={{ color: TC.text }}> file(s) · TraceID: </span>
        <span style={{ color: TC.path }}>8f9a21c4e0b2</span>
      </span>
    ),
  },
  {
    num: 3,
    content: (
      <span>
        <span style={{ color: TC.brand }}>[veripr]</span>
        <span style={{ color: TC.action }}> ▶ </span>
        <span style={{ color: TC.cmd }}>inspect_diff_hunks</span>
        <span style={{ color: TC.path }}> "api/users.py"</span>
        <span style={{ color: TC.dim }}> → [[obs-000001]]</span>
      </span>
    ),
  },
  {
    num: 4,
    content: (
      <span>
        <span style={{ color: TC.brand }}>[veripr]</span>
        <span style={{ color: TC.success }}> ✔ </span>
        <span style={{ color: TC.cmd }}>read_repo_file</span>
        <span style={{ color: TC.path }}> "src/cache.py"</span>
        <span style={{ color: TC.dim }}> (12ms) → [[obs-000002]]</span>
      </span>
    ),
  },
  {
    num: 5,
    content: (
      <span>
        <span style={{ color: TC.brand }}>[veripr]</span>
        <span style={{ color: TC.success }}> ✔ </span>
        <span style={{ color: TC.cmd }}>anchor.resolve</span>
        <span style={{ color: TC.text }}> api/users.py:11-11</span>
        <span style={{ color: TC.dim }}> (exact new_hunk)</span>
      </span>
    ),
  },
  {
    num: 6,
    content: (
      <span>
        <span style={{ color: TC.brand }}>[veripr]</span>
        <span style={{ color: TC.success }}> ✔ </span>
        <span style={{ color: TC.cmd }}>eval.finding</span>
        <span style={{ color: TC.text }}> faithfulness=0.94 groundedness=0.96</span>
        <span style={{ color: TC.success }}> PASS</span>
      </span>
    ),
  },
  {
    num: 7,
    content: (
      <span>
        <span style={{ color: TC.brand }}>[veripr]</span>
        <span style={{ color: TC.danger }}> ✖ </span>
        <span style={{ color: TC.danger }}>quarantined_eval</span>
        <span style={{ color: TC.dim }}> missing symbol `verify_jwt_token` blocked</span>
      </span>
    ),
  },
  {
    num: 8,
    content: (
      <span>
        <span style={{ color: TC.brand }}>[veripr]</span>
        <span style={{ color: TC.text }}> Summary: </span>
        <span style={{ color: TC.success }}>2 verified</span>
        <span style={{ color: TC.text }}>, </span>
        <span style={{ color: TC.danger }}>2 quarantined</span>
        <span style={{ color: TC.text }}>, ~1,420 tokens, 1.8s</span>
      </span>
    ),
  },
  { num: 9, content: <span>&nbsp;</span> },
  { num: 10, content: <span style={{ color: TC.dim }}>─── api/users.py:11-11 · [[obs-000001]] ───</span> },
  { num: 11, content: <span style={{ color: TC.text }}>SQL injection via f-string interpolation. [git apply --check OK]</span> },
  { num: 12, content: <span className="terminal-cursor" style={{ color: TC.text }}>｜</span> },
];

interface InstallChannel {
  key: string;
  label: string;
  cmd: string;
  imgSrc?: string;
  primary: boolean;
}

const INSTALL_CHANNELS: InstallChannel[] = [
  { key: 'pip', label: 'pip / uv', cmd: 'pip install -e ".[dev,trajectdb]"', primary: true },
  { key: 'serve', label: 'Studio', cmd: 'veripr serve --port 8787', primary: true },
  { key: 'trajectdb', label: 'TrajectDB', cmd: 'veripr trajectdb start && veripr trajectdb demo', primary: true },
  { key: 'macos', label: 'macOS', cmd: 'veripr review --repo . --mode workspace', imgSrc: appleIcon, primary: false },
  { key: 'linux', label: 'Linux', cmd: 'veripr review --repo . --pr owner/repo#123', imgSrc: linuxIcon, primary: false },
  { key: 'windows', label: 'Windows', cmd: '.\\.venv\\Scripts\\veripr.exe serve', imgSrc: windowsIcon, primary: false },
];

const PRIMARY_CHANNELS = INSTALL_CHANNELS.filter((ch) => ch.primary);
const SECONDARY_CHANNELS = INSTALL_CHANNELS.filter((ch) => !ch.primary);
const EVAL_COMMAND = 'veripr eval';

function installControlClass(highlighted: boolean) {
  const base = 'inline-flex cursor-pointer items-center gap-1.5 border-b-2 px-[9px] py-1.5 text-[13px] leading-normal transition-colors duration-200 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-white';
  return `${base} ${highlighted ? 'border-white/80 bg-white/10 font-semibold text-white' : 'border-transparent bg-transparent font-medium text-white/[0.45]'}`;
}

function InstallCommand({ command, onCopy }: { command: string; onCopy: (command: string) => void }) {
  return (
    <div className="flex min-h-9 w-full items-center gap-2 rounded-lg border border-white/[0.12] bg-black/75 pl-3.5 pr-1">
      <code className="command-scroll min-w-0 flex-1 overflow-x-auto whitespace-nowrap font-mono text-[13px] text-white/85">
        {command}
      </code>
      <button
        type="button"
        aria-label={`Copy: ${command}`}
        onClick={() => onCopy(command)}
        className="grid h-8 w-8 shrink-0 place-items-center rounded opacity-70 hover:bg-white/10 hover:opacity-100 focus-visible:opacity-100"
      >
        <img src={copyIcon} alt="" width={16} height={16} />
      </button>
    </div>
  );
}

const HeroSection: React.FC = () => {
  const { isMobile, isTablet, isDesktop } = useResponsive();
  const twoCol = isDesktop;
  const { toast, handleCopy } = useCopyToast();
  const [activeChannelKey, setActiveChannelKey] = useState(INSTALL_CHANNELS[0].key);
  const [menuOpen, setMenuOpen] = useState(false);
  const menuRef = useRef<HTMLDivElement>(null);

  const activeChannel = INSTALL_CHANNELS.find((ch) => ch.key === activeChannelKey) ?? INSTALL_CHANNELS[0];
  const activeIsSecondary = !activeChannel.primary;

  useEffect(() => {
    if (!menuOpen) return;
    const handlePointerDown = (e: MouseEvent | TouchEvent) => {
      if (menuRef.current && !menuRef.current.contains(e.target as Node)) setMenuOpen(false);
    };
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setMenuOpen(false);
    };
    document.addEventListener('mousedown', handlePointerDown);
    document.addEventListener('touchstart', handlePointerDown);
    document.addEventListener('keydown', handleKeyDown);
    return () => {
      document.removeEventListener('mousedown', handlePointerDown);
      document.removeEventListener('touchstart', handlePointerDown);
      document.removeEventListener('keydown', handleKeyDown);
    };
  }, [menuOpen]);

  const shaderFallback = (
    <div
      style={{
        position: 'absolute',
        inset: 0,
        zIndex: 0,
        background: 'radial-gradient(50% 60% at 80% 40%, rgba(16,185,129,0.22), transparent 70%), radial-gradient(40% 50% at 20% 85%, rgba(43,222,94,0.12), transparent 70%)',
      }}
    />
  );

  return (
    <>
      <CopyToast toast={toast} />
      <section
        style={{
          width: '100vw',
          marginLeft: 'calc(-50vw + 50%)',
          minHeight: isMobile ? 620 : isTablet ? 700 : 690,
          paddingBottom: isMobile ? 60 : 80,
          position: 'relative',
          overflow: 'hidden',
          display: 'flex',
          flexDirection: 'column',
          alignItems: 'center',
        }}
      >
        {shaderFallback}
        <ErrorBoundary fallback={shaderFallback}>
          <NeuralMatrixCanvas
            style={{
              position: 'absolute',
              left: 0,
              top: 0,
              width: '100%',
              height: '100%',
              zIndex: 0,
            }}
          />
        </ErrorBoundary>

        <div
          style={{
            position: 'absolute',
            left: 0,
            bottom: 0,
            width: '100%',
            height: 200,
            background: 'linear-gradient(180deg, rgba(0,0,0,0) 0%, #000000 100%)',
            zIndex: 1,
          }}
        />

        <div
          style={{
            position: 'absolute',
            inset: 0,
            background: twoCol
              ? 'linear-gradient(90deg, rgba(0,0,0,0.68) 0%, rgba(0,0,0,0.34) 44%, rgba(0,0,0,0) 64%)'
              : 'none',
            zIndex: 1,
            pointerEvents: 'none',
          }}
        />
        <div
          style={{
            position: 'relative',
            zIndex: 2,
            display: 'flex',
            flexDirection: twoCol ? 'row' : 'column',
            alignItems: 'center',
            justifyContent: 'center',
            paddingTop: isMobile ? 72 : isTablet ? 116 : 136,
            paddingLeft: isMobile ? 20 : 40,
            paddingRight: isMobile ? 20 : 40,
            gap: twoCol ? 48 : isMobile ? 28 : 36,
            maxWidth: twoCol ? 1140 : isMobile ? '100%' : 742,
            width: '100%',
          }}
        >
          <div
            style={{
              display: 'flex',
              flexDirection: 'column',
              alignItems: twoCol ? 'flex-start' : 'center',
              gap: isMobile ? 20 : 22,
              flex: twoCol ? '1 1 0' : undefined,
              minWidth: 0,
              maxWidth: twoCol ? 520 : '100%',
              width: '100%',
            }}
          >
            <div style={{ display: 'flex', flexDirection: 'column', alignItems: twoCol ? 'flex-start' : 'center', width: '100%' }}>
              <h1
                style={{
                  color: '#FFFFFF',
                  fontSize: isMobile ? 28 : isTablet ? 36 : 46,
                  fontWeight: 500,
                  textAlign: twoCol ? 'left' : 'center',
                  lineHeight: isMobile ? '34px' : isTablet ? '42px' : '52px',
                  letterSpacing: '0.96px',
                  margin: 0,
                }}
              >
                Zero-Hallucination PR Review
                <br />
                Grounded in Verbatim Code
              </h1>
              <p
                style={{
                  color: 'rgba(255,255,255,0.65)',
                  fontSize: isMobile ? 14 : 16,
                  textAlign: twoCol ? 'left' : 'center',
                  lineHeight: '24px',
                  marginTop: 16,
                  maxWidth: isMobile ? '100%' : 520,
                }}
              >
                VeriPR brings deterministic quote anchoring, immutable [[obs-xxxxxx]] evidence citations, Future AGI TraceAI &amp; Evals, and human-gated safe patching into your enterprise workflow.
              </p>
            </div>

            <div style={{ width: '100%', maxWidth: 520 }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: 0, marginBottom: 8 }}>
                {PRIMARY_CHANNELS.map((ch) => {
                  const isActive = ch.key === activeChannelKey;
                  return (
                    <button
                      key={ch.key}
                      type="button"
                      onClick={() => { setActiveChannelKey(ch.key); setMenuOpen(false); }}
                      className={installControlClass(isActive)}
                    >
                      <ChannelIcon kind={ch.key} imgSrc={ch.imgSrc} active={isActive} />
                      {ch.label}
                    </button>
                  );
                })}

                <div ref={menuRef} style={{ position: 'relative' }}>
                  <button
                    type="button"
                    aria-expanded={menuOpen}
                    onClick={() => setMenuOpen((open) => !open)}
                    className={installControlClass(activeIsSecondary)}
                  >
                    {activeIsSecondary && (
                      <ChannelIcon kind={activeChannel.key} imgSrc={activeChannel.imgSrc} active />
                    )}
                    {activeIsSecondary ? activeChannel.label : 'More'}
                    <img
                      src={chevronDownIcon}
                      alt=""
                      style={{ width: 12, height: 12, flexShrink: 0, opacity: activeIsSecondary ? 0.8 : 0.5, transform: menuOpen ? 'rotate(180deg)' : 'none', transition: 'transform 0.2s' }}
                    />
                  </button>

                  {menuOpen && (
                    <div
                      style={{
                        position: 'absolute',
                        top: '100%',
                        left: 0,
                        marginTop: 8,
                        background: 'rgba(26,26,26,0.94)',
                        backdropFilter: 'blur(12px)',
                        border: '1px solid rgba(255,255,255,0.15)',
                        borderRadius: 8,
                        padding: '8px 4px',
                        zIndex: 200,
                        minWidth: 200,
                      }}
                    >
                      {SECONDARY_CHANNELS.map((ch) => {
                        const isActive = ch.key === activeChannelKey;
                        return (
                          <button
                            key={ch.key}
                            type="button"
                            onClick={() => { setActiveChannelKey(ch.key); setMenuOpen(false); }}
                            style={{
                              display: 'flex',
                              alignItems: 'center',
                              gap: 8,
                              width: '100%',
                              padding: '8px 12px',
                              background: isActive ? 'rgba(255,255,255,0.08)' : 'transparent',
                              border: 'none',
                              borderRadius: 6,
                              color: isActive ? '#fff' : 'rgba(255,255,255,0.65)',
                              fontSize: 13,
                              textAlign: 'left',
                              cursor: 'pointer',
                              whiteSpace: 'nowrap',
                            }}
                          >
                            <ChannelIcon kind={ch.key} imgSrc={ch.imgSrc} active={isActive} />
                            <span style={{ fontWeight: isActive ? 600 : 500 }}>{ch.label}</span>
                          </button>
                        );
                      })}
                      <div style={{ height: 1, background: 'rgba(255,255,255,0.12)', margin: '4px 8px' }} />
                      <Link
                        to="/docs/installation"
                        onClick={() => setMenuOpen(false)}
                        style={{
                          display: 'flex',
                          alignItems: 'center',
                          justifyContent: 'space-between',
                          gap: 8,
                          padding: '8px 12px',
                          borderRadius: 6,
                          color: 'rgba(255,255,255,0.65)',
                          fontSize: 13,
                        }}
                      >
                        <span>All install options</span>
                        <span aria-hidden="true">→</span>
                      </Link>
                    </div>
                  )}
                </div>
              </div>
              <InstallCommand command={activeChannel.cmd} onCopy={handleCopy} />
            </div>

            <section className="w-full max-w-[520px]">
              <h2 className="mb-2 flex">
                <Link to="/studio" className={installControlClass(true)}>
                  <BrandMarkSvg size={15} />
                  Run Hallucination Eval or Open Live Studio
                </Link>
              </h2>
              <div className="flex flex-wrap items-center gap-2.5">
                <div className="min-w-0 flex-1">
                  <InstallCommand command={EVAL_COMMAND} onCopy={handleCopy} />
                </div>
                <Link
                  to="/studio"
                  style={{
                    height: 36,
                    display: 'inline-flex',
                    alignItems: 'center',
                    gap: 6,
                    padding: '0 14px',
                    borderRadius: 8,
                    background: '#2BDE5E',
                    color: '#052e16',
                    fontSize: 13,
                    fontWeight: 600,
                    whiteSpace: 'nowrap',
                  }}
                >
                  Open Live Studio →
                </Link>
                <Link
                  to="/observatory"
                  style={{
                    height: 36,
                    display: 'inline-flex',
                    alignItems: 'center',
                    gap: 6,
                    padding: '0 12px',
                    borderRadius: 8,
                    background: 'rgba(236, 72, 153, 0.14)',
                    border: '1px solid rgba(236, 72, 153, 0.45)',
                    color: '#F472B6',
                    fontSize: 13,
                    fontWeight: 600,
                    whiteSpace: 'nowrap',
                  }}
                >
                  TrajectDB
                </Link>
              </div>
            </section>
          </div>

          <div
            style={{
              width: '100%',
              maxWidth: isMobile ? '100%' : twoCol ? 600 : isTablet ? 560 : 692,
              flexShrink: twoCol ? 0 : undefined,
              borderRadius: 8,
              overflow: 'hidden',
              border: '1px solid rgba(43,222,94,0.22)',
              boxShadow: '0 16px 48px rgba(0, 0, 0, 0.55)',
            }}
          >
            <div
              style={{
                display: 'flex',
                justifyContent: 'space-between',
                alignItems: 'center',
                background: 'rgba(10,16,12,0.82)',
                padding: '8px 15px',
                borderBottom: '1px solid rgba(255,255,255,0.06)',
              }}
            >
              <span style={{ color: 'rgba(255,255,255,0.68)', fontSize: 13, fontFamily: 'Menlo, monospace' }}>
                Terminal · VeriPR Agent
              </span>
            </div>
            <div
              style={{
                padding: '10px 0 8px 0',
                background: 'rgba(4, 10, 8, 0.76)',
                backdropFilter: 'blur(16px)',
                WebkitBackdropFilter: 'blur(16px)',
                overflowX: 'auto',
              }}
            >
              {terminalLines.map((line) => (
                <div key={line.num} style={{ display: 'flex', alignItems: 'center', gap: 10, padding: '4px 0' }}>
                  <div style={{ width: 38, display: 'flex', alignItems: 'center', paddingLeft: 15, flexShrink: 0 }}>
                    <span style={{ width: 19, color: 'rgba(255,255,255,0.32)', fontSize: 'clamp(10px, 1.8vw, 13px)', fontFamily: 'Menlo, monospace' }}>
                      {line.num}
                    </span>
                  </div>
                  <span style={{ fontSize: 'clamp(10px, 1.7vw, 14px)', fontFamily: 'Menlo, monospace', lineHeight: '20px', whiteSpace: 'nowrap', paddingRight: 16 }}>
                    {line.content}
                  </span>
                </div>
              ))}
            </div>
          </div>
        </div>
      </section>
    </>
  );
};

export default HeroSection;
