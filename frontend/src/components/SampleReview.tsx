import React, { useEffect, useState } from 'react';
import findings from './sampleReview.json';
import './SampleReview.css';

interface Props {
  running: boolean;
  disabled: boolean;
  hasKey?: boolean;
  onRun: () => void;
}

export default function SampleReview({ running, disabled, hasKey, onRun }: Props) {
  const [open, setOpen] = useState(false);
  const [selected, setSelected] = useState(0);
  const [seconds, setSeconds] = useState(0);
  const finding = findings[selected];

  useEffect(() => {
    if (!running) return;
    const started = Date.now();
    setSeconds(0);
    const interval = window.setInterval(() => setSeconds(Math.floor((Date.now() - started) / 1000)), 1000);
    return () => window.clearInterval(interval);
  }, [running]);

  return (
    <section className="sample-review" aria-label="Review demo">
      <div className="sample-header">
        <div>
          <h2>Review a sample pull request</h2>
          <p>See how VeriPR checks an orders API against the code.</p>
        </div>
        <div className="sample-controls">
          <button type="button" className="vp-btn-emerald" aria-expanded={open}
            aria-controls="sample-detail" onClick={() => setOpen(!open)}>
            {open ? 'Close sample' : 'Explore sample'}
          </button>
          <button type="button" className="ocr-btn" disabled={running || disabled || hasKey === false}
            title="Run two reviews with your configured model" onClick={onRun}>
            {running ? 'Reviewing… ' + seconds + 's' : 'Run live demo'}
          </button>
        </div>
      </div>
      {hasKey === false && <p>Explore the recording without a key. Configure a model API key to run a live review.</p>}
      {running && <div role="status" className="sample-status">
        Running baseline and security reviews with your configured model. You can explore the recorded sample while you wait.
      </div>}
      <div id="sample-detail" hidden={!open}>
        <p className="sample-meta">Recorded review · gemini-3.5-flash-lite · Local fallback · Read only</p>
        <div className="sample-controls">
          {findings.map((item, index) => (
            <button type="button" key={item.id} className="ocr-btn" aria-pressed={selected === index}
              onClick={() => setSelected(index)}>
              {index === 0 ? 'SQL injection' : 'Path traversal'}
            </button>
          ))}
        </div>
        <article aria-live="polite">
          <h3><span className="sample-severity">{finding.severity}</span> {finding.title}</h3>
          <p>api/orders.py · Line {finding.line} · {finding.citations.map(id => '[[' + id + ']]').join(' ')}</p>
          <div className="sample-code">
            <div><strong>Observed code</strong><pre>{finding.existing_code}</pre></div>
            <div><strong>Proposed change</strong><pre>{finding.suggestion_code}</pre></div>
          </div>
          <p>Docker verification and human approval are still required to apply a patch.</p>
        </article>
      </div>
    </section>
  );
}
