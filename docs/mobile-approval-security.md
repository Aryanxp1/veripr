# Mobile Approval Key Security Assessment

## Current Architecture (Honest Classification)

VeriPR Mobile (`mobile/`) currently implements `storageTier: "os_secure_store_exportable_js"`:

- **Key generation & signing:** `@noble/ed25519` inside the React Native JavaScript runtime.
- **Storage:** `expo-secure-store` (`requireAuthentication: true`, `keychainAccessible: WHEN_PASSCODE_SET_THIS_DEVICE_ONLY`).
- **User verification gate:** `expo-local-authentication` with `disableDeviceFallback: true` immediately before reading the stored secret from SecureStore.
- **Server-side classification:** Paired mobile keys are recorded with `attestation_format: "mobile_secure_store_exportable"`, `hardware_attestation_verified: false`, `attestation_trust_level: "mobile_secure_store_exportable"`, and `hardware_assurance_claimed: false`.
- **Memory hygiene:** Temporary `Uint8Array` private key buffers are zeroized with `.fill(0)` in `finally` blocks after key generation and signing.

## Honest Platform Limitations

1. **Exportable into JS memory:** `expo-secure-store` only exposes `setItemAsync` / `getItemAsync`. It does **not** expose a signing API (`sign(message)`), so the raw Ed25519 private key bytes must be decrypted and loaded into the JS heap to compute a signature.
2. **No hardware key attestation:** A server cannot cryptographically verify that the key resides inside Android StrongBox/TEE or the iOS Secure Enclave.
3. **Device compromise boundary:** A rooted Android device, jailbroken iOS device, or compromised JS bundle executing while the OS biometric prompt is satisfied could exfiltrate the private key.
4. **JavaScript string immutability:** While `Uint8Array` buffers are zeroized, the hex string returned by `SecureStore.getItemAsync` cannot be explicitly wiped from the JS engine heap until garbage collection.

## Practical Path to Hardware-Backed Non-Exportable Signing

Because Expo SDK 52 managed packages do not ship a native non-exportable signing bridge, true hardware-backed mobile signing requires a **custom Expo native module** (Swift + Kotlin) built via EAS / prebuild:

| Platform | Target Keystore API | Key Properties | User-Auth Binding | Attestation |
|---|---|---|---|---|
| **Android** | Android Keystore / StrongBox (`KeyGenParameterSpec`) | `EC` P-256 (`secp256r1`), non-exportable, `setIsStrongBoxBacked(true)` with TEE fallback | `setUserAuthenticationRequired(true)`, `AUTH_BIOMETRIC_STRONG`, `BiometricPrompt.CryptoObject` wrapping `Signature` | `setAttestationChallenge(challenge)` + server-side X.509 Android Key Attestation chain verification + Play Integrity |
| **iOS** | Secure Enclave (`SecKeyCreateRandomKey`) | `kSecAttrKeyTypeECSECPrimeRandom` (256-bit), `kSecAttrTokenIDSecureEnclave`, non-exportable | `SecAccessControlCreateWithFlags(..., .biometryCurrentSet)` + `LAContext` | Apple App Attest (`DCAppAttestService`) + server-side attestation verification |

Until that native module is implemented and verified on physical Android and iOS devices, VeriPR **refuses to claim hardware-backed assurance** for mobile approval keys. For high-assurance environments, use a WebAuthn security key or platform authenticator with verified `UV=1` assertions.
