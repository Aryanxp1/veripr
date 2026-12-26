export function b64urlToBytes(b64url: string): Uint8Array {
  const normalized = b64url.replace(/-/g, '+').replace(/_/g, '/');
  const pad = '='.repeat((4 - (normalized.length % 4)) % 4);
  const bin = atob(normalized + pad);
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i += 1) {
    out[i] = bin.charCodeAt(i);
  }
  return out;
}

export function bytesToB64url(bytes: ArrayBuffer | Uint8Array): string {
  const arr = bytes instanceof Uint8Array ? bytes : new Uint8Array(bytes);
  let bin = '';
  for (let i = 0; i < arr.length; i += 1) {
    bin += String.fromCharCode(arr[i]);
  }
  return btoa(bin).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/g, '');
}

export function isWebAuthnAvailable(): boolean {
  return (
    typeof window !== 'undefined' &&
    typeof window.PublicKeyCredential !== 'undefined' &&
    typeof navigator !== 'undefined' &&
    typeof navigator.credentials?.create === 'function' &&
    typeof navigator.credentials?.get === 'function'
  );
}

export interface WebAuthnRegistrationResult {
  client_data_json_b64: string;
  attestation_object_b64: string;
  credential_id_b64: string;
}

export async function createPasskeyCredential(options: {
  challenge: string;
  rp: { id: string; name: string };
  user: { id: string; name: string; displayName: string };
  pubKeyCredParams: Array<{ type: 'public-key'; alg: number }>;
  timeout?: number;
}): Promise<WebAuthnRegistrationResult> {
  if (!isWebAuthnAvailable()) {
    throw new Error('WebAuthn passkeys are not supported in this browser.');
  }
  const cred = (await navigator.credentials.create({
    publicKey: {
      challenge: b64urlToBytes(options.challenge) as BufferSource,
      rp: options.rp,
      user: {
        id: b64urlToBytes(options.user.id) as BufferSource,
        name: options.user.name,
        displayName: options.user.displayName,
      },
      pubKeyCredParams: options.pubKeyCredParams,
      authenticatorSelection: { userVerification: 'required' },
      attestation: 'none',
      timeout: options.timeout ?? 120000,
    },
  })) as PublicKeyCredential | null;
  if (!cred) {
    throw new Error('Passkey registration was cancelled.');
  }
  const response = cred.response as AuthenticatorAttestationResponse;
  return {
    credential_id_b64: bytesToB64url(cred.rawId),
    client_data_json_b64: bytesToB64url(response.clientDataJSON),
    attestation_object_b64: bytesToB64url(response.attestationObject),
  };
}

export interface WebAuthnAssertionProof {
  proof_type: 'webauthn';
  credential_id: string;
  signature_b64: string;
  authenticator_data_b64: string;
  client_data_json_b64: string;
  user_presence_confirmed: true;
  confirmation_method: 'hardware_key';
}

export async function signWithPasskey(options: {
  challengeDigest: string;
  rpId: string;
  allowedCredentialIds: string[];
}): Promise<WebAuthnAssertionProof> {
  if (!isWebAuthnAvailable()) {
    throw new Error('WebAuthn passkeys are not available in this browser.');
  }
  const assertion = (await navigator.credentials.get({
    publicKey: {
      challenge: b64urlToBytes(options.challengeDigest) as BufferSource,
      rpId: options.rpId,
      allowCredentials: options.allowedCredentialIds.map((id) => ({
        type: 'public-key' as const,
        id: b64urlToBytes(id) as BufferSource,
      })),
      userVerification: 'required',
      timeout: 120000,
    },
  })) as PublicKeyCredential | null;
  if (!assertion) {
    throw new Error('Passkey confirmation was cancelled.');
  }
  const response = assertion.response as AuthenticatorAssertionResponse;
  return {
    proof_type: 'webauthn',
    credential_id: bytesToB64url(assertion.rawId),
    signature_b64: bytesToB64url(response.signature),
    authenticator_data_b64: bytesToB64url(response.authenticatorData),
    client_data_json_b64: bytesToB64url(response.clientDataJSON),
    user_presence_confirmed: true,
    confirmation_method: 'hardware_key',
  };
}
