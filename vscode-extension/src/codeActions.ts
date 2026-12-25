import * as path from 'path';
import * as vscode from 'vscode';
import { findingLineRange, isFindingApplyEligible, resolveSafeFindingPath } from './client';
import type { ReviewRun } from './types';

export class VeriPRCodeActionProvider implements vscode.CodeActionProvider {
  static readonly providedCodeActionKinds = [vscode.CodeActionKind.QuickFix];
  private run: ReviewRun | null = null;

  setRun(run: ReviewRun | null): void {
    this.run = run;
  }

  provideCodeActions(
    document: vscode.TextDocument,
    range: vscode.Range | vscode.Selection,
  ): vscode.CodeAction[] {
    if (!this.run) return [];
    const docNorm = path.resolve(document.uri.fsPath).toLowerCase();
    const actions: vscode.CodeAction[] = [];

    for (const f of this.run.findings) {
      if (f.status !== 'verified') continue;
      const safePath = resolveSafeFindingPath(this.run.repo_path, f);
      if (!safePath || safePath.toLowerCase() !== docNorm) continue;
      const span = findingLineRange(f);
      if (range.end.line < span.start || range.start.line > span.end) continue;

      const inspect = new vscode.CodeAction(`VeriPR: Inspect "${f.title}"`, vscode.CodeActionKind.QuickFix);
      inspect.command = { command: 'veripr.inspectFinding', title: 'Inspect', arguments: [f] };
      actions.push(inspect);

      if (f.human_decision !== 'approved' && f.human_decision !== 'applied') {
        const approve = new vscode.CodeAction(`VeriPR: Approve "${f.title}"`, vscode.CodeActionKind.QuickFix);
        approve.command = { command: 'veripr.approveFinding', title: 'Approve', arguments: [f] };
        actions.push(approve);
      }

      if (f.patch_diff) {
        const verify = new vscode.CodeAction('VeriPR: Verify patch in offline Docker', vscode.CodeActionKind.QuickFix);
        verify.command = { command: 'veripr.verifyFindingDocker', title: 'Verify', arguments: [f] };
        actions.push(verify);

        if (isFindingApplyEligible(f)) {
          const apply = new vscode.CodeAction('VeriPR: Apply verified fix', vscode.CodeActionKind.QuickFix);
          apply.isPreferred = true;
          apply.command = { command: 'veripr.applyVerifiedFix', title: 'Apply', arguments: [f] };
          actions.push(apply);
        }
      }
    }
    return actions;
  }
}
