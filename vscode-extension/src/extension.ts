import * as vscode from 'vscode';
import { isFindingApplyEligible, reviewSummary, VeriPRClient } from './client';
import { VeriPRCodeActionProvider } from './codeActions';
import { VeriPRCodeLensProvider } from './codeLens';
import { applyRunDiagnostics, resolveFindingUri } from './diagnostics';
import { VeriPRHoverProvider } from './hover';
import { VeriPRTreeProvider } from './treeView';
import { VeriPRInspectorPanel } from './webviewPanel';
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

function extractFinding(arg: unknown): FindingItem | undefined {
  if (!arg || typeof arg !== 'object') return undefined;
  if ('finding' in arg && arg.finding && typeof arg.finding === 'object') {
    return arg.finding as FindingItem;
  }
  if ('id' in arg && 'path' in arg) {
    return arg as FindingItem;
  }
  return undefined;
}

export function activate(context: vscode.ExtensionContext): void {
  const diagnostics = vscode.languages.createDiagnosticCollection('veripr');
  const codeLens = new VeriPRCodeLensProvider();
  const hoverProvider = new VeriPRHoverProvider();
  const codeActions = new VeriPRCodeActionProvider();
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
    hoverProvider.setRun(run);
    codeActions.setRun(run);
    tree.setRun(run);
    VeriPRInspectorPanel.syncIfOpen(run);
    if (!run) {
      statusBar.text = '$(shield) VeriPR';
      return;
    }
    const verified = run.findings.filter((f) => f.status === 'verified').length;
    const quarantined = Math.max(0, run.findings.length - verified);
    statusBar.text = `$(shield) VeriPR: ${verified} verified${quarantined > 0 ? ` · ${quarantined} quarantined` : ''}`;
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
      const summary = reviewSummary(run.findings);
      if (run.findings.some((f) => f.eval_verdict?.verification_status === 'unavailable')) {
        vscode.window.showWarningMessage(summary);
      } else {
        vscode.window.showInformationMessage(summary);
      }
    } catch (err) {
      syncUi(currentRun);
      const msg = err instanceof Error ? err.message : String(err);
      vscode.window.showErrorMessage(msg);
    }
  };

  const withFinding = async (
    findingArg: unknown,
    action: (run: ReviewRun, finding: FindingItem, client: VeriPRClient) => Promise<void>,
  ) => {
    const finding = extractFinding(findingArg);
    if (!currentRun || !finding) {
      vscode.window.showWarningMessage('Run a VeriPR review and select a finding first.');
      return;
    }
    try {
      await action(currentRun, finding, makeClient());
    } catch (err) {
      vscode.window.showErrorMessage(err instanceof Error ? err.message : String(err));
    }
  };

  const jumpToFinding = async (findingArg: unknown) => {
    const finding = extractFinding(findingArg);
    if (!currentRun || !finding) {
      return;
    }
    const uri = resolveFindingUri(currentRun.repo_path, finding);
    if (!uri) {
      vscode.window.showWarningMessage(`Refusing to open path outside repository root: ${finding.path}`);
      return;
    }
    const doc = await vscode.workspace.openTextDocument(uri);
    const editor = await vscode.window.showTextDocument(doc);
    const line = Math.max(0, (finding.anchor?.start_line || 1) - 1);
    const pos = new vscode.Position(line, 0);
    editor.selection = new vscode.Selection(pos, pos);
    editor.revealRange(new vscode.Range(pos, pos), vscode.TextEditorRevealType.InCenter);
  };

  const openFindingInStudio = async (run: ReviewRun, finding: FindingItem, client: VeriPRClient) => {
    const target = await client.studioFindingUrl(run.run_id, finding.id);
    if (!await vscode.env.openExternal(vscode.Uri.parse(target))) {
      throw new Error('Could not open the review in VeriPR Studio.');
    }
  };

  const approveAction = (arg: unknown) =>
    withFinding(arg, async (run, f, client) => {
      const choice = await vscode.window.showInformationMessage(
        'Review "' + f.title + '" in Studio. Confirm with your WebAuthn passkey and apply in the same tab.',
        { modal: true },
        'Open VeriPR Studio',
      );
      if (choice) await openFindingInStudio(run, f, client);
    });

  const rejectAction = (arg: unknown) =>
    withFinding(arg, async (run, f, client) => {
      const updated = await client.decide(run.run_id, f.id, 'rejected', 'Dismissed from VS Code');
      syncUi(updated);
      vscode.window.showInformationMessage(`Dismissed finding "${f.title}" (recorded in repo memory).`);
    });

  const verifyAction = (arg: unknown) =>
    withFinding(arg, async (run, f, client) => {
      const resp = await vscode.window.withProgress(
        {
          location: vscode.ProgressLocation.Notification,
          title: 'VeriPR: Testing patch in offline Docker (--network=none)…',
        },
        () => client.verifySandbox(run.run_id, f.id),
      );
      syncUi(resp.run);
      const status = resp.result?.verification_status || 'unverified';
      vscode.window.showInformationMessage(
        `Docker sandbox result: ${status} — ${resp.result?.summary || ''}`,
      );
    });

  const applyAction = (arg: unknown) =>
    withFinding(arg, async (run, f, client) => {
      const refreshed = await client.getRun(run.run_id);
      if (currentRun?.run_id !== refreshed.run_id) return;
      syncUi(refreshed);
      const latest = refreshed.findings.find((item) => item.id === f.id);
      if (!latest || !isFindingApplyEligible(latest)) {
        vscode.window.showWarningMessage('Apply requires an approved finding and a verified Docker check.');
        return;
      }
      const choice = await vscode.window.showInformationMessage(
        'Apply in the Studio tab where you approved this patch. Opening another tab requires a new passkey confirmation.',
        'Open Studio',
      );
      if (choice) await openFindingInStudio(refreshed, latest, client);
    });

  const inspectAction = async (arg: unknown) => {
    const finding = extractFinding(arg);
    if (!currentRun || !finding) {
      return;
    }
    const latest = currentRun.findings.find((x) => x.id === finding.id) || finding;
    await jumpToFinding(latest);
    VeriPRInspectorPanel.show(currentRun, latest, {
      onApprove: (f) => { void approveAction(f); },
      onReject: (f) => { void rejectAction(f); },
      onVerifyDocker: (f) => { void verifyAction(f); },
      onApplyPatch: (f) => { void applyAction(f); },
      onJumpToFile: (f) => { void jumpToFinding(f); },
    });
  };

  context.subscriptions.push(
    diagnostics,
    statusBar,
    vscode.languages.registerCodeLensProvider({ scheme: 'file' }, codeLens),
    vscode.languages.registerHoverProvider({ scheme: 'file' }, hoverProvider),
    vscode.languages.registerCodeActionsProvider({ scheme: 'file' }, codeActions, {
      providedCodeActionKinds: VeriPRCodeActionProvider.providedCodeActionKinds,
    }),
    vscode.window.registerTreeDataProvider('veriprFindings', tree),
    vscode.commands.registerCommand('veripr.reviewWorkspace', () => runReview('workspace')),
    vscode.commands.registerCommand('veripr.reviewStaged', () => runReview('staged')),
    vscode.commands.registerCommand('veripr.refreshReview', async () => {
      if (!currentRun) {
        vscode.window.showInformationMessage('Run a VeriPR review first.');
        return;
      }
      try {
        const refreshed = await makeClient().getRun(currentRun.run_id);
        if (currentRun?.run_id === refreshed.run_id) syncUi(refreshed);
      } catch (err) {
        vscode.window.showErrorMessage(err instanceof Error ? err.message : String(err));
      }
    }),
    vscode.commands.registerCommand('veripr.clearDiagnostics', () => syncUi(null)),
    vscode.commands.registerCommand('veripr.openStudio', () => {
      const base = getConfig().serverUrl.replace(/\/+$/, '');
      vscode.env.openExternal(vscode.Uri.parse(`${base}/studio`));
    }),
    vscode.commands.registerCommand('veripr.openObservatory', () => {
      const base = getConfig().serverUrl.replace(/\/+$/, '');
      vscode.env.openExternal(vscode.Uri.parse(`${base}/observatory`));
    }),
    vscode.commands.registerCommand('veripr.openFinding', jumpToFinding),
    vscode.commands.registerCommand('veripr.inspectFinding', inspectAction),
    vscode.commands.registerCommand('veripr.approveFinding', approveAction),
    vscode.commands.registerCommand('veripr.rejectFinding', rejectAction),
    vscode.commands.registerCommand('veripr.verifyFindingDocker', verifyAction),
    vscode.commands.registerCommand('veripr.applyVerifiedFix', applyAction),
  );
}

export function deactivate(): void {}
