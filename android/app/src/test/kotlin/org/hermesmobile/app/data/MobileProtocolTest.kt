package org.hermesmobile.app.data

import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class MobileProtocolTest {
    @Test fun exactIntegerVersionTwoIsRequiredWithoutCoercionOrDuplicates() {
        assertTrue(MobileProtocol.supported(JSONObject().put("supported_mobile_protocols", JSONArray().put(1).put(2))))
        for (invalid in listOf(JSONObject(), JSONObject().put("supported_mobile_protocols", "[2]"),
            JSONObject().put("supported_mobile_protocols", JSONArray()),
            JSONObject().put("supported_mobile_protocols", JSONArray().put(1)),
            JSONObject().put("supported_mobile_protocols", JSONArray().put("2")),
            JSONObject().put("supported_mobile_protocols", JSONArray().put(2.0)),
            JSONObject().put("supported_mobile_protocols", JSONArray().put(2).put(2)),
            JSONObject().put("supported_mobile_protocols", JSONArray().put(0).put(2)),
            JSONObject().put("supported_mobile_protocols", JSONArray().put(true).put(2)))) {
            assertFalse(invalid.toString(), MobileProtocol.supported(invalid))
        }
    }
    @Test fun ordinaryGatewayUsesExplicitProtocolHeaderWithoutChangingRouteNamespace() {
        val request = Gateway("https://fixture.invalid", "synthetic-only", "sha256/" + "A".repeat(43) + "=").ordinaryRequest("/capabilities").build()
        assertEquals("2", request.header("X-Hermes-Mobile-Protocol"))
        assertEquals("/mobile/v1/capabilities", request.url.encodedPath)
    }
}
