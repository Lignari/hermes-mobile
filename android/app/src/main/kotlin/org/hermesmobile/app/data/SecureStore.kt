package org.hermesmobile.app.data

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.AtomicFile
import java.io.File
import java.security.KeyStore
import java.security.SecureRandom
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.SecretKeySpec
import org.json.JSONObject

/** Strictly wake-only credentials (zero chat/session/profile access) for background notifications. */
internal data class WakeCredentials(
    val endpoint: String,
    val pin: String,
    val wakeToken: String,
    val binding: String,
    val expiresAtMs: Long = Long.MAX_VALUE,
)

internal interface WakeTokenPersistence {
    fun load(): WakeCredentials?
    fun save(creds: WakeCredentials)
    fun clear()
    fun clearIfMatches(endpoint: String, pin: String, wakeToken: String, binding: String): Boolean {
        val current = load() ?: return false
        if (current.endpoint == endpoint && current.pin == pin && current.wakeToken == wakeToken && current.binding == binding) {
            clear()
            return true
        }
        return false
    }
}

/**
 * Separate encrypted store for strictly wake-only notification credentials (`wake.enc`).
 * Readable while the screen is locked so `NotificationStreamService` can receive content-free
 * wake pings, while containing ZERO chat history, ZERO full tokens, and ZERO signing keys.
 */
internal class WakeStore(context: Context) : WakeTokenPersistence {
    private val file by lazy { AtomicFile(File(context.noBackupFilesDir, "wake.enc")) }

    private fun loadOrCreateKey(): SecretKey {
        val ks = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        return ks.getKey(WAKE_KEY_ALIAS, null) as? SecretKey
            ?: KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore")
                .apply {
                    init(
                        KeyGenParameterSpec.Builder(
                            WAKE_KEY_ALIAS,
                            KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT,
                        )
                            .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                            .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                            .setKeySize(256)
                            .build()
                    )
                }
                .generateKey()
    }

    private fun cipherLocked(): CacheCipher = sharedCipherRef ?: CacheCipher(loadOrCreateKey()).also { sharedCipherRef = it }

    override fun load(): WakeCredentials? = synchronized(WAKE_STORE_LOCK) {
        if (!file.baseFile.exists()) return@synchronized null
        runCatching {
            val obj = JSONObject(String(cipherLocked().decrypt(file.readFully()), Charsets.UTF_8))
            val ep = obj.optString("endpoint").trim()
            val pin = obj.optString("pin").trim()
            val tok = obj.optString("wake_token").trim()
            val binding = obj.optString("binding").trim()
            val expiresAtMs = obj.optLong("expires_at_ms", 0L)
            if (ep.isBlank() || pin.isBlank() || !tok.startsWith("wk1_")) null
            else WakeCredentials(ep, pin, tok, binding, expiresAtMs)
        }.getOrNull()
    }

    override fun save(creds: WakeCredentials) = synchronized(WAKE_STORE_LOCK) {
        val obj = JSONObject()
            .put("endpoint", creds.endpoint)
            .put("pin", creds.pin)
            .put("wake_token", creds.wakeToken)
            .put("binding", creds.binding)
            .put("expires_at_ms", creds.expiresAtMs)
        val raw = cipherLocked().encrypt(obj.toString().toByteArray(Charsets.UTF_8))
        val out = file.startWrite()
        try {
            out.write(raw)
            file.finishWrite(out)
        } catch (e: Exception) {
            file.failWrite(out)
            throw e
        }
    }

    override fun clear() = synchronized(WAKE_STORE_LOCK) {
        runCatching { file.delete() }
        runCatching {
            val ks = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
            if (ks.containsAlias(WAKE_KEY_ALIAS)) ks.deleteEntry(WAKE_KEY_ALIAS)
        }
        sharedCipherRef = null
    }

    override fun clearIfMatches(endpoint: String, pin: String, wakeToken: String, binding: String): Boolean =
        synchronized(WAKE_STORE_LOCK) {
            val current = load() ?: return@synchronized false
            if (current.endpoint == endpoint && current.pin == pin && current.wakeToken == wakeToken && current.binding == binding) {
                runCatching { file.delete() }
                true
            } else {
                false
            }
        }

    companion object {
        private const val WAKE_KEY_ALIAS = "hermes-mobile-wake-v1"
        private val WAKE_STORE_LOCK = Any()
        private var sharedCipherRef: CacheCipher? = null
    }
}

class SecureStore(context: Context) : LocalStore {
    private val file by lazy { AtomicFile(File(context.noBackupFilesDir, "mobile.enc")) }
    private val cacheDekFile by lazy { AtomicFile(File(context.noBackupFilesDir, "cache-dek.enc")) }
    private var stateCipherRef: CacheCipher? = null
    private var activeCacheDek: ByteArray? = null
    private var activeCacheCipher: CacheCipher? = null

    private fun loadOrCreateStateKeyV2(): SecretKey {
        val ks = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        return ks.getKey(STATE_KEY_ALIAS_V2, null) as? SecretKey
            ?: KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore")
                .apply {
                    init(
                        KeyGenParameterSpec.Builder(
                            STATE_KEY_ALIAS_V2,
                            KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT,
                        )
                            .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                            .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                            .setKeySize(256)
                            .setUnlockedDeviceRequired(true)
                            .build()
                    )
                }
                .generateKey()
    }

    private fun loadLegacyStateKeyV1(): SecretKey? {
        val ks = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        return ks.getKey(STATE_KEY_ALIAS_V1, null) as? SecretKey
    }

    private fun loadOrCreateCacheKekV2(): SecretKey {
        val ks = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        return ks.getKey(CACHE_KEK_ALIAS_V2, null) as? SecretKey
            ?: KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore")
                .apply {
                    init(
                        KeyGenParameterSpec.Builder(
                            CACHE_KEK_ALIAS_V2,
                            KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT,
                        )
                            .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                            .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                            .setKeySize(256)
                            .setUnlockedDeviceRequired(true)
                            .setUserAuthenticationRequired(true)
                            .setUserAuthenticationParameters(
                                CACHE_AUTH_WINDOW_SECONDS,
                                KeyProperties.AUTH_BIOMETRIC_STRONG or KeyProperties.AUTH_DEVICE_CREDENTIAL,
                            )
                            .setInvalidatedByBiometricEnrollment(false)
                            .build()
                    )
                }
                .generateKey()
    }

    @Synchronized
    private fun stateCipher(): CacheCipher {
        return stateCipherRef ?: CacheCipher(loadOrCreateStateKeyV2()).also { stateCipherRef = it }
    }

    /**
     * Unwraps (or creates) the 256-bit RAM-only cache DEK using the biometric-protected Keystore KEK.
     * Must be invoked inside the 30s hardware-authenticated BiometricPrompt window.
     */
    @Synchronized
    fun unlockCacheCipher(): Boolean {
        if (activeCacheCipher != null) return true
        fun attemptUnlock(): Boolean {
            val kekCipher = CacheCipher(loadOrCreateCacheKekV2())
            val dek = if (cacheDekFile.baseFile.exists()) {
                runCatching { kekCipher.decrypt(cacheDekFile.readFully()) }
                    .getOrNull()
                    ?.takeIf { it.size == 32 }
            } else null
            val resolvedDek = dek ?: ByteArray(32).also { fresh ->
                SecureRandom().nextBytes(fresh)
                val wrapped = kekCipher.encrypt(fresh)
                val out = cacheDekFile.startWrite()
                try {
                    out.write(wrapped)
                    cacheDekFile.finishWrite(out)
                } catch (e: Exception) {
                    cacheDekFile.failWrite(out)
                    fresh.fill(0)
                    throw e
                }
                runCatching {
                    val ks = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
                    if (ks.containsAlias(CACHE_KEY_ALIAS_V1)) ks.deleteEntry(CACHE_KEY_ALIAS_V1)
                }
            }
            activeCacheDek = resolvedDek
            activeCacheCipher = CacheCipher(SecretKeySpec(resolvedDek, "AES"))
            return true
        }
        return try {
            attemptUnlock()
        } catch (_: android.security.keystore.KeyPermanentlyInvalidatedException) {
            // Biometric enrollment invalidated an older KEK: recreate cache KEK + DEK cleanly once.
            runCatching {
                val ks = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
                if (ks.containsAlias(CACHE_KEK_ALIAS_V2)) ks.deleteEntry(CACHE_KEK_ALIAS_V2)
                cacheDekFile.delete()
            }
            runCatching { attemptUnlock() }.getOrDefault(false)
        } catch (_: Throwable) {
            false
        }
    }

    /** Immediately zero-fills and drops the in-RAM cache DEK when leaving the app or locking screen. */
    @Synchronized
    fun lockCacheCipher() {
        activeCacheDek?.fill(0)
        activeCacheDek = null
        activeCacheCipher = null
    }

    /** Dedicated RAM-only cache cipher unlocked by biometric KEK; throws while locked. */
    @Synchronized
    fun cacheCipher(): CacheCipher {
        return activeCacheCipher ?: throw IllegalStateException("Cache cipher is locked")
    }

    @Synchronized
    fun rotateCacheKey(): Boolean {
        lockCacheCipher()
        val fileOk = !cacheDekFile.baseFile.exists() || runCatching { cacheDekFile.delete(); true }.getOrDefault(false)
        val ksOk = runCatching {
            val ks = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
            if (ks.containsAlias(CACHE_KEK_ALIAS_V2)) ks.deleteEntry(CACHE_KEK_ALIAS_V2)
            if (ks.containsAlias(CACHE_KEY_ALIAS_V1)) ks.deleteEntry(CACHE_KEY_ALIAS_V1)
            !ks.containsAlias(CACHE_KEK_ALIAS_V2) && !ks.containsAlias(CACHE_KEY_ALIAS_V1)
        }.getOrDefault(false)
        return fileOk && ksOk
    }

    @Synchronized
    fun rotateStateKey(): Boolean {
        val ok = runCatching {
            val ks = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
            if (ks.containsAlias(STATE_KEY_ALIAS_V2)) ks.deleteEntry(STATE_KEY_ALIAS_V2)
            if (ks.containsAlias(STATE_KEY_ALIAS_V1)) ks.deleteEntry(STATE_KEY_ALIAS_V1)
            !ks.containsAlias(STATE_KEY_ALIAS_V2) && !ks.containsAlias(STATE_KEY_ALIAS_V1)
        }.getOrDefault(false)
        stateCipherRef = null
        return ok
    }

    @Synchronized
    override fun load(): JSONObject {
        if (!file.baseFile.exists()) return JSONObject()
        val encrypted = file.readFully()
        return try {
            JSONObject(String(stateCipher().decrypt(encrypted), Charsets.UTF_8))
        } catch (v2Err: Exception) {
            val legacyKey = loadLegacyStateKeyV1() ?: throw v2Err
            val migrated = JSONObject(String(CacheCipher(legacyKey).decrypt(encrypted), Charsets.UTF_8))
            // Bank Mode migration: strip persisted ephemeral access/refresh tokens from disk.
            migrated.remove("token")
            migrated.remove("refresh_token")
            save(migrated)
            runCatching {
                val ks = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
                if (ks.containsAlias(STATE_KEY_ALIAS_V1)) ks.deleteEntry(STATE_KEY_ALIAS_V1)
            }
            migrated
        }
    }

    @Synchronized
    override fun save(data: JSONObject) {
        val raw = stateCipher().encrypt(data.toString().toByteArray(Charsets.UTF_8))
        val out = file.startWrite()
        try {
            out.write(raw)
            file.finishWrite(out)
        } catch (e: Exception) {
            file.failWrite(out)
            throw e
        }
    }

    @Synchronized
    override fun saveUploadPublication(data: JSONObject, publish: (() -> Unit) -> Boolean): Boolean {
        val cipher = stateCipher()
        val plain = data.toString().toByteArray(Charsets.UTF_8)
        val raw = cipher.encrypt(plain)
        val out = file.startWrite()
        try {
            out.write(raw)
            out.flush()
            out.fd.sync()
            if (!publish {
                file.finishWrite(out)
                check(cipher.decrypt(file.readFully()).contentEquals(plain))
            }) {
                file.failWrite(out)
                return false
            }
            return true
        } catch (e: Exception) {
            file.failWrite(out)
            throw e
        }
    }

    @Synchronized
    override fun clear() {
        file.delete()
        lockCacheCipher()
        runCatching { cacheDekFile.delete() }
    }

    companion object {
        private const val STATE_KEY_ALIAS_V1 = "hermes-mobile-v1"
        private const val STATE_KEY_ALIAS_V2 = "hermes-mobile-v2"
        private const val CACHE_KEY_ALIAS_V1 = "hermes-mobile-cache-v1"
        private const val CACHE_KEK_ALIAS_V2 = "hermes-mobile-cache-kek-v2"
        private const val CACHE_AUTH_WINDOW_SECONDS = 30
    }
}
