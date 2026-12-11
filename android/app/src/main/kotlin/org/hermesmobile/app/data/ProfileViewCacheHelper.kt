package org.hermesmobile.app.data

import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicLong
import java.util.concurrent.atomic.AtomicReference
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONObject

internal data class DraftPutResult(
    val truncated: Boolean,
    val evictedCount: Int,
)

/** Manages the bounded 7-day LRU conversation cache and reply-media RAM + encrypted disk cache. */
internal class ProfileViewCacheHelper(
    private val scope: CoroutineScope,
    private val clock: () -> Long,
    private val cachePersistence: (() -> ProfileCachePersistence?)?,
    private val privateProfilesProvider: () -> Set<String> = { emptySet() },
) {
    private data class PendingSnapshotWrite(
        val store: ProfileCachePersistence,
        val binding: String,
        val snapshot: CachedProfileSnapshot,
        val nowMs: Long,
        val generation: Long?,
        val writeSeq: Long?,
        val draftRevision: Long?,
    )

    private val replyMediaCache = LinkedHashMap<Triple<String, String, String>, ByteArray>(24, 0.75f, true)
    private val ramGeneration = AtomicLong(0L)
    private val conversationCache = LinkedHashMap<String, CachedConversationWindow>()
    private val draftCache = LinkedHashMap<String, CachedDraftEntry>()
    private var draftsHydratedBinding: String? = null
    private var draftRevision = 0L
    private var savedRevision = 0L
    private val editedBeforeHydration = mutableSetOf<String>()

    private fun markSaved(binding: String, revision: Long) = synchronized(draftCache) {
        if (draftsHydratedBinding == binding && draftRevision == revision) savedRevision = revision
    }
    private val pendingSnapshot = AtomicReference<PendingSnapshotWrite?>(null)
    private val snapshotWorkerRunning = AtomicBoolean(false)

    private fun isPrivate(profileRef: String): Boolean = profileRef in privateProfilesProvider()

    fun hydrateFromDisk(pc: ProfileReadAuthority): Pair<List<LocalProfile>, Map<String, ProfileInventory>>? {
        val store = cachePersistence?.invoke() ?: return null
        val now = clock()
        val priv = privateProfilesProvider()
        // R14-01 / R15-01: Hydrate biometric-encrypted normal-profile drafts independently and only mark
        // draftsHydratedBinding when decryption/read succeeded (never allowing an unhydrated empty map to delete disk).
        val diskDrafts = runCatching { store.loadDraftsChecked(pc.binding, now) }.getOrNull()
        val cached = runCatching { store.load(pc.binding, now) }.getOrNull()
        synchronized(draftCache) {
            draftCache.clear()
            cached?.drafts?.forEach { (k, v) ->
                val ref = k.substringBefore('|')
                if (ref !in priv) draftCache[k] = v
            }
            diskDrafts?.forEach { (k, v) ->
                val ref = k.substringBefore('|')
                if (ref !in priv) {
                    val prev = draftCache[k]
                    if (prev == null || v.updatedAtMs >= prev.updatedAtMs) {
                        draftCache[k] = v
                    }
                }
            }
            if (diskDrafts != null) {
                draftsHydratedBinding = pc.binding
                savedRevision = draftRevision
                editedBeforeHydration.clear()
            }
        }
        if (cached == null) return null
        synchronized(conversationCache) {
            conversationCache.clear()
            cached.conversations.forEach { (k, v) -> if (v.profileRef !in priv) conversationCache[k] = v }
        }
        val hydratedInventory = linkedMapOf<String, ProfileInventory>()
        cached.inventory.forEach { (ref, metas) ->
            if (ref in priv) return@forEach
            val rows = metas.mapNotNull { meta ->
                val sid = meta.optString("session_id").takeIf { it.isNotBlank() } ?: return@mapNotNull null
                ProfileConversation(ProfileConversationKey(pc, ref, sid), meta)
            }
            if (rows.isNotEmpty()) {
                hydratedInventory[ref] = ProfileInventory(rows, null, partial = false, pages = 1)
            }
        }
        return cached.catalog to hydratedInventory
    }

    fun draftsReady(binding: String): Boolean = synchronized(draftCache) {
        binding.isNotBlank() && draftsHydratedBinding == binding
    }

    fun retryDraftHydration(pc: ProfileReadAuthority): Boolean {
        synchronized(draftCache) { if (draftsHydratedBinding != null) return false }
        val store = cachePersistence?.invoke() ?: return false
        val now = clock()
        val disk = runCatching { store.loadDraftsChecked(pc.binding, now) }.getOrNull() ?: return false
        val privateRefs = privateProfilesProvider()
        synchronized(draftCache) {
            if (draftsHydratedBinding != null) return false
            disk.entries.sortedByDescending { it.value.updatedAtMs }.forEach { (key, entry) ->
                if (key !in editedBeforeHydration && key.substringBefore('|') !in privateRefs &&
                    now - entry.updatedAtMs <= ProfileCacheLimits.CONVERSATION_TTL_MS &&
                    (draftCache.size < ProfileCacheLimits.MAX_DRAFTS || key in draftCache) &&
                    entry.updatedAtMs >= (draftCache[key]?.updatedAtMs ?: 0L)) {
                    draftCache[key] = entry
                }
            }
            draftsHydratedBinding = pc.binding
            editedBeforeHydration.clear()
        }
        return true
    }

    fun getCachedConversation(profileRef: String, sessionId: String): CachedConversationWindow? =
        synchronized(conversationCache) { conversationCache["$profileRef|$sessionId"] }

    fun getDraft(profileRef: String, sessionId: String): String = synchronized(draftCache) {
        val key = "$profileRef|$sessionId"
        val entry = draftCache[key] ?: return ""
        if (clock() - entry.updatedAtMs > ProfileCacheLimits.CONVERSATION_TTL_MS) {
            draftCache.remove(key)
            return ""
        }
        entry.text
    }

    fun putDraft(profileRef: String, sessionId: String, text: String): DraftPutResult {
        val key = "$profileRef|$sessionId"
        val (safeText, truncated) = truncateMessageTextSafe(text)
        var evictedCount = 0
        synchronized(draftCache) {
            if (safeText.isBlank()) {
                draftCache.remove(key)
            } else {
                val now = clock()
                val expIter = draftCache.entries.iterator()
                while (expIter.hasNext()) {
                    if (now - expIter.next().value.updatedAtMs > ProfileCacheLimits.CONVERSATION_TTL_MS) {
                        expIter.remove()
                    }
                }
                draftCache[key] = CachedDraftEntry(safeText, now)
                while (draftCache.size > ProfileCacheLimits.MAX_DRAFTS) {
                    val oldest = draftCache.entries
                        .filter { it.key != key }
                        .minByOrNull { it.value.updatedAtMs }
                        ?.key ?: break
                    draftCache.remove(oldest)
                    evictedCount += 1
                }
            }
            if (!isPrivate(profileRef)) {
                if (draftsHydratedBinding == null) editedBeforeHydration += key
                draftRevision++
            }
        }
        return DraftPutResult(truncated = truncated, evictedCount = evictedCount)
    }

    /** Dropping a queued copy requires a confirmed write of this exact, still-current draft. */
    suspend fun commitRestoredDraft(binding: String, profileRef: String, sessionId: String, text: String): Boolean {
        if (binding.isBlank() || isPrivate(profileRef)) return false
        val store = cachePersistence?.invoke() ?: return false
        val key = "$profileRef|$sessionId"
        val priv = privateProfilesProvider()
        val (copy, revision) = synchronized(draftCache) {
            if (draftsHydratedBinding != binding || draftCache[key]?.text != text) return false
            LinkedHashMap(draftCache.filterKeys { it.substringBefore('|') !in priv }) to draftRevision
        }
        if (copy[key]?.text != text) return false
        val now = clock()
        val committed = if (store is EncryptedProfileCacheStore) {
            val prepared = store.prepareEncryptedDraftsWrite(binding, copy, now) ?: return false
            withContext(Dispatchers.IO) { store.commitPreparedDraftsWrite(prepared) }
        } else {
            runCatching {
                store.saveDrafts(binding, copy, now)
                store.loadDraftsChecked(binding, now)?.get(key) == copy[key]
            }.getOrDefault(false)
        }
        if (!committed || isPrivate(profileRef)) return false
        return synchronized(draftCache) {
            if (draftsHydratedBinding != binding || draftRevision != revision || draftCache[key]?.text != text) return false
            savedRevision = revision
            true
        }
    }

    fun flushDraftsSync(binding: String) {
        val store = cachePersistence?.invoke() ?: return
        if (binding.isBlank()) return
        val priv = privateProfilesProvider()
        val (draftCopy, revision) = synchronized(draftCache) {
            if (draftsHydratedBinding != binding) return
            LinkedHashMap(draftCache.filterKeys { it.substringBefore('|') !in priv }) to draftRevision
        }
        val saved = runCatching {
            if (store is EncryptedProfileCacheStore) store.saveDraftsConfirmed(binding, draftCopy, clock())
            else { store.saveDrafts(binding, draftCopy, clock()); true }
        }.getOrDefault(false)
        if (saved) markSaved(binding, revision)
    }

    /**
     * R15-08: Synchronously pre-encrypt dirty normal-profile drafts in RAM before lockSession() wipes the DEK,
     * then commit the pre-encrypted ciphertext asynchronously on Dispatchers.IO without blocking Main.
     */
    fun flushDirtyDraftsBeforeLock(binding: String) {
        val store = cachePersistence?.invoke() ?: return
        if (binding.isBlank()) return
        val priv = privateProfilesProvider()
        val (draftCopy, revision) = synchronized(draftCache) {
            if (savedRevision == draftRevision || draftsHydratedBinding != binding) return
            LinkedHashMap(draftCache.filterKeys { it.substringBefore('|') !in priv }) to draftRevision
        }
        val now = clock()
        if (store is EncryptedProfileCacheStore) {
            val prepared = store.prepareEncryptedDraftsWrite(binding, draftCopy, now) ?: return
            scope.launch(Dispatchers.IO) {
                if (runCatching { store.commitPreparedDraftsWrite(prepared) }.getOrDefault(false)) markSaved(binding, revision)
            }
        } else {
            if (runCatching { store.saveDrafts(binding, draftCopy, now) }.isSuccess) markSaved(binding, revision)
        }
    }

    fun clearDraft(profileRef: String, sessionId: String) {
        synchronized(draftCache) {
            val key = "$profileRef|$sessionId"
            val removed = draftCache.remove(key)
            if (!isPrivate(profileRef) && (removed != null || draftsHydratedBinding == null)) {
                if (draftsHydratedBinding == null) editedBeforeHydration += key
                draftRevision++
            }
        }
    }

    fun saveSnapshotAsync(binding: String, catalog: List<LocalProfile>, inventory: Map<String, ProfileInventory>) {
        val store = cachePersistence?.invoke() ?: return
        val now = clock()
        val priv = privateProfilesProvider()
        val catalogCopy = catalog.filterNot { it.ref in priv }
        val inventoryCopy = inventory
            .filterKeys { it !in priv }
            .mapValues { (_, inv) -> inv.rows.map { JSONObject(it.metadata.toString()) } }
        val convCopy = synchronized(conversationCache) {
            LinkedHashMap(conversationCache.filterValues { it.profileRef !in priv })
        }
        val (draftCopy, revision) = synchronized(draftCache) {
            LinkedHashMap(draftCache.filterKeys { it.substringBefore('|') !in priv }) to
                draftRevision.takeIf { draftsHydratedBinding == binding }
        }
        val snapshot = CachedProfileSnapshot(catalogCopy, inventoryCopy, convCopy, now, draftCopy)
        val gen = (store as? EncryptedProfileCacheStore)?.currentGeneration()
        val writeSeq = (store as? EncryptedProfileCacheStore)?.allocateWriteSeq()
        // R15-09: Latest-wins conflation + monotonic writeSeq ensures an older IO coroutine never overwrites a newer snapshot/draft.
        pendingSnapshot.set(
            PendingSnapshotWrite(store, binding, snapshot, now, gen, writeSeq, draftRevision = revision),
        )
        if (!snapshotWorkerRunning.compareAndSet(false, true)) return
        scope.launch(Dispatchers.IO) {
            do {
                try {
                    while (true) {
                        val next = pendingSnapshot.getAndSet(null) ?: break
                        val saved = runCatching {
                            if (next.store is EncryptedProfileCacheStore && next.generation != null && next.writeSeq != null) {
                                next.store.saveIfGeneration(
                                    next.generation, next.binding, next.snapshot, next.nowMs,
                                    next.writeSeq, writeDrafts = next.draftRevision != null,
                                )
                            } else {
                                next.store.save(next.binding, next.snapshot, next.nowMs)
                                true
                            }
                        }.getOrDefault(false)
                        if (saved && next.draftRevision != null) markSaved(next.binding, next.draftRevision)
                    }
                } finally {
                    snapshotWorkerRunning.set(false)
                }
            } while (pendingSnapshot.get() != null && snapshotWorkerRunning.compareAndSet(false, true))
        }
    }

    fun rememberConversation(
        key: ProfileConversationKey,
        title: String,
        owner: MobileViewOwner,
        window: MobileViewWindow,
        catalog: List<LocalProfile>,
        inventory: Map<String, ProfileInventory>,
    ) {
        if (isPrivate(key.profileRef)) return
        val entry = CachedConversationWindow.from(key.profileRef, key.sessionId, title, owner, window, clock())
        synchronized(conversationCache) {
            conversationCache[entry.cacheKey()] = entry
            val now = entry.lastOpenedAtMs
            val iter = conversationCache.entries.iterator()
            while (iter.hasNext()) {
                if (now - iter.next().value.lastOpenedAtMs > ProfileCacheLimits.CONVERSATION_TTL_MS) {
                    iter.remove()
                }
            }
            while (conversationCache.size > ProfileCacheLimits.MAX_CACHED_CONVERSATIONS) {
                val oldest = conversationCache.entries.minByOrNull { it.value.lastOpenedAtMs }?.key ?: break
                conversationCache.remove(oldest)
            }
        }
        saveSnapshotAsync(key.pc.binding, catalog, inventory)
    }

    suspend fun peekCachedReplyMedia(
        binding: String,
        ref: String,
        mediaId: String,
    ): ByteArray? {
        val ramGen = ramGeneration.get()
        val cacheKey = Triple(binding, ref, mediaId)
        synchronized(replyMediaCache) {
            replyMediaCache[cacheKey]?.let { return it }
        }
        val diskStore = if (isPrivate(ref)) null else cachePersistence?.invoke()
        if (diskStore == null || binding.isBlank()) return null
        val fromDisk = withContext(Dispatchers.IO) {
            runCatching { diskStore.loadReplyMedia(binding, ref, mediaId, clock()) }.getOrNull()
        } ?: return null
        if (ramGeneration.get() != ramGen) return null
        putReplyMediaInRam(cacheKey, fromDisk, ramGen)
        return fromDisk
    }

    suspend fun loadReplyMedia(
        binding: String,
        ref: String,
        mediaId: String,
        fetcher: suspend () -> ByteArray,
    ): ByteArray? {
        val ramGen = ramGeneration.get()
        val cacheKey = Triple(binding, ref, mediaId)
        synchronized(replyMediaCache) {
            replyMediaCache[cacheKey]?.let { return it }
        }
        val diskStore = if (isPrivate(ref)) null else cachePersistence?.invoke()
        if (diskStore != null && binding.isNotBlank()) {
            val fromDisk = withContext(Dispatchers.IO) {
                runCatching { diskStore.loadReplyMedia(binding, ref, mediaId, clock()) }.getOrNull()
            }
            if (fromDisk != null) {
                if (ramGeneration.get() != ramGen) return null
                putReplyMediaInRam(cacheKey, fromDisk, ramGen)
                return fromDisk
            }
        }
        val diskGen = (diskStore as? EncryptedProfileCacheStore)?.currentGeneration()
        return try {
            val bytes = fetcher()
            if (ramGeneration.get() != ramGen) return null
            putReplyMediaInRam(cacheKey, bytes, ramGen)
            if (diskStore != null && binding.isNotBlank()) {
                val now = clock()
                scope.launch(Dispatchers.IO) {
                    runCatching {
                        if (diskStore is EncryptedProfileCacheStore && diskGen != null) {
                            diskStore.saveReplyMediaIfGeneration(diskGen, binding, ref, mediaId, bytes, now)
                        } else {
                            diskStore.saveReplyMedia(binding, ref, mediaId, bytes, now)
                        }
                    }
                }
            }
            bytes
        } catch (_: Exception) {
            null
        }
    }

    private fun putReplyMediaInRam(key: Triple<String, String, String>, bytes: ByteArray, expectedGen: Long) {
        val maxEntryBytes = 4 * 1024 * 1024
        val maxTotalBytes = 32 * 1024 * 1024
        if (bytes.size > maxEntryBytes) return
        synchronized(replyMediaCache) {
            if (ramGeneration.get() != expectedGen) return
            replyMediaCache.remove(key)
            replyMediaCache[key] = bytes
            var totalBytes = replyMediaCache.values.sumOf { it.size.toLong() }
            while (replyMediaCache.size > 24 || totalBytes > maxTotalBytes.toLong()) {
                val eldest = replyMediaCache.keys.firstOrNull() ?: break
                val removed = replyMediaCache.remove(eldest) ?: break
                totalBytes -= removed.size.toLong()
            }
        }
    }

    fun clearProfileRam(profileRef: String) {
        ramGeneration.incrementAndGet()
        synchronized(conversationCache) {
            conversationCache.entries.removeAll { it.value.profileRef == profileRef }
        }
        synchronized(draftCache) {
            draftCache.entries.removeAll { it.key.substringBefore('|') == profileRef }
        }
        synchronized(replyMediaCache) {
            replyMediaCache.entries.removeAll { it.key.second == profileRef }
        }
    }

    fun purgeProfile(binding: String, profileRef: String) {
        clearProfileRam(profileRef)
        val diskStore = cachePersistence?.invoke() ?: return
        if (binding.isBlank()) return
        val now = clock()
        scope.launch(Dispatchers.IO) {
            val ok = runCatching { diskStore.purgeProfile(binding, profileRef, now) }.getOrDefault(false)
            if (!ok) {
                runCatching { diskStore.clear() }
            }
        }
    }

    fun clearTransientRam(privateProfiles: Set<String> = emptySet()) {
        ramGeneration.incrementAndGet()
        pendingSnapshot.set(null)
        synchronized(conversationCache) { conversationCache.clear() }
        synchronized(replyMediaCache) { replyMediaCache.clear() }
        if (privateProfiles.isNotEmpty()) {
            synchronized(draftCache) {
                draftCache.entries.removeAll { it.key.substringBefore('|') in privateProfiles }
            }
        }
    }

    fun clearAll(clearDisk: Boolean = false) {
        clearTransientRam()
        synchronized(draftCache) {
            draftCache.clear()
            draftsHydratedBinding = null
            editedBeforeHydration.clear()
            savedRevision = ++draftRevision
        }
        if (clearDisk) {
            cachePersistence?.invoke()?.clear()
        }
    }
}
