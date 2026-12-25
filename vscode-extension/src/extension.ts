import * as vscode from 'vscode';
import { isFindingApplyEligible, VeriPRClient } from './client';
import { VeriPRCodeLensProvider } from './codeLens';
import { applyRunDiagnostics, resolveFindingUri } from './diagnostics';
import { VeriPRTreeProvider } from './treeView';
import type { FindingItem, ReviewRun } from './types';

function getConfig(): { serverUrl: string; apiToken: string; defaultMode: 'auto' | 'workspace' | 'staged' } {
  const cfg = vscode.workspace.getConfiguration('veripr');
  return {
    serverUrl: cfg.get<string>('serverUrl', 'http://127.0.0.1:8787'),
    apiToken: cfg.get<string>('apiToken', ''),
    defaultMode: cfg.get<'auto' | 'workspace' | 'staged'>('defaultMode', 'auto'),
  };
}

function makeClient(): VeriPRClient {
  const cfg = getConfig();
  return new VeriPRClient(cfg.serverUrl, cfg.apiToken);
}

export function activate(context: vscode.ExtensionContext): void {
  const diagnostics = vscode.languages.createDiagnosticCollection('veripr');
  const codeLens = new VeriPRCodeLensProvider();
  const tree = new VeriPRTreeProvider();
  let currentRun: ReviewRun | null = null;

  const statusBar = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Left, 95);
  statusBar.text = '$(shield) VeriPR';
  statusBar.tooltip = 'Click to run grounded VeriPR review on current workspace';
  statusBar.command = 'veripr.reviewWorkspace';
  statusBar.show();

  const syncUi = (run: ReviewRun | null) => {
    currentRun = run;
    applyRunDiagnostics(diagnostics, run);
    codeLens.setRun(run);
    tree.setRun(run);
    if (!run) {
      statusBar.text = '$(shield) VeriPR';
      return;
    }
    const verified = run.findings.filter((f) => f.status === 'verified').length;
    const blocked = Math.max(0, run.findings.length - verified);
    statusBar.text = `$(shield) VeriPR: ${verified} verified${blocked > 0 ? ` · ${blocked} blocked` : ''}`;
  };

  const runReview = async (modeOverride?: 'auto' | 'workspace' | 'staged') => {
    const folder = vscode.workspace.workspaceFolders?.[0];
    if (!folder) {
      vscode.window.showWarningMessage('Open a git repository folder first to run VeriPR.');
      return;
    }
    const mode = modeOverride || getConfig().defaultMode;
    statusBar.text = '$(sync~spin) VeriPR reviewing…';
    try {
      const client = makeClient();
      const run = await vscode.window.withProgress(
        {
          location: vscode.ProgressLocation.Notification,
          title: `VeriPR: Reviewing ${folder.name} (${mode})…`,
          cancellable: false,
        },
        () => client.review(folder.uri.fsPath, mode),
      );
      syncUi(run);
      const verified = run.findings.filter((f) => f.status === 'verified').length;
      const blocked = Math.max(0, run.findings.length - verified);
      vscode.window.showInformationMessage(
        `VeriPR finished: ${verified} verified finding(s), ${blocked} hallucination(s) blocked.`,
      );
    } catch (err) {
      syncUi(currentRun);
      const msg = err instanceof Error ? err.message : String(err);
      vscode.window.showErrorMessage(msg);
    }
  };

  const withFinding = async (
    findingArg: FindingItem | undefined,
    action: (run: ReviewRun, finding: FindingItem, client: VeriPRClient) => Promise<void>,
  ) => {
    if (!currentRun || !findingArg) {
      vscode.window.showWarningMessage('Run a VeriPR review and select a finding first.');
      return;
    }
    try {
      await action(currentRun, findingArg, makeClient());
    } catch (err) {
      vscode.window.showErrorMessage(err instanceof Error ? err.message : String(err));
    }
  };

  context.subscriptions.push(
    diagnostics,
    statusBar,
    vscode.languages.registerCodeLensProvider({ scheme: 'file' }, codeLens),
    vscode.window.registerTreeDataProvider('veriprFindings', tree),
    vscode.commands.registerCommand('veripr.reviewWorkspace', () => runReview('workspace')),
    vscode.commands.registerCommand('veripr.reviewStaged', () => runReview('staged')),
    vscode.commands.registerCommand('veripr.clearDiagnostics', () => syncUi(null)),
    vscode.commands.registerCommand('veripr.openStudio', () => {
      const base = getConfig().serverUrl.replace(/\/+$/, '');
      vscode.env.openExternal(vscode.Uri.parse(`${base}/studio`));
    }),
    vscode.commands.registerCommand('veripr.openObservatory', () => {
      const base = getConfig().serverUrl.replace(/\/+$/, '');
      vscode.env.openExternal(vscode.Uri.parse(`${base}/observatory`));
    }),
    vscode.commands.registerCommand('veripr.openFinding', async (finding?: FindingItem) => {
      if (!currentRun || !finding) {
        return;
      }
      const uri = resolveFindingUri(currentRun.repo_path, finding);
      const doc = await vscode.workspace.openTextDocument(uri);
      const editor = await vscode.window.showTextDocument(doc);
      const line = Math.max(0, (finding.anchor?.start_line || 1) - 1);
      const pos = new vscode.Position(line, 0);
      editor.selection = new vscode.Selection(pos, pos);
      editor.revealRange(new vscode.Range(pos, pos), vscode.TextEditorRevealType.InCenter);
    }),
    vscode.commands.registerCommand('veripr.approveFinding', (finding?: FindingItem) =>
      withFinding(finding, async (run, f, client) => {
        const updated = await client.decide(run.run_id, f.id, 'approved');
        syncUi(updated);
        vscode.window.showInformationMessage(`Approved finding "${f.title}".`);
      }),
    ),
    vscode.commands.registerCommand('veripr.rejectFinding', (finding?: FindingItem) =>
      withFinding(finding, async (run, f, client) => {
        const updated = await client.decide(run.run_id, f.id, 'rejected', 'Dismissed from VS Code');
        syncUi(updated);
        vscode.window.showInformationMessage(`Dismissed finding "${f.title}" (recorded in repo memory).`);
      }),
    ),
    vscode.commands.registerCommand('veripr.verifyFindingDocker', (finding?: FindingItem) =>
      withFinding(finding, async (run, f, client) => {
        const updated = await vscode.window.withProgress(
          {
            location: vscode.ProgressLocation.Notification,
            title: `VeriPR: Testing patch in offline Docker (--network=none)…`,
          },
          () => client.verifySandbox(run.run_id, f.id),
        );
        syncUi(updated);
        const match = updated.findings.find((item) => item.id === f.id);
        const status = match?.sandbox_verification?.verification_status || 'unverified';
        vscode.window.showInformationMessage(
          `Docker sandbox result: ${status} — ${match?.sandbox_verification?.summary || ''}`,
        );
      }),
    ),
    vscode.commands.registerCommand('veripr.applyVerifiedFix', (finding?: FindingItem) =>
      withFinding(finding, async (run, f, client) => {
        if (!isFindingApplyEligible(f)) {
          vscode.window.showWarningMessage(
            'Patch apply is locked (fail-closed): finding must be Approved AND verified in offline Docker (--network=none).',
          );
          return;
        }
        const res = await client.applyPatch(run.run_id, f.id);
        if (res.run) {
          syncUi(res.run);
        }
        vscode.window.showInformationMessage(res.message || 'Patch applied.');
      }),
    ),
  );
}

export function deactivate(): void {}
