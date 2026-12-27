# VeriPR Hardware Keystore Native Module (Reference Sources)

> **Status: Not yet autolinked into the shipped debug APK.**
> The Kotlin and Swift sources in this folder are ready for Expo native prebuild / EAS dev-client integration, but are intentionally **not** wired into `mobile/package.json` or `mobile/app.json` until compiled and verified on physical Android StrongBox/TEE and iOS Secure Enclave devices.

## JavaScript Bridge Contract (`NativeModules.VeriPRHardwareKeystore`)

- `getCapabilities(): Promise<{ hardwareBacked: boolean; nonExportable: boolean; strongBox?: boolean; secureEnclave?: boolean; algorithm?: 'ES256' }>`
- `generateSigningKey(alias: string): Promise<{ publicKeyPem: string; algorithm: 'ES256' }>`
- `signWithBiometric(alias: string, messageB64: string, promptMessage: string): Promise<{ signatureB64Url: string }>`

When this module is absent or reports `hardwareBacked !== true || nonExportable !== true`, `mobile/src/security/approvalKey.ts` **fails back honestly** to `os_secure_store_exportable_js` (`hardwareBacked: false`, `nonExportable: false`, `EdDSA`) without claiming hardware assurance.

## Integration & Physical-Device Verification Checklist

1. Wrap `android/VeriPRHardwareKeystoreModule.kt` in a ReactPackage / Expo Modules config plugin and compile against `androidx.biometric:biometric:1.1.0`.
2. Add `ios/VeriPRHardwareKeystoreModule.swift` + Objective-C bridge (`RCT_EXTERN_MODULE`) in a CocoaPods podspec and compile on macOS/Xcode against a physical iPhone (Secure Enclave is unavailable on Simulator).
3. Add `setAttestationChallenge(...)` on Android + server-side `android-key` X.509 attestation verification (`veripr/approval_auth.py`) with Google Hardware Attestation Root CA configured via `VERIPR_WEBAUTHN_ATTESTATION_ROOTS_PEM`.
4. Verify biometric cancellation, enrollment invalidation (`setInvalidatedByBiometricEnrollment(true)` / `.biometryCurrentSet`), and signature verification against `veripr/approval_auth.py` on physical Android and iOS devices before enabling `hardwareBacked: true` in release notes.
