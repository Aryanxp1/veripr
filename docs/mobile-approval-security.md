# Mobile Approval Key Security Assessment

## Current Architecture (Honest Classification)

VeriPR Mobile (`mobile/`) defaults to `storageTier: "os_secure_store_exportable_js"` on all currently shipped APKs and Expo builds:

- **Key generation & signing (default fallback):** `@noble/ed25519` inside the React Native JavaScript runtime.
- **Storage:** `expo-secure-store` (`requireAuthentication: true`, `keychainAccessible: WHEN_PASSCODE_SET_THIS_DEVICE_ONLY`).
- **User verification gate:** `expo-local-authentication` with `disableDeviceFallback: true` immediately before reading the stored secret from SecureStore.
- **Server-side classification:** Paired mobile keys are recorded with `attestation_format: "mobile_secure_store_exportable"`, `hardware_attestation_verified: false`, `attestation_trust_level: "mobile_secure_store_exportable"`, and `hardware_assurance_claimed: false`.
- **Memory hygiene:** Temporary `Uint8Array` private key buffers are zeroized with `.fill(0)` in `finally` blocks after key generation and signing.

## Optional Native Hardware Keystore Bridge (Prepared, Not Yet Autolinked)

`mobile/src/security/approvalKey.ts` now supports an optional `NativeModules.VeriPRHardwareKeystore` bridge (`NativeHardwareKeystoreBridge`) with reference native implementations staged under `mobile/modules/veripr-hardware-keystore/`:

- **Android:** `mobile/modules/veripr-hardware-keystore/android/VeriPRHardwareKeystoreModule.kt` (`AndroidKeyStore`, P-256 `secp256r1`, `AUTH_BIOMETRIC_STRONG`, StrongBox with TEE fallback, `BiometricPrompt.CryptoObject`).
- **iOS:** `mobile/modules/veripr-hardware-keystore/ios/VeriPRHardwareKeystoreModule.swift` (Secure Enclave `kSecAttrTokenIDSecureEnclave`, `.biometryCurrentSet`, `SecKeyCreateSignature`).
- **Server-side WebAuthn attestation support:** `veripr/approval_auth.py` now validates `packed` `x5c`, `fido-u2f`, `apple` anonymous attestation (`OID 1.2.840.113635.100.8.2`), and `android-key` KeyDescription attestation (`OID 1.3.6.1.4.1.11129.2.1.17`) against `VERIPR_WEBAUTHN_ATTESTATION_ROOTS_PEM`.

> **Important:** The Kotlin/Swift native module sources are **not** yet autolinked into `mobile/package.json` or `mobile/app.json` and have **not** been compiled or tested on physical StrongBox/Secure Enclave devices. Until linked and verified on hardware, `getActiveMobileApprovalKeySecurityProfile()` honestly reports `hardwareBacked: false` and `nonExportable: false`.

## Honest Platform Limitations (Default SecureStore Fallback)

1. **Exportable into JS memory:** `expo-secure-store` only exposes `setItemAsync` / `getItemAsync`. It does **not** expose a signing API (`sign(message)`), so the raw Ed25519 private key bytes must be decrypted and loaded into the JS heap to compute a signature.
2. **No hardware key attestation:** Without the native module linked and verified, a server cannot cryptographically verify that the key resides inside Android StrongBox/TEE or the iOS Secure Enclave.
3. **Device compromise boundary:** A rooted Android device, jailbroken iOS device, or compromised JS bundle executing while the OS biometric prompt is satisfied could exfiltrate the private key.
4. **JavaScript string immutability:** While `Uint8Array` buffers are zeroized, the hex string returned by `SecureStore.getItemAsync` cannot be explicitly wiped from the JS engine heap until garbage collection.
