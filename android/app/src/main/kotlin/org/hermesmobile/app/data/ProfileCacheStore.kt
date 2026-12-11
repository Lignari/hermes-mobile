package org.hermesmobile.app.data

import java.io.File
import java.security.MessageDigest
import org.json.JSONArray
import org.json.JSONObject

internal data class CachedConversationWindow(
    val profileRef: String,
    val sessionId: String,
    val title: String,
    val owner: MobileViewOwner,
    val rows: List<JSONObject>,
    val revision: String,
    val upperBound: String,
    val hasMore: Boolean,
    val cursor: String?,
    val executionJson: String,
    val lastOpenedAtMs: Long,
    val visibleHead: String? = null,
) {
    fun cacheKey(): String = "$profileRef|$sessionId"

    fun toMobileViewWindow(): MobileViewWindow {
        val exec = runCatching { JSONObject(executionJson) }.getOrElse { JSONObject() }
        return MobileViewWindow(
            rows = rows.map { JSONObject(it.toString()) },
            revision = revision,
            hasMore = hasMore,
            cursor = cursor,
            upperBound = upperBound,
            execution = exec,
            visibleHead = visibleHead,
        )
    }

    companion object {
        fun from(
            profileRef: String,
            sessionId: String,
            title: String,
            owner: MobileViewOwner,
            window: MobileViewWindow,
            lastOpenedAtMs: Long,
        ): CachedConversationWindow {
            val truncated = window.rows.size > ProfileCacheLimits.MAX_ROWS_PER_CONVERSATION
            val trimmedRows = if (truncated) {
                window.rows.takeLast(ProfileCacheLimits.MAX_ROWS_PER_CONVERSATION)
            } else {
                window.rows
            }
            return CachedConversationWindow(
                profileRef = profileRef,
                sessionId = sessionId,
                title = title,
                owner = owner,
                rows = trimmedRows.map { JSONObject(it.toString()) },
                revision = window.revision,
                upperBound = window.upperBound,
                hasMore = if (truncated) true else window.hasMore,
                cursor = if (truncated) null else window.cursor,
                executionJson = window.execution.toString(),
                lastOpenedAtMs = lastOpenedAtMs,
                visibleHead = window.visibleHead,
            )
        }
    }
}

internal data class CachedDraftEntry(
    val text: String,
    val updatedAtMs: Long,
)

internal data class CachedProfileSnapshot(
    val catalog: List<LocalProfile>,
    val inventory: Map<String, List<JSONObject>>,
    val conversations: Map<String, CachedConversationWindow>,
    val savedAtMs: Long,
    val drafts: Map<String, CachedDraftEntry> = emptyMap(),
)

internal object ProfileCacheLimits {
    const val CONVERSATION_TTL_MS: Long = 7L * 24L * 60L * 60L * 1000L
    const val MAX_CACHED_CONVERSATIONS: Int = 15
    const val MAX_ROWS_PER_CONVERSATION: Int = 90
    const val MAX_INVENTORY_PER_PROFILE: Int = 50
    const val MAX_SNAPSHOT_BYTES: Int = 2 * 1024 * 1024
    const val MAX_MEDIA_DISK_BYTES: Long = 32L * 1024L * 1024L
    const val MAX_MESSAGE_CHARS: Int = 32_000
    const val MAX_MESSAGE_UTF8_BYTES: Int = 32 * 1024
    const val MAX_DRAFTS: Int = 50
}

internal fun truncateUtf16Safe(text: String, maxChars: Int = 32_000): Pair<String, Boolean> {
    if (text.length <= maxChars) return text to false
    var end = maxChars.coerceAtLeast(0)
    if (end > 0 && Character.isHighSurrogate(text[end - 1])) {
        end -= 1
    }
    return text.substring(0, end) to true
}

/**
 * R15-11: Clamp message text against BOTH UTF-16 code-unit limit (32,000) and UTF-8 byte limit (32 KiB)
 * without splitting surrogate pairs or multibyte Unicode code points.
 */
internal fun truncateMessageTextSafe(
    text: String,
    maxChars: Int = ProfileCacheLimits.MAX_MESSAGE_CHARS,
    maxUtf8Bytes: Int = ProfileCacheLimits.MAX_MESSAGE_UTF8_BYTES,
): Pair<String, Boolean> {
    if (text.length <= maxChars && text.toByteArray(Charsets.UTF_8).size <= maxUtf8Bytes) {
        return text to false
    }
    val safeMaxChars = maxChars.coerceAtLeast(0)
    val safeMaxBytes = maxUtf8Bytes.coerceAtLeast(0)
    var idx = 0
    var bytes = 0
    while (idx < text.length) {
        val cp = Character.codePointAt(text, idx)
        val charCount = Character.charCount(cp)
        val cpBytes = when {
            cp <= 0x7F -> 1
            cp <= 0x7FF -> 2
            cp <= 0xFFFF -> 3
            else -> 4
        }
        if (idx + charCount > safeMaxChars || bytes + cpBytes > safeMaxBytes) {
            return text.substring(0, idx) to true
        }
        idx += charCount
        bytes += cpBytes
    }
    return text to false
}

internal data class PreparedDraftsWrite(
    val generation: Long,
    val writeSeq: Long,
    val encryptedBytes: ByteArray?,
    val isDelete: Boolean,
)

internal interface ProfileCachePersistence {
    fun load(binding: String, nowMs: Long): CachedProfileSnapshot?
    fun save(binding: String, snapshot: CachedProfileSnapshot, nowMs: Long)
    fun clear()
    fun clearTransient() { clear() }
    fun loadDrafts(binding: String, nowMs: Long): Map<String, CachedDraftEntry> = emptyMap()
    fun loadDraftsChecked(binding: String, nowMs: Long): Map<String, CachedDraftEntry>? = loadDrafts(binding, nowMs)
    fun saveDrafts(binding: String, drafts: Map<String, CachedDraftEntry>, nowMs: Long) {}
    fun loadReplyMedia(binding: String, profileRef: String, mediaId: String, nowMs: Long): ByteArray?
    fun saveReplyMedia(binding: String, profileRef: String, mediaId: String, bytes: ByteArray, nowMs: Long)
    fun purgeProfile(binding: String, profileRef: String, nowMs: Long = System.currentTimeMillis()): Boolean = true
}

internal class EncryptedProfileCacheStore(
    private val cacheDir: File,
    private val cipherProvider: () -> CacheCipher,
    private val onRotateKey: (() -> Boolean)? = null,
    initialQuarantined: Boolean = false,
    private val onQuarantineChanged: ((Boolean) -> Boolean)? = null,
    private val draftsDir: File = cacheDir,
) : ProfileCachePersistence {
    constructor(cacheDir: File, cipher: CacheCipher) : this(cacheDir, { cipher }, null, false, null, cacheDir)
    @Volatile var lastClearClean: Boolean = true
        private set
    private val quarantineMarker = File(cacheDir, ".cache-quarantine")
    @Volatile private var quarantined: Boolean = initialQuarantined || quarantineMarker.exists()

    private val cipher: CacheCipher get() = cipherProvider()
    private val lock = Any()
    private val draftsLock = Any()
    private val nextWriteSeq = java.util.concurrent.atomic.AtomicLong(0L)
    private var lastSnapshotSeq: Long = Long.MIN_VALUE
    private var lastDraftsSeq: Long = Long.MIN_VALUE
    private val snapshotFile = File(cacheDir, "profile-cache-v1.enc")
    private val draftsFile = File(draftsDir, "profile-drafts-v1.enc")
    private val mediaDir = File(cacheDir, "reply-media-v1")

    fun allocateWriteSeq(): Long = nextWriteSeq.incrementAndGet()

    override fun load(binding: String, nowMs: Long): CachedProfileSnapshot? = synchronized(lock) {
        if (quarantined || binding.isBlank() || !snapshotFile.isFile) return null
        return runCatching {
            val decrypted = cipher.decrypt(snapshotFile.readBytes())
            val root = JSONObject(String(decrypted, Charsets.UTF_8))
            if (root.optInt("schema_version", -1) != 1 || root.optString("binding") != binding) return null
            val savedAtMs = root.optLong("saved_at_ms", 0L)
            if (savedAtMs <= 0L || nowMs - savedAtMs > ProfileCacheLimits.CONVERSATION_TTL_MS) {
                runCatching { snapshotFile.delete() }
                return null
            }
            val catalog = mutableListOf<LocalProfile>()
            val catalogArr = root.optJSONArray("catalog") ?: JSONArray()
            for (i in 0 until catalogArr.length()) {
                val o = catalogArr.optJSONObject(i) ?: continue
                val ref = o.optString("ref")
                val label = o.optString("label")
                if (validLocalProfileRef(ref) && label.isNotBlank()) {
                    catalog += LocalProfile(ref, label)
                }
            }
            val inventory = linkedMapOf<String, List<JSONObject>>()
            val invObj = root.optJSONObject("inventory") ?: JSONObject()
            val invKeys = invObj.keys()
            while (invKeys.hasNext()) {
                val ref = invKeys.next()
                val arr = invObj.optJSONArray(ref) ?: continue
                val rows = mutableListOf<JSONObject>()
                for (i in 0 until minOf(arr.length(), ProfileCacheLimits.MAX_INVENTORY_PER_PROFILE)) {
                    arr.optJSONObject(i)?.let { rows += JSONObject(it.toString()) }
                }
                inventory[ref] = rows
            }
            val conversations = linkedMapOf<String, CachedConversationWindow>()
            val convArr = root.optJSONArray("conversations") ?: JSONArray()
            val decoded = mutableListOf<CachedConversationWindow>()
            for (i in 0 until convArr.length()) {
                val o = convArr.optJSONObject(i) ?: continue
                val lastOpened = o.optLong("last_opened_at_ms", 0L)
                if (lastOpened <= 0L || nowMs - lastOpened > ProfileCacheLimits.CONVERSATION_TTL_MS) continue
                val ownerObj = o.optJSONObject("owner") ?: continue
                val owner = MobileViewOwner.read(ownerObj) ?: continue
                val rowsArr = o.optJSONArray("rows") ?: JSONArray()
                val rows = mutableListOf<JSONObject>()
                for (r in 0 until minOf(rowsArr.length(), ProfileCacheLimits.MAX_ROWS_PER_CONVERSATION)) {
                    rowsArr.optJSONObject(r)?.let { rows += JSONObject(it.toString()) }
                }
                val profileRef = o.optString("profile_ref")
                val sessionId = o.optString("session_id")
                if (!validLocalProfileRef(profileRef) || sessionId.isBlank()) continue
                decoded += CachedConversationWindow(
                    profileRef = profileRef,
                    sessionId = sessionId,
                    title = o.optString("title").ifBlank { "Rozmowa" },
                    owner = owner,
                    rows = rows,
                    revision = o.optString("revision"),
                    upperBound = o.optString("upper_bound"),
                    hasMore = o.optBoolean("has_more", false),
                    cursor = o.optString("cursor").takeIf { it.isNotEmpty() && !o.isNull("cursor") },
                    executionJson = o.optString("execution_json", "{}"),
                    lastOpenedAtMs = lastOpened,
                    visibleHead = o.optString("visible_head").takeIf { it.isNotEmpty() && !o.isNull("visible_head") },
                )
            }
            decoded
                .sortedByDescending { it.lastOpenedAtMs }
                .take(ProfileCacheLimits.MAX_CACHED_CONVERSATIONS)
                .forEach { conversations[it.cacheKey()] = it }
            val drafts = linkedMapOf<String, CachedDraftEntry>()
            val draftsObj = root.optJSONObject("drafts")
            if (draftsObj != null) {
                val keys = draftsObj.keys()
                while (keys.hasNext()) {
                    val k = keys.next()
                    val entry = draftsObj.optJSONObject(k) ?: continue
                    val updatedAt = entry.optLong("updated_at_ms", 0L)
                    val txt = entry.optString("text")
                    if (updatedAt > 0L && nowMs - updatedAt <= ProfileCacheLimits.CONVERSATION_TTL_MS &&
                        txt.isNotBlank() && txt.length <= 32_000
                    ) {
                        drafts[k] = CachedDraftEntry(txt, updatedAt)
                    }
                }
            }
            CachedProfileSnapshot(catalog, inventory, conversations, savedAtMs, drafts)
        }.getOrNull()
    }

    override fun save(binding: String, snapshot: CachedProfileSnapshot, nowMs: Long) {
        saveInternal(binding, snapshot, nowMs)
    }

    private fun saveInternal(
        binding: String,
        snapshot: CachedProfileSnapshot,
        nowMs: Long,
        writeDrafts: Boolean = true,
    ): Boolean =
        synchronized(lock) {
            if (quarantined || binding.isBlank()) return@synchronized false
            runCatching {
                val activeConvs = snapshot.conversations.values
                    .filter { nowMs - it.lastOpenedAtMs <= ProfileCacheLimits.CONVERSATION_TTL_MS }
                    .sortedByDescending { it.lastOpenedAtMs }
                    .take(ProfileCacheLimits.MAX_CACHED_CONVERSATIONS)
                    .toMutableList()

                fun encode(convs: List<CachedConversationWindow>): ByteArray {
                    val root = JSONObject()
                        .put("schema_version", 1)
                        .put("binding", binding)
                        .put("saved_at_ms", nowMs)
                    val catArr = JSONArray()
                    snapshot.catalog.forEach { p ->
                        catArr.put(JSONObject().put("ref", p.ref).put("label", p.label))
                    }
                    root.put("catalog", catArr)
                    val invObj = JSONObject()
                    snapshot.inventory.forEach { (ref, list) ->
                        val arr = JSONArray()
                        list.take(ProfileCacheLimits.MAX_INVENTORY_PER_PROFILE).forEach { arr.put(JSONObject(it.toString())) }
                        invObj.put(ref, arr)
                    }
                    root.put("inventory", invObj)
                    val convArr = JSONArray()
                    convs.forEach { c ->
                        val rowsArr = JSONArray()
                        c.rows.takeLast(ProfileCacheLimits.MAX_ROWS_PER_CONVERSATION).forEach {
                            rowsArr.put(JSONObject(it.toString()))
                        }
                        convArr.put(
                            JSONObject()
                                .put("profile_ref", c.profileRef)
                                .put("session_id", c.sessionId)
                                .put("title", c.title)
                                .put(
                                    "owner",
                                    JSONObject()
                                        .put("instance_id", c.owner.instanceId)
                                        .put("profile_id", c.owner.profileId)
                                        .put("authority_epoch", c.owner.authorityEpoch),
                                )
                                .put("rows", rowsArr)
                                .put("revision", c.revision)
                                .put("upper_bound", c.upperBound)
                                .put("has_more", c.hasMore)
                                .put("cursor", c.cursor ?: JSONObject.NULL)
                                .put("execution_json", c.executionJson)
                                .put("last_opened_at_ms", c.lastOpenedAtMs)
                                .put("visible_head", c.visibleHead ?: JSONObject.NULL),
                        )
                    }
                    root.put("conversations", convArr)
                    if (snapshot.drafts.isNotEmpty()) {
                        val draftsObj = JSONObject()
                        snapshot.drafts.entries
                            .filter { it.value.text.isNotBlank() && nowMs - it.value.updatedAtMs <= ProfileCacheLimits.CONVERSATION_TTL_MS }
                            .sortedByDescending { it.value.updatedAtMs }
                            .take(ProfileCacheLimits.MAX_DRAFTS)
                            .forEach { (k, v) ->
                                draftsObj.put(
                                    k,
                                    JSONObject()
                                        .put("text", truncateMessageTextSafe(v.text).first)
                                        .put("updated_at_ms", v.updatedAtMs),
                                )
                            }
                        if (draftsObj.length() > 0) root.put("drafts", draftsObj)
                    }
                    return root.toString().toByteArray(Charsets.UTF_8)
                }

                var plain = encode(activeConvs)
                while (plain.size > ProfileCacheLimits.MAX_SNAPSHOT_BYTES && activeConvs.isNotEmpty()) {
                    activeConvs.removeAt(activeConvs.lastIndex)
                    plain = encode(activeConvs)
                }
                if (plain.size > ProfileCacheLimits.MAX_SNAPSHOT_BYTES) return@synchronized false
                cacheDir.mkdirs()
                val encrypted = cipher.encrypt(plain)
                val tmp = File(cacheDir, "profile-cache-v1.enc.tmp")
                tmp.writeBytes(encrypted)
                if (snapshotFile.exists()) snapshotFile.delete()
                if (!tmp.renameTo(snapshotFile)) {
                    tmp.copyTo(snapshotFile, overwrite = true)
                    tmp.delete()
                }
                if (writeDrafts) {
                    saveDraftsInternal(binding, snapshot.drafts, nowMs, writeSeq = allocateWriteSeq())
                }
                true
            }.getOrDefault(false)
        }

    override fun loadDrafts(binding: String, nowMs: Long): Map<String, CachedDraftEntry> =
        loadDraftsChecked(binding, nowMs) ?: emptyMap()

    override fun loadDraftsChecked(binding: String, nowMs: Long): Map<String, CachedDraftEntry>? = synchronized(draftsLock) {
        if (quarantined || binding.isBlank()) return null
        val activeCipher = runCatching { cipher }.getOrNull() ?: return null
        if (!draftsFile.isFile) return emptyMap()
        return runCatching {
            val decrypted = activeCipher.decrypt(draftsFile.readBytes())
            val root = JSONObject(String(decrypted, Charsets.UTF_8))
            if (root.optInt("schema_version", -1) != 1 || root.optString("binding") != binding) return@runCatching emptyMap()
            val draftsObj = root.optJSONObject("drafts") ?: return@runCatching emptyMap()
            val out = linkedMapOf<String, CachedDraftEntry>()
            val keys = draftsObj.keys()
            while (keys.hasNext()) {
                val k = keys.next()
                val d = draftsObj.optJSONObject(k) ?: continue
                val txt = d.optString("text")
                val upd = d.optLong("updated_at_ms", 0L)
                if (txt.isNotBlank() && txt.length <= 32_000 && upd > 0L && nowMs - upd <= ProfileCacheLimits.CONVERSATION_TTL_MS) {
                    out[k] = CachedDraftEntry(txt, upd)
                }
            }
            out
        }.getOrNull()
    }

    override fun saveDrafts(binding: String, drafts: Map<String, CachedDraftEntry>, nowMs: Long) {
        saveDraftsInternal(binding, drafts, nowMs, writeSeq = allocateWriteSeq())
    }

    fun saveDraftsConfirmed(binding: String, drafts: Map<String, CachedDraftEntry>, nowMs: Long): Boolean =
        saveDraftsInternal(binding, drafts, nowMs, writeSeq = allocateWriteSeq())

    /**
     * R15-08: Pre-encrypt drafts in RAM while the biometric cache cipher is still unlocked
     * (pure CPU, zero disk IO, zero lock wait) so commitPreparedDraftsWrite can persist on IO
     * even after lockSession() immediately wipes the DEK.
     */
    fun prepareEncryptedDraftsWrite(
        binding: String,
        drafts: Map<String, CachedDraftEntry>,
        nowMs: Long,
    ): PreparedDraftsWrite? {
        if (quarantined || binding.isBlank()) return null
        val gen = draftGeneration.get()
        val seq = allocateWriteSeq()
        return runCatching {
            val activeCipher = cipher
            val active = drafts.entries
                .filter { it.value.text.isNotBlank() && nowMs - it.value.updatedAtMs <= ProfileCacheLimits.CONVERSATION_TTL_MS }
                .sortedByDescending { it.value.updatedAtMs }
                .take(ProfileCacheLimits.MAX_DRAFTS)
            if (active.isEmpty()) {
                return@runCatching PreparedDraftsWrite(gen, seq, encryptedBytes = null, isDelete = true)
            }
            val draftsObj = JSONObject()
            active.forEach { (k, v) ->
                draftsObj.put(
                    k,
                    JSONObject()
                        .put("text", truncateMessageTextSafe(v.text).first)
                        .put("updated_at_ms", v.updatedAtMs),
                )
            }
            val root = JSONObject()
                .put("schema_version", 1)
                .put("binding", binding)
                .put("saved_at_ms", nowMs)
                .put("drafts", draftsObj)
            val plain = root.toString().toByteArray(Charsets.UTF_8)
            val encrypted = activeCipher.encrypt(plain)
            PreparedDraftsWrite(gen, seq, encryptedBytes = encrypted, isDelete = false)
        }.getOrNull()
    }

    fun commitPreparedDraftsWrite(prepared: PreparedDraftsWrite): Boolean = synchronized(draftsLock) {
        if (quarantined || draftGeneration.get() != prepared.generation || prepared.writeSeq < lastDraftsSeq) {
            return false
        }
        return runCatching {
            if (prepared.isDelete) {
                runCatching { draftsFile.delete() }
                runCatching { File(draftsDir, "profile-drafts-v1.enc.tmp").delete() }
                lastDraftsSeq = prepared.writeSeq
                return@runCatching true
            }
            val encrypted = prepared.encryptedBytes ?: return@runCatching false
            draftsDir.mkdirs()
            val tmp = File(draftsDir, "profile-drafts-v1.enc.tmp")
            tmp.writeBytes(encrypted)
            if (draftsFile.exists()) draftsFile.delete()
            if (!tmp.renameTo(draftsFile)) {
                tmp.copyTo(draftsFile, overwrite = true)
                tmp.delete()
            }
            lastDraftsSeq = prepared.writeSeq
            true
        }.getOrDefault(false)
    }

    private fun saveDraftsInternal(
        binding: String,
        drafts: Map<String, CachedDraftEntry>,
        nowMs: Long,
        writeSeq: Long = allocateWriteSeq(),
    ): Boolean = synchronized(draftsLock) {
        if (quarantined || binding.isBlank() || writeSeq < lastDraftsSeq) return false
        return runCatching {
            // R15-01: Require an unlocked biometric cipher BEFORE deciding to delete profile-drafts-v1.enc.
            val activeCipher = cipher
            val active = drafts.entries
                .filter { it.value.text.isNotBlank() && nowMs - it.value.updatedAtMs <= ProfileCacheLimits.CONVERSATION_TTL_MS }
                .sortedByDescending { it.value.updatedAtMs }
                .take(ProfileCacheLimits.MAX_DRAFTS)
            if (active.isEmpty()) {
                runCatching { draftsFile.delete() }
                runCatching { File(draftsDir, "profile-drafts-v1.enc.tmp").delete() }
                lastDraftsSeq = writeSeq
                return@runCatching true
            }
            val draftsObj = JSONObject()
            active.forEach { (k, v) ->
                draftsObj.put(
                    k,
                    JSONObject()
                        .put("text", truncateMessageTextSafe(v.text).first)
                        .put("updated_at_ms", v.updatedAtMs),
                )
            }
            val root = JSONObject()
                .put("schema_version", 1)
                .put("binding", binding)
                .put("saved_at_ms", nowMs)
                .put("drafts", draftsObj)
            val plain = root.toString().toByteArray(Charsets.UTF_8)
            draftsDir.mkdirs()
            val encrypted = activeCipher.encrypt(plain)
            val tmp = File(draftsDir, "profile-drafts-v1.enc.tmp")
            tmp.writeBytes(encrypted)
            if (draftsFile.exists()) draftsFile.delete()
            if (!tmp.renameTo(draftsFile)) {
                tmp.copyTo(draftsFile, overwrite = true)
                tmp.delete()
            }
            lastDraftsSeq = writeSeq
            true
        }.getOrDefault(false)
    }

    override fun clearTransient() {
        synchronized(lock) {
            clearGeneration.incrementAndGet()
            runCatching { snapshotFile.delete() }
            runCatching { File(cacheDir, "profile-cache-v1.enc.tmp").delete() }
            if (mediaDir.isDirectory) {
                mediaDir.listFiles()?.forEach { f -> runCatching { f.delete() } }
            }
        }
    }

    private val clearGeneration = java.util.concurrent.atomic.AtomicLong(0L)
    // Closing the app discards transient snapshots, but pre-lock ciphertext must still reach the draft file.
    private val draftGeneration = java.util.concurrent.atomic.AtomicLong(0L)

    fun currentGeneration(): Long = clearGeneration.get()

    fun saveIfGeneration(
        generation: Long,
        binding: String,
        snapshot: CachedProfileSnapshot,
        nowMs: Long,
        writeSeq: Long = allocateWriteSeq(),
        writeDrafts: Boolean = true,
    ): Boolean = synchronized(lock) {
        if (clearGeneration.get() != generation || writeSeq < lastSnapshotSeq) return@synchronized false
        lastSnapshotSeq = writeSeq
        saveInternal(binding, snapshot, nowMs, writeDrafts = false)
        writeDrafts && saveDraftsInternal(binding, snapshot.drafts, nowMs, writeSeq = writeSeq)
    }

    fun saveReplyMediaIfGeneration(
        generation: Long,
        binding: String,
        profileRef: String,
        mediaId: String,
        bytes: ByteArray,
        nowMs: Long,
    ) {
        synchronized(lock) {
            if (clearGeneration.get() != generation) return
            saveReplyMedia(binding, profileRef, mediaId, bytes, nowMs)
        }
    }

    override fun clear() {
        synchronized(lock) {
            synchronized(draftsLock) {
            clearGeneration.incrementAndGet()
            draftGeneration.incrementAndGet()
            val snapOk = !snapshotFile.exists() || runCatching { snapshotFile.delete() }.getOrDefault(false)
            val tmpFile = File(cacheDir, "profile-cache-v1.enc.tmp")
            val tmpOk = !tmpFile.exists() || runCatching { tmpFile.delete() }.getOrDefault(false)
            val draftsOk = !draftsFile.exists() || runCatching { draftsFile.delete() }.getOrDefault(false)
            val draftsTmp = File(draftsDir, "profile-drafts-v1.enc.tmp")
            val draftsTmpOk = !draftsTmp.exists() || runCatching { draftsTmp.delete() }.getOrDefault(false)
            val mediaOk = if (mediaDir.isDirectory) {
                val listed = mediaDir.listFiles()
                if (listed == null) false else listed.all { f -> runCatching { f.delete() }.getOrDefault(false) && !f.exists() }
            } else true
            val keyOk = runCatching { onRotateKey?.invoke() ?: true }.getOrDefault(false)
            val filesAndKeyOk = snapOk && tmpOk && draftsOk && draftsTmpOk && mediaOk && keyOk
            if (filesAndKeyOk) {
                runCatching { quarantineMarker.delete() }
                val markerGone = !quarantineMarker.exists()
                val prefCleared = if (markerGone) {
                    runCatching { onQuarantineChanged?.invoke(false) ?: true }.getOrDefault(false)
                } else {
                    false
                }
                lastClearClean = markerGone && prefCleared
                quarantined = !lastClearClean
                if (quarantined) {
                    runCatching { cacheDir.mkdirs(); quarantineMarker.writeText("1") }
                    runCatching { onQuarantineChanged?.invoke(true) }
                }
            } else {
                lastClearClean = false
                quarantined = true
                runCatching { cacheDir.mkdirs(); quarantineMarker.writeText("1") }
                runCatching { onQuarantineChanged?.invoke(true) }
            }
            }
        }
    }

    private fun profilePrefix(binding: String, profileRef: String): String {
        val key = "$binding\u0000$profileRef".toByteArray(Charsets.UTF_8)
        return MessageDigest.getInstance("SHA-256").digest(key).take(8).joinToString("") { "%02x".format(it) }
    }

    private fun mediaFile(binding: String, profileRef: String, mediaId: String): File {
        val prefix = profilePrefix(binding, profileRef)
        val key = "$binding\u0000$profileRef\u0000$mediaId".toByteArray(Charsets.UTF_8)
        val hex = MessageDigest.getInstance("SHA-256").digest(key).joinToString("") { "%02x".format(it) }
        return File(mediaDir, "${prefix}_$hex.enc")
    }

    override fun purgeProfile(binding: String, profileRef: String, nowMs: Long): Boolean {
        synchronized(lock) {
            if (binding.isBlank() || profileRef.isBlank()) return true
            // Bump generation so any in-flight saveIfGeneration/saveReplyMediaIfGeneration from before marking Sealed is rejected.
            clearGeneration.incrementAndGet()
            synchronized(draftsLock) { draftGeneration.incrementAndGet() }
            var mediaOk = true
            // 1. Delete all encrypted media files for this profile (plus any legacy unprefixed files).
            if (mediaDir.isDirectory) {
                val prefix = "${profilePrefix(binding, profileRef)}_"
                val listed = mediaDir.listFiles()
                if (listed == null) {
                    mediaOk = false
                } else {
                    listed.forEach { f ->
                        if (f.isFile && (f.name.startsWith(prefix) || !f.name.contains('_'))) {
                            val deleted = runCatching { f.delete() }.getOrDefault(false) && !f.exists()
                            if (!deleted) mediaOk = false
                        }
                    }
                }
            }
            val tmpFile = File(cacheDir, "profile-cache-v1.enc.tmp")
            // 2. Strip catalog, inventory, conversations & drafts for this profile from profile-cache-v1.enc.
            // If cipher is already locked (load returns null), fail closed by deleting the snapshot file on disk.
            val existing = load(binding, nowMs)
            var snapOk = true
            var tmpOk = true
            if (existing == null) {
                snapOk = !snapshotFile.exists() || (runCatching { snapshotFile.delete() }.getOrDefault(false) && !snapshotFile.exists())
                tmpOk = !tmpFile.exists() || (runCatching { tmpFile.delete() }.getOrDefault(false) && !tmpFile.exists())
            } else {
                val filtered = CachedProfileSnapshot(
                    catalog = existing.catalog.filterNot { it.ref == profileRef },
                    inventory = existing.inventory.filterKeys { it != profileRef },
                    conversations = existing.conversations.filterValues { it.profileRef != profileRef },
                    savedAtMs = nowMs,
                    drafts = existing.drafts.filterKeys { !it.startsWith("$profileRef|") },
                )
                if (!saveInternal(binding, filtered, nowMs, writeDrafts = false)) {
                    // Fail closed if cache cipher locked or write failed after load(): remove the unfiltered snapshot.
                    snapOk = !snapshotFile.exists() || (runCatching { snapshotFile.delete() }.getOrDefault(false) && !snapshotFile.exists())
                    tmpOk = !tmpFile.exists() || (runCatching { tmpFile.delete() }.getOrDefault(false) && !tmpFile.exists())
                }
            }
            var draftsOk = true
            val existingDrafts = loadDrafts(binding, nowMs)
            val filteredDrafts = existingDrafts.filterKeys { !it.startsWith("$profileRef|") }
            if (draftsFile.exists()) {
                if (filteredDrafts.size != existingDrafts.size) {
                    if (!saveDraftsInternal(binding, filteredDrafts, nowMs)) {
                        draftsOk = !draftsFile.exists() || (runCatching { draftsFile.delete() }.getOrDefault(false) && !draftsFile.exists())
                    }
                } else if (existingDrafts.isEmpty()) {
                    // Fail closed if drafts file existed but could not be decrypted.
                    draftsOk = runCatching { draftsFile.delete() }.getOrDefault(false) && !draftsFile.exists()
                }
            }
            val ok = mediaOk && snapOk && tmpOk && draftsOk
            if (!ok) {
                quarantined = true
                lastClearClean = false
                runCatching { onQuarantineChanged?.invoke(true) }
                runCatching { cacheDir.mkdirs(); quarantineMarker.writeText("1") }
                runCatching { onRotateKey?.invoke() ?: false }.getOrDefault(false)
                return false
            }
            return true
        }
    }

    override fun loadReplyMedia(binding: String, profileRef: String, mediaId: String, nowMs: Long): ByteArray? =
        synchronized(lock) {
            if (quarantined || binding.isBlank()) return null
            val file = mediaFile(binding, profileRef, mediaId)
            if (!file.isFile) return null
            if (nowMs - file.lastModified() > ProfileCacheLimits.CONVERSATION_TTL_MS) {
                runCatching { file.delete() }
                return null
            }
            return runCatching {
                val bytes = cipher.decrypt(file.readBytes())
                runCatching { file.setLastModified(nowMs) }
                bytes
            }.getOrElse {
                runCatching { file.delete() }
                null
            }
        }

    override fun saveReplyMedia(binding: String, profileRef: String, mediaId: String, bytes: ByteArray, nowMs: Long) {
        synchronized(lock) {
            if (quarantined || binding.isBlank() || bytes.isEmpty() || bytes.size > 25 * 1024 * 1024) return
            runCatching {
                mediaDir.mkdirs()
                val file = mediaFile(binding, profileRef, mediaId)
                val tmp = File(mediaDir, "${file.name}.tmp")
                tmp.writeBytes(cipher.encrypt(bytes))
                if (file.exists()) file.delete()
                if (!tmp.renameTo(file)) {
                    tmp.copyTo(file, overwrite = true)
                    tmp.delete()
                }
                runCatching { file.setLastModified(nowMs) }
                pruneMediaLocked(nowMs)
            }
        }
    }

    private fun pruneMediaLocked(nowMs: Long) {
        if (!mediaDir.isDirectory) return
        val files = mediaDir.listFiles()?.filter { it.isFile }?.toMutableList() ?: return
        val iter = files.iterator()
        while (iter.hasNext()) {
            val f = iter.next()
            if (f.name.endsWith(".tmp") || nowMs - f.lastModified() > ProfileCacheLimits.CONVERSATION_TTL_MS) {
                runCatching { f.delete() }
                iter.remove()
            }
        }
        var total = files.sumOf { it.length() }
        if (total <= ProfileCacheLimits.MAX_MEDIA_DISK_BYTES) return
        files.sortBy { it.lastModified() }
        for (f in files) {
            if (total <= ProfileCacheLimits.MAX_MEDIA_DISK_BYTES) break
            val len = f.length()
            if (runCatching { f.delete() }.getOrDefault(false)) {
                total -= len
            }
        }
    }

    companion object {
        fun clearFilesOnDisk(cacheDir: File): Boolean {
            val snap = File(cacheDir, "profile-cache-v1.enc")
            val tmp = File(cacheDir, "profile-cache-v1.enc.tmp")
            val media = File(cacheDir, "reply-media-v1")
            val snapOk = !snap.exists() || (runCatching { snap.delete() }.getOrDefault(false) && !snap.exists())
            val tmpOk = !tmp.exists() || (runCatching { tmp.delete() }.getOrDefault(false) && !tmp.exists())
            val mediaOk = !media.exists() || (runCatching { media.deleteRecursively() }.getOrDefault(false) && !media.exists())
            return snapOk && tmpOk && mediaOk
        }
    }
}
