import * as path from 'path';
import * as vscode from 'vscode';
import { findingLineRange, humanCheckLabel, isFindingApplyEligible } from './client';
import type { FindingItem, ReviewRun } from './types';

function normalizeFsPath(p: string): string {
  return path.resolve(p).toLowerCase();
}

export class VeriPRCodeLensProvider implements vscode.CodeLensProvider {
  private readonly _onDidChangeCodeLenses = new vscode.EventEmitter<void>();
  readonly onDidChangeCodeLenses = this._onDidChangeCodeLenses.event;
  private run: ReviewRun | null = null;

  setRun(run: ReviewRun | null): void {
    this.run = run;
    this._onDidChangeCodeLenses.fire();
  }

  provideCodeLenses(document: vscode.TextDocument): vscode.CodeLens[] {
    if (!this.run) {
      return [];
    }
    const docNorm = normalizeFsPath(document.uri.fsPath);
    const lenses: vscode.CodeLens[] = [];

    for (const f of this.run.findings) {
      if (f.status !== 'verified') {
        continue;
      }
      const rel = (f.anchor?.resolved_path || f.path).replace(/^[/\\]+/, '');
      const fullNorm = normalizeFsPath(path.resolve(this.run.repo_path, rel));
      if (fullNorm !== docNorm) {
        continue;
      }
      const { start } = findingLineRange(f);
      const safeLine = Math.min(Math.max(0, start), Math.max(0, document.lineCount - 1));
      const range = new vscode.Range(safeLine, 0, safeLine, 0);
      const cite = f.citations && f.citations[0] ? ` · [[${f.citations[0]}]]` : '';

      lenses.push(
        new vscode.CodeLens(range, {
          title: `VeriPR [${f.severity.toUpperCase()} · ${humanCheckLabel(f)}${cite}]`,
          command: 'veripr.openFinding',
          arguments: [f],
        }),
      );

      lenses.push(
        new vscode.CodeLens(range, {
          title: f.human_decision === 'approved' ? '$(check) Approved' : 'Approve',
          command: 'veripr.approveFinding',
          arguments: [f],
        }),
      );

      if (f.patch_diff && f.patch_diff.trim().length > 0) {
        const sb = f.sandbox_verification;
        const verified = sb?.sandbox_mode === 'docker' && sb.ran && sb.ok && sb.verification_status === 'verified';
        lenses.push(
          new vscode.CodeLens(range, {
            title: verified ? '$(pass) Docker Verified' : 'Verify in Docker',
            command: 'veripr.verifyFindingDocker',
            arguments: [f],
          }),
        );

        const canApply = isFindingApplyEligible(f);
        lenses.push(
          new vscode.CodeLens(range, {
            title: f.human_decision === 'applied'
              ? '$(check-all) Patch Applied'
              : canApply
                ? 'Apply Fix'
                : '$(lock) Apply Locked (Approve + Docker)',
            command: 'veripr.applyVerifiedFix',
            arguments: [f],
          }),
        );
      }
    }
    return lenses;
  }
}
