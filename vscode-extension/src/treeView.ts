import * as vscode from 'vscode';
import { humanCheckLabel } from './client';
import type { FindingItem, ReviewRun } from './types';

class GroupNode extends vscode.TreeItem {
  constructor(
    label: string,
    readonly items: FindingItem[],
    readonly isQuarantined: boolean,
  ) {
    super(label, vscode.TreeItemCollapsibleState.Expanded);
    this.description = `${items.length}`;
    this.iconPath = new vscode.ThemeIcon(isQuarantined ? 'circle-slash' : 'file-code');
  }
}

class FindingNode extends vscode.TreeItem {
  constructor(readonly finding: FindingItem) {
    super(finding.title, vscode.TreeItemCollapsibleState.None);
    const line = finding.anchor?.start_line ? `:L${finding.anchor.start_line}` : '';
    const label = finding.status === 'verified' ? humanCheckLabel(finding) : finding.status;
    this.contextValue = finding.status === 'verified' ? 'veriprVerifiedFinding' : 'veriprQuarantinedFinding';
    this.description = `${finding.severity} · ${label}${line}`;
    this.tooltip = new vscode.MarkdownString(
      `**${finding.title}**\n\n` +
      `\`${finding.anchor?.resolved_path || finding.path}${line}\` · \`${label}\`\n\n` +
      `${finding.content}` +
      (finding.filter_reason && finding.status !== 'verified' ? `\n\n**Blocked reason:** ${finding.filter_reason}` : ''),
    );
    this.iconPath = new vscode.ThemeIcon(
      finding.status !== 'verified'
        ? 'shield'
        : finding.severity === 'critical' || finding.severity === 'high'
          ? 'error'
          : 'warning',
    );
    this.command = {
      command: 'veripr.inspectFinding',
      title: 'Inspect Finding',
      arguments: [finding],
    };
  }
}

type TreeNode = GroupNode | FindingNode;

export class VeriPRTreeProvider implements vscode.TreeDataProvider<TreeNode> {
  private readonly _onDidChangeTreeData = new vscode.EventEmitter<TreeNode | undefined>();
  readonly onDidChangeTreeData = this._onDidChangeTreeData.event;
  private run: ReviewRun | null = null;

  setRun(run: ReviewRun | null): void {
    this.run = run;
    this._onDidChangeTreeData.fire(undefined);
  }

  getTreeItem(element: TreeNode): vscode.TreeItem {
    return element;
  }

  getChildren(element?: TreeNode): TreeNode[] {
    if (!this.run) {
      return [];
    }
    if (element instanceof GroupNode) {
      return element.items.map((f) => new FindingNode(f));
    }

    const byFile = new Map<string, FindingItem[]>();
    const quarantined: FindingItem[] = [];
    for (const f of this.run.findings) {
      if (f.status !== 'verified') {
        quarantined.push(f);
        continue;
      }
      const key = f.anchor?.resolved_path || f.path;
      if (!byFile.has(key)) {
        byFile.set(key, []);
      }
      byFile.get(key)!.push(f);
    }

    const nodes: TreeNode[] = [];
    for (const [filePath, items] of byFile.entries()) {
      nodes.push(new GroupNode(filePath, items, false));
    }
    if (quarantined.length > 0) {
      nodes.push(new GroupNode('Quarantined (Blocked Hallucinations)', quarantined, true));
    }
    return nodes;
  }
}
