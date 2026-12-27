import * as ed from '@noble/ed25519';
import { sha512 } from '@noble/hashes/sha512';
import * as LocalAuthentication from 'expo-local-authentication';
import * as SecureStore from 'expo-secure-store';
import { NativeModules } from 'react-native';

ed.etc.sha512Sync = (...m) => sha512(ed.etc.concatBytes(...m));

const APPROVAL_PRIV_KEY_SLOT = 'veripr_approval_ed25519_priv_hex';
const NATIVE_KEY_ALIAS = 'veripr.approval.p256.v1';
const ED25519_SPKI_PREFIX = new Uint8Array([
  0x30, 0x2a, 0x30, 0x05, 0x06, 0x03, 0x2b, 0x65, 0x70, 0x03, 0x21, 0x00,
]);

export type MobileApprovalStorageTier =
  | 'os_hardware_keystore_non_exportable'
  | 'os_secure_store_exportable_js';

export type MobileApprovalAlgorithm = 'ES256' | 'EdDSA';

export interface MobileApprovalKeySecurityProfile {
  storageTier: MobileApprovalStorageTier;
  algorithm: MobileApprovalAlgorithm;
  hardwareBacked: boolean;
  nonExportable: boolean;
  biometricPromptEnforced: true;
  platformLimitations: string[];
}

export interface NativeHardwareKeystoreCapabilities {
  hardwareBacked: boolean;
  nonExportable: boolean;
  strongBox?: boolean;
  secureEnclave?: boolean;
  algorithm?: 'ES256';
}

export interface NativeHardwareKeystoreBridge {
  getCapabilities(): Promise<NativeHardwareKeystoreCapabilities>;
  generateSigningKey(alias: string): Promise<{ publicKeyPem: string; algorithm: 'ES256' }>;
  signWithBiometric(
    alias: string,
    messageB64: string,
    promptMessage: string,
  ): Promise<{ signatureB64Url: string }>;
}

export const MOBILE_APPROVAL_KEY_SECURITY_PROFILE: MobileApprovalKeySecurityProfile = {
  storageTier: 'os_secure_store_exportable_js',
  algorithm: 'EdDSA',
  hardwareBacked: false,
  nonExportable: false,
  biometricPromptEnforced: true,
  platformLimitations: [
    'expo-secure-store stores encrypted bytes retrieved into JavaScript memory for @noble/ed25519 signing.',
    'Keys are not hardware-bound non-exportable StrongBox (Android) or Secure Enclave (iOS) signing keys.',
    'A compromised app process or rooted/jailbroken device with active biometric unlock could extract the key material.',
  ],
};

function resolveNativeBridge(explicit?: NativeHardwareKeystoreBridge | null): NativeHardwareKeystoreBridge | null {
  if (explicit !== undefined) {
    return explicit;
  }
  const mods = NativeModules as Record<string, unknown> | undefined;
  const candidate = mods?.VeriPRHardwareKeystore as Partial<NativeHardwareKeystoreBridge> | undefined;
  if (
    candidate &&
    typeof candidate.getCapabilities === 'function' &&
    typeof candidate.generateSigningKey === 'function' &&
    typeof candidate.signWithBiometric === 'function'
  ) {
    return candidate as NativeHardwareKeystoreBridge;
  }
  return null;
}

async function resolveVerifiedHardwareBridge(
  explicit?: NativeHardwareKeystoreBridge | null,
): Promise<{ bridge: NativeHardwareKeystoreBridge; profile: MobileApprovalKeySecurityProfile } | null> {
  const bridge = resolveNativeBridge(explicit);
  if (!bridge) {
    return null;
  }
  try {
    const caps = await bridge.getCapabilities();
    if (caps?.hardwareBacked === true && caps?.nonExportable === true) {
      const limitations: string[] = [];
      if (!caps.strongBox && !caps.secureEnclave) {
        limitations.push('Hardware-backed TEE keystore active (StrongBox / Secure Enclave not reported).');
      }
      return {
        bridge,
        profile: {
          storageTier: 'os_hardware_keystore_non_exportable',
          algorithm: 'ES256',
          hardwareBacked: true,
          nonExportable: true,
          biometricPromptEnforced: true,
          platformLimitations: limitations,
        },
      };
    }
  } catch {
    return null;
  }
  return null;
}

export function getMobileApprovalKeySecurityProfile(): MobileApprovalKeySecurityProfile {
  return {
    ...MOBILE_APPROVAL_KEY_SECURITY_PROFILE,
    platformLimitations: [...MOBILE_APPROVAL_KEY_SECURITY_PROFILE.platformLimitations],
  };
}

export async function getActiveMobileApprovalKeySecurityProfile(
  nativeBridge?: NativeHardwareKeystoreBridge | null,
): Promise<MobileApprovalKeySecurityProfile> {
  const active = await resolveVerifiedHardwareBridge(nativeBridge);
  if (active) {
    return active.profile;
  }
  return getMobileApprovalKeySecurityProfile();
}

function secureStoreOptions(promptMessage: string): SecureStore.SecureStoreOptions {
  const opts: SecureStore.SecureStoreOptions = {
    requireAuthentication: true,
    authenticationPrompt: promptMessage,
  };
  if (typeof SecureStore.WHEN_PASSCODE_SET_THIS_DEVICE_ONLY !== 'undefined') {
    opts.keychainAccessible = SecureStore.WHEN_PASSCODE_SET_THIS_DEVICE_ONLY;
  }
  return opts;
}

function bytesToBase64(bytes: Uint8Array): string {
  const alphabet = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
  let out = '';
  for (let i = 0; i < bytes.length; i += 3) {
    const a = bytes[i];
    const b = i + 1 < bytes.length ? bytes[i + 1] : 0;
    const c = i + 2 < bytes.length ? bytes[i + 2] : 0;
    const n = (a << 16) | (b << 8) | c;
    out += alphabet[(n >> 18) & 63];
    out += alphabet[(n >> 12) & 63];
    out += i + 1 < bytes.length ? alphabet[(n >> 6) & 63] : '=';
    out += i + 2 < bytes.length ? alphabet[n & 63] : '=';
  }
  return out;
}

function bytesToB64url(bytes: Uint8Array): string {
  return bytesToBase64(bytes).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/g, '');
}

function bytesToHex(bytes: Uint8Array): string {
  return Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
}

function hexToBytes(hex: string): Uint8Array {
  const clean = hex.trim();
  const out = new Uint8Array(clean.length / 2);
  for (let i = 0; i < out.length; i += 1) {
    out[i] = parseInt(clean.slice(i * 2, i * 2 + 2), 16);
  }
  return out;
}

function utf8Bytes(text: string): Uint8Array {
  if (typeof TextEncoder !== 'undefined') {
    return new TextEncoder().encode(text);
  }
  const encoded = unescape(encodeURIComponent(text));
  const out = new Uint8Array(encoded.length);
  for (let i = 0; i < encoded.length; i += 1) {
    out[i] = encoded.charCodeAt(i);
  }
  return out;
}

export function ed25519PublicKeyToPem(rawPub: Uint8Array): string {
  if (rawPub.length !== 32) {
    throw new Error('Ed25519 public key must be 32 bytes.');
  }
  const spki = new Uint8Array(ED25519_SPKI_PREFIX.length + rawPub.length);
  spki.set(ED25519_SPKI_PREFIX, 0);
  spki.set(rawPub, ED25519_SPKI_PREFIX.length);
  const b64 = bytesToBase64(spki);
  const lines = b64.match(/.{1,64}/g) || [b64];
  return `-----BEGIN PUBLIC KEY-----\n${lines.join('\n')}\n-----END PUBLIC KEY-----`;
}

export async function requireBiometricHardware(): Promise<void> {
  const hasHardware = await LocalAuthentication.hasHardwareAsync();
  if (!hasHardware) {
    throw new Error('Biometric hardware is unavailable; fail-closed approval requires biometric authentication.');
  }
  const enrolled = await LocalAuthentication.isEnrolledAsync();
  if (!enrolled) {
    throw new Error('No biometric credentials are enrolled on this device; enable Face ID / fingerprint first.');
  }
}

export async function generateAndStoreBiometricApprovalKey(
  nativeBridge?: NativeHardwareKeystoreBridge | null,
): Promise<{
  publicKeyPem: string;
  algorithm: MobileApprovalAlgorithm;
  securityProfile: MobileApprovalKeySecurityProfile;
}> {
  await requireBiometricHardware();
  const active = await resolveVerifiedHardwareBridge(nativeBridge);
  if (active) {
    const nativeRes = await active.bridge.generateSigningKey(NATIVE_KEY_ALIAS);
    return {
      publicKeyPem: nativeRes.publicKeyPem,
      algorithm: 'ES256',
      securityProfile: active.profile,
    };
  }
  const priv = ed.utils.randomPrivateKey();
  try {
    const pub = ed.getPublicKey(priv);
    await SecureStore.setItemAsync(
      APPROVAL_PRIV_KEY_SLOT,
      bytesToHex(priv),
      secureStoreOptions('Protect your VeriPR approval signing key'),
    );
    return {
      publicKeyPem: ed25519PublicKeyToPem(pub),
      algorithm: 'EdDSA',
      securityProfile: getMobileApprovalKeySecurityProfile(),
    };
  } finally {
    priv.fill(0);
  }
}

export async function signApprovalWithBiometric(
  canonicalMessage: string,
  credentialId: string,
  promptMessage: string,
  nativeBridge?: NativeHardwareKeystoreBridge | null,
): Promise<{
  proof_type: 'device_key';
  credential_id: string;
  signature_b64: string;
  user_presence_confirmed: true;
  confirmation_method: 'biometric';
}> {
  await requireBiometricHardware();
  const active = await resolveVerifiedHardwareBridge(nativeBridge);
  if (active) {
    const msgB64 = bytesToBase64(utf8Bytes(canonicalMessage));
    const nativeSig = await active.bridge.signWithBiometric(NATIVE_KEY_ALIAS, msgB64, promptMessage);
    if (!nativeSig?.signatureB64Url) {
      throw new Error('Native hardware keystore returned an empty signature; patch approval refused.');
    }
    return {
      proof_type: 'device_key',
      credential_id: credentialId,
      signature_b64: nativeSig.signatureB64Url,
      user_presence_confirmed: true,
      confirmation_method: 'biometric',
    };
  }
  const auth = await LocalAuthentication.authenticateAsync({
    promptMessage,
    cancelLabel: 'Cancel',
    disableDeviceFallback: true,
  });
  if (!auth.success) {
    throw new Error('Biometric confirmation failed or was cancelled; patch approval refused.');
  }
  const privHex = await SecureStore.getItemAsync(
    APPROVAL_PRIV_KEY_SLOT,
    secureStoreOptions(promptMessage),
  );
  if (!privHex) {
    throw new Error('Device approval signing key not found in secure storage; re-pair this device.');
  }
  const privBytes = hexToBytes(privHex);
  try {
    const sig = ed.sign(utf8Bytes(canonicalMessage), privBytes);
    return {
      proof_type: 'device_key',
      credential_id: credentialId,
      signature_b64: bytesToB64url(sig),
      user_presence_confirmed: true,
      confirmation_method: 'biometric',
    };
  } finally {
    privBytes.fill(0);
  }
}
