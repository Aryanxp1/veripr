import assert from 'node:assert/strict';
import test from 'node:test';
import {
  findingLineRange,
  formatDiagnosticMessage,
  humanCheckLabel,
  isFindingApplyEligible,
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

test('VeriPRClient reports clear startup guidance on connection failure', async () => {
  const client = new VeriPRClient('http://127.0.0.1:19999');
  await assert.rejects(() => client.health(), /Cannot reach VeriPR server.*start\.bat/i);
});
