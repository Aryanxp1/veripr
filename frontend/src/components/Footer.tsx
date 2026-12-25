import React from 'react';
import { Link } from 'react-router-dom';
import BrandLogo from './BrandLogo';
import githubIcon from '../assets/icons/icon-github.svg';
import { useResponsive } from '../hooks/useResponsive';
import { studioHref } from '../lib/api';
import './Footer.css';

const Footer: React.FC<{ variant?: 'emerald' | 'magenta'; standalone?: boolean }> = ({
  variant = 'emerald',
  standalone = false,
}) => {
  const { isMobile } = useResponsive();
  const brand = <BrandLogo variant={variant} size={22} />;
  return (
    <footer
      style={{
        width: '100%',
        borderTop: '1px solid rgba(255,255,255,0.12)',
        padding: isMobile ? '28px 20px' : '42px 32px',
        boxSizing: 'border-box',
      }}
    >
      <div
        style={{
          width: '100%',
          maxWidth: 1200,
          margin: '0 auto',
          display: 'flex',
          flexDirection: isMobile ? 'column' : 'row',
          flexWrap: 'wrap',
          justifyContent: 'space-between',
          alignItems: isMobile ? 'flex-start' : 'center',
          gap: isMobile ? 16 : 20,
        }}
      >
        {standalone ? (
          <a href={studioHref('/')} style={{ display: 'inline-flex', alignItems: 'center', textDecoration: 'none' }}>
            {brand}
          </a>
        ) : (
          <Link to="/" style={{ display: 'inline-flex', alignItems: 'center', textDecoration: 'none' }}>
            {brand}
          </Link>
        )}
        <span style={{ color: 'rgba(255,255,255,0.48)', fontSize: 13 }}>
          Zero-Hallucination PR Agent · Future AGI TraceAI &amp; Evals · TrajectDB
        </span>
        <div className="footer-actions">
          {standalone ? (
            <>
              <a className="footer-action" href={studioHref('/studio')}>Studio</a>
              <a className="footer-action" href={studioHref('/observatory')}>TrajectDB</a>
              <a className="footer-action" href={studioHref('/docs/quickstart')}>Docs</a>
            </>
          ) : (
            <>
              <Link className="footer-action" to="/studio">Studio</Link>
              <Link className="footer-action" to="/observatory">TrajectDB</Link>
              <Link className="footer-action" to="/docs/quickstart">Docs</Link>
            </>
          )}
          <a
            className="footer-action"
            href="https://github.com/Aryanxp1/veripr"
            target="_blank"
            rel="noopener noreferrer"
          >
            <img src={githubIcon} alt="" style={{ width: 14, height: 14 }} />
            GitHub
          </a>
        </div>
      </div>
    </footer>
  );
};

export default Footer;
