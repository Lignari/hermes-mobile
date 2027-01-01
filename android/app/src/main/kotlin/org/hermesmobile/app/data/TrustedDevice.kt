package org.hermesmobile.app.data

import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyInfo
import android.security.keystore.KeyProperties
import okhttp3.HttpUrl.Companion.toHttpUrl
import org.json.JSONObject
import java.io.IOException
import java.security.KeyFactory
import java.security.KeyPairGenerator
import java.security.KeyStore
import java.security.MessageDigest
import java.security.PrivateKey
import java.security.Signature
import java.security.spec.ECGenParameterSpec
import java.util.Base64

internal const val DEVICE_KEY_MODE = "device-key-v1"
internal const val TRUSTED_DEVICE = "trusted_device"
internal const val PENDING_DEVICE_KEY = "pending_device_key"
private val uuid = Regex("[a-f0-9]{8}(-[a-f0-9]{4}){3}-[a-f0-9]{12}")
private val fingerprintPattern = Regex("[a-f0-9]{64}")
private val profilePattern = Regex("[A-Za-z0-9._-]{1,96}")

internal class DeviceKeyUnavailable : IOException("Wymagane ponowne parowanie — brak klucza urządzenia")

internal class DeviceAuthRequiredException : IOException("Wymagana biometria lub PIN urządzenia")

internal interface InstallationKeys {
    val hardwareAuthBacked: Boolean get() = false
    fun isHardwareBacked(alias: String): Boolean = hardwareAuthBacked
    fun create(alias: String): ByteArray
    fun publicKey(alias: String): ByteArray
    fun sign(alias: String, message: ByteArray): ByteArray
    fun delete(alias: String) {}
}

internal object AndroidInstallationKeys : InstallationKeys {
    override val hardwareAuthBacked: Boolean = true
    private const val HARDWARE_AUTH_WINDOW_SECONDS = 30
    private fun store() = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }

    override fun isHardwareBacked(alias: String): Boolean = runCatching {
        val key = store().getKey(alias, null) as? PrivateKey ?: return@runCatching false
        val factory = KeyFactory.getInstance(key.algorithm, "AndroidKeyStore")
        val info = factory.getKeySpec(key, KeyInfo::class.java)
        info.securityLevel == KeyProperties.SECURITY_LEVEL_STRONGBOX ||
            info.securityLevel == KeyProperties.SECURITY_LEVEL_TRUSTED_ENVIRONMENT
    }.getOrDefault(false)

    override fun create(alias: String): ByteArray {
        fun buildSpec(strongBox: Boolean) = KeyGenParameterSpec.Builder(alias, KeyProperties.PURPOSE_SIGN)
            .setAlgorithmParameterSpec(ECGenParameterSpec("secp256r1"))
            .setDigests(KeyProperties.DIGEST_SHA256)
            .setUnlockedDeviceRequired(true)
            .setUserAuthenticationRequired(true)
            .setUserAuthenticationParameters(
                HARDWARE_AUTH_WINDOW_SECONDS,
                KeyProperties.AUTH_BIOMETRIC_STRONG or KeyProperties.AUTH_DEVICE_CREDENTIAL,
            )
            .setInvalidatedByBiometricEnrollment(false)
            .apply {
                if (strongBox && android.os.Build.VERSION.SDK_INT >= android.os.Build.VERSION_CODES.P) {
                    setIsStrongBoxBacked(true)
                }
            }
            .build()
        if (android.os.Build.VERSION.SDK_INT >= android.os.Build.VERSION_CODES.P) {
            try {
                return KeyPairGenerator.getInstance("EC", "AndroidKeyStore").run {
                    initialize(buildSpec(strongBox = true))
                    generateKeyPair().public.encoded
                }
            } catch (e: IllegalStateException) {
                throw IOException(
                    "Sejf Sprzętowy wymaga ustawionej blokady ekranu (PIN, wzór lub biometria) w ustawieniach Androida.",
                    e,
                )
            } catch (_: Exception) {
                // StrongBox unavailable or failed on this device — fall back to a fresh TEE generator.
            }
        }
        return try {
            KeyPairGenerator.getInstance("EC", "AndroidKeyStore").run {
                initialize(buildSpec(strongBox = false))
                generateKeyPair().public.encoded
            }
        } catch (e: IllegalStateException) {
            throw IOException(
                "Sejf Sprzętowy wymaga ustawionej blokady ekranu (PIN, wzór lub biometria) w ustawieniach Androida.",
                e,
            )
        }
    }

    override fun publicKey(alias: String): ByteArray = store().getCertificate(alias)?.publicKey?.encoded
        ?: throw DeviceKeyUnavailable()

    override fun sign(alias: String, message: ByteArray): ByteArray {
        val key = store().getKey(alias, null) as? PrivateKey ?: throw DeviceKeyUnavailable()
        return try {
            Signature.getInstance("SHA256withECDSA").run {
                initSign(key)
                update(message)
                sign()
            }
        } catch (_: android.security.keystore.UserNotAuthenticatedException) {
            throw DeviceAuthRequiredException()
        } catch (_: android.security.keystore.KeyPermanentlyInvalidatedException) {
            throw DeviceKeyUnavailable()
        }
    }

    override fun delete(alias: String) {
        if (alias.isNotBlank()) {
            runCatching { store().deleteEntry(alias) }
        }
    }
}

internal fun signingFingerprint(der: ByteArray): String =
    MessageDigest.getInstance("SHA-256").digest(der).joinToString("") { "%02x".format(it) }

internal fun isTrustedInvitation(code: String): Boolean =
    code.length == 47 && code.startsWith("td1_")

internal fun deviceAuthOrigin(endpoint: String): String {
    val root = endpoint.toHttpUrl()
    require(root.isHttps)
    val host = root.host.let { if (it.contains(':')) "[$it]" else it }
    return "https://$host:" + root.port
}

private fun encoded(data: ByteArray) = Base64.getUrlEncoder().withoutPadding().encodeToString(data)

private fun signed(keys: InstallationKeys, alias: String, vararg fields: String) =
    encoded(keys.sign(alias, fields.joinToString("\n").toByteArray(Charsets.UTF_8)))

internal fun deviceKeyEnrollment(invitation: PairingInvitation, alias: String, keys: InstallationKeys,
                                 name: String): Pair<JSONObject, String> {
    val der = keys.create(alias)
    val fingerprint = signingFingerprint(der)
    val signature = signed(keys, alias, "hermes-mobile:enroll:v1", deviceAuthOrigin(invitation.endpoint),
        signingFingerprint(invitation.code.toByteArray(Charsets.UTF_8)), fingerprint)
    return JSONObject().put("pair_token", invitation.code).put("device_name", name)
        .put("device_key", encoded(der)).put("device_signature", signature) to fingerprint
}

internal data class TrustedDevice(
    val device: String,
    val pairing: String,
    val profile: String,
    val alias: String,
    val fingerprint: String,
    val hardwareAuth: Boolean = false,
) {
    init {
        require(uuid.matches(device) && uuid.matches(pairing) && profilePattern.matches(profile) &&
            alias.startsWith("hermes-device-") && uuid.matches(alias.removePrefix("hermes-device-")) &&
            fingerprintPattern.matches(fingerprint))
    }

    val migration: Boolean get() = device != pairing

    fun scope() = JSONObject().put("device_id", device).put("pairing_id", pairing).put("profile", profile)
    fun json() = scope().put("alias", alias).put("fingerprint", fingerprint).put("hardware_auth", hardwareAuth)

    fun verifyReply(reply: JSONObject, includesFingerprint: Boolean) {
        require(reply.opt("mode") == DEVICE_KEY_MODE && reply.opt("device_id") == device &&
            reply.opt("pairing_id") == pairing && reply.opt("profile") == profile &&
            (!includesFingerprint || reply.opt("fingerprint") == fingerprint)) { "Niezgodny dowód urządzenia" }
    }

    fun verifyCapabilities(caps: JSONObject) {
        require(caps.opt("mobile_device_id") == device && caps.opt("mobile_device_profile") == profile) {
            "Niezgodna tożsamość urządzenia"
        }
    }

    @Volatile
    var lastGrantedExpiresInSeconds: Int = 900
        private set

    fun exchange(gateway: Gateway, origin: String, keys: InstallationKeys): String {
        if (signingFingerprint(keys.publicKey(alias)) != fingerprint) throw DeviceKeyUnavailable()
        val challenge = gateway.call("/device-auth/challenges", scope())
        verifyReply(challenge, includesFingerprint = false)
        val nonce = challenge.getString("challenge")
        require(challenge.opt("purpose") == "access" && challenge.opt("origin") == origin &&
            nonce.matches(Regex("[A-Za-z0-9_-]{43}"))) { "Niezgodne wyzwanie mostu" }
        val signature = signed(keys, alias, "hermes-mobile:access:v1", origin, profile, device, pairing, nonce)
        val grant = gateway.call("/device-auth/exchanges", scope().put("challenge", nonce).put("signature", signature))
        verifyReply(grant, includesFingerprint = true)
        val access = grant.getString("access_token")
        val expiresIn = grant.optInt("expires_in", -1)
        require(grant.opt("token_type") == "Bearer" && expiresIn in 300..3600 &&
            !grant.has("refresh_token") && access.matches(Regex("[A-Za-z0-9_-]{64}"))) { "Niezgodna odpowiedź wydania tokenu" }
        lastGrantedExpiresInSeconds = expiresIn
        return access
    }

    companion object {
        fun read(value: JSONObject, alias: String = value.getString("alias")) =
            TrustedDevice(
                value.getString("device_id"),
                value.getString("pairing_id"),
                value.getString("profile"),
                alias,
                value.getString("fingerprint"),
                hardwareAuth = value.optBoolean("hardware_auth", false),
            )
    }
}

internal data class PendingDeviceKey(val trust: TrustedDevice, val endpoint: String, val pin: String,
                                     val originalBinding: String) {
    fun json() = JSONObject().put("device", trust.json()).put("endpoint", endpoint)
        .put("pin", pin).put("original_binding", originalBinding)

    companion object {
        fun read(value: JSONObject) = PendingDeviceKey(TrustedDevice.read(value.getJSONObject("device")),
            value.getString("endpoint"), value.getString("pin"), value.getString("original_binding"))
    }
}
