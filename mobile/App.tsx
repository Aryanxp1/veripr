import React, { useEffect, useMemo, useState } from 'react';
import { ActivityIndicator, SafeAreaView, StyleSheet, Text, TouchableOpacity, View } from 'react-native';
import { StatusBar } from 'expo-status-bar';
import { VeriPRCloudClient } from './src/api/client';
import DevicesScreen from './src/screens/DevicesScreen';
import JobsScreen from './src/screens/JobsScreen';
import NotificationsScreen from './src/screens/NotificationsScreen';
import PairScreen from './src/screens/PairScreen';
import RunDetailScreen from './src/screens/RunDetailScreen';
import RunsScreen from './src/screens/RunsScreen';
import { clearCredentials, loadCredentials } from './src/storage/secure';
import type { StoredPairingCredentials } from './src/types/contracts';

type Tab = 'devices' | 'jobs' | 'runs' | 'notifications';

export default function App() {
  const [booting, setBooting] = useState(true);
  const [creds, setCreds] = useState<StoredPairingCredentials | null>(null);
  const [tab, setTab] = useState<Tab>('devices');
  const [selectedRunId, setSelectedRunId] = useState<string | null>(null);

  useEffect(() => {
    loadCredentials()
      .then(setCreds)
      .finally(() => setBooting(false));
  }, []);

  const client = useMemo(
    () => (creds ? new VeriPRCloudClient(creds.cloudUrl, creds.deviceToken) : null),
    [creds],
  );

  async function handleUnpair() {
    await clearCredentials();
    setCreds(null);
    setSelectedRunId(null);
    setTab('devices');
  }

  if (booting) {
    return (
      <SafeAreaView style={styles.boot}>
        <ActivityIndicator color="#2BDE5E" />
      </SafeAreaView>
    );
  }

  if (!creds || !client) {
    return (
      <SafeAreaView style={styles.root}>
        <StatusBar style="light" />
        <PairScreen onPaired={setCreds} />
      </SafeAreaView>
    );
  }

  function openRun(runId: string) {
    setSelectedRunId(runId);
    setTab('runs');
  }

  return (
    <SafeAreaView style={styles.root}>
      <StatusBar style="light" />
      <View style={styles.content}>
        {tab === 'devices' && (
          <DevicesScreen
            client={client}
            onJobCreated={() => setTab('jobs')}
            onUnpair={handleUnpair}
          />
        )}
        {tab === 'jobs' && <JobsScreen client={client} onOpenRun={openRun} />}
        {tab === 'runs' && (
          selectedRunId ? (
            <RunDetailScreen
              client={client}
              runId={selectedRunId}
              onBack={() => setSelectedRunId(null)}
            />
          ) : (
            <RunsScreen client={client} onSelectRun={setSelectedRunId} />
          )
        )}
        {tab === 'notifications' && (
          <NotificationsScreen client={client} onOpenRun={openRun} />
        )}
      </View>

      <View style={styles.tabBar}>
        {(['devices', 'jobs', 'runs', 'notifications'] as Tab[]).map((key) => (
          <TouchableOpacity
            key={key}
            style={styles.tabItem}
            onPress={() => {
              if (key !== 'runs') setSelectedRunId(null);
              setTab(key);
            }}
          >
            <Text style={[styles.tabLabel, tab === key && styles.tabActive]}>
              {key === 'notifications' ? 'Alerts' : key.charAt(0).toUpperCase() + key.slice(1)}
            </Text>
          </TouchableOpacity>
        ))}
      </View>
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  root: { flex: 1, backgroundColor: '#000' },
  boot: { flex: 1, backgroundColor: '#000', justifyContent: 'center', alignItems: 'center' },
  content: { flex: 1 },
  tabBar: {
    flexDirection: 'row',
    backgroundColor: '#0b0f0d',
    borderTopWidth: 1,
    borderTopColor: '#1f2937',
    paddingVertical: 10,
  },
  tabItem: { flex: 1, alignItems: 'center' },
  tabLabel: { color: '#9ca3af', fontSize: 12.5, fontWeight: '600' },
  tabActive: { color: '#2BDE5E' },
});
