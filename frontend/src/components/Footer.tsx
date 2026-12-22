import React from 'react';
import { Link } from 'react-router-dom';
import githubIcon from '../assets/icons/icon-github.svg';
import { useResponsive } from '../hooks/useResponsive';
import './Footer.css';

const Footer: React.FC = () => {
  const { isMobile } = useResponsive();
  return (
    <footer
      style={{
        width: '100%',
        borderTop: '1px solid rgba(255,255,255,0.12)',
        padding: isMobile ? '32px 16px' : '56px 32px',
        display: 'flex',
        justifyContent: 'center',
      }}
    >
      <div
        style={{
          width: '100%',
          display: 'flex',
          flexDirection: isMobile ? 'column' : 'row',
          flexWrap: 'wrap',
          justifyContent: 'space-between',
          alignItems: isMobile ? 'flex-start' : 'center',
          gap: isMobile ? 16 : 24,
          maxWidth: 1440,
          margin: '0 auto',
        }}
      >
        <a
          href="https://github.com/Aryanxp1/veripr"
          target="_blank"
          rel="noopener noreferrer"
          style={{ display: 'flex', alignItems: 'center', gap: 8, textDecoration: 'none' }}
        >
          <img src={githubIcon} alt="" style={{ width: 18, height: 18 }} />
          <span style={{ color: 'rgba(255,255,255,0.7)', fontSize: 14, fontWeight: 500 }}>VeriPR</span>
        </a>
        <span style={{ color: 'rgba(255,255,255,0.42)', fontSize: 13 }}>
          Zero-Hallucination PR Agent · Built with Future AGI TraceAI &amp; Evals
        </span>
        <div className="footer-actions">
          <Link className="footer-action" to="/studio">Open Live Studio</Link>
          <Link className="footer-action" to="/docs/quickstart">Documentation</Link>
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
