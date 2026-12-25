import React, { useCallback, useEffect, useRef, useState } from 'react';
import {
  FlatList,
  RefreshControl,
  StyleSheet,
  Text,
  TouchableOpacity,
  View,
} from 'react-native';
import type { VeriPRCloudClient } from '../api/client';
import type { JobRecord } from '../types/contracts';

export default function JobsScreen({
  client,
  onOpenRun,
}: {
  client: VeriPRCloudClient;
  onOpenRun: (runId: string) => void;
}) {
  const [jobs, setJobs] = useState<JobRecord[]>([]);
  const [refreshing, setRefreshing] = useState(false);
  const [err, setErr] = useState('');
  const loadSeq = useRef(0);

  const load = useCallback(async (quiet = false) => {
    const seq = ++loadSeq.current;
    if (!quiet) setRefreshing(true);
    if (!quiet) setErr('');
    try {
      const next = await client.listJobs();
      if (seq !== loadSeq.current) return;
      setJobs(next);
      setErr('');
    } catch (e) {
      if (seq !== loadSeq.current) return;
      setErr(e instanceof Error ? e.message : 'Failed to load jobs');
    } finally {
      if (seq === loadSeq.current && !quiet) setRefreshing(false);
    }
  }, [client]);

  useEffect(() => {
    load();
    const timer = setInterval(() => {
      void load(true);
    }, 5000);
    let socket: WebSocket | null = null;
    try {
      socket = client.openClientSocket();
      socket.onmessage = () => {
        void load(true);
      };
    } catch {
      socket = null;
    }
    return () => {
      loadSeq.current += 1;
      clearInterval(timer);
      socket?.close();
    };
  }, [client, load]);

  async function handleCancel(jobId: string) {
    try {
      await client.cancelJob(jobId);
      await load(true);
    } catch (e) {
      setErr(e instanceof Error ? e.message : 'Cancel failed');
    }
  }

  return (
    <View style={styles.root}>
      <Text style={styles.title}>Jobs &amp; Progress</Text>
      {err ? <Text style={styles.error}>{err}</Text> : null}
      <FlatList
        data={jobs}
        keyExtractor={(j) => j.job_id}
        refreshControl={<RefreshControl refreshing={refreshing} onRefresh={() => { void load(); }} tintColor="#2BDE5E" />}
        ListEmptyComponent={<Text style={styles.empty}>No jobs queued yet.</Text>}
        renderItem={({ item }) => {
          const lastEv = item.events[item.events.length - 1];
          const isActive = item.status === 'queued' || item.status === 'dispatched' || item.status === 'running';
          return (
            <View style={styles.card}>
              <View style={styles.row}>
                <Text style={styles.jobType}>{item.job_type}</Text>
                <Text style={[styles.badge, item.status === 'completed' ? styles.ok : item.status === 'failed' ? styles.fail : styles.warn]}>
                  {item.status.toUpperCase()}
                </Text>
              </View>
              <Text style={styles.meta}>
                {item.execution_target} · {item.job_id}
              </Text>
              {lastEv ? <Text style={styles.eventText}>{lastEv.message}</Text> : null}
              {item.error ? <Text style={styles.error}>{item.error}</Text> : null}
              <View style={[styles.row, { marginTop: 8 }]}>
                {item.result_run_id ? (
                  <TouchableOpacity
                    style={styles.openBtn}
                    onPress={() => onOpenRun(item.result_run_id!)}
                    accessibilityRole="button"
                    accessibilityLabel={`View synced run ${item.result_run_id}`}
                  >
                    <Text style={styles.openBtnText}>View Synced Run →</Text>
                  </TouchableOpacity>
                ) : (
                  <View />
                )}
                {isActive ? (
                  <TouchableOpacity
                    style={styles.cancelBtn}
                    onPress={() => handleCancel(item.job_id)}
                    accessibilityRole="button"
                    accessibilityLabel={`Cancel job ${item.job_id}`}
                  >
                    <Text style={styles.cancelBtnText}>Cancel</Text>
                  </TouchableOpacity>
                ) : null}
              </View>
            </View>
          );
        }}
      />
    </View>
  );
}

const styles = StyleSheet.create({
  root: { flex: 1, backgroundColor: '#000', padding: 14 },
  title: { color: '#fff', fontSize: 19, fontWeight: '700', marginBottom: 12 },
  card: { backgroundColor: '#0b0f0d', borderWidth: 1, borderColor: '#1f2937', borderRadius: 10, padding: 14, marginBottom: 10 },
  row: { flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center' },
  jobType: { color: '#fff', fontSize: 14.5, fontWeight: '600' },
  meta: { color: '#9ca3af', fontSize: 11.5, marginTop: 3 },
  eventText: { color: '#d1d5db', fontSize: 12.5, marginTop: 6 },
  badge: { fontSize: 10.5, fontWeight: '700', paddingHorizontal: 7, paddingVertical: 2, borderRadius: 5 },
  ok: { color: '#4ade80', backgroundColor: 'rgba(43,222,94,0.12)' },
  fail: { color: '#f87171', backgroundColor: 'rgba(239,68,68,0.14)' },
  warn: { color: '#fbbf24', backgroundColor: 'rgba(245,158,11,0.14)' },
  openBtn: { backgroundColor: '#2BDE5E', paddingHorizontal: 10, paddingVertical: 6, borderRadius: 6 },
  openBtnText: { color: '#052e16', fontWeight: '700', fontSize: 12 },
  cancelBtn: { borderWidth: 1, borderColor: '#ef4444', paddingHorizontal: 10, paddingVertical: 6, borderRadius: 6 },
  cancelBtnText: { color: '#f87171', fontSize: 12 },
  error: { color: '#f87171', fontSize: 12, marginTop: 4 },
  empty: { color: '#9ca3af', textAlign: 'center', marginTop: 32 },
});
