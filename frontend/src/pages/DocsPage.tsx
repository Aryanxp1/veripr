import React, { useState, useEffect, useMemo, useCallback } from 'react';
import { Link, useParams, useNavigate } from 'react-router-dom';
import Navbar from '../components/Navbar';
import Footer from '../components/Footer';
import MarkdownRenderer from '../components/MarkdownRenderer';
import { SearchTrigger } from '../components/SearchTrigger';
import { useResponsive } from '../hooks/useResponsive';
import { useCommandSearch, useSearchKeyboardNav } from '../hooks/useCommandSearch';
import { DOCS, searchDocs, type DocSlug } from '../content/docs';
import { extractHeadings } from '../utils/headingId';
import docContentsIcon from '../assets/icons/doc-contents.svg';
import searchIcon from '../assets/icons/icon-search.svg';
import '../styles/docs-markdown.css';

interface SidebarGroup {
  groupLabel: string;
  items: Array<{ label: string; slug: DocSlug }>;
}

const sidebarTree: SidebarGroup[] = [
  {
    groupLabel: 'GETTING STARTED',
    items: [
      { label: 'QuickStart', slug: 'quickstart' },
      { label: 'Installation', slug: 'installation' },
      { label: 'Configuration & Providers', slug: 'configuration' },
    ],
  },
  {
    groupLabel: 'CORE ARCHITECTURE',
    items: [
      { label: 'Hybrid Architecture', slug: 'architecture' },
      { label: '4-Layer Anti-Hallucination Gate', slug: 'anti-hallucination' },
      { label: 'Future AGI TraceAI & Evals', slug: 'future-agi' },
      { label: 'TrajectDB & Counterfactuals', slug: 'trajectdb' },
      { label: 'CLI Reference', slug: 'cli-reference' },
    ],
  },
  {
    groupLabel: 'INTEGRATIONS & SAFETY',
    items: [
      { label: 'Team Review Rules', slug: 'review-rules' },
      { label: 'Web Studio & Session Viewer', slug: 'studio' },
      { label: 'GitHub PR Bridge', slug: 'github-bridge' },
      { label: 'Host Guard & HITL Safety', slug: 'security' },
    ],
  },
];

const flatDocList = sidebarTree.flatMap((g) => g.items);

const DocsPage: React.FC = () => {
  const { slug: slugParam } = useParams<{ slug?: string }>();
  const navigate = useNavigate();
  const { isMobile } = useResponsive();
  const activeSlug: DocSlug = slugParam && slugParam in DOCS ? (slugParam as DocSlug) : 'quickstart';
  const entry = DOCS[activeSlug];

  const [activeHeadingId, setActiveHeadingId] = useState('');
  const [hoveredHeadingId, setHoveredHeadingId] = useState('');
  const {
    searchOpen, setSearchOpen,
    searchQuery, setSearchQuery,
    searchSelectedIdx, setSearchSelectedIdx,
    searchInputRef,
    searchResults,
  } = useCommandSearch(searchDocs);

  const headings = useMemo(() => extractHeadings(entry.markdown), [entry.markdown]);

  useEffect(() => {
    if (!headings.length) return;
    const observer = new IntersectionObserver(
      (entries) => {
        for (const e of entries) {
          if (e.isIntersecting) setActiveHeadingId(e.target.id);
        }
      },
      { rootMargin: '-80px 0px -60% 0px', threshold: 0 },
    );
    headings.map((h) => document.getElementById(h.id)).filter(Boolean).forEach((el) => observer.observe(el!));
    return () => observer.disconnect();
  }, [headings]);

  const idx = flatDocList.findIndex((d) => d.slug === activeSlug);
  const prevDoc = idx > 0 ? flatDocList[idx - 1] : null;
  const nextDoc = idx >= 0 && idx < flatDocList.length - 1 ? flatDocList[idx + 1] : null;

  const navigateToDoc = useCallback((slug: DocSlug) => {
    navigate(`/docs/${slug}`);
    window.scrollTo(0, 0);
  }, [navigate]);

  const handleSearchSelect = useCallback((slug: DocSlug) => {
    navigateToDoc(slug);
    setSearchOpen(false);
  }, [navigateToDoc, setSearchOpen]);

  const handleSearchKeyDown = useSearchKeyboardNav(
    searchResults, searchSelectedIdx, setSearchSelectedIdx, handleSearchSelect,
  );

  const scrollToHeading = useCallback((id: string) => {
    const el = document.getElementById(id);
    if (el) {
      const top = el.getBoundingClientRect().top + window.scrollY - 90;
      window.scrollTo({ top, behavior: 'smooth' });
    }
  }, []);

  return (
    <div style={{ minHeight: '100vh', background: '#000000', paddingTop: 72 }}>
      <Navbar />
      <div style={{ display: 'flex', justifyContent: 'flex-start', alignItems: 'flex-start', maxWidth: 1440, margin: '0 auto', minHeight: 'calc(100vh - 72px)' }}>
        {!isMobile && (
          <nav style={{ position: 'sticky', top: 72, width: 268, flexShrink: 0, height: 'calc(100vh - 72px)', overflowY: 'auto', padding: '40px 12px 40px 24px' }}>
            <SearchTrigger
              placeholder="Search docs…"
              onClick={() => setSearchOpen(true)}
              style={{ width: '100%', marginBottom: 20 }}
            />
            {sidebarTree.map((group, gi) => (
              <div key={gi} style={{ display: 'flex', flexDirection: 'column', marginBottom: 16 }}>
                <div style={{ padding: '8px 12px 10px', fontSize: 12, fontWeight: 600, color: '#ffffff', letterSpacing: '0.05em' }}>
                  {group.groupLabel}
                </div>
                {group.items.map((item) => {
                  const isActive = item.slug === activeSlug;
                  return (
                    <Link
                      key={item.slug}
                      to={`/docs/${item.slug}`}
                      aria-current={isActive ? 'page' : undefined}
                      onClick={() => window.scrollTo(0, 0)}
                      style={{
                        height: 36,
                        textDecoration: 'none',
                        display: 'flex',
                        alignItems: 'center',
                        borderRadius: 6,
                        padding: '8px 12px',
                        cursor: 'pointer',
                        background: isActive ? 'rgba(43, 222, 94, 0.12)' : 'transparent',
                        color: isActive ? '#2BDE5E' : 'rgba(255,255,255,0.7)',
                        fontSize: 14,
                        fontWeight: isActive ? 500 : 400,
                      }}
                    >
                      {item.label}
                    </Link>
                  );
                })}
              </div>
            ))}
          </nav>
        )}

        <div style={{ flex: 1, minWidth: 0, padding: isMobile ? '32px 20px 80px' : '40px 48px 80px' }}>
          {isMobile && (
            <div style={{ marginBottom: 24 }}>
              <select
                value={activeSlug}
                onChange={(e) => navigateToDoc(e.target.value as DocSlug)}
                style={{ width: '100%', padding: '10px 12px', borderRadius: 8, background: '#141414', color: '#fff', border: '1px solid rgba(255,255,255,0.16)' }}
              >
                {flatDocList.map((d) => <option key={d.slug} value={d.slug}>{d.label}</option>)}
              </select>
            </div>
          )}

          <h1 style={{ fontSize: 28, fontWeight: 700, color: '#FFFFFF', margin: '0 0 28px 0', lineHeight: '36px' }}>
            {entry.title}
          </h1>
          <MarkdownRenderer content={entry.markdown} />

          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginTop: 56 }}>
            {prevDoc ? (
              <button
                type="button"
                onClick={() => navigateToDoc(prevDoc.slug)}
                style={{ background: 'none', border: 'none', cursor: 'pointer', display: 'flex', alignItems: 'center', gap: 6, color: 'rgba(255,255,255,0.75)', fontSize: 14 }}
              >
                <span>‹</span>
                <span>{prevDoc.label}</span>
              </button>
            ) : <span />}
            {nextDoc ? (
              <button
                type="button"
                onClick={() => navigateToDoc(nextDoc.slug)}
                style={{ background: 'none', border: 'none', cursor: 'pointer', display: 'flex', alignItems: 'center', gap: 6, color: 'rgba(255,255,255,0.75)', fontSize: 14 }}
              >
                <span>{nextDoc.label}</span>
                <span>›</span>
              </button>
            ) : <span />}
          </div>
        </div>

        {!isMobile && headings.length > 0 && (
          <div style={{ position: 'sticky', top: 72, width: 224, flexShrink: 0, height: 'calc(100vh - 72px)', overflowY: 'auto', padding: '40px 24px 40px 16px' }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 16 }}>
              <img src={docContentsIcon} alt="" style={{ width: 20, height: 20 }} />
              <span style={{ fontSize: 13, fontWeight: 500, color: 'rgba(255,255,255,0.5)', letterSpacing: '0.05em' }}>CONTENTS</span>
            </div>
            <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
              {headings.map((h, i) => {
                const isActive = h.id === activeHeadingId;
                const isHovered = h.id === hoveredHeadingId;
                return (
                  <button
                    key={i}
                    type="button"
                    onClick={() => scrollToHeading(h.id)}
                    onMouseEnter={() => setHoveredHeadingId(h.id)}
                    onMouseLeave={() => setHoveredHeadingId('')}
                    style={{
                      background: 'none',
                      border: 'none',
                      cursor: 'pointer',
                      textAlign: 'left',
                      fontSize: 13,
                      fontWeight: isActive ? 500 : 400,
                      color: isActive ? '#2BDE5E' : isHovered ? 'rgba(255,255,255,0.88)' : 'rgba(255,255,255,0.5)',
                      lineHeight: '20px',
                      padding: 0,
                      paddingLeft: h.level === 3 ? 14 : 0,
                    }}
                  >
                    {h.text}
                  </button>
                );
              })}
            </div>
          </div>
        )}
      </div>
      <Footer />

      {searchOpen && (
        <div
          style={{ position: 'fixed', inset: 0, background: 'rgba(0,0,0,0.65)', zIndex: 9999, display: 'flex', justifyContent: 'center', alignItems: 'flex-start', paddingTop: 120 }}
          onClick={() => setSearchOpen(false)}
        >
          <div
            style={{ width: 560, maxWidth: '90vw', background: '#141414', border: '1px solid rgba(255,255,255,0.14)', borderRadius: 12, overflow: 'hidden' }}
            onClick={(e) => e.stopPropagation()}
          >
            <div style={{ display: 'flex', alignItems: 'center', padding: '12px 16px' }}>
              <img src={searchIcon} alt="" style={{ width: 16, height: 16, opacity: 0.6 }} />
              <input
                ref={searchInputRef}
                type="text"
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
                onKeyDown={handleSearchKeyDown}
                placeholder="Search documentation…"
                style={{ flex: 1, marginLeft: 12, background: 'transparent', border: 'none', outline: 'none', color: '#fff', fontSize: 14 }}
              />
            </div>
            <div style={{ maxHeight: 380, overflowY: 'auto' }}>
              {searchQuery && searchResults.length === 0 && (
                <div style={{ padding: '24px 16px', textAlign: 'center', color: 'rgba(255,255,255,0.45)', fontSize: 14 }}>No results found</div>
              )}
              {searchResults.map((result, i) => (
                <button
                  key={result.slug}
                  type="button"
                  onClick={() => handleSearchSelect(result.slug)}
                  style={{ display: 'block', width: '100%', padding: '10px 16px', background: i === searchSelectedIdx ? 'rgba(255,255,255,0.08)' : 'transparent', border: 'none', textAlign: 'left', cursor: 'pointer' }}
                >
                  <div style={{ color: '#fff', fontSize: 14, fontWeight: 500, marginBottom: 3 }}>{result.title}</div>
                  <div style={{ color: 'rgba(255,255,255,0.45)', fontSize: 12, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>{result.snippet}</div>
                </button>
              ))}
            </div>
          </div>
        </div>
      )}
    </div>
  );
};

export default DocsPage;
