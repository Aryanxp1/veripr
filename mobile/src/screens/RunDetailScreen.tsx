import React, { useCallback, useEffect, useState } from 'react';
import {
  ActivityIndicator,
  Alert,
  ScrollView,
  StyleSheet,
  Text,
  TouchableOpacity,
  View,
} from 'react-native';
import { canApplyPatch, VeriPRCloudClient } from '../api/client';
import { signApprovalWithBiometric } from '../security/approvalKey';
import type { SyncedFindingSummary, SyncedRunPayload } from '../types/contracts';

export default function RunDetailScreen({
  client,
  runId,
  onBack,
}: {
  client: VeriPRCloudClient;
  runId: string;
  onBack: () => void;
}) {
  const [run, setRun] = useState<SyncedRunPayload | null>(null);
  const [loading, setLoading] = useState(true);
  const [busyId, setBusyId] = useState('');
  const [approvalTokens, setApprovalTokens] = useState<Record<string, string>>({});
  const [msg, setMsg] = useState('');
  const [err, setErr] = useState('');

  const load = useCallback(async () => {
    setErr('');
    try {
      setRun(await client.getRun(runId));
    } catch (e) {
      setErr(e instanceof Error ? e.message : 'Failed to load run');
    } finally {
      setLoading(false);
    }
  }, [client, runId]);

  useEffect(() => {
    load();
  }, [load]);

  async function handleDecision(f: SyncedFindingSummary, decision: 'approved' | 'rejected') {
    setBusyId(f.id);
    setErr('');
    setMsg('');
    try {
      if (decision === 'rejected') {
        const updated = await client.decideFinding(runId, f.id, 'rejected', 'Dismissed on mobile');
        setApprovalTokens((prev) => {
          const next = { ...prev };
          delete next[f.id];
          return next;
        });
        setRun(updated);
        setMsg(`Marked ${f.id} as rejected.`);
        return;
      }
      const chal = await client.requestApprovalChallenge(runId, f.id);
      const devCred = chal.allowed_credentials.find((c) => c.kind === 'device_key');
      if (!devCred) {
        throw new Error('No biometric device approval key is registered for this phone. Re-pair with biometrics enabled.');
      }
      await new Promise<void>((resolve) => {
        Alert.alert(
          'Biometric Patch Approval',
          `File: ${chal.path}\nPatch SHA-256: ${chal.patch_hash.slice(0, 12)}\n\nAuthenticate with biometrics to sign this single-use approval?`,
          [
            { text: 'Cancel', style: 'cancel', onPress: () => resolve() },
            {
              text: 'Authenticate & Sign',
              onPress: () => {
                signApprovalWithBiometric(
                  chal.canonical_message,
                  devCred.credential_id,
                  `Approve patch for ${chal.path} (${chal.patch_hash.slice(0, 10)})`,
                )
                  .then((proof) =>
                    client.decideFinding(runId, f.id, 'approved', 'Biometrically signed on mobile', {
                      challenge_id: chal.challenge_id,
                      patch_hash: chal.patch_hash,
                      approval_proof: proof,
                    }),
                  )
                  .then((updated) => {
                    if (updated.approval_token) {
                      setApprovalTokens((prev) => ({ ...prev, [f.id]: updated.approval_token! }));
                    }
                    setRun(updated);
                    setMsg(`Approved ${f.id} (biometrically signed, single-use authorization issued).`);
                  })
                  .catch((e) => setErr(e instanceof Error ? e.message : 'Approval failed'))
                  .finally(() => resolve());
              },
            },
          ],
          { cancelable: true, onDismiss: () => resolve() },
        );
      });
    } catch (e) {
      setErr(e instanceof Error ? e.message : 'Decision failed');
    } finally {
      setBusyId('');
    }
  }

  async function handleVerifySandbox(f: SyncedFindingSummary) {
    if (!run) return;
    setBusyId(f.id);
    setErr('');
    setMsg('');
    try {
      await client.createJob({
        job_type: 'verify_sandbox',
        execution_target: 'local_desktop',
        target_device_id: run.device_id !== 'remote-worker' ? run.device_id : undefined,
        run_id: run.run_id,
        finding_id: f.id,
      });
      setMsg(`Queued Docker sandbox verification for ${f.id}.`);
    } catch (e) {
      setErr(e instanceof Error ? e.message : 'Sandbox verification request failed');
    } finally {
      setBusyId('');
    }
  }

  async function handleApplyPatch(f: SyncedFindingSummary) {
    if (!run || !canApplyPatch(f)) return;
    setBusyId(f.id);
    setErr('');
    setMsg('');
    try {
      await client.createJob({
        job_type: 'apply_patch',
        execution_target: 'local_desktop',
        target_device_id: run.device_id !== 'remote-worker' ? run.device_id : undefined,
        run_id: run.run_id,
        finding_id: f.id,
        approval_token: approvalTokens[f.id] || '',
      });
      setApprovalTokens((prev) => {
        const next = { ...prev };
        delete next[f.id];
        return next;
      });
      setMsg(`Dispatched fail-closed apply_patch job for ${f.id}.`);
    } catch (e) {
      setErr(e instanceof Error ? e.message : 'Apply patch failed');
    } finally {
      setBusyId('');
    }
  }

  return (
    <ScrollView style={styles.root} contentContainerStyle={{ paddingBottom: 32 }}>
      <TouchableOpacity onPress={onBack} style={styles.backBtn} accessibilityRole="button" accessibilityLabel="Back to runs">
        <Text style={styles.backText}>← Back to Runs</Text>
      </TouchableOpacity>
      {loading ? <ActivityIndicator color="#2BDE5E" style={{ marginTop: 24 }} /> : null}
      {err ? <Text style={styles.error}>{err}</Text> : null}
      {msg ? <Text style={styles.notice}>{msg}</Text> : null}

      {run ? (
        <>
          <Text style={styles.title}>{run.repo_name}</Text>
          <Text style={styles.meta}>
            {run.target_label} · {run.model} · {run.verified_count} verified / {run.quarantined_count} quarantined
          </Text>

          {run.findings.map((f) => {
            const allowApply = canApplyPatch(f);
            return (
              <View key={f.id} style={styles.card}>
                <View style={styles.row}>
                  <Text style={styles.sev}>{f.severity.toUpperCase()} · {f.category}</Text>
                  <Text style={styles.checkLabel}>Check: {f.check_label}</Text>
                </View>
                <Text style={styles.fTitle}>{f.title}</Text>
                <Text style={styles.loc}>{f.path}:{f.start_line}-{f.end_line}</Text>
                <Text style={styles.body}>{f.content}</Text>
                <Text style={styles.scores}>
                  Faithfulness {f.faithfulness_score.toFixed(2)} · Groundedness {f.groundedness_score.toFixed(2)} · Decision: {f.human_decision}
                </Text>
                {f.citations.length > 0 ? (
                  <Text style={styles.cites}>Evidence: {f.citations.map((c) => `[[${c}]]`).join(' ')}</Text>
                ) : null}
                {f.existing_code ? (
                  <View style={styles.codeBox}>
                    <Text style={styles.codeText}>{f.existing_code}</Text>
                    {f.suggestion_code ? <Text style={styles.codeAdd}>+ {f.suggestion_code}</Text> : null}
                  </View>
                ) : null}
                <Text style={styles.sandboxLine}>
                  Sandbox: {f.sandbox_mode} / {f.sandbox_status} (ran={String(f.sandbox_ran)}, ok={String(f.sandbox_ok)})
                </Text>
                <View style={styles.actions}>
                  <TouchableOpacity
                    style={styles.approveBtn}
                    disabled={busyId === f.id}
                    onPress={() => handleDecision(f, 'approved')}
                    accessibilityRole="button"
                    accessibilityLabel={`Approve finding ${f.title}`}
                  >
                    <Text style={styles.approveText}>Approve</Text>
                  </TouchableOpacity>
                  <TouchableOpacity
                    style={styles.rejectBtn}
                    disabled={busyId === f.id}
                    onPress={() => handleDecision(f, 'rejected')}
                    accessibilityRole="button"
                    accessibilityLabel={`Reject finding ${f.title}`}
                  >
                    <Text style={styles.rejectText}>Reject</Text>
                  </TouchableOpacity>
                  {run.device_id !== 'remote-worker' ? (
                    <TouchableOpacity
                      style={styles.sandboxBtn}
                      disabled={busyId === f.id}
                      onPress={() => handleVerifySandbox(f)}
                      accessibilityRole="button"
                      accessibilityLabel={`Verify finding ${f.title} in Docker`}
                    >
                      <Text style={styles.sandboxText}>Docker Verify</Text>
                    </TouchableOpacity>
                  ) : null}
                  <TouchableOpacity
                    style={[styles.applyBtn, !allowApply && styles.disabledBtn]}
                    disabled={!allowApply || busyId === f.id}
                    onPress={() => handleApplyPatch(f)}
                    accessibilityRole="button"
                    accessibilityLabel={allowApply ? `Apply patch for ${f.title}` : `Apply locked for ${f.title}`}
                  >
                    <Text style={styles.applyText}>{allowApply ? 'Apply Patch' : 'Apply Locked'}</Text>
                  </TouchableOpacity>
                </View>
              </View>
            );
          })}

          {run.observations.length > 0 ? (
            <View style={styles.obsSection}>
              <Text style={styles.obsHeader}>Observation Evidence ({run.observations.length})</Text>
              {run.observations.slice(0, 12).map((o) => (
                <View key={o.obs_id} style={styles.obsCard}>
                  <Text style={styles.obsId}>[[{o.obs_id}]] {o.tool_name} → {o.target}</Text>
                  <Text style={styles.obsExcerpt}>{o.excerpt || o.summary}</Text>
                </View>
              ))}
            </View>
          ) : null}
        </>
      ) : null}
    </ScrollView>
  );
}

const styles = StyleSheet.create({
  root: { flex: 1, backgroundColor: '#000', padding: 14 },
  backBtn: { marginBottom: 10 },
  backText: { color: '#86efac', fontSize: 13.5, fontWeight: '600' },
  title: { color: '#fff', fontSize: 20, fontWeight: '700' },
  meta: { color: '#9ca3af', fontSize: 12, marginTop: 4, marginBottom: 14 },
  error: { color: '#f87171', fontSize: 12.5, marginBottom: 8 },
  notice: { color: '#86efac', fontSize: 12.5, marginBottom: 8 },
  card: { backgroundColor: '#0b0f0d', borderWidth: 1, borderColor: '#1f2937', borderRadius: 10, padding: 14, marginBottom: 12 },
  row: { flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center' },
  sev: { color: '#fbbf24', fontSize: 11, fontWeight: '700' },
  checkLabel: { color: '#86efac', fontSize: 11, fontWeight: '600' },
  fTitle: { color: '#fff', fontSize: 15, fontWeight: '600', marginTop: 6 },
  loc: { color: '#6b7280', fontSize: 11.5, marginTop: 2 },
  body: { color: '#d1d5db', fontSize: 12.5, lineHeight: 18, marginTop: 6 },
  scores: { color: '#9ca3af', fontSize: 11.5, marginTop: 8 },
  cites: { color: '#60a5fa', fontSize: 11.5, marginTop: 4 },
  codeBox: { backgroundColor: '#050806', borderRadius: 6, padding: 8, marginTop: 8, borderWidth: 1, borderColor: '#1f2937' },
  codeText: { color: '#fca5a5', fontSize: 11, fontFamily: 'monospace' },
  codeAdd: { color: '#86efac', fontSize: 11, fontFamily: 'monospace', marginTop: 4 },
  sandboxLine: { color: '#9ca3af', fontSize: 11, marginTop: 8 },
  actions: { flexDirection: 'row', flexWrap: 'wrap', gap: 8, marginTop: 10 },
  approveBtn: { backgroundColor: '#2BDE5E', paddingHorizontal: 10, paddingVertical: 6, borderRadius: 6 },
  approveText: { color: '#052e16', fontWeight: '700', fontSize: 12 },
  rejectBtn: { borderWidth: 1, borderColor: '#ef4444', paddingHorizontal: 10, paddingVertical: 6, borderRadius: 6 },
  rejectText: { color: '#f87171', fontSize: 12 },
  sandboxBtn: { borderWidth: 1, borderColor: '#3b82f6', paddingHorizontal: 10, paddingVertical: 6, borderRadius: 6 },
  sandboxText: { color: '#93c5fd', fontSize: 12 },
  applyBtn: { backgroundColor: '#16a34a', paddingHorizontal: 10, paddingVertical: 6, borderRadius: 6 },
  applyText: { color: '#fff', fontSize: 12, fontWeight: '600' },
  disabledBtn: { backgroundColor: '#1f2937', opacity: 0.6 },
  obsSection: { marginTop: 10 },
  obsHeader: { color: '#fff', fontSize: 15, fontWeight: '700', marginBottom: 8 },
  obsCard: { backgroundColor: '#0b0f0d', borderRadius: 8, borderWidth: 1, borderColor: '#1f2937', padding: 10, marginBottom: 8 },
  obsId: { color: '#86efac', fontSize: 11.5, fontWeight: '600' },
  obsExcerpt: { color: '#9ca3af', fontSize: 11, marginTop: 4 },
});
