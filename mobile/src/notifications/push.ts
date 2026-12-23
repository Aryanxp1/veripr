import { Platform } from 'react-native';
import * as Notifications from 'expo-notifications';
import type { VeriPRCloudClient } from '../api/client';

Notifications.setNotificationHandler({
  handleNotification: async () => ({
    shouldShowAlert: true,
    shouldPlaySound: true,
    shouldSetBadge: true,
  }),
});

export async function registerForPushNotifications(
  client: VeriPRCloudClient,
  deviceId: string,
): Promise<{ registered: boolean; reason?: string }> {
  try {
    const { status: existing } = await Notifications.getPermissionsAsync();
    let finalStatus = existing;
    if (existing !== 'granted') {
      const res = await Notifications.requestPermissionsAsync();
      finalStatus = res.status;
    }
    if (finalStatus !== 'granted') {
      return { registered: false, reason: 'Notification permission denied.' };
    }
    const tokenRes = await Notifications.getExpoPushTokenAsync();
    const token = tokenRes.data;
    if (!token) {
      return { registered: false, reason: 'No Expo push token available.' };
    }
    await client.registerPushToken(token, Platform.OS === 'ios' ? 'ios' : 'android', deviceId);
    return { registered: true };
  } catch (err) {
    return {
      registered: false,
      reason: err instanceof Error ? err.message : 'Push registration unavailable on this runtime.',
    };
  }
}
