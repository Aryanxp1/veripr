import React, { useState } from 'react';
import {
  ActivityIndicator,
  KeyboardAvoidingView,
  Platform,
  StyleSheet,
  Text,
  TextInput,
  TouchableOpacity,
  View,
} from 'react-native';
import { parsePairingInput, VeriPRCloudClient } from '../api/client';
import { registerForPushNotifications } from '../notifications/push';
import { generateAndStoreBiometricApprovalKey } from '../security/approvalKey';
import { saveCredentials } from '../storage/secure';
import type { StoredPairingCredentials } from '../types/contracts';

export default function PairScreen({
  onPaired,
}: {
  onPaired: (creds: StoredPairingCredentials) => void;
}) {
  const [cloudUrl, setCloudUrl] = useState('https://');
  const [codeOrQr, setCodeOrQr] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  async function handlePair() {
    setBusy(true);
    setError('');
    try {
      const parsed = parsePairingInput(codeOrQr, cloudUrl);
      const isHttps = parsed.cloudUrl.startsWith('https://');
      const isDevLoopback =
        typeof __DEV__ !== 'undefined' &&
        __DEV__ &&
        /^http:\/\/(127\.0\.0\.1|localhost)(:\d+)?(\/|$)/i.test(parsed.cloudUrl);
      if (!isHttps && !isDevLoopback) {
        throw new Error('Enter a valid Cloud Control Plane URL (https://...).');
      }
      if (!parsed.pairingCode) {
        throw new Error('Enter the 6-character pairing code or paste QR payload JSON.');
      }
      let approvalKey: { publicKeyPem: string; algorithm: string; requireBiometric: boolean; label: string } | undefined;
      try {
        const gen = await generateAndStoreBiometricApprovalKey();
        approvalKey = {
          publicKeyPem: gen.publicKeyPem,
          algorithm: gen.algorithm,
          requireBiometric: true,
          label: `${Platform.OS} biometric key`,
        };
      } catch {
        // Pairing still succeeds for read-only/monitoring; patch approval will fail closed without a biometric key.
        approvalKey = undefined;
      }
      const res = await VeriPRCloudClient.completePairing(parsed.cloudUrl, parsed.pairingCode, fetch, approvalKey);
      const creds: StoredPairingCredentials = {
        cloudUrl: parsed.cloudUrl,
        deviceId: res.device.device_id,
        ownerId: res.device.owner_id,
        deviceToken: res.device_token,
      };
      await saveCredentials(creds);
      const client = new VeriPRCloudClient(creds.cloudUrl, creds.deviceToken);
      await registerForPushNotifications(client, creds.deviceId);
      onPaired(creds);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Pairing failed');
    } finally {
      setBusy(false);
    }
  }

  return (
    <KeyboardAvoidingView
      style={styles.root}
      behavior={Platform.OS === 'ios' ? 'padding' : undefined}
    >
      <View style={styles.card}>
        <Text style={styles.brand}>VeriPR Companion</Text>
        <Text style={styles.sub}>
          Pair with your VeriPR Cloud Control Plane using a single-use code generated in Studio → Setup &amp; Pairing.
        </Text>
        <Text style={styles.sub}>
          Approval key notice: mobile approval keys use biometric-gated OS SecureStore (expo-secure-store) with JS-side Ed25519 signing — not non-exportable StrongBox or Secure Enclave hardware keys.
        </Text>

        <Text style={styles.label}>CLOUD CONTROL PLANE URL</Text>
        <TextInput
          style={styles.input}
          value={cloudUrl}
          onChangeText={setCloudUrl}
          autoCapitalize="none"
          autoCorrect={false}
          placeholder="https://your-veripr.onrender.com"
          placeholderTextColor="#6b7280"
          accessibilityLabel="Cloud control plane URL"
        />

        <Text style={styles.label}>PAIRING CODE OR QR PAYLOAD JSON</Text>
        <TextInput
          style={[styles.input, styles.codeInput]}
          value={codeOrQr}
          onChangeText={setCodeOrQr}
          autoCapitalize="characters"
          autoCorrect={false}
          placeholder="AB12CD or {&quot;pairing_code&quot;:...}"
          placeholderTextColor="#6b7280"
          multiline
          accessibilityLabel="Pairing code or QR payload"
        />

        {error ? <Text style={styles.error}>{error}</Text> : null}

        <TouchableOpacity
          style={styles.btn}
          onPress={handlePair}
          disabled={busy}
          accessibilityRole="button"
          accessibilityLabel="Pair device securely"
        >
          {busy ? (
            <ActivityIndicator color="#052e16" />
          ) : (
            <Text style={styles.btnText}>Pair Device Securely</Text>
          )}
        </TouchableOpacity>
        <Text style={styles.footnote}>
          Device tokens are encrypted via {Platform.OS === 'ios' ? 'iOS Keychain' : 'Android Keystore'} (expo-secure-store).
        </Text>
      </View>
    </KeyboardAvoidingView>
  );
}

const styles = StyleSheet.create({
  root: { flex: 1, backgroundColor: '#000', justifyContent: 'center', padding: 20 },
  card: {
    backgroundColor: '#0b0f0d',
    borderWidth: 1,
    borderColor: 'rgba(43,222,94,0.35)',
    borderRadius: 14,
    padding: 20,
  },
  brand: { color: '#2BDE5E', fontSize: 22, fontWeight: '700', marginBottom: 6 },
  sub: { color: '#9ca3af', fontSize: 13, lineHeight: 19, marginBottom: 18 },
  label: { color: '#9ca3af', fontSize: 11, fontWeight: '600', marginBottom: 6, letterSpacing: 0.6 },
  input: {
    backgroundColor: '#050806',
    borderWidth: 1,
    borderColor: '#1f2937',
    borderRadius: 8,
    color: '#fff',
    paddingHorizontal: 12,
    paddingVertical: 10,
    fontSize: 14,
    marginBottom: 14,
  },
  codeInput: { minHeight: 56 },
  error: { color: '#f87171', fontSize: 12.5, marginBottom: 12 },
  btn: {
    backgroundColor: '#2BDE5E',
    borderRadius: 8,
    paddingVertical: 13,
    alignItems: 'center',
    marginTop: 4,
  },
  btnText: { color: '#052e16', fontWeight: '700', fontSize: 15 },
  footnote: { color: '#6b7280', fontSize: 11, textAlign: 'center', marginTop: 14 },
});
