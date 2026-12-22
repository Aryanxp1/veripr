import React, { useMemo, useEffect, useRef } from 'react';
import { Marked, Renderer } from 'marked';
import DOMPurify from 'dompurify';
import { useCopyToast } from '../hooks/useCopyToast';
import CopyToast from './CopyToast';
import copyIcon from '../assets/icons/icon-copy.svg';
import { extractHeadingInfo, generateHeadingId, parseExplicitHeadingId } from '../utils/headingId';

interface MarkdownRendererProps {
  content: string;
}

const MarkdownRenderer: React.FC<MarkdownRendererProps> = ({ content }) => {
  const containerRef = useRef<HTMLDivElement>(null);
  const { toast, handleCopy } = useCopyToast();

  const html = useMemo(() => {
    const renderer = new Renderer();
    const headingIds = extractHeadingInfo(content).map(({ id }) => id);
    let headingIndex = 0;

    renderer.heading = function ({ text, depth }: { text: string; depth: number }) {
      const { text: headingText, id: explicitId } = parseExplicitHeadingId(text);
      const id = headingIds[headingIndex++] ?? (explicitId ?? generateHeadingId(headingText));
      const safeId = id.replace(/"/g, '&quot;');
      return `<h${depth} id="${safeId}">${headingText}</h${depth}>\n`;
    };

    renderer.code = function ({ text, lang, escaped }: { text: string; lang?: string; escaped?: boolean }) {
      const trimmed = text.replace(/^\n+|\n+$/g, '');
      const safe = escaped
        ? trimmed
        : trimmed.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
      const langClass = lang ? ` class="language-${lang}"` : '';
      return `<pre><code${langClass}>${safe}</code></pre>\n`;
    };

    const instance = new Marked({ gfm: true, breaks: false, renderer });
    return DOMPurify.sanitize(instance.parse(content) as string);
  }, [content]);

  useEffect(() => {
    if (!containerRef.current) return;
    const preBlocks = containerRef.current.querySelectorAll('pre');
    preBlocks.forEach((pre) => {
      const codeEl = pre.querySelector('code');
      if (!codeEl || pre.querySelector('.code-copy-btn')) return;
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.setAttribute('aria-label', 'Copy code');
      btn.className = 'code-copy-btn';
      btn.innerHTML = `<img src="${copyIcon}" alt="" style="width:16px;height:16px;" />`;
      btn.addEventListener('click', () => handleCopy(codeEl.textContent || ''));
      pre.appendChild(btn);
    });
  }, [html, handleCopy]);

  return (
    <>
      <CopyToast toast={toast} />
      <div ref={containerRef} className="docs-markdown" dangerouslySetInnerHTML={{ __html: html }} />
    </>
  );
};

export default MarkdownRenderer;
