import * as SecureStore from 'expo-secure-store';
import type { StoredPairingCredentials } from '../types/contracts';

const CREDS_KEY = 'veripr_pairing_credentials_v1';

export async function saveCredentials(creds: StoredPairingCredentials): Promise<void> {
  await SecureStore.setItemAsync(CREDS_KEY, JSON.stringify(creds), {
    keychainAccessible: SecureStore.WHEN_UNLOCKED_THIS_DEVICE_ONLY,
  });
}

export async function loadCredentials(): Promise<StoredPairingCredentials | null> {
  const raw = await SecureStore.getItemAsync(CREDS_KEY);
  if (!raw) return null;
  try {
    const parsed = JSON.parse(raw) as Partial<StoredPairingCredentials>;
    if (!parsed.cloudUrl || !parsed.deviceId || !parsed.deviceToken) {
      return null;
    }
    return {
      cloudUrl: parsed.cloudUrl,
      deviceId: parsed.deviceId,
      ownerId: parsed.ownerId || '',
      deviceToken: parsed.deviceToken,
    };
  } catch {
    return null;
  }
}

export async function clearCredentials(): Promise<void> {
  await SecureStore.deleteItemAsync(CREDS_KEY);
}
