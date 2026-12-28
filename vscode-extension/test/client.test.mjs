import assert from 'node:assert/strict';
import http from 'node:http';
import test from 'node:test';
import {
  escapeHoverMarkdown,
  findingLineRange,
  formatDiagnosticMessage,
  humanCheckLabel,
  isFindingApplyEligible,
  resolveSafeFindingPath,
  reviewSummary,
  VeriPRClient,
} from '../out/client.js';

function baseFinding(overrides = {}) {
  return {
    id: 'f-1',
    path: 'api/orders.py',
    title: 'SQL injection via f-string',
    content: 'Use parameterized queries.',
    category: 'security',
    severity: 'critical',
    status: 'verified',
    citations: ['obs-000001'],
    patch_diff: '--- a/api/orders.py\n+++ b/api/orders.py\n@@ -1 +1 @@\n-a\n+b\n',
    patch_valid: true,
    human_decision: 'approved',
    anchor: { anchored: true, resolved_path: 'api/orders.py', start_line: 12, end_line: 14 },
    eval_verdict: { check_label: 'turing', turing_used: true, engine: 'turing' },
    sandbox_verification: {
      ran: true,
      ok: true,
      verification_status: 'verified',
      sandbox_mode: 'docker',
      summary: 'All checks passed',
    },
    ...overrides,
  };
}

test('isFindingApplyEligible enforces strict fail-closed matrix', () => {
  assert.equal(isFindingApplyEligible(baseFinding()), true);
  assert.equal(isFindingApplyEligible(baseFinding({ human_decision: 'pending' })), false);
  assert.equal(isFindingApplyEligible(baseFinding({ status: 'quarantined_ungrounded' })), false);
  assert.equal(isFindingApplyEligible(baseFinding({ patch_valid: false })), false);
  assert.equal(
    isFindingApplyEligible(
      baseFinding({
        sandbox_verification: {
          ran: false,
          ok: false,
          verification_status: 'unverified',
          sandbox_mode: 'unverified',
          summary: 'Docker offline',
        },
      }),
    ),
    false,
  );
  assert.equal(
    isFindingApplyEligible(
      baseFinding({
        sandbox_verification: {
          ran: true,
          ok: false,
          verification_status: 'failed',
          sandbox_mode: 'docker',
          summary: 'Tests failed',
        },
      }),
    ),
    false,
  );
});

test('humanCheckLabel, findingLineRange, and formatDiagnosticMessage format accurately', () => {
  assert.equal(humanCheckLabel(baseFinding()), 'check: turing');
  assert.equal(
    humanCheckLabel(baseFinding({ eval_verdict: { check_label: 'local fallback', turing_used: false } })),
    'check: local fallback',
  );
  assert.equal(
    humanCheckLabel(baseFinding({ eval_verdict: { check_label: 'unverified', turing_used: false } })),
    'check: unverified',
  );
  assert.deepEqual(findingLineRange(baseFinding()), { start: 11, end: 13 });
  const msg = formatDiagnosticMessage(baseFinding());
  assert.match(msg, /check: turing/);
  assert.match(msg, /\[\[obs-000001\]\]/);
});

test('VeriPRClient hits exact backend contract paths and unwraps verify/apply payloads', async () => {
  const seen = [];
  const sampleRun = {
    run_id: 'run_123',
    repo_path: '/repo',
    target_label: 'workspace',
    model: 'gemini',
    findings: [baseFinding()],
  };
  const server = http.createServer((req, res) => {
    let body = '';
    req.on('data', (chunk) => { body += chunk; });
    req.on('end', () => {
      seen.push({ method: req.method, url: req.url, auth: req.headers.authorization, body });
      res.setHeader('Content-Type', 'application/json');
      if (req.url === '/api/runs/run_123/findings/f-1/verify-sandbox') {
        res.end(JSON.stringify({ ok: true, result: sampleRun.findings[0].sandbox_verification, run: sampleRun }));
        return;
      }
      if (req.url === '/api/runs/run_123/findings/f-1/apply') {
        res.end(JSON.stringify({ ok: true, message: 'Patch applied cleanly.', run: sampleRun }));
        return;
      }
      if (req.url === '/api/runs/run_123/findings/f-1/decision') {
        res.end(JSON.stringify(sampleRun));
        return;
      }
      res.statusCode = 404;
      res.end(JSON.stringify({ detail: `Unexpected route ${req.url}` }));
    });
  });

  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
  const addr = server.address();
  const client = new VeriPRClient(`http://127.0.0.1:${addr.port}`, 'tok-abc');
  try {
    const decided = await client.decide('run_123', 'f-1', 'approved');
    assert.equal(decided.run_id, 'run_123');

    const verified = await client.verifySandbox('run_123', 'f-1');
    assert.equal(verified.ok, true);
    assert.equal(verified.result.verification_status, 'verified');
    assert.equal(verified.run.run_id, 'run_123');

    const applied = await client.applyPatch('run_123', 'f-1', 'vpra_tok_123');
    assert.equal(applied.ok, true);
    assert.equal(applied.run.run_id, 'run_123');
    assert.equal(JSON.parse(seen[2].body).allow_unverified_override, false);
    assert.equal(JSON.parse(seen[2].body).approval_token, 'vpra_tok_123');

    assert.deepEqual(
      seen.map((s) => `${s.method} ${s.url}`),
      [
        'POST /api/runs/run_123/findings/f-1/decision',
        'POST /api/runs/run_123/findings/f-1/verify-sandbox',
        'POST /api/runs/run_123/findings/f-1/apply',
      ],
    );
    assert.ok(seen.every((s) => s.auth === 'Bearer tok-abc'));
  } finally {
    await new Promise((resolve) => server.close(resolve));
  }
});

test('VeriPRClient reports clear startup guidance on connection failure', async () => {
  const client = new VeriPRClient('http://127.0.0.1:19999');
  await assert.rejects(() => client.health(), /Cannot reach VeriPR server.*start\.bat/i);
});

test('escapeHoverMarkdown neutralizes command-link injection', () => {
  const raw = 'Bug [click](command:workbench.action.terminal.new) *bold* `x`';
  const escaped = escapeHoverMarkdown(raw);
  assert.doesNotMatch(escaped, /\]\(command:/);
  assert.match(escaped, /\\\[click\\\]\\\(command:workbench\.action\.terminal\.new\\\)/);
});

test('resolveSafeFindingPath jails paths strictly to repository root', () => {
  const repo = process.platform === 'win32' ? 'C:\\repo' : '/repo';
  const ok = resolveSafeFindingPath(repo, baseFinding({ path: 'src/app.py', anchor: { anchored: false, resolved_path: '' } }));
  assert.ok(ok && ok.toLowerCase().includes('src'));

  for (const evil of ['../secret.txt', '../../etc/passwd', '/etc/passwd', 'C:/Windows/notepad.exe', '']) {
    const res = resolveSafeFindingPath(repo, baseFinding({ path: evil, anchor: { anchored: false, resolved_path: '' } }));
    assert.equal(res, null, `expected ${evil} to be blocked`);
  }
});

test('Studio handoff resolves the exact recent run and encodes the finding', async () => {
  const client = new VeriPRClient('http://localhost:8787/');
  client.listRuns = async () => [
    { run_id: 'other', repo_id: 'wrong' },
    { run_id: 'run_123', repo_id: 'abc' },
  ];
  assert.equal(await client.studioFindingUrl('run_123', 'f 1&x'),
    'http://localhost:8787/studio/r/abc/run_123?tab=findings&finding=f%201%26x');
  await assert.rejects(client.studioFindingUrl('missing', 'f'), /unavailable/);
});

test('review summary distinguishes unavailable evaluations from false positives', () => {
  const unavailable = baseFinding({
    status: 'quarantined_eval',
    eval_verdict: { check_label: 'unverified', verification_status: 'unavailable' },
  });
  const summary = reviewSummary([baseFinding(), unavailable]);
  assert.match(summary, /1 verified, 1 quarantined/);
  assert.match(summary, /Evaluation unavailable for 1/);
  assert.doesNotMatch(summary, /hallucination/i);
  assert.doesNotMatch(reviewSummary([baseFinding()]), /unavailable/);
});
