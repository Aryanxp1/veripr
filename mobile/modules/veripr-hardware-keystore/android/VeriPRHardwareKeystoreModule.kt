package dev.veripr.hardwarekeystore

import android.content.pm.PackageManager
import android.os.Build
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.security.keystore.StrongBoxUnavailableException
import android.util.Base64
import androidx.biometric.BiometricManager
import androidx.biometric.BiometricPrompt
import androidx.core.content.ContextCompat
import androidx.fragment.app.FragmentActivity
import com.facebook.react.bridge.Arguments
import com.facebook.react.bridge.Promise
import com.facebook.react.bridge.ReactApplicationContext
import com.facebook.react.bridge.ReactContextBaseJavaModule
import com.facebook.react.bridge.ReactMethod
import java.security.KeyPairGenerator
import java.security.KeyStore
import java.security.PrivateKey
import java.security.Signature
import java.security.spec.ECGenParameterSpec

class VeriPRHardwareKeystoreModule(
    reactContext: ReactApplicationContext
) : ReactContextBaseJavaModule(reactContext) {

    override fun getName(): String = "VeriPRHardwareKeystore"

    @ReactMethod
    fun getCapabilities(promise: Promise) {
        try {
            val hasStrongBox = Build.VERSION.SDK_INT >= Build.VERSION_CODES.P &&
                reactApplicationContext.packageManager.hasSystemFeature(
                    PackageManager.FEATURE_STRONGBOX_KEYSTORE
                )
            val biometricReady = BiometricManager.from(reactApplicationContext)
                .canAuthenticate(BiometricManager.Authenticators.BIOMETRIC_STRONG) ==
                BiometricManager.BIOMETRIC_SUCCESS
            val out = Arguments.createMap().apply {
                putBoolean("hardwareBacked", biometricReady)
                putBoolean("nonExportable", biometricReady)
                putBoolean("strongBox", hasStrongBox && biometricReady)
                putBoolean("secureEnclave", false)
                putString("algorithm", "ES256")
            }
            promise.resolve(out)
        } catch (exc: Exception) {
            promise.reject("CAPABILITIES_ERROR", exc.message, exc)
        }
    }

    @ReactMethod
    fun generateSigningKey(alias: String, promise: Promise) {
        try {
            val keyStore = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
            if (keyStore.containsAlias(alias)) {
                keyStore.deleteEntry(alias)
            }
            val keyPair = try {
                generateEcKey(alias, strongBox = Build.VERSION.SDK_INT >= Build.VERSION_CODES.P)
            } catch (_: StrongBoxUnavailableException) {
                generateEcKey(alias, strongBox = false)
            }
            val spkiB64 = Base64.encodeToString(keyPair.public.encoded, Base64.NO_WRAP)
            val pemLines = spkiB64.chunked(64).joinToString("\n")
            val pem = "-----BEGIN PUBLIC KEY-----\n$pemLines\n-----END PUBLIC KEY-----"
            val out = Arguments.createMap().apply {
                putString("publicKeyPem", pem)
                putString("algorithm", "ES256")
            }
            promise.resolve(out)
        } catch (exc: Exception) {
            promise.reject("KEYGEN_ERROR", exc.message, exc)
        }
    }

    private fun generateEcKey(alias: String, strongBox: Boolean): java.security.KeyPair {
        val builder = KeyGenParameterSpec.Builder(
            alias,
            KeyProperties.PURPOSE_SIGN or KeyProperties.PURPOSE_VERIFY
        )
            .setAlgorithmParameterSpec(ECGenParameterSpec("secp256r1"))
            .setDigests(KeyProperties.DIGEST_SHA256)
            .setUserAuthenticationRequired(true)

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            builder.setUserAuthenticationParameters(0, KeyProperties.AUTH_BIOMETRIC_STRONG)
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.N) {
            builder.setInvalidatedByBiometricEnrollment(true)
        }
        if (strongBox && Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
            builder.setIsStrongBoxBacked(true)
        }

        val kpg = KeyPairGenerator.getInstance(
            KeyProperties.KEY_ALGORITHM_EC,
            "AndroidKeyStore"
        )
        kpg.initialize(builder.build())
        return kpg.generateKeyPair()
    }

    @ReactMethod
    fun signWithBiometric(alias: String, messageB64: String, promptMessage: String, promise: Promise) {
        val activity = currentActivity as? FragmentActivity
        if (activity == null) {
            promise.reject("NO_ACTIVITY", "FragmentActivity required for BiometricPrompt signing.")
            return
        }
        try {
            val keyStore = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
            val privateKey = keyStore.getKey(alias, null) as? PrivateKey
                ?: throw IllegalStateException("Hardware signing key not found for alias $alias")
            val signature = Signature.getInstance("SHA256withECDSA").apply {
                initSign(privateKey)
            }
            val payload = Base64.decode(messageB64, Base64.DEFAULT)
            val executor = ContextCompat.getMainExecutor(activity)
            val promptInfo = BiometricPrompt.PromptInfo.Builder()
                .setTitle("Confirm VeriPR Patch Approval")
                .setSubtitle(promptMessage)
                .setAllowedAuthenticators(BiometricManager.Authenticators.BIOMETRIC_STRONG)
                .setNegativeButtonText("Cancel")
                .build()

            activity.runOnUiThread {
                val prompt = BiometricPrompt(
                    activity,
                    executor,
                    object : BiometricPrompt.AuthenticationCallback() {
                        override fun onAuthenticationSucceeded(result: BiometricPrompt.AuthenticationResult) {
                            try {
                                val unlocked = result.cryptoObject?.signature
                                    ?: throw IllegalStateException("CryptoObject signature missing after biometric auth.")
                                unlocked.update(payload)
                                val derSig = unlocked.sign()
                                val sigB64Url = Base64.encodeToString(
                                    derSig,
                                    Base64.URL_SAFE or Base64.NO_PADDING or Base64.NO_WRAP
                                )
                                val out = Arguments.createMap().apply {
                                    putString("signatureB64Url", sigB64Url)
                                }
                                promise.resolve(out)
                            } catch (exc: Exception) {
                                promise.reject("SIGN_ERROR", exc.message, exc)
                            }
                        }

                        override fun onAuthenticationError(errorCode: Int, errString: CharSequence) {
                            promise.reject("AUTH_ERROR", errString.toString())
                        }

                        override fun onAuthenticationFailed() {
                            // Keep waiting until cancel or terminal error
                        }
                    }
                )
                prompt.authenticate(promptInfo, BiometricPrompt.CryptoObject(signature))
            }
        } catch (exc: Exception) {
            promise.reject("SIGN_INIT_ERROR", exc.message, exc)
        }
    }
}
