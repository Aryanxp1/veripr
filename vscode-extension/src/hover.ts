import * as path from 'path';
import * as vscode from 'vscode';
import { escapeHoverMarkdown, findingLineRange, humanCheckLabel, isFindingApplyEligible, resolveSafeFindingPath } from './client';
import type { ReviewRun } from './types';

function cmdLink(command: string, arg: unknown): string {
  return `command:${command}?${encodeURIComponent(JSON.stringify([arg]))}`;
}

export class VeriPRHoverProvider implements vscode.HoverProvider {
  private run: ReviewRun | null = null;

  setRun(run: ReviewRun | null): void {
    this.run = run;
  }

  provideHover(document: vscode.TextDocument, position: vscode.Position): vscode.Hover | null {
    if (!this.run) return null;
    const docNorm = path.resolve(document.uri.fsPath).toLowerCase();
    const matches = this.run.findings.filter((f) => {
      if (f.status !== 'verified') return false;
      const safePath = resolveSafeFindingPath(this.run!.repo_path, f);
      if (!safePath || safePath.toLowerCase() !== docNorm) return false;
      const { start, end } = findingLineRange(f);
      return position.line >= start && position.line <= end;
    });
    if (matches.length === 0) return null;

    const md = new vscode.MarkdownString(undefined, true);
    md.isTrusted = {
      enabledCommands: [
        'veripr.inspectFinding',
        'veripr.approveFinding',
        'veripr.verifyFindingDocker',
        'veripr.applyVerifiedFix',
      ],
    };
    for (const f of matches) {
      const cites = (f.citations || []).map((c) => `\`[[${escapeHoverMarkdown(c)}]]\``).join(' ') || '—';
      md.appendMarkdown(
        `**VeriPR [${escapeHoverMarkdown(f.severity.toUpperCase())}]** · ${escapeHoverMarkdown(f.title)}\n\n`,
      );
      md.appendMarkdown(`\`${escapeHoverMarkdown(humanCheckLabel(f))}\` · Evidence: ${cites}\n\n`);
      md.appendMarkdown(`${escapeHoverMarkdown(f.content)}\n\n`);
      if (f.existing_code || f.suggestion_code) {
        const diffLines: string[] = [];
        if (f.existing_code) diffLines.push(...f.existing_code.split('\n').map((l) => `- ${l}`));
        if (f.suggestion_code) diffLines.push(...f.suggestion_code.split('\n').map((l) => `+ ${l}`));
        md.appendCodeblock(diffLines.join('\n'), 'diff');
      }
      const actions = [
        `[Inspect](${cmdLink('veripr.inspectFinding', f)})`,
        `[Approve](${cmdLink('veripr.approveFinding', f)})`,
      ];
      if (f.patch_diff) {
        actions.push(`[Verify in Docker](${cmdLink('veripr.verifyFindingDocker', f)})`);
        if (isFindingApplyEligible(f)) {
          actions.push(`[Apply in Studio](${cmdLink('veripr.applyVerifiedFix', f)})`);
        }
      }
      md.appendMarkdown(actions.join(' · ') + '\n\n---\n\n');
    }
    return new vscode.Hover(md);
  }
}
