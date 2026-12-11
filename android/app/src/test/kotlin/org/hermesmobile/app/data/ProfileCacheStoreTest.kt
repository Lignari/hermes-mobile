package org.hermesmobile.app.data

import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

class ProfileCacheStoreTest {
    @get:Rule val temp = TemporaryFolder()

    private fun testSecretKey(): SecretKey = KeyGenerator.getInstance("AES").apply { init(256) }.generateKey()

    @Test fun truncateUtf16SafeNeverSplitsSurrogatePair() {
        val emoji = "\uD83D\uDE80" // rocket (2 UTF-16 code units)
        val input = "a".repeat(9) + emoji + "b"
        // Limit 10 lands right on the high surrogate at index 9 -> must back off to 9.
        val (truncated, wasTruncated) = truncateUtf16Safe(input, 10)
        assertTrue(wasTruncated)
        assertEquals(9, truncated.length)
        assertFalse(Character.isHighSurrogate(truncated.last()))
        // Limit 11 keeps full surrogate pair
        val (kept, keptTruncated) = truncateUtf16Safe(input, 11)
        assertTrue(keptTruncated)
        assertEquals(11, kept.length)
        assertTrue(kept.endsWith(emoji))
    }

    @Test fun preparedDraftSurvivesCloseButNeverFullClearSealOrANewerWrite() {
        val key = testSecretKey()
        var unlocked = true
        val store = EncryptedProfileCacheStore(
            cacheDir = temp.newFolder("transient"), draftsDir = temp.newFolder("durable"),
            cipherProvider = { check(unlocked); CacheCipher(key) }, onRotateKey = { true },
        )
        val now = 1_700_000_000_000L
        fun prepared(text: String) = requireNotNull(store.prepareEncryptedDraftsWrite(
            "pc", mapOf("work|s1" to CachedDraftEntry(text, now)), now))
        val earlier = prepared("old")
        val latest = prepared("last edit")
        val generation = store.currentGeneration()
        unlocked = false
        store.clearTransient()
        assertTrue(store.currentGeneration() != generation)
        assertTrue(store.commitPreparedDraftsWrite(latest))
        assertFalse(store.commitPreparedDraftsWrite(earlier))
        unlocked = true
        assertEquals("last edit", store.loadDrafts("pc", now)["work|s1"]?.text)
        val beforeSeal = prepared("never restore")
        assertTrue(store.purgeProfile("pc", "work", now))
        assertFalse(store.commitPreparedDraftsWrite(beforeSeal))
        val beforeClear = prepared("never restore")
        store.clear()
        assertFalse(store.commitPreparedDraftsWrite(beforeClear))
        assertTrue(store.loadDrafts("pc", now).isEmpty())
    }

    @Test fun normalProfileDraftsSurviveClearTransientWhileCacheWipesAndClearWipesAll() {
        val cacheDir = temp.newFolder("cache")
        val draftsDir = temp.newFolder("drafts")
        var key = testSecretKey()
        val now = 1_700_000_000_000L
        val store = EncryptedProfileCacheStore(
            cacheDir = cacheDir,
            cipherProvider = { CacheCipher(key) },
            onRotateKey = {
                key = testSecretKey()
                true
            },
            draftsDir = draftsDir,
        )

        store.saveDrafts(
            binding = "bind-1",
            drafts = mapOf(
                "default|sess-1" to CachedDraftEntry("unfinished draft", now),
                "sealed-p|sess-2" to CachedDraftEntry("must be purged", now),
            ),
            nowMs = now,
        )
        assertTrue(store.purgeProfile("bind-1", "sealed-p", now))
        // Transient wipe on app close preserves encrypted normal-profile drafts
        store.clearTransient()

        val reloaded = store.loadDrafts("bind-1", now)
        assertEquals("unfinished draft", reloaded["default|sess-1"]?.text)
        assertNull(reloaded["sealed-p|sess-2"])

        // Full clear (unpair / logout) wipes drafts AND rotates KEK
        store.clear()
        assertTrue(store.loadDrafts("bind-1", now).isEmpty())
    }
}
