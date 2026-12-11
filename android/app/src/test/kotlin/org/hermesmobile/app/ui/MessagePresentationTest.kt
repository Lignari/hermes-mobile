package org.hermesmobile.app.ui

import android.app.Application
import java.io.File
import org.json.JSONObject
import org.json.JSONArray
import org.junit.Assert.*
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/** Shared, tracked synthetic producer -> bridge -> UI contract, not an artifact capture.
 * Python verifies raw -> bridge; this test verifies that exact bridge DTO -> UI.
 * No generated copy: both languages read the same source fixture.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], application = Application::class)
class MessagePresentationTest {
    @Test fun canonicalProducerContract() {
        val root = generateSequence(File(System.getProperty("user.dir")).absoluteFile) { it.parentFile }
            .firstOrNull { File(it, "bridge/tests/fixtures/transcript_projection.json").isFile }
        requireNotNull(root) { "Run from project/android; shared tracked fixture was not found" }
        val cases = JSONArray(File(root, "bridge/tests/fixtures/transcript_projection.json").readText(Charsets.UTF_8))
        for (index in 0 until cases.length()) {
            val case = cases.getJSONObject(index)
            val bridge = case.getJSONObject("bridge")
            val before = bridge.toString()
            val result = presentMessage(bridge)
            val name = case.getString("name")
            if (case.isNull("ui")) assertNull(name, result) else {
                val expected = case.getJSONObject("ui")
                assertNotNull(name, result)
                assertEquals(name, expected.getString("role"), result!!.role)
                assertEquals(name, expected.getString("text"), result.text)
                assertEquals(name, expected.getBoolean("operation"), result.operation)
                assertEquals(name, expected.getBoolean("speakable"), result.speakable)
            }
            assertEquals(name, before, bridge.toString())
        }
    }

    @Test fun directCanonicalRowsHonorProjectionAndPrivacy() {
        assertEquals("display", presentMessage(JSONObject().put("role", "assistant")
            .put("content", "raw").put("text", "canonical").put("display_content", "display"))!!.text)
        assertEquals("canonical", presentMessage(JSONObject().put("role", "assistant")
            .put("content", "raw").put("text", "canonical"))!!.text)
        assertNull(presentMessage(JSONObject().put("role", "tool").put("hidden", true)))
        assertNull(presentMessage(JSONObject().put("role", "user").put("display_metadata", "{\"model_only\":true}")))
        val blocks = JSONArray("""[{"type":"text","text":"a"},{"type":"reasoning","text":"PRIVATE"},{"type":"output_text","text":"b"},{"is_image":false,"text":"PRIVATE"}]""")
        assertEquals("ab", presentMessage(JSONObject().put("role", "assistant").put("content", blocks))!!.text)
    }
    @Test fun emptyAssistantRowsDoNotPaint() {
        assertNull(presentMessage(JSONObject().put("role", "assistant").put("text", "")))
    }

    @Test fun replyMediaSplitsImagesAndResultFilesAndStripsMediaLines() {
        val imgId = "rm_" + "a".repeat(32)
        val xlsxId = "rm_" + "b".repeat(32)
        val pdfId = "rm_" + "c".repeat(32)
        val replyMedia = JSONArray()
            .put(
                JSONObject()
                    .put("media_id", imgId)
                    .put("filename", "look.png")
                    .put("mime", "image/png")
                    .put("size", 2048)
                    .put("kind", "image")
            )
            .put(
                JSONObject()
                    .put("media_id", xlsxId)
                    .put("filename", "Raport.xlsx")
                    .put("mime", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
                    .put("size", 16384)
                    .put("kind", "file")
            )
            .put(
                JSONObject()
                    .put("media_id", pdfId)
                    .put("filename", "summary.pdf")
                    .put("mime", "application/pdf")
                    .put("size", 4096)
                    .put("kind", "file")
            )
        val msg = JSONObject()
            .put("role", "assistant")
            .put("text", "Oto gotowe pliki:\n\nMEDIA:/tmp/look.png\nMEDIA:/tmp/Raport.xlsx\nMEDIA:/tmp/summary.pdf")
            .put("display_metadata", JSONObject().put("reply_media", replyMedia))

        val presented = presentMessage(msg)
        assertNotNull(presented)
        assertEquals("Oto gotowe pliki:", presented!!.text)
        assertEquals(1, presented.replyImages.size)
        assertEquals(imgId, presented.replyImages[0].mediaId)
        assertTrue(presented.replyImages[0].isImage)
        assertEquals(2, presented.replyFiles.size)
        assertEquals(xlsxId, presented.replyFiles[0].mediaId)
        assertEquals("Raport.xlsx", presented.replyFiles[0].filename)
        assertFalse(presented.replyFiles[0].isImage)
        assertEquals(pdfId, presented.replyFiles[1].mediaId)
    }

    @Test
    fun presentMessageSplitsReplyVideosAndCleansInlineMediaMarkers() {
        val vidId = "rm_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
        val imgId = "rm_bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
        val meta = JSONObject().put(
            "reply_media",
            JSONArray()
                .put(JSONObject().put("media_id", imgId).put("filename", "shot.png").put("mime", "image/png").put("size", 2048).put("kind", "image"))
                .put(JSONObject().put("media_id", vidId).put("filename", "clip.mp4").put("mime", "video/mp4").put("size", 1048576).put("kind", "video")),
        )
        val msg = JSONObject()
            .put("role", "assistant")
            .put("text", "Gotowe! [Video: clip.mp4](#media:C%3A%5Cclip.mp4)\n**MEDIA: C:\\shot.png**")
            .put("display_metadata", meta)
        val presented = presentMessage(msg)!!
        assertEquals("Gotowe!", presented.text)
        assertEquals(1, presented.replyImages.size)
        assertEquals(1, presented.replyVideos.size)
        assertEquals(0, presented.replyFiles.size)
        assertTrue(presented.replyVideos[0].isVideo)
        assertEquals(vidId, presented.replyVideos[0].mediaId)
    }

    @Test
    fun collapseSkillInvocationHidesFullPromptBodyForSingleBundleAndAutoload() {
        val singleBare = "[IMPORTANT: The user has invoked the \"work\" skill. The full skill content is loaded below.]\n\nBody..."
        assertEquals("/work", collapseSkillInvocation(singleBare))

        val singleInst = "[IMPORTANT: The user has invoked the \"video-gen\" skill. The full skill content is loaded below.]\n" +
            "Body...\n" +
            "The user has provided the following instruction alongside the skill invocation: zrób klip z kotem\n\n" +
            "[Runtime note: desktop]"
        val presentedSingle = presentMessage(JSONObject().put("role", "user").put("text", singleInst))!!
        assertEquals("/video-gen zrób klip z kotem", presentedSingle.text)

        val bundle = "[IMPORTANT: The user has invoked the \"/clean /work\" skill bundle, which loads multiple skills.]\n" +
            "User instruction: sprawdź   testy\n\n" +
            "[Loaded as part of the bundle: clean]\nBody"
        assertEquals("/clean /work sprawdź testy", collapseSkillInvocation(bundle))

        val autoload = "[IMPORTANT: The \"daily-ops\" skill is auto-loaded. Follow its instructions for this session.]\n" +
            "Body...\nthen run them with the terminal tool using the absolute path.\n" +
            "[Skill config (daily-ops):\na=b\n]\nPokaż raport"
        assertEquals("Pokaż raport", collapseSkillInvocation(autoload))

        assertEquals("Zwykły tekst", collapseSkillInvocation("Zwykły tekst"))
    }

}
