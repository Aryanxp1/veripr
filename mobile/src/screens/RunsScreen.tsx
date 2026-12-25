import React, { useCallback, useEffect, useState } from 'react';
import {
  FlatList,
  RefreshControl,
  StyleSheet,
  Text,
  TouchableOpacity,
  View,
} from 'react-native';
import type { VeriPRCloudClient } from '../api/client';
import type { SyncedRunPayload } from '../types/contracts';

export default function RunsScreen({
  client,
  onSelectRun,
}: {
  client: VeriPRCloudClient;
  onSelectRun: (runId: string) => void;
}) {
  const [runs, setRuns] = useState<SyncedRunPayload[]>([]);
  const [refreshing, setRefreshing] = useState(false);
  const [err, setErr] = useState('');

  const load = useCallback(async () => {
    setRefreshing(true);
    setErr('');
    try {
      setRuns(await client.listRuns());
    } catch (e) {
      setErr(e instanceof Error ? e.message : 'Failed to load runs');
    } finally {
      setRefreshing(false);
    }
  }, [client]);

  useEffect(() => {
    load();
  }, [load]);

  return (
    <View style={styles.root}>
      <Text style={styles.title}>Synced Reviews</Text>
      {err ? <Text style={styles.error}>{err}</Text> : null}
      <FlatList
        data={runs}
        keyExtractor={(r) => r.run_id}
        refreshControl={<RefreshControl refreshing={refreshing} onRefresh={load} tintColor="#2BDE5E" />}
        ListEmptyComponent={<Text style={styles.empty}>No synced review runs yet.</Text>}
        renderItem={({ item }) => (
          <TouchableOpacity
            style={styles.card}
            onPress={() => onSelectRun(item.run_id)}
            accessibilityRole="button"
            accessibilityLabel={`Open run ${item.repo_name} ${item.target_label}`}
          >
            <View style={styles.row}>
              <Text style={styles.repo}>{item.repo_name}</Text>
              <Text style={styles.model}>{item.model}</Text>
            </View>
            <Text style={styles.meta}>{item.target_label} · {item.device_id}</Text>
            <View style={styles.counts}>
              <Text style={styles.ok}>✓ {item.verified_count} verified</Text>
              <Text style={styles.quar}>✕ {item.quarantined_count} quarantined</Text>
              <Text style={styles.tok}>{item.total_tokens.toLocaleString()} tok</Text>
            </View>
          </TouchableOpacity>
        )}
      />
    </View>
  );
}

const styles = StyleSheet.create({
  root: { flex: 1, backgroundColor: '#000', padding: 14 },
  title: { color: '#fff', fontSize: 19, fontWeight: '700', marginBottom: 12 },
  card: { backgroundColor: '#0b0f0d', borderWidth: 1, borderColor: '#1f2937', borderRadius: 10, padding: 14, marginBottom: 10 },
  row: { flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center' },
  repo: { color: '#fff', fontSize: 15, fontWeight: '600' },
  model: { color: '#86efac', fontSize: 11.5 },
  meta: { color: '#9ca3af', fontSize: 12, marginTop: 4 },
  counts: { flexDirection: 'row', gap: 14, marginTop: 8 },
  ok: { color: '#4ade80', fontSize: 12.5, fontWeight: '600' },
  quar: { color: '#fbbf24', fontSize: 12.5 },
  tok: { color: '#9ca3af', fontSize: 12 },
  error: { color: '#f87171', fontSize: 12, marginBottom: 8 },
  empty: { color: '#9ca3af', textAlign: 'center', marginTop: 32 },
});
