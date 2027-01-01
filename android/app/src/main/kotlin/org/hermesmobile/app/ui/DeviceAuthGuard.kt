package org.hermesmobile.app.ui

import android.app.Activity
import android.app.KeyguardManager
import android.hardware.biometrics.BiometricManager
import android.hardware.biometrics.BiometricPrompt
import android.os.CancellationSignal

/**
 * OS-delegated verification for destructive local actions (Danger Zone).
 * Uses native API 31+ BiometricPrompt (BIOMETRIC_STRONG | DEVICE_CREDENTIAL):
 * the app never reads, sees, or stores the phone's PIN, pattern, or biometrics.
 */
internal object DeviceAuthGuard {
    /**
     * Bank Mode app-unlock gate: fail-closed biometric / device-credential prompt.
     * Refuses to unlock if the device has no screen lock configured.
     */
    fun authenticateAppUnlock(
        activity: Activity,
        title: String,
        subtitle: String,
        cancelledMessage: String,
        noLockMessage: String,
        onSuccess: () -> Unit,
        onCancelled: (String) -> Unit,
        unavailableMessage: String = noLockMessage,
        cancellationSignal: CancellationSignal = CancellationSignal(),
    ) {
        val keyguard = activity.getSystemService(KeyguardManager::class.java)
        val biometric = activity.getSystemService(BiometricManager::class.java)
        val authenticators = BiometricManager.Authenticators.BIOMETRIC_STRONG or
            BiometricManager.Authenticators.DEVICE_CREDENTIAL
        val deviceSecure = keyguard?.isDeviceSecure == true
        val canAuth = biometric?.canAuthenticate(authenticators) == BiometricManager.BIOMETRIC_SUCCESS
        if (!deviceSecure) {
            onCancelled(noLockMessage)
            return
        }
        if (!canAuth) {
            onCancelled(unavailableMessage)
            return
        }
        runCatching {
            val prompt = BiometricPrompt.Builder(activity)
                .setTitle(title)
                .setSubtitle(subtitle)
                .setAllowedAuthenticators(authenticators)
                .build()
            prompt.authenticate(
                cancellationSignal,
                activity.mainExecutor,
                object : BiometricPrompt.AuthenticationCallback() {
                    override fun onAuthenticationSucceeded(result: BiometricPrompt.AuthenticationResult?) {
                        onSuccess()
                    }

                    override fun onAuthenticationError(errorCode: Int, errString: CharSequence?) {
                        onCancelled(cancelledMessage)
                    }
                },
            )
        }.onFailure {
            onCancelled(cancelledMessage)
        }
    }

    fun authenticateDangerAction(
        activity: Activity,
        title: String,
        subtitle: String,
        cancelledMessage: String,
        onSuccess: () -> Unit,
        onCancelled: (String) -> Unit,
    ) {
        val keyguard = activity.getSystemService(KeyguardManager::class.java)
        val biometric = activity.getSystemService(BiometricManager::class.java)
        val authenticators = BiometricManager.Authenticators.BIOMETRIC_STRONG or
            BiometricManager.Authenticators.DEVICE_CREDENTIAL
        val deviceSecure = keyguard?.isDeviceSecure == true
        val canAuth = biometric?.canAuthenticate(authenticators) == BiometricManager.BIOMETRIC_SUCCESS
        if (!deviceSecure) {
            // No screen lock configured on this device; the prior confirmation dialog suffices.
            onSuccess()
            return
        }
        if (!canAuth) {
            // Device IS secured, but BiometricPrompt cannot authenticate right now -> fail closed.
            onCancelled(cancelledMessage)
            return
        }
        runCatching {
            val prompt = BiometricPrompt.Builder(activity)
                .setTitle(title)
                .setSubtitle(subtitle)
                .setAllowedAuthenticators(authenticators)
                .build()
            prompt.authenticate(
                CancellationSignal(),
                activity.mainExecutor,
                object : BiometricPrompt.AuthenticationCallback() {
                    override fun onAuthenticationSucceeded(result: BiometricPrompt.AuthenticationResult?) {
                        onSuccess()
                    }

                    override fun onAuthenticationError(errorCode: Int, errString: CharSequence?) {
                        onCancelled(cancelledMessage)
                    }
                },
            )
        }.onFailure {
            onCancelled(cancelledMessage)
        }
    }
}
