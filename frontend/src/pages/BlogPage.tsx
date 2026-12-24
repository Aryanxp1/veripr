import React, { useState, useMemo, useCallback } from 'react';
import { Link, useParams, useNavigate } from 'react-router-dom';
import Navbar from '../components/Navbar';
import Footer from '../components/Footer';
import MarkdownRenderer from '../components/MarkdownRenderer';
import { SearchTrigger } from '../components/SearchTrigger';
import { useResponsive } from '../hooks/useResponsive';
import { useCommandSearch, useSearchKeyboardNav } from '../hooks/useCommandSearch';
import { BLOG_POSTS, getAllTags, searchBlog, type BlogSlug } from '../content/blog';
import { extractHeadings } from '../utils/headingId';
import docContentsIcon from '../assets/icons/doc-contents.svg';
import searchIcon from '../assets/icons/icon-search.svg';
import '../styles/docs-markdown.css';

const BlogPage: React.FC = () => {
  const { slug: slugParam } = useParams<{ slug?: string }>();
  const navigate = useNavigate();
  const { isMobile } = useResponsive();
  const [activeTag, setActiveTag] = useState<string | null>(null);
  const {
    searchOpen, setSearchOpen,
    searchQuery, setSearchQuery,
    searchSelectedIdx, setSearchSelectedIdx,
    searchInputRef,
    searchResults,
  } = useCommandSearch(searchBlog);

  const post = useMemo(() => BLOG_POSTS.find((p) => p.slug === slugParam) ?? null, [slugParam]);
  const tags = useMemo(() => getAllTags(), []);
  const filteredPosts = useMemo(
    () => (activeTag ? BLOG_POSTS.filter((p) => p.tags.includes(activeTag)) : BLOG_POSTS),
    [activeTag],
  );
  const headings = useMemo(() => (post ? extractHeadings(post.content) : []), [post]);

  const handleSearchSelect = useCallback((slug: BlogSlug) => {
    navigate(`/blog/${slug}`);
    setSearchOpen(false);
    window.scrollTo(0, 0);
  }, [navigate, setSearchOpen]);

  const handleSearchKeyDown = useSearchKeyboardNav(
    searchResults, searchSelectedIdx, setSearchSelectedIdx, handleSearchSelect,
  );

  if (post) {
    return (
      <div style={{ minHeight: '100vh', background: '#000000', paddingTop: 72, display: 'flex', flexDirection: 'column' }}>
        <Navbar />
        <div style={{ display: 'flex', justifyContent: 'center', maxWidth: 1440, margin: '0 auto', flex: 1, width: '100%' }}>
          <div style={{ flex: 1, minWidth: 0, padding: isMobile ? '32px 20px 80px' : '40px 48px 80px', maxWidth: isMobile ? undefined : '68%' }}>
            <button
              type="button"
              onClick={() => navigate('/blog')}
              style={{ background: 'none', border: 'none', cursor: 'pointer', padding: 0, marginBottom: 24, fontSize: 14, color: 'rgba(255,255,255,0.55)' }}
            >
              ← Back to Blog
            </button>
            <h1 style={{ fontSize: 28, fontWeight: 700, color: '#fff', margin: '0 0 16px 0', lineHeight: '36px' }}>
              {post.title}
            </h1>
            <div className="blog-detail-meta">
              <span>{post.date}</span>
              <span className="blog-detail-meta-separator" />
              <span>{post.author}</span>
              <span className="blog-detail-meta-separator" />
              <div className="blog-detail-tags">
                {post.tags.map((tag) => <span key={tag} className="blog-detail-tag">{tag}</span>)}
              </div>
            </div>
            <MarkdownRenderer content={post.content} />
          </div>

          {!isMobile && headings.length > 0 && (
            <div style={{ position: 'sticky', top: 72, width: 220, flexShrink: 0, height: 'calc(100vh - 72px)', overflowY: 'auto', padding: '40px 24px 40px 16px' }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 16 }}>
                <img src={docContentsIcon} alt="" style={{ width: 20, height: 20 }} />
                <span style={{ fontSize: 13, fontWeight: 500, color: 'rgba(255,255,255,0.5)' }}>CONTENTS</span>
              </div>
              <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                {headings.map((h, i) => (
                  <button
                    key={i}
                    type="button"
                    onClick={() => document.getElementById(h.id)?.scrollIntoView({ behavior: 'smooth' })}
                    style={{ background: 'none', border: 'none', cursor: 'pointer', textAlign: 'left', fontSize: 13, color: 'rgba(255,255,255,0.55)', padding: 0 }}
                  >
                    {h.text}
                  </button>
                ))}
              </div>
            </div>
          )}
        </div>
        <Footer />
      </div>
    );
  }

  return (
    <div style={{ minHeight: '100vh', background: '#000000', paddingTop: 72, display: 'flex', flexDirection: 'column' }}>
      <Navbar />
      <div style={{ maxWidth: 960, width: '100%', margin: '0 auto', padding: isMobile ? '36px 20px 80px' : '48px 32px 80px', flex: 1 }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 16, marginBottom: 28 }}>
          <h1 style={{ fontSize: 32, fontWeight: 600, color: '#fff', margin: 0 }}>Engineering Blog</h1>
          <SearchTrigger placeholder="Search posts…" onClick={() => setSearchOpen(true)} style={{ width: isMobile ? '100%' : 240 }} />
        </div>

        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, marginBottom: 28 }}>
          <button
            type="button"
            aria-pressed={activeTag === null}
            className={`blog-tag ${activeTag === null ? 'blog-tag--active' : ''}`}
            onClick={() => setActiveTag(null)}
          >
            All
          </button>
          {tags.map((tag) => (
            <button
              key={tag}
              type="button"
              aria-pressed={activeTag === tag}
              className={`blog-tag ${activeTag === tag ? 'blog-tag--active' : ''}`}
              onClick={() => setActiveTag(tag)}
            >
              {tag}
            </button>
          ))}
        </div>

        <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
          {filteredPosts.map((p) => (
            <Link key={p.slug} className="blog-card" to={`/blog/${p.slug}`} style={{ textDecoration: 'none' }}>
              <div className="blog-card-header">
                <h2 className="blog-card-title">{p.title}</h2>
                <span className="blog-card-date">{p.date}</span>
              </div>
              <p className="blog-card-summary">{p.summary}</p>
              <div className="blog-card-footer">
                <div className="blog-card-tags">
                  {p.tags.map((t) => <span key={t} className="blog-tag">{t}</span>)}
                </div>
                <span className="blog-card-author">{p.author}</span>
              </div>
            </Link>
          ))}
        </div>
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
                placeholder="Search posts…"
                style={{ flex: 1, marginLeft: 12, background: 'transparent', border: 'none', outline: 'none', color: '#fff', fontSize: 14 }}
              />
            </div>
            <div style={{ maxHeight: 360, overflowY: 'auto' }}>
              {searchResults.map((result, i) => (
                <button
                  key={result.slug}
                  type="button"
                  onClick={() => handleSearchSelect(result.slug)}
                  style={{ display: 'block', width: '100%', padding: '10px 16px', background: i === searchSelectedIdx ? 'rgba(255,255,255,0.08)' : 'transparent', border: 'none', textAlign: 'left', cursor: 'pointer' }}
                >
                  <div style={{ color: '#fff', fontSize: 14, fontWeight: 500, marginBottom: 3 }}>{result.title}</div>
                  <div style={{ color: 'rgba(255,255,255,0.45)', fontSize: 12 }}>{result.snippet}</div>
                </button>
              ))}
            </div>
          </div>
        </div>
      )}
    </div>
  );
};

export default BlogPage;
