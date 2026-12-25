import React, { useCallback, useEffect, useState } from 'react';
import {
  ActivityIndicator,
  FlatList,
  Modal,
  RefreshControl,
  StyleSheet,
  Text,
  TextInput,
  TouchableOpacity,
  View,
} from 'react-native';
import type { VeriPRCloudClient } from '../api/client';
import type { DeviceRecord, ExecutionTarget } from '../types/contracts';

export default function DevicesScreen({
  client,
  onJobCreated,
  onUnpair,
}: {
  client: VeriPRCloudClient;
  onJobCreated: () => void;
  onUnpair: () => void;
}) {
  const [devices, setDevices] = useState<DeviceRecord[]>([]);
  const [loading, setLoading] = useState(true);
  const [err, setErr] = useState('');
  const [modalOpen, setModalOpen] = useState(false);
  const [target, setTarget] = useState<ExecutionTarget>('local_desktop');
  const [selectedDeviceId, setSelectedDeviceId] = useState<string>('');
  const [inputRef, setInputRef] = useState('');
  const [submitting, setSubmitting] = useState(false);

  const load = useCallback(async () => {
    setErr('');
    try {
      const list = await client.listDevices();
      setDevices(list);
    } catch (e) {
      setErr(e instanceof Error ? e.message : 'Failed to load devices');
    } finally {
      setLoading(false);
    }
  }, [client]);

  useEffect(() => {
    load();
  }, [load]);

  async function handleStartReview() {
    setSubmitting(true);
    setErr('');
    try {
      if (target === 'remote_worker') {
        await client.createJob({
          job_type: 'review_remote_pr',
          execution_target: 'remote_worker',
          pr_ref: inputRef.trim(),
        });
      } else {
        await client.createJob({
          job_type: 'review_local',
          execution_target: 'local_desktop',
          target_device_id: selectedDeviceId || undefined,
          repo_path: inputRef.trim(),
          mode: 'auto',
        });
      }
      setModalOpen(false);
      setInputRef('');
      onJobCreated();
    } catch (e) {
      setErr(e instanceof Error ? e.message : 'Failed to start review');
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <View style={styles.root}>
      <View style={styles.header}>
        <Text style={styles.title}>Paired Devices</Text>
        <View style={styles.headerBtns}>
          <TouchableOpacity
            style={styles.primaryBtn}
            onPress={() => { setTarget('remote_worker'); setModalOpen(true); }}
            accessibilityRole="button"
            accessibilityLabel="Start review"
          >
            <Text style={styles.primaryBtnText}>+ Start Review</Text>
          </TouchableOpacity>
          <TouchableOpacity style={styles.ghostBtn} onPress={onUnpair} accessibilityRole="button" accessibilityLabel="Unpair device">
            <Text style={styles.ghostBtnText}>Unpair</Text>
          </TouchableOpacity>
        </View>
      </View>

      {err ? <Text style={styles.error}>{err}</Text> : null}

      {loading ? (
        <ActivityIndicator color="#2BDE5E" style={{ marginTop: 32 }} />
      ) : (
        <FlatList
          data={devices}
          keyExtractor={(item) => item.device_id}
          refreshControl={<RefreshControl refreshing={loading} onRefresh={load} tintColor="#2BDE5E" />}
          ListEmptyComponent={
            <Text style={styles.empty}>No paired devices yet. Pair a Windows desktop from Studio → Setup &amp; Pairing.</Text>
          }
          renderItem={({ item }) => (
            <View style={styles.card}>
              <View style={styles.row}>
                <Text style={styles.devName}>{item.device_name}</Text>
                <Text style={[styles.badge, item.online ? styles.online : styles.offline]}>
                  {item.online ? 'ONLINE' : 'OFFLINE'}
                </Text>
              </View>
              <Text style={styles.meta}>
                {item.platform.toUpperCase()} · {item.device_id}
              </Text>
              <View style={styles.pills}>
                <Text style={styles.pill}>Git: {item.capabilities.git ? '✓' : '—'}</Text>
                <Text style={styles.pill}>Docker: {item.capabilities.docker ? '✓' : '—'}</Text>
                <Text style={styles.pill}>TrajectDB: {item.capabilities.trajectdb ? '✓' : '—'}</Text>
              </View>
              {item.platform === 'windows' && !item.revoked_at ? (
                <TouchableOpacity
                  style={styles.secondaryBtn}
                  onPress={() => {
                    setTarget('local_desktop');
                    setSelectedDeviceId(item.device_id);
                    setInputRef(item.allowed_repos[0] || '');
                    setModalOpen(true);
                  }}
                  accessibilityRole="button"
                  accessibilityLabel={`Review local repo on ${item.device_name}`}
                >
                  <Text style={styles.secondaryBtnText}>Review Local Repo on This Desktop</Text>
                </TouchableOpacity>
              ) : null}
            </View>
          )}
        />
      )}

      <Modal visible={modalOpen} transparent animationType="slide">
        <View style={styles.modalBackdrop}>
          <View style={styles.modalCard}>
            <Text style={styles.modalTitle}>Start Grounded Review</Text>
            <View style={styles.toggleRow}>
              <TouchableOpacity
                style={[styles.toggleBtn, target === 'local_desktop' && styles.toggleActive]}
                onPress={() => setTarget('local_desktop')}
                accessibilityRole="button"
                accessibilityLabel="Local desktop review"
              >
                <Text style={styles.toggleText}>Local Desktop</Text>
              </TouchableOpacity>
              <TouchableOpacity
                style={[styles.toggleBtn, target === 'remote_worker' && styles.toggleActive]}
                onPress={() => setTarget('remote_worker')}
                accessibilityRole="button"
                accessibilityLabel="Remote GitHub pull request review"
              >
                <Text style={styles.toggleText}>Remote GitHub PR</Text>
              </TouchableOpacity>
            </View>
            <TextInput
              style={styles.input}
              value={inputRef}
              onChangeText={setInputRef}
              autoCapitalize="none"
              placeholder={
                target === 'remote_worker'
                  ? 'owner/repo#123 or PR URL'
                  : 'Allowlisted local repo path'
              }
              placeholderTextColor="#6b7280"
              accessibilityLabel={target === 'remote_worker' ? 'GitHub pull request target' : 'Local repository path'}
            />
            {err ? <Text style={styles.error}>{err}</Text> : null}
            <View style={styles.row}>
              <TouchableOpacity
                style={styles.ghostBtn}
                onPress={() => setModalOpen(false)}
                accessibilityRole="button"
                accessibilityLabel="Cancel review"
              >
                <Text style={styles.ghostBtnText}>Cancel</Text>
              </TouchableOpacity>
              <TouchableOpacity
                style={styles.primaryBtn}
                onPress={handleStartReview}
                disabled={submitting || !inputRef.trim()}
                accessibilityRole="button"
                accessibilityLabel="Launch review"
              >
                <Text style={styles.primaryBtnText}>{submitting ? 'Dispatching…' : 'Launch Review'}</Text>
              </TouchableOpacity>
            </View>
          </View>
        </View>
      </Modal>
    </View>
  );
}

const styles = StyleSheet.create({
  root: { flex: 1, backgroundColor: '#000', padding: 14 },
  header: { flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center', marginBottom: 12 },
  headerBtns: { flexDirection: 'row', gap: 8 },
  title: { color: '#fff', fontSize: 19, fontWeight: '700' },
  card: {
    backgroundColor: '#0b0f0d',
    borderWidth: 1,
    borderColor: '#1f2937',
    borderRadius: 10,
    padding: 14,
    marginBottom: 10,
  },
  row: { flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center' },
  devName: { color: '#fff', fontSize: 15, fontWeight: '600' },
  meta: { color: '#9ca3af', fontSize: 12, marginTop: 4 },
  badge: { fontSize: 11, fontWeight: '700', paddingHorizontal: 8, paddingVertical: 2, borderRadius: 6 },
  online: { color: '#4ade80', backgroundColor: 'rgba(43,222,94,0.12)' },
  offline: { color: '#9ca3af', backgroundColor: 'rgba(255,255,255,0.08)' },
  pills: { flexDirection: 'row', gap: 8, marginTop: 10 },
  pill: { color: '#d1d5db', fontSize: 11.5, backgroundColor: '#111827', paddingHorizontal: 8, paddingVertical: 3, borderRadius: 5 },
  primaryBtn: { backgroundColor: '#2BDE5E', paddingHorizontal: 12, paddingVertical: 8, borderRadius: 7 },
  primaryBtnText: { color: '#052e16', fontWeight: '700', fontSize: 12.5 },
  secondaryBtn: { marginTop: 10, borderWidth: 1, borderColor: 'rgba(43,222,94,0.45)', borderRadius: 7, paddingVertical: 8, alignItems: 'center' },
  secondaryBtnText: { color: '#86efac', fontWeight: '600', fontSize: 12.5 },
  ghostBtn: { borderWidth: 1, borderColor: '#374151', paddingHorizontal: 10, paddingVertical: 8, borderRadius: 7 },
  ghostBtnText: { color: '#d1d5db', fontSize: 12.5 },
  error: { color: '#f87171', fontSize: 12.5, marginBottom: 8 },
  empty: { color: '#9ca3af', textAlign: 'center', marginTop: 32, lineHeight: 20 },
  modalBackdrop: { flex: 1, backgroundColor: 'rgba(0,0,0,0.8)', justifyContent: 'center', padding: 18 },
  modalCard: { backgroundColor: '#0b0f0d', borderRadius: 12, borderWidth: 1, borderColor: '#2BDE5E', padding: 18 },
  modalTitle: { color: '#fff', fontSize: 17, fontWeight: '700', marginBottom: 12 },
  toggleRow: { flexDirection: 'row', gap: 8, marginBottom: 12 },
  toggleBtn: { flex: 1, paddingVertical: 8, alignItems: 'center', borderRadius: 6, borderWidth: 1, borderColor: '#374151' },
  toggleActive: { borderColor: '#2BDE5E', backgroundColor: 'rgba(43,222,94,0.12)' },
  toggleText: { color: '#fff', fontSize: 12.5, fontWeight: '600' },
  input: { backgroundColor: '#050806', borderWidth: 1, borderColor: '#374151', borderRadius: 8, color: '#fff', padding: 10, marginBottom: 14 },
});
