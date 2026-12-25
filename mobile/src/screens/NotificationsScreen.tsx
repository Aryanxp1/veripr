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
import type { NotificationRecord } from '../types/contracts';

export default function NotificationsScreen({
  client,
  onOpenRun,
}: {
  client: VeriPRCloudClient;
  onOpenRun: (runId: string) => void;
}) {
  const [items, setItems] = useState<NotificationRecord[]>([]);
  const [refreshing, setRefreshing] = useState(false);
  const [err, setErr] = useState('');

  const load = useCallback(async () => {
    setRefreshing(true);
    setErr('');
    try {
      setItems(await client.listNotifications());
    } catch (e) {
      setErr(e instanceof Error ? e.message : 'Failed to load notifications');
    } finally {
      setRefreshing(false);
    }
  }, [client]);

  useEffect(() => {
    load();
  }, [load]);

  async function handleTap(n: NotificationRecord) {
    if (!n.read) {
      await client.markNotificationRead(n.notification_id).catch(() => {});
      setItems((prev) => prev.map((x) => (x.notification_id === n.notification_id ? { ...x, read: true } : x)));
    }
    if (n.run_id) onOpenRun(n.run_id);
  }

  return (
    <View style={styles.root}>
      <Text style={styles.title}>Notifications</Text>
      {err ? <Text style={styles.error}>{err}</Text> : null}
      <FlatList
        data={items}
        keyExtractor={(n) => n.notification_id}
        refreshControl={<RefreshControl refreshing={refreshing} onRefresh={load} tintColor="#2BDE5E" />}
        ListEmptyComponent={<Text style={styles.empty}>All caught up.</Text>}
        renderItem={({ item }) => (
          <TouchableOpacity
            style={[styles.card, !item.read && styles.unread]}
            onPress={() => handleTap(item)}
            accessibilityRole="button"
            accessibilityLabel={item.title}
          >
            <Text style={styles.nTitle}>{item.title}</Text>
            <Text style={styles.nBody}>{item.body}</Text>
            <Text style={styles.nMeta}>
              {item.push_sent ? 'Push sent' : 'In-app'} · {item.created_at.slice(0, 19).replace('T', ' ')}
            </Text>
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
  unread: { borderColor: '#2BDE5E' },
  nTitle: { color: '#fff', fontSize: 14.5, fontWeight: '600' },
  nBody: { color: '#d1d5db', fontSize: 12.5, marginTop: 4 },
  nMeta: { color: '#6b7280', fontSize: 11, marginTop: 6 },
  error: { color: '#f87171', fontSize: 12, marginBottom: 8 },
  empty: { color: '#9ca3af', textAlign: 'center', marginTop: 32 },
});
