import 'react-native-gesture-handler';
import React, { useEffect, useMemo, useState } from 'react';
import { ActivityIndicator, StyleSheet } from 'react-native';
import { StatusBar } from 'expo-status-bar';
import {
  DarkTheme,
  NavigationContainer,
  type NavigatorScreenParams,
} from '@react-navigation/native';
import { createBottomTabNavigator, type BottomTabScreenProps } from '@react-navigation/bottom-tabs';
import { createNativeStackNavigator, type NativeStackScreenProps } from '@react-navigation/native-stack';
import { GestureHandlerRootView } from 'react-native-gesture-handler';
import { SafeAreaProvider } from 'react-native-safe-area-context';
import { VeriPRCloudClient } from './src/api/client';
import DevicesScreen from './src/screens/DevicesScreen';
import JobsScreen from './src/screens/JobsScreen';
import NotificationsScreen from './src/screens/NotificationsScreen';
import PairScreen from './src/screens/PairScreen';
import RunDetailScreen from './src/screens/RunDetailScreen';
import RunsScreen from './src/screens/RunsScreen';
import { registerForPushNotifications } from './src/notifications/push';
import { clearCredentials, loadCredentials } from './src/storage/secure';
import type { StoredPairingCredentials } from './src/types/contracts';

type RunsStackParamList = {
  RunsList: undefined;
  RunDetail: { runId: string };
};

type RootTabParamList = {
  Devices: undefined;
  Jobs: undefined;
  Runs: NavigatorScreenParams<RunsStackParamList>;
  Alerts: undefined;
};

const Tab = createBottomTabNavigator<RootTabParamList>();
const RunsStack = createNativeStackNavigator<RunsStackParamList>();

const navTheme = {
  ...DarkTheme,
  colors: {
    ...DarkTheme.colors,
    background: '#000000',
    card: '#0b0f0d',
    border: '#1f2937',
    primary: '#2BDE5E',
    text: '#ffffff',
  },
};

function RunsListScreen({
  client,
  navigation,
}: NativeStackScreenProps<RunsStackParamList, 'RunsList'> & { client: VeriPRCloudClient }) {
  return <RunsScreen client={client} onSelectRun={(runId) => navigation.navigate('RunDetail', { runId })} />;
}

function RunDetailRoute({
  client,
  navigation,
  route,
}: NativeStackScreenProps<RunsStackParamList, 'RunDetail'> & { client: VeriPRCloudClient }) {
  return <RunDetailScreen client={client} runId={route.params.runId} onBack={() => navigation.goBack()} />;
}

function RunsStackScreen({ client }: { client: VeriPRCloudClient }) {
  return (
    <RunsStack.Navigator screenOptions={{ headerShown: false, contentStyle: { backgroundColor: '#000' } }}>
      <RunsStack.Screen name="RunsList">
        {(props) => <RunsListScreen {...props} client={client} />}
      </RunsStack.Screen>
      <RunsStack.Screen name="RunDetail">
        {(props) => <RunDetailRoute {...props} client={client} />}
      </RunsStack.Screen>
    </RunsStack.Navigator>
  );
}

function openRun(navigation: BottomTabScreenProps<RootTabParamList>['navigation'], runId: string) {
  navigation.navigate('Runs', { screen: 'RunDetail', params: { runId } });
}

function SignedInApp({
  client,
  onUnpair,
}: {
  client: VeriPRCloudClient;
  onUnpair: () => void;
}) {
  return (
    <Tab.Navigator
      screenOptions={{
        headerShown: false,
        tabBarStyle: { backgroundColor: '#0b0f0d', borderTopColor: '#1f2937' },
        tabBarActiveTintColor: '#2BDE5E',
        tabBarInactiveTintColor: '#9ca3af',
        tabBarLabelStyle: { fontSize: 12.5, fontWeight: '600' },
      }}
    >
      <Tab.Screen name="Devices" options={{ tabBarAccessibilityLabel: 'Devices' }}>
        {({ navigation }) => (
          <DevicesScreen
            client={client}
            onJobCreated={() => navigation.navigate('Jobs')}
            onUnpair={onUnpair}
          />
        )}
      </Tab.Screen>
      <Tab.Screen name="Jobs" options={{ tabBarAccessibilityLabel: 'Jobs' }}>
        {({ navigation }) => (
          <JobsScreen client={client} onOpenRun={(runId) => openRun(navigation, runId)} />
        )}
      </Tab.Screen>
      <Tab.Screen name="Runs" options={{ tabBarAccessibilityLabel: 'Runs' }}>
        {() => <RunsStackScreen client={client} />}
      </Tab.Screen>
      <Tab.Screen name="Alerts" options={{ tabBarAccessibilityLabel: 'Notifications' }}>
        {({ navigation }) => (
          <NotificationsScreen client={client} onOpenRun={(runId) => openRun(navigation, runId)} />
        )}
      </Tab.Screen>
    </Tab.Navigator>
  );
}

export default function App() {
  const [booting, setBooting] = useState(true);
  const [creds, setCreds] = useState<StoredPairingCredentials | null>(null);

  useEffect(() => {
    loadCredentials()
      .then(setCreds)
      .finally(() => setBooting(false));
  }, []);

  const client = useMemo(
    () => (creds ? new VeriPRCloudClient(creds.cloudUrl, creds.deviceToken) : null),
    [creds],
  );

  useEffect(() => {
    if (!client || !creds) return;
    void registerForPushNotifications(client, creds.deviceId);
  }, [client, creds]);

  async function handleUnpair() {
    await clearCredentials();
    setCreds(null);
  }

  return (
    <GestureHandlerRootView style={styles.root}>
      <SafeAreaProvider>
        <StatusBar style="light" />
        {booting ? (
          <ActivityIndicator color="#2BDE5E" style={styles.boot} />
        ) : !creds || !client ? (
          <PairScreen onPaired={setCreds} />
        ) : (
          <NavigationContainer theme={navTheme}>
            <SignedInApp client={client} onUnpair={handleUnpair} />
          </NavigationContainer>
        )}
      </SafeAreaProvider>
    </GestureHandlerRootView>
  );
}

const styles = StyleSheet.create({
  root: { flex: 1, backgroundColor: '#000' },
  boot: { flex: 1 },
});
