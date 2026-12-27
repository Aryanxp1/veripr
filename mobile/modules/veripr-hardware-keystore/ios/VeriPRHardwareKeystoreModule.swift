import Foundation
import LocalAuthentication
import Security

@objc(VeriPRHardwareKeystore)
class VeriPRHardwareKeystoreModule: NSObject {

    @objc static func requiresMainQueueSetup() -> Bool { false }

    @objc func getCapabilities(
        _ resolve: @escaping RCTPromiseResolveBlock,
        rejecter reject: @escaping RCTPromiseRejectBlock
    ) {
        let context = LAContext()
        var error: NSError?
        let bioReady = context.canEvaluatePolicy(.deviceOwnerAuthenticationWithBiometrics, error: &error)
        let hasEnclave = SecureEnclaveIsAvailable()
        resolve([
            "hardwareBacked": bioReady && hasEnclave,
            "nonExportable": bioReady && hasEnclave,
            "strongBox": false,
            "secureEnclave": bioReady && hasEnclave,
            "algorithm": "ES256"
        ])
    }

    @objc func generateSigningKey(
        _ alias: String,
        resolver resolve: @escaping RCTPromiseResolveBlock,
        rejecter reject: @escaping RCTPromiseRejectBlock
    ) {
        let tag = alias.data(using: .utf8)!
        let deleteQuery: [String: Any] = [
            kSecClass as String: kSecClassKey,
            kSecAttrApplicationTag as String: tag,
            kSecAttrKeyType as String: kSecAttrKeyTypeECSECPrimeRandom
        ]
        SecItemDelete(deleteQuery as CFDictionary)

        var acError: Unmanaged<CFError>?
        guard let access = SecAccessControlCreateWithFlags(
            kCFAllocatorDefault,
            kSecAttrAccessibleWhenPasscodeSetThisDeviceOnly,
            [.privateKeyUsage, .biometryCurrentSet],
            &acError
        ) else {
            reject("ACL_ERROR", acError?.takeRetainedValue().localizedDescription ?? "Failed to create access control", nil)
            return
        }

        let attributes: [String: Any] = [
            kSecAttrKeyType as String: kSecAttrKeyTypeECSECPrimeRandom,
            kSecAttrKeySizeInBits as String: 256,
            kSecAttrTokenID as String: kSecAttrTokenIDSecureEnclave,
            kSecPrivateKeyAttrs as String: [
                kSecAttrIsPermanent as String: true,
                kSecAttrApplicationTag as String: tag,
                kSecAttrAccessControl as String: access
            ]
        ]

        var keyError: Unmanaged<CFError>?
        guard let privateKey = SecKeyCreateRandomKey(attributes as CFDictionary, &keyError),
              let publicKey = SecKeyCopyPublicKey(privateKey),
              let rawX963 = SecKeyCopyExternalRepresentation(publicKey, &keyError) as Data? else {
            reject("KEYGEN_ERROR", keyError?.takeRetainedValue().localizedDescription ?? "Secure Enclave keygen failed", nil)
            return
        }

        // Standard RFC 5480 P-256 SPKI prefix wrapping uncompressed 65-byte EC point
        let spkiPrefix = Data([
            0x30, 0x59, 0x30, 0x13, 0x06, 0x07, 0x2A, 0x86, 0x48, 0xCE, 0x3D, 0x02,
            0x01, 0x06, 0x08, 0x2A, 0x86, 0x48, 0xCE, 0x3D, 0x03, 0x01, 0x07, 0x03,
            0x42, 0x00
        ])
        let spkiB64 = (spkiPrefix + rawX963).base64EncodedString()
        let lines = stride(from: 0, to: spkiB64.count, by: 64).map { idx -> String in
            let start = spkiB64.index(spkiB64.startIndex, offsetBy: idx)
            let end = spkiB64.index(start, offsetBy: min(64, spkiB64.count - idx))
            return String(spkiB64[start..<end])
        }
        let pem = "-----BEGIN PUBLIC KEY-----\n" + lines.joined(separator: "\n") + "\n-----END PUBLIC KEY-----"
        resolve(["publicKeyPem": pem, "algorithm": "ES256"])
    }

    @objc func signWithBiometric(
        _ alias: String,
        messageB64: String,
        promptMessage: String,
        resolver resolve: @escaping RCTPromiseResolveBlock,
        rejecter reject: @escaping RCTPromiseRejectBlock
    ) {
        guard let payload = Data(base64Encoded: messageB64) else {
            reject("INVALID_PAYLOAD", "Invalid base64 signing payload.", nil)
            return
        }
        let context = LAContext()
        context.localizedReason = promptMessage
        let tag = alias.data(using: .utf8)!
        let query: [String: Any] = [
            kSecClass as String: kSecClassKey,
            kSecAttrApplicationTag as String: tag,
            kSecAttrKeyType as String: kSecAttrKeyTypeECSECPrimeRandom,
            kSecReturnRef as String: true,
            kSecUseAuthenticationContext as String: context
        ]

        var item: CFTypeRef?
        let status = SecItemCopyMatching(query as CFDictionary, &item)
        guard status == errSecSuccess, let keyRef = item else {
            reject("KEY_NOT_FOUND", "Secure Enclave signing key not found (OSStatus \(status)).", nil)
            return
        }

        let privateKey = keyRef as! SecKey
        var sigError: Unmanaged<CFError>?
        guard let sig = SecKeyCreateSignature(
            privateKey,
            .ecdsaSignatureMessageX962SHA256,
            payload as CFData,
            &sigError
        ) as Data? else {
            reject("SIGN_ERROR", sigError?.takeRetainedValue().localizedDescription ?? "Signing failed", nil)
            return
        }
        let b64url = sig.base64EncodedString()
            .replacingOccurrences(of: "+", with: "-")
            .replacingOccurrences(of: "/", with: "_")
            .replacingOccurrences(of: "=", with: "")
        resolve(["signatureB64Url": b64url])
    }

    private func SecureEnclaveIsAvailable() -> Bool {
        #if targetEnvironment(simulator)
        return false
        #else
        return true
        #endif
    }
}
