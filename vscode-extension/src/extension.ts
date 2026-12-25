import * as vscode from 'vscode';
import { isFindingApplyEligible, VeriPRClient } from './client';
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

  const approvalTokens = new Map<string, string>();

  const approveAction = (arg: unknown) =>
    withFinding(arg, async (run, f, client) => {
      try {
        await client.ensureSessionCookie();
      } catch {
        const unlock = await vscode.window.showInputBox({
          prompt: 'Enter the local UI approval unlock code printed by `veripr serve`',
          password: true,
        });
        if (!unlock) {
          return;
        }
        await client.ensureSessionCookie(unlock);
      }
      const chal = await client.requestApprovalChallenge(run.run_id, f.id);
      const choice = await vscode.window.showWarningMessage(
        `Confirm approval for ${chal.path} (patch ${chal.patch_hash.slice(0, 12)}, code ${chal.confirm_code})?`,
        { modal: true },
        'Confirm Approval',
      );
      if (choice !== 'Confirm Approval') {
        return;
      }
      const updated = await client.decide(run.run_id, f.id, 'approved', 'Confirmed in VS Code', {
        challenge_id: chal.challenge_id,
        confirm_code: chal.confirm_code,
        patch_hash: chal.patch_hash,
      });
      if (updated.approval_token) {
        approvalTokens.set(`${run.run_id}:${f.id}`, updated.approval_token);
      }
      syncUi(updated);
      vscode.window.showInformationMessage(`Approved finding "${f.title}" (single-use patch authorization issued).`);
    });

  const rejectAction = (arg: unknown) =>
    withFinding(arg, async (run, f, client) => {
      const updated = await client.decide(run.run_id, f.id, 'rejected', 'Dismissed from VS Code');
      approvalTokens.delete(`${run.run_id}:${f.id}`);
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
      const latest = currentRun?.findings.find((x) => x.id === f.id) || f;
      if (!isFindingApplyEligible(latest)) {
        vscode.window.showWarningMessage(
          'Patch apply is locked (fail-closed): finding must be Approved AND verified in offline Docker (--network=none).',
        );
        return;
      }
      const key = `${run.run_id}:${latest.id}`;
      const res = await client.applyPatch(run.run_id, latest.id, approvalTokens.get(key) || '');
      approvalTokens.delete(key);
      if (res.run) {
        syncUi(res.run);
      }
      vscode.window.showInformationMessage(res.message || 'Patch applied.');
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
