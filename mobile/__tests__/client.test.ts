jest.mock('react-native', () => ({ Platform: { OS: 'android' }, NativeModules: {} }));
jest.mock('expo-local-authentication', () => ({
  hasHardwareAsync: jest.fn(async () => false),
  isEnrolledAsync: jest.fn(async () => false),
  authenticateAsync: jest.fn(async () => ({ success: false })),
}));
jest.mock('expo-secure-store', () => ({
  WHEN_PASSCODE_SET_THIS_DEVICE_ONLY: 2,
  setItemAsync: jest.fn(async () => undefined),
  getItemAsync: jest.fn(async () => null),
}));

import * as LocalAuthentication from 'expo-local-authentication';
import * as SecureStore from 'expo-secure-store';
import { canApplyPatch, parsePairingInput, VeriPRCloudClient } from '../src/api/client';
import {
  ed25519PublicKeyToPem,
  generateAndStoreBiometricApprovalKey,
  getActiveMobileApprovalKeySecurityProfile,
  getMobileApprovalKeySecurityProfile,
  requireBiometricHardware,
  signApprovalWithBiometric,
  type NativeHardwareKeystoreBridge,
} from '../src/security/approvalKey';
import type { SyncedFindingSummary } from '../src/types/contracts';

function makeFinding(overrides: Partial<SyncedFindingSummary> = {}): SyncedFindingSummary {
  return {
    id: 'f-1',
    path: 'app.py',
    title: 'SQL injection',
    content: 'Use params',
    category: 'security',
    severity: 'critical',
    rule_matched: 'security_api.md',
    status: 'verified',
    check_label: 'turing',
    turing_used: true,
    faithfulness_score: 0.95,
    groundedness_score: 0.96,
    start_line: 10,
    end_line: 10,
    existing_code: 'cur.execute(f"{x}")',
    suggestion_code: 'cur.execute("?", (x,))',
    patch_diff: '--- a/app.py\n+++ b/app.py',
    patch_valid: true,
    citations: ['obs-000001'],
    human_decision: 'approved',
    sandbox_ran: true,
    sandbox_ok: true,
    sandbox_status: 'verified',
    sandbox_mode: 'docker',
    sandbox_summary: 'passed',
    filter_reason: '',
    ...overrides,
  };
}

describe('VeriPR mobile client & fail-closed guards', () => {
  test('canApplyPatch requires approved + Docker verified + ran + ok + valid patch', () => {
    expect(canApplyPatch(makeFinding())).toBe(true);
    expect(canApplyPatch(makeFinding({ human_decision: 'pending' }))).toBe(false);
    expect(canApplyPatch(makeFinding({ sandbox_mode: 'unverified' }))).toBe(false);
    expect(canApplyPatch(makeFinding({ sandbox_ok: false }))).toBe(false);
    expect(canApplyPatch(makeFinding({ sandbox_ran: false }))).toBe(false);
    expect(canApplyPatch(makeFinding({ sandbox_status: 'partially_verified' }))).toBe(false);
    expect(canApplyPatch(makeFinding({ status: 'quarantined_eval' }))).toBe(false);
  });

  test('parsePairingInput handles raw code and QR JSON', () => {
    expect(parsePairingInput('ab12cd', 'https://veripr.example/')).toEqual({
      cloudUrl: 'https://veripr.example',
      pairingCode: 'AB12CD',
    });
    expect(
      parsePairingInput(
        JSON.stringify({ cloud_url: 'https://cloud.veripr.dev/', pairing_code: 'xy89zw' }),
        '',
      ),
    ).toEqual({
      cloudUrl: 'https://cloud.veripr.dev',
      pairingCode: 'XY89ZW',
    });
  });

  test('client attaches Bearer device token and calls real cloud endpoints', async () => {
    const calls: Array<{ url: string; init?: RequestInit }> = [];
    const mockFetch = (async (url: string, init?: RequestInit) => {
      calls.push({ url, init });
      return {
        ok: true,
        status: 200,
        text: async () => JSON.stringify([]),
      } as Response;
    }) as typeof fetch;

    const client = new VeriPRCloudClient('https://cloud.example.com/', 'vprd_dev1.secret', mockFetch);
    await client.listDevices();
    await client.createJob({
      job_type: 'review_remote_pr',
      execution_target: 'remote_worker',
      pr_ref: 'octocat/hello-world#42',
    });

    expect(calls[0].url).toBe('https://cloud.example.com/api/cloud/devices');
    expect((calls[0].init?.headers as Record<string, string>).Authorization).toBe('Bearer vprd_dev1.secret');
    expect(calls[1].url).toBe('https://cloud.example.com/api/cloud/jobs');
    expect(JSON.parse(String(calls[1].init?.body)).pr_ref).toBe('octocat/hello-world#42');
    expect(client.toClientWebSocketUrl()).toBe('wss://cloud.example.com/api/cloud/ws/client');
    expect(client.clientWebSocketHeaders()).toEqual({ Authorization: 'Bearer vprd_dev1.secret' });
    const opened: Array<{ url: string; headers?: Record<string, string> }> = [];
    const OriginalSocket = global.WebSocket;
    class FakeSocket {
      constructor(url: string, _protocols?: string | string[], options?: { headers?: Record<string, string> }) {
        opened.push({ url, headers: options?.headers });
      }
    }
    // React Native accepts connection headers on the WebSocket constructor.
    global.WebSocket = FakeSocket as unknown as typeof WebSocket;
    try {
      client.openClientSocket();
    } finally {
      global.WebSocket = OriginalSocket;
    }
    expect(opened).toEqual([
      {
        url: 'wss://cloud.example.com/api/cloud/ws/client',
        headers: { Authorization: 'Bearer vprd_dev1.secret' },
      },
    ]);
  });

  test('ed25519PublicKeyToPem encodes valid SPKI PEM and biometric guard fails closed', async () => {
    const rawKey = new Uint8Array(32).fill(7);
    const pem = ed25519PublicKeyToPem(rawKey);
    expect(pem).toContain('-----BEGIN PUBLIC KEY-----');
    expect(pem).toContain('-----END PUBLIC KEY-----');
    expect(() => ed25519PublicKeyToPem(new Uint8Array(16))).toThrow(/32 bytes/i);
    await expect(requireBiometricHardware()).rejects.toThrow(/biometric/i);
  });

  test('security profile honestly discloses non-hardware JS-side SecureStore signing and enforces keychain options', async () => {
    const profile = getMobileApprovalKeySecurityProfile();
    expect(profile.storageTier).toBe('os_secure_store_exportable_js');
    expect(profile.hardwareBacked).toBe(false);
    expect(profile.nonExportable).toBe(false);
    expect(profile.biometricPromptEnforced).toBe(true);
    expect(profile.platformLimitations.length).toBeGreaterThanOrEqual(2);

    (LocalAuthentication.hasHardwareAsync as jest.Mock).mockResolvedValueOnce(true);
    (LocalAuthentication.isEnrolledAsync as jest.Mock).mockResolvedValueOnce(true);
    const generated = await generateAndStoreBiometricApprovalKey();
    expect(generated.algorithm).toBe('EdDSA');
    expect(generated.securityProfile.hardwareBacked).toBe(false);
    expect(SecureStore.setItemAsync).toHaveBeenCalledWith(
      'veripr_approval_ed25519_priv_hex',
      expect.stringMatching(/^[0-9a-f]{64}$/),
      expect.objectContaining({
        requireAuthentication: true,
        keychainAccessible: SecureStore.WHEN_PASSCODE_SET_THIS_DEVICE_ONLY,
      }),
    );
  });

  test('optional native hardware keystore bridge enables non-exportable ES256 signing without touching SecureStore', async () => {
    const fakeBridge: NativeHardwareKeystoreBridge = {
      getCapabilities: jest.fn(async () => ({
        hardwareBacked: true,
        nonExportable: true,
        strongBox: true,
        secureEnclave: false,
        algorithm: 'ES256' as const,
      })),
      generateSigningKey: jest.fn(async () => ({
        publicKeyPem: '-----BEGIN PUBLIC KEY-----\nMFkw\n-----END PUBLIC KEY-----',
        algorithm: 'ES256' as const,
      })),
      signWithBiometric: jest.fn(async () => ({ signatureB64Url: 'MEUCIQ-fake-sig' })),
    };

    const activeProfile = await getActiveMobileApprovalKeySecurityProfile(fakeBridge);
    expect(activeProfile.storageTier).toBe('os_hardware_keystore_non_exportable');
    expect(activeProfile.hardwareBacked).toBe(true);
    expect(activeProfile.nonExportable).toBe(true);
    expect(activeProfile.algorithm).toBe('ES256');

    (SecureStore.setItemAsync as jest.Mock).mockClear();
    (LocalAuthentication.hasHardwareAsync as jest.Mock).mockResolvedValueOnce(true);
    (LocalAuthentication.isEnrolledAsync as jest.Mock).mockResolvedValueOnce(true);
    const keyRes = await generateAndStoreBiometricApprovalKey(fakeBridge);
    expect(keyRes.algorithm).toBe('ES256');
    expect(keyRes.securityProfile.hardwareBacked).toBe(true);
    expect(SecureStore.setItemAsync).not.toHaveBeenCalled();

    (LocalAuthentication.hasHardwareAsync as jest.Mock).mockResolvedValueOnce(true);
    (LocalAuthentication.isEnrolledAsync as jest.Mock).mockResolvedValueOnce(true);
    const proof = await signApprovalWithBiometric('{"v":1}', 'cred-hw-1', 'Approve patch', fakeBridge);
    expect(proof).toEqual({
      proof_type: 'device_key',
      credential_id: 'cred-hw-1',
      signature_b64: 'MEUCIQ-fake-sig',
      user_presence_confirmed: true,
      confirmation_method: 'biometric',
    });

    // Fail closed if native signing returns empty signature
    (fakeBridge.signWithBiometric as jest.Mock).mockResolvedValueOnce({ signatureB64Url: '' });
    (LocalAuthentication.hasHardwareAsync as jest.Mock).mockResolvedValueOnce(true);
    (LocalAuthentication.isEnrolledAsync as jest.Mock).mockResolvedValueOnce(true);
    await expect(
      signApprovalWithBiometric('{"v":1}', 'cred-hw-1', 'Approve patch', fakeBridge),
    ).rejects.toThrow(/empty signature/i);

    // Absent bridge still falls back honestly to exportable JS SecureStore profile
    const defaultProfile = await getActiveMobileApprovalKeySecurityProfile(null);
    expect(defaultProfile.hardwareBacked).toBe(false);
    expect(defaultProfile.nonExportable).toBe(false);
    expect(defaultProfile.algorithm).toBe('EdDSA');
  });
});
