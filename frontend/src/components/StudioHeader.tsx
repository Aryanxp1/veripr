import React, { useRef } from 'react';
import { Link } from 'react-router-dom';
import { BrandMarkSvg } from './BrandLogo';
import { StudioIcon } from './StudioIcon';
import { studioHref } from '../lib/api';

export default function StudioHeader({ observatory = false, standalone = false }: {
  observatory?: boolean;
  standalone?: boolean;
}) {
  const menu = useRef<HTMLDetailsElement>(null);
  const closeMenu = () => { if (menu.current) menu.current.open = false; };
  return (
    <header className={`studio-header ${observatory ? 'studio-header-observatory' : ''}`}>
      <div className="studio-header-inner">
        <details ref={menu} className="studio-header-menu" onKeyDown={e => { if (e.key === 'Escape') closeMenu(); }}>
          <summary aria-label="Open navigation menu"><StudioIcon name="menu" size={20} /></summary>
          <nav aria-label="Site navigation">
            {standalone ? (
              <>
                <a href={studioHref('/')} onClick={closeMenu}>VeriPR home</a>
                <a href={studioHref('/studio')} onClick={closeMenu}>Studio</a>
                <a href={studioHref('/docs')} onClick={closeMenu}>Documentation</a>
              </>
            ) : (
              <>
                <Link to="/" onClick={closeMenu}>VeriPR home</Link>
                <Link to="/studio" onClick={closeMenu}>Studio</Link>
                <Link to="/features" onClick={closeMenu}>Features</Link>
                <Link to="/benchmark" onClick={closeMenu}>Benchmark</Link>
                <Link to="/docs" onClick={closeMenu}>Documentation</Link>
                <Link to="/blog" onClick={closeMenu}>Blog</Link>
                <Link to="/observatory" onClick={closeMenu}>Observatory</Link>
              </>
            )}
          </nav>
        </details>
        {standalone
          ? <a className="studio-header-brand" href={studioHref('/')} aria-label="VeriPR home"><BrandMarkSvg variant="magenta" size={30} /> <span>VeriPR</span></a>
          : <Link className="studio-header-brand" to="/" aria-label="VeriPR home"><BrandMarkSvg variant={observatory ? 'magenta' : 'emerald'} size={30} /> <span>VeriPR</span></Link>}
        <span className="studio-header-divider" aria-hidden="true">/</span>
        {observatory
          ? (standalone
            ? <a className="studio-header-context" href="/observatory">TrajectDB</a>
            : <Link className="studio-header-context" to="/observatory">TrajectDB</Link>)
          : <Link className="studio-header-context" to="/studio">Studio</Link>}
        <nav className="studio-header-links" aria-label="Product links">
          {standalone ? (
            <>
              <a href={studioHref('/studio')}>VeriPR Studio</a>
              <a href={studioHref('/docs')}>Docs</a>
            </>
          ) : (
            <>
              <Link to="/docs">Docs</Link>
              <Link to="/benchmark">Benchmark</Link>
              {observatory ? <Link to="/studio">VeriPR Studio</Link> : <Link to="/observatory">Observatory</Link>}
            </>
          )}
        </nav>
      </div>
    </header>
  );
}
