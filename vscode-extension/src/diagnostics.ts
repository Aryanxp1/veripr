import * as vscode from 'vscode';
import { findingLineRange, formatDiagnosticMessage, resolveSafeFindingPath } from './client';
import type { FindingItem, ReviewRun } from './types';

function toSeverity(sev: string): vscode.DiagnosticSeverity {
  const s = (sev || '').toLowerCase();
  if (s === 'critical' || s === 'high') {
    return vscode.DiagnosticSeverity.Error;
  }
  if (s === 'medium') {
    return vscode.DiagnosticSeverity.Warning;
  }
  return vscode.DiagnosticSeverity.Information;
}

export function resolveFindingUri(repoPath: string, finding: FindingItem): vscode.Uri | null {
  const safePath = resolveSafeFindingPath(repoPath, finding);
  return safePath ? vscode.Uri.file(safePath) : null;
}

export function applyRunDiagnostics(
  collection: vscode.DiagnosticCollection,
  run: ReviewRun | null,
): void {
  collection.clear();
  if (!run) {
    return;
  }
  const byUri = new Map<string, { uri: vscode.Uri; items: vscode.Diagnostic[] }>();
  for (const f of run.findings) {
    if (f.status !== 'verified' || f.human_decision === 'rejected') {
      continue;
    }
    const uri = resolveFindingUri(run.repo_path, f);
    if (!uri) {
      continue;
    }
    const { start, end } = findingLineRange(f);
    const range = new vscode.Range(start, 0, end, 240);
    const diag = new vscode.Diagnostic(range, formatDiagnosticMessage(f), toSeverity(f.severity));
    diag.source = 'VeriPR';
    diag.code = f.citations && f.citations[0] ? `[[${f.citations[0]}]]` : f.id;
    const key = uri.toString();
    if (!byUri.has(key)) {
      byUri.set(key, { uri, items: [] });
    }
    byUri.get(key)!.items.push(diag);
  }
  for (const entry of byUri.values()) {
    collection.set(entry.uri, entry.items);
  }
}
