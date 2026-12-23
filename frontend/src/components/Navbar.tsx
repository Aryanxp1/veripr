import React, { useEffect, useRef, useState } from 'react';
import { Link, useLocation } from 'react-router-dom';
import { useResponsive } from '../hooks/useResponsive';
import BrandLogo from './BrandLogo';
import socialIcon from '../assets/icons/icon-github.svg';
import { apiFetch } from '../lib/api';

const navTabs = [
  { path: '/features', label: 'Features' },
  { path: '/benchmark', label: 'Benchmark' },
  { path: '/docs', label: 'Docs' },
  { path: '/blog', label: 'Blog' },
  { path: '/studio', label: 'Live Studio', badge: 'live' },
  { path: '/observatory', label: 'TrajectDB', badge: 'obs' },
];

interface NavbarProps {
  variant?: 'emerald' | 'magenta';
  standaloneObservatory?: boolean;
}

const Navbar: React.FC<NavbarProps> = ({ variant = 'emerald', standaloneObservatory = false }) => {
  const { isMobile } = useResponsive();
  const location = useLocation();
  const [healthOk, setHealthOk] = useState<boolean | null>(null);
  const menuRef = useRef<HTMLDetailsElement>(null);
  const accentColor = variant === 'magenta' ? '#EC4899' : '#2BDE5E';

  useEffect(() => {
    const handler = (e: MouseEvent) => {
      if (menuRef.current && !menuRef.current.contains(e.target as Node)) menuRef.current.open = false;
    };
    document.addEventListener('mousedown', handler);
    return () => document.removeEventListener('mousedown', handler);
  }, []);

  useEffect(() => {
    let active = true;
    const endpoint = standaloneObservatory ? '/health' : '/api/health';
    apiFetch(endpoint)
      .then(r => (r.ok ? r.json() : null))
      .then(data => {
        if (active && data) setHealthOk(Boolean(data.ok || data.status === 'ok'));
      })
      .catch(() => {
        if (active) setHealthOk(false);
      });
    return () => { active = false; };
  }, [standaloneObservatory]);

  const currentPath = location.pathname;

  return (
    <nav
      style={{
        width: '100%',
        height: isMobile ? 56 : 72,
        display: 'flex',
        justifyContent: 'center',
        alignItems: 'center',
        background: 'rgba(0,0,0,0.55)',
        borderBottom: '1px solid rgba(61,61,61,0.6)',
        backdropFilter: 'blur(10px)',
        WebkitBackdropFilter: 'blur(10px)',
        position: 'fixed',
        top: 0,
        left: 0,
        zIndex: 100,
      }}
    >
      <div
        style={{
          width: '100%',
          maxWidth: 1440,
          height: isMobile ? 56 : 72,
          display: 'flex',
          justifyContent: 'space-between',
          alignItems: 'center',
          padding: isMobile ? '0 16px' : '0 32px',
        }}
      >
        <Link to="/" className="flex min-w-0 items-center" style={{ gap: 10 }}>
          <BrandLogo
            variant={variant}
            size={isMobile ? 22 : 26}
            badge={variant === 'magenta' ? 'TrajectDB' : undefined}
          />
        </Link>

        {!isMobile && !standaloneObservatory && (
          <div style={{ display: 'flex', alignItems: 'center', gap: 4 }}>
            {navTabs.map((tab) => {
              const isActive = tab.path === '/features'
                ? (currentPath === '/' || currentPath.startsWith('/features'))
                : currentPath.startsWith(tab.path);
              const dotColor = tab.badge === 'obs' ? '#EC4899' : '#2BDE5E';
              const activeLabelColor = tab.badge === 'obs' ? '#EC4899' : '#2BDE5E';
              return (
                <Link
                  key={tab.path}
                  to={tab.path}
                  aria-current={isActive ? 'page' : undefined}
                  style={{
                    padding: '8px 16px',
                    borderRadius: 8,
                    display: 'inline-flex',
                    alignItems: 'center',
                    gap: 6,
                    transition: 'background 0.2s',
                  }}
                >
                  <span
                    style={{
                      color: tab.badge && isActive ? activeLabelColor : '#FFFFFF',
                      fontSize: 14,
                      lineHeight: '20px',
                      opacity: isActive ? 1 : 0.65,
                      fontWeight: isActive ? 500 : 400,
                    }}
                  >
                    {tab.label}
                  </span>
                  {tab.badge && (
                    <span
                      style={{
                        width: 6,
                        height: 6,
                        borderRadius: '50%',
                        background: healthOk === false ? '#ef4444' : dotColor,
                      }}
                    />
                  )}
                </Link>
              );
            })}
          </div>
        )}

        {!isMobile && standaloneObservatory && (
          <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
            <a
              href="http://127.0.0.1:8787/studio"
              style={{
                padding: '8px 14px',
                borderRadius: 8,
                color: '#ffffff',
                opacity: 0.72,
                fontSize: 14,
                textDecoration: 'none',
              }}
            >
              VeriPR Studio
            </a>
            <span
              style={{
                padding: '8px 14px',
                borderRadius: 8,
                color: accentColor,
                fontSize: 14,
                fontWeight: 600,
                display: 'inline-flex',
                alignItems: 'center',
                gap: 6,
              }}
            >
              Observatory
              <span
                style={{
                  width: 6,
                  height: 6,
                  borderRadius: '50%',
                  background: healthOk === false ? '#ef4444' : accentColor,
                }}
              />
            </span>
          </div>
        )}

        <div style={{ display: 'flex', flexShrink: 0, alignItems: 'center', gap: isMobile ? 8 : 14 }}>
          {isMobile && (
            <details
              className="mobile-nav"
              ref={menuRef}
              onKeyDown={(e) => {
                if (e.key === 'Escape' && menuRef.current) {
                  menuRef.current.open = false;
                }
              }}
            >
              <summary aria-label="Menu">☰</summary>
              <div>
                {navTabs.map((tab) => (
                  <Link
                    key={tab.path}
                    to={tab.path}
                    onClick={() => { if (menuRef.current) menuRef.current.open = false; }}
                  >
                    {tab.label}
                  </Link>
                ))}
              </div>
            </details>
          )}

          <a
            href="https://github.com/Aryanxp1/veripr"
            target="_blank"
            rel="noopener noreferrer"
            style={{ display: 'flex', alignItems: 'center', opacity: 0.78 }}
            aria-label="VeriPR GitHub Repository"
          >
            <img src={socialIcon} alt="GitHub" style={{ width: 20, height: 20 }} />
          </a>

          {standaloneObservatory ? (
            <a
              href="http://127.0.0.1:8787/studio"
              style={{
                height: 32,
                display: 'flex',
                justifyContent: 'center',
                alignItems: 'center',
                gap: 6,
                padding: '4px 12px',
                background: '#ffffff',
                border: '1px solid #EBEBEB',
                borderRadius: 6,
                color: 'rgba(0,0,0,0.85)',
                fontSize: isMobile ? 12 : 14,
                fontWeight: 600,
                cursor: 'pointer',
                whiteSpace: 'nowrap',
                textDecoration: 'none',
              }}
            >
              Open VeriPR Studio
            </a>
          ) : (
            <Link
              to="/studio"
              style={{
                height: 32,
                display: 'flex',
                justifyContent: 'center',
                alignItems: 'center',
                gap: 6,
                padding: '4px 12px',
                background: '#ffffff',
                border: '1px solid #EBEBEB',
                borderRadius: 6,
                color: 'rgba(0,0,0,0.85)',
                fontSize: isMobile ? 12 : 14,
                fontWeight: 600,
                cursor: 'pointer',
                whiteSpace: 'nowrap',
              }}
            >
              Get Started
            </Link>
          )}
        </div>
      </div>
    </nav>
  );
};

export default Navbar;
