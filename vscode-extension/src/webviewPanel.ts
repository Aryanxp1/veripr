import * as crypto from 'crypto';
import * as vscode from 'vscode';
import { humanCheckLabel, isFindingApplyEligible } from './client';
import type { FindingItem, ReviewRun } from './types';

function esc(value: string): string {
  return (value || '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

export interface InspectorCallbacks {
  onApprove: (finding: FindingItem) => void;
  onReject: (finding: FindingItem) => void;
  onVerifyDocker: (finding: FindingItem) => void;
  onApplyPatch: (finding: FindingItem) => void;
  onJumpToFile: (finding: FindingItem) => void;
}

export class VeriPRInspectorPanel {
  private static current: VeriPRInspectorPanel | undefined;
  private finding: FindingItem;
  private run: ReviewRun;

  private constructor(
    private readonly panel: vscode.WebviewPanel,
    run: ReviewRun,
    finding: FindingItem,
    private readonly callbacks: InspectorCallbacks,
  ) {
    this.run = run;
    this.finding = finding;
    this.panel.onDidDispose(() => {
      if (VeriPRInspectorPanel.current === this) VeriPRInspectorPanel.current = undefined;
    });
    this.panel.webview.onDidReceiveMessage((msg: { type?: string }) => {
      if (msg.type === 'approve') this.callbacks.onApprove(this.finding);
      else if (msg.type === 'reject') this.callbacks.onReject(this.finding);
      else if (msg.type === 'verifyDocker') this.callbacks.onVerifyDocker(this.finding);
      else if (msg.type === 'applyPatch') this.callbacks.onApplyPatch(this.finding);
      else if (msg.type === 'jump') this.callbacks.onJumpToFile(this.finding);
    });
    this.render();
  }

  static show(run: ReviewRun, finding: FindingItem, callbacks: InspectorCallbacks): void {
    const column = vscode.ViewColumn.Beside;
    if (VeriPRInspectorPanel.current) {
      VeriPRInspectorPanel.current.run = run;
      VeriPRInspectorPanel.current.finding = finding;
      VeriPRInspectorPanel.current.panel.reveal(column, true);
      VeriPRInspectorPanel.current.render();
      return;
    }
    const panel = vscode.window.createWebviewPanel(
      'veriprInspector',
      `VeriPR: ${finding.title.slice(0, 32)}`,
      column,
      { enableScripts: true, retainContextWhenHidden: true },
    );
    VeriPRInspectorPanel.current = new VeriPRInspectorPanel(panel, run, finding, callbacks);
  }

  static syncIfOpen(run: ReviewRun | null): void {
    const inst = VeriPRInspectorPanel.current;
    if (!inst) return;
    const updated = run?.findings.find((f) => f.id === inst.finding.id);
    // Finding IDs repeat across reviews. Never reuse a panel across runs.
    if (!run || run.run_id !== inst.run.run_id || !updated) {
      inst.panel.dispose();
      return;
    }
    inst.run = run;
    inst.finding = updated;
    inst.render();
  }

  private render(): void {
    const f = this.finding;
    this.panel.title = 'VeriPR: ' + f.title.slice(0, 32);
    const nonce = crypto.randomBytes(16).toString('hex');
    const isVerified = f.status === 'verified';
    const check = humanCheckLabel(f);
    const checkTone = check === 'check: turing' ? 'ok' : check === 'check: unverified' ? 'err' : 'warn';
    const startLine = f.anchor?.start_line || 0;
    const endLine = f.anchor?.end_line || startLine;
    const locPath = f.anchor?.resolved_path || f.path;
    const loc = startLine ? `${locPath}:L${startLine}${endLine > startLine ? `-L${endLine}` : ''}` : locPath;
    const sb = f.sandbox_verification;
    const sbStatus = sb?.verification_status || (sb?.ok ? 'verified' : 'unverified');
    const canApply = isFindingApplyEligible(f);
    const faith = Number(f.eval_verdict?.faithfulness_score ?? 0).toFixed(2);
    const ground = Number(f.eval_verdict?.groundedness_score ?? 0).toFixed(2);

    const oldLines = f.existing_code ? f.existing_code.split('\n') : [];
    const newLines = f.suggestion_code ? f.suggestion_code.split('\n') : [];
    const diffHtml =
      oldLines.length || newLines.length
        ? `<div class="card">
            <div class="card-head">
              <span>${newLines.length ? 'Verbatim Quote vs Proposed Patch' : 'Verbatim Quoted Code'}</span>
              <span class="cites">${(f.citations || []).map((c) => `<code>[[${esc(c)}]]</code>`).join(' ')}</span>
            </div>
            <div class="diff-body">
              ${oldLines.map((ln) => `<div class="line del">- ${esc(ln)}</div>`).join('')}
              ${newLines.map((ln) => `<div class="line add">+ ${esc(ln)}</div>`).join('')}
            </div>
          </div>`
        : '';

    const sbHtml =
      sb && (sb.ran || sb.verification_status === 'unverified')
        ? `<div class="alert ${sbStatus === 'verified' ? 'ok' : sbStatus === 'failed' ? 'err' : 'warn'}">
            <strong>Docker Sandbox (${esc(sbStatus)}):</strong> ${esc(sb.summary || '')}
            ${sb.output ? `<pre>${esc(sb.output.slice(0, 1200))}</pre>` : ''}
          </div>`
        : '';

    const quarantinedHtml = !isVerified
      ? `<div class="alert err"><strong>Blocked (${esc(f.status)}):</strong> ${esc(f.filter_reason || 'Failed verification gate')}</div>`
      : '';

    this.panel.title = `VeriPR: ${f.title.slice(0, 32)}`;
    this.panel.webview.html = `<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'nonce-${nonce}'; script-src 'nonce-${nonce}';" />
<style nonce="${nonce}">
  * { box-sizing: border-box; }
  body { margin: 0; padding: 20px; background: #000000; color: #f0f6fc; font-family: -apple-system, BlinkMacSystemFont, 'Inter', sans-serif; display: flex; flex-direction: column; gap: 16px; min-height: 100vh; }
  .head { display: flex; justify-content: space-between; align-items: flex-start; gap: 10px; flex-wrap: wrap; }
  .title-row { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
  h1 { margin: 0; font-size: 18px; font-weight: 600; letter-spacing: -0.02em; }
  .sev { padding: 2px 8px; border-radius: 4px; font-size: 11px; font-weight: 700; text-transform: uppercase; background: #d29922; color: #0d1117; }
  .sev.critical { background: #f85149; color: #0d1117; }
  .sev.low { background: #58a6ff; color: #051b36; }
  .pill { padding: 3px 9px; border-radius: 4px; font-family: ui-monospace, Menlo, monospace; font-size: 11.5px; border: 1px solid #21262d; }
  .pill.ok { background: #0a2615; color: #6bff83; border-color: rgba(43,222,94,.35); }
  .pill.warn { background: #271f0d; color: #f2cc60; border-color: rgba(210,153,34,.35); }
  .pill.err { background: #2d1215; color: #ffa198; border-color: rgba(248,81,73,.35); }
  .meta { font-family: ui-monospace, Menlo, monospace; font-size: 12px; color: #8b949e; display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
  .meta a { color: #58a6ff; cursor: pointer; text-decoration: none; }
  .meta a:hover { text-decoration: underline; }
  p.prose { margin: 0; font-size: 13.5px; line-height: 1.55; color: #e6edf3; }
  .card { background: #11161d; border: 1px solid #21262d; border-radius: 8px; overflow: hidden; }
  .card-head { padding: 8px 12px; background: #161b22; border-bottom: 1px solid #21262d; display: flex; justify-content: space-between; align-items: center; font-family: ui-monospace, Menlo, monospace; font-size: 11.5px; color: #8b949e; flex-wrap: wrap; gap: 6px; }
  .cites code { color: #6bff83; background: #0a2615; padding: 1px 6px; border-radius: 3px; }
  .diff-body { padding: 12px; font-family: ui-monospace, Menlo, monospace; font-size: 12px; display: flex; flex-direction: column; gap: 4px; overflow-x: auto; }
  .line { padding: 5px 8px; border-radius: 4px; white-space: pre; }
  .line.del { background: #2d1215; color: #ffa198; }
  .line.add { background: #0a2615; color: #6bff83; }
  .alert { padding: 10px 12px; border-radius: 6px; font-size: 12.5px; border: 1px solid #21262d; background: #0d1117; color: #c9d1d9; }
  .alert.ok { border-color: rgba(43,222,94,.4); background: #0a2615; color: #6bff83; }
  .alert.warn { border-color: rgba(210,153,34,.4); background: #271f0d; color: #f2cc60; }
  .alert.err { border-color: rgba(248,81,73,.4); background: #2d1215; color: #ffa198; }
  .alert pre { margin: 8px 0 0; padding: 8px; background: #07090b; border-radius: 4px; overflow-x: auto; font-size: 11.5px; color: #c9d1d9; }
  .scores { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 8px; }
  .score-box { background: #0d1117; border: 1px solid #21262d; border-radius: 6px; padding: 8px 10px; }
  .score-lbl { font-size: 10.5px; color: #8b949e; text-transform: uppercase; letter-spacing: 0.04em; }
  .score-val { font-family: ui-monospace, Menlo, monospace; font-size: 14px; font-weight: 600; margin-top: 2px; color: #f0f6fc; }
  .dock { margin-top: auto; padding: 12px 14px; background: #11161d; border: 1px solid #21262d; border-radius: 8px; display: flex; justify-content: space-between; align-items: center; gap: 10px; flex-wrap: wrap; }
  .dock-left { display: flex; gap: 8px; flex-wrap: wrap; }
  button { height: 32px; padding: 0 12px; border-radius: 6px; font-size: 12.5px; font-weight: 600; cursor: pointer; border: 1px solid #21262d; background: #161b22; color: #f0f6fc; }
  button:hover:not(:disabled) { border-color: #30363d; background: #1c222b; }
  button.primary { background: #2bde5e; color: #052e16; border-color: #2bde5e; }
  button.danger { color: #ffa198; border-color: rgba(248,81,73,.35); }
  button:disabled { opacity: 0.55; cursor: not-allowed; }
</style>
</head>
<body>
  <div class="head">
    <div class="title-row">
      <span class="sev ${esc(f.severity)}">${esc(f.severity)}</span>
      <h1>${esc(f.title)}</h1>
    </div>
    <span class="pill ${checkTone}">${esc(check)}</span>
  </div>
  <div class="meta">
    <a id="jump-btn">${esc(loc)}</a>
    <span>·</span>
    <span>${esc(f.category)}</span>
    <span>·</span>
    <span>rule: ${esc(f.rule_matched || 'default.md')}</span>
    <span>·</span>
    <span>decision: ${esc(f.human_decision)}</span>
    <span>·</span>
    <span>run: ${esc(this.run.run_id.slice(0, 12))}</span>
  </div>
  <p class="prose">${esc(f.content)}</p>
  ${quarantinedHtml}
  ${diffHtml}
  <div class="scores">
    <div class="score-box"><div class="score-lbl">Faithfulness</div><div class="score-val">${faith}</div></div>
    <div class="score-box"><div class="score-lbl">Groundedness</div><div class="score-val">${ground}</div></div>
    <div class="score-box"><div class="score-lbl">Docker Gate</div><div class="score-val">${esc(sbStatus)}</div></div>
  </div>
  ${sbHtml}
  ${
    isVerified
      ? `<div class="dock">
          <div class="dock-left">
            <button id="approve-btn" class="${f.human_decision === 'approved' ? '' : 'primary'}">${f.human_decision === 'approved' ? '✓ Approved' : 'Approve'}</button>
            ${f.patch_diff ? `<button id="verify-btn">${sbStatus === 'verified' ? '✓ Docker Verified' : 'Verify in Docker'}</button>` : ''}
            <button id="reject-btn" class="danger">Dismiss</button>
          </div>
          ${
            f.patch_diff
              ? `<button id="apply-btn" class="${canApply ? 'primary' : ''}" ${canApply ? '' : 'disabled'}>${f.human_decision === 'applied' ? 'Patch Applied' : canApply ? 'Apply in Studio' : '🔒 Apply Locked'}</button>`
              : ''
          }
        </div>`
      : ''
  }
  <script nonce="${nonce}">
    const vscode = acquireVsCodeApi();
    const bind = (id, type) => {
      const el = document.getElementById(id);
      if (el) el.addEventListener('click', () => vscode.postMessage({ type }));
    };
    bind('jump-btn', 'jump');
    bind('approve-btn', 'approve');
    bind('verify-btn', 'verifyDocker');
    bind('reject-btn', 'reject');
    bind('apply-btn', 'applyPatch');
  </script>
</body>
</html>`;
  }
}
