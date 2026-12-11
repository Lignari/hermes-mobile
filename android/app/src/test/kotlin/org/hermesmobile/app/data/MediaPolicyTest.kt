package org.hermesmobile.app.data

import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class MediaPolicyTest {
    private fun image() = JSONObject().put("artifact_id", "fixture-image").put("session_id", "A")
        .put("mime", "image/png").put("size", 123).put("sha256", "a".repeat(64)).put("state", "staged")
    private fun caps() = JSONObject("""{"image_attachments":true,"supported_attachment_mime_types":["image/png","image/jpeg"],"max_image_attachment_bytes":1000}""")
    @Test fun `canonical capability admits only exact supported session bound images`() {
        assertTrue(MediaPolicy.valid(image(), "A"))
        assertTrue(MediaPolicy.canSubmit(listOf(image()), "A", caps()))
        assertFalse(MediaPolicy.canSubmit(listOf(image()), "A", JSONObject().put("files", true)))
        assertFalse(MediaPolicy.canSubmit(listOf(image().put("mime", "application/pdf")), "A", caps()))
        assertFalse(MediaPolicy.canSubmit(listOf(image().put("size", 1001)), "A", caps()))
        assertFalse(MediaPolicy.canSubmit(listOf(image()), "B", caps()))
        assertFalse(MediaPolicy.canSubmit(listOf(image().put("mime", "image/jpeg")), "A", caps().put("supported_attachment_mime_types", org.json.JSONArray().put("image/png"))))
    }
    @Test fun `published ZIP is a readable artifact but never a model input image`() {
        val ref = image().put("artifact_id", "exp_" + "a".repeat(32)).put("mime", "application/zip")
        assertTrue(MediaPolicy.valid(ref, "A"))
        assertFalse(MediaPolicy.canSubmit(listOf(ref), "A", caps()))
        assertFalse(MediaPolicy.valid(ref, "B"))
    }
    @Test fun `paths external URLs hashes and missing provenance fail closed`() {
        for (id in listOf("", "../private", "https://foreign/x", "file://x", "folder/file", "x\\file"))
            assertFalse(MediaPolicy.valid(image().put("artifact_id", id), "A"))
        assertFalse(MediaPolicy.valid(image().put("sha256", "bad"), "A"))
        assertFalse(MediaPolicy.valid(JSONObject().put("text", "MEDIA:file://private"), "A"))
        assertFalse(MediaPolicy.valid(image().put("size", -1), "A"))
        assertFalse(MediaPolicy.valid(image().put("size", 2.5), "A"))
        assertFalse(MediaPolicy.valid(image().put("mime", "text/html"), "A"))
    }
}
