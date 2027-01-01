package org.hermesmobile.app.data

import java.util.concurrent.TimeUnit
import okhttp3.*
import okhttp3.HttpUrl.Companion.toHttpUrl
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONObject

class HttpFailure(
    val code: Int,
    val detail: JSONObject? = null,
    val retryAfterSeconds: Long? = null,
    val correlationId: String? = null,
) : java.io.IOException("Brama HTTP $code")

internal fun Response.asHttpFailure(detail: JSONObject? = null): HttpFailure = HttpFailure(
    code = code,
    detail = detail,
    retryAfterSeconds = header("Retry-After")?.toLongOrNull()?.takeIf { it >= 0 },
    correlationId = header("X-Correlation-Id")?.takeIf { it.isNotBlank() }
        ?: request.header("X-Correlation-Id")?.takeIf { it.isNotBlank() },
)

internal fun submissionFailureDetail(code: Int, detail: Any?, withAttachment: Boolean): JSONObject? {
    if (code == 404 && withAttachment && (detail == "attachment not found for this profile session" ||
            detail == "attachment unavailable" || detail == "artifact unavailable")) {
        return JSONObject().put("code", OutboxErrorCodes.ATTACHMENT_EXPIRED)
    }
    if (detail !is JSONObject) return null
    return JSONObject().also { target ->
        for (field in listOf("code", "message")) {
            if (detail.has(field)) target.put(field, detail.opt(field))
        }
        (detail.opt("upstream_attempted") as? Boolean)?.let { target.put("upstream_attempted", it) }
    }
}

internal fun HttpFailure.isQueueRefusal(): Boolean =
    detail?.opt("upstream_attempted") == false && when (code) {
        429 -> detail.optString("code") == "BRIDGE_QUEUE_FULL"
        503 -> detail.optString("code") == "BRIDGE_QUEUE_TIMEOUT"
        else -> false
    }

open class Gateway(base: String, private val token: String, private val pin: String) {
    private val root = base.trimEnd('/').toHttpUrl()
    private val client: OkHttpClient
    private val getClient: OkHttpClient

    init {
        require(
            root.isHttps &&
                root.username.isEmpty() &&
                root.password.isEmpty() &&
                root.query == null &&
                root.fragment == null
        ) {
            "Wymagany adres HTTPS bez loginu i parametrów"
        }
        require(isValidCertificatePin(pin)) { "Wymagany prawidłowy pin certyfikatu TLS sha256/…" }
        client = sharedClient(root.toString(), root.host, pin)
        getClient = sharedGetClient(root.toString(), root.host, pin)
    }


    open fun call(
        path: String,
        body: JSONObject? = null,
        method: String = if (body == null) "GET" else "POST",
    ): JSONObject {
        require(path.startsWith('/') && !path.contains(".."))
        val started = ClientDiagnostics.start()
        val reqCid = "hm-${java.util.UUID.randomUUID().toString().replace("-", "").take(12)}"
        val request = ordinaryRequest(path).header("X-Correlation-Id", reqCid)
        if (path == "/device-auth/exchanges") {
            request.header("X-Hermes-Token-TTL-Support", "3600")
        }
        val delivery = deliveryHeaders.get()
        delivery?.let { headers ->
            headers.sent?.let { request.tag(Sent::class.java, Sent(it)) } // Local to this Call, never an HTTP header.
            headers.scope?.let {
                request.header("X-Hermes-Mobile-Signals", "1").header("X-Hermes-Mobile-Signal-Scope", it)
            }
            headers.budget?.let {
                val remaining = it.remainingMillis().coerceAtMost(4900)
                if (remaining < 1) throw ViewPageUnavailable("VIEW_BUDGET_EXHAUSTED")
                request.header("X-Hermes-Mobile-Read-Budget-Ms", remaining.toString())
            }
        }
        if (body != null) {
            val json = body.toString().toRequestBody("application/json".toMediaType())
            val oneUse = path == "/tokens/refresh" || path == "/pairings" || path == "/logout" ||
                path.startsWith("/device-auth/") || path.endsWith("/submissions")
            request.method(method, if (oneUse) oneShot(json) else json)
        }
        val budget = viewReadBudget.get()
        // A new entry or a live head after an idle interval uses fresh HTTP.
        // Evict only idle connections; the authenticated WSS and write path are unchanged.
        if (method == "GET" && body == null && budget != null && delivery?.budget != null &&
            (path == "/health" || delivery.freshLiveHead)) client.connectionPool.evictAll()
        // A deliberate ordinary Send gets one fresh transport, not a retry on
        // or after a stale idle HTTP socket. Do not evict the shared read/WSS pool.
        val transport = if (method == "POST" && body != null && delivery?.scope != null && path.endsWith("/submissions"))
            client.newBuilder().connectionPool(ConnectionPool(0, 1, TimeUnit.SECONDS)).build()
        else client
        val call = transport.newCall(request.build())
        budget?.attach(call)
        try { call.execute().use { r ->
            ClientDiagnostics.finish(ClientDiagnostics.Stage.HTTP_HEADERS, started)
            if (!r.isSuccessful) {
                val detail = runCatching { JSONObject(String(r.body!!.byteStream().use { it.readBounded(16 * 1024) }, Charsets.UTF_8)) }
                    .getOrNull()?.optJSONObject("detail")
                val safe = detail?.let { value -> JSONObject().also { target ->
                    for (key in listOf("code", "known_created_session_id", "naming_request_id", "naming_expected_revision", "creation_binding", "authority_verified", "naming_status"))
                        if (value.has(key)) target.put(key, value.opt(key))
                } }
                throw r.asHttpFailure(safe)
            }
            return JSONObject(
                r.body?.byteStream()?.use {
                    String(it.readBounded(4 * 1024 * 1024), Charsets.UTF_8)
                } ?: throw java.io.IOException("Pusta odpowiedź")
            )
        } } finally { budget?.detach(call) }
    }

    private fun oneShot(body: RequestBody) = object : RequestBody() {
        override fun contentType() = body.contentType()
        override fun contentLength() = body.contentLength()
        override fun isOneShot() = true
        override fun writeTo(sink: okio.BufferedSink) = body.writeTo(sink)
    }

    /** One rotating POST. 503/Retry-After:0 can otherwise replay even with connection retry off. */
    internal fun renewExisting(refresh: String, onResponse: (Int) -> Unit): Pair<String, String> {
        check(token.isEmpty() && !client.retryOnConnectionFailure && !client.followRedirects && !client.followSslRedirects)
        val body = JSONObject().put("refresh_token",refresh).toString().toRequestBody("application/json".toMediaType())
        val request = ordinaryRequest("/tokens/refresh").post(oneShot(body)).build()
        client.newCall(request).execute().use { response ->
            onResponse(response.code)
            if (response.code != 200) throw response.asHttpFailure()
            val bytes = requireNotNull(response.body).byteStream().readBounded(4096)
            val raw = Charsets.UTF_8.newDecoder().decode(java.nio.ByteBuffer.wrap(bytes)).toString()
            val ack = FlatAckJson(raw).read()
            require(ack.keys == setOf("token_type","expires_in","access_token","refresh_token") &&
                ack["token_type"] == "Bearer" && (ack["expires_in"] as? Long ?: 0) > 0)
            val access = ack["access_token"] as? String
            val next = ack["refresh_token"] as? String
            val opaque = Regex("[A-Za-z0-9_-]{1,256}")
            require(access != null && next != null && opaque.matches(access) && opaque.matches(next) &&
                access != next && access != refresh && next != refresh)
            return access to next
        }
    }

    private class FlatAckJson(private val raw: String) {
        private fun wellFormed(value: String): Boolean {
        var i = 0
        while (i < value.length) {
            val c = value[i++]
            if (c.isHighSurrogate()) { if (i == value.length || !value[i++].isLowSurrogate()) return false }
            else if (c.isLowSurrogate()) return false
        }
        return true
    }

        private var i = 0
        private fun bad(): Nothing = throw IllegalArgumentException("Invalid acknowledgement")
        private fun spaces() { while (i < raw.length && raw[i] in " \t\r\n") i++ }
        private fun take(c: Char) { spaces(); if (i >= raw.length || raw[i++] != c) bad() }
        private fun string(): String {
            take('"')
            val result = StringBuilder()
            while (i < raw.length) {
                val c = raw[i++]
                if (c == '"') return result.toString().also { if (!wellFormed(it)) bad() }
                if (c.code < 32) bad()
                if (c != '\\') { result.append(c); continue }
                if (i == raw.length) bad()
                when (val escaped = raw[i++]) {
                    '"', '\\', '/' -> result.append(escaped)
                    'b' -> result.append('\b')
                    'f' -> result.append('\u000c')
                    'n' -> result.append('\n')
                    'r' -> result.append('\r')
                    't' -> result.append('\t')
                    'u' -> {
                        if (i + 4 > raw.length) bad()
                        val digits = raw.substring(i, i + 4)
                        if (digits.any { it !in "0123456789abcdefABCDEF" }) bad()
                        result.append(digits.toInt(16).toChar()); i += 4
                    }
                    else -> bad()
                }
            }
            bad()
        }
        private fun value(): Any? {
            spaces(); if (i >= raw.length) bad()
            if (raw[i] == '"') return string()
            if (raw.startsWith("null", i)) { i += 4; return null }
            val start = i
            if (raw[i] == '-') i++
            if (i >= raw.length || raw[i] !in '0'..'9') bad()
            if (raw[i] == '0') i++ else while (i < raw.length && raw[i] in '0'..'9') i++
            // Dot/exponent, trailing garbage and leading zero are rejected by read().
            return raw.substring(start, i).toLongOrNull() ?: bad()
        }
        fun read(): Map<String, Any?> {
            take('{'); spaces()
            val result = linkedMapOf<String, Any?>()
            if (i < raw.length && raw[i] == '}') { i++ } else {
                while (true) {
                    val key = string(); if (result.containsKey(key)) bad()
                    take(':'); result[key] = value(); spaces()
                    if (i >= raw.length) bad()
                    when (raw[i++]) { '}' -> break; ',' -> Unit; else -> bad() }
                }
            }
            spaces(); if (i != raw.length) bad()
            return result
        }
    }

    open fun profilePushTarget(reference: String): JSONObject {
        require(MobileSafety.validRequestRef(reference))
        return call("/profile-push-ref/${strictPathSegment(reference)}")
    }

    internal fun ordinaryRequest(path: String): Request.Builder = Request.Builder()
        .url(root.toString().trimEnd('/') + "/mobile/v1" + path)
        .header("X-Hermes-Mobile-Protocol", MobileProtocol.CURRENT.toString()).also {
            if (token.isNotBlank()) it.header("Authorization", "Bearer $token")
        }

    private fun profileRequest(path: String, ref: String): Request {
        // OkHttp trims edge whitespace. Refuse such a ref rather than address a different profile.
        require(validLocalProfileRef(ref))
        require(token.isNotBlank())
        return ordinaryRequest(path).header("X-Hermes-Profile-Ref", ref).get().build()
    }

    internal fun profileViewRequest(ref: String, session: String, cursor: String?): Request {
        // The HTTP URL implementation canonicalizes dot segments even when escaped.
        return profileRequest("/sessions/${pathSegment(session)}/view?limit=${MobileViewPages.LIMIT}" +
            (cursor?.let { "&cursor=${profileCursor(it)}" } ?: ""), ref)
    }

    internal fun profileCompactViewRequest(ref: String, session: String, cursor: String?): Request {
        return profileRequest("/sessions/${pathSegment(session)}/view?limit=${MobileViewPages.LIMIT}" +
            (cursor?.let { "&cursor=${profileCursor(it)}" } ?: "") + "&compact_ops=1", ref)
    }

    private fun profileCursor(cursor: String): String {
        require(MobileViewPages.opaque(cursor) && cursor.length <= 16384)
        return segment(cursor)
    }

    internal open fun profileInventory(ref: String, cursor: String?, budget: ViewReadBudget): JSONObject =
        profileGet(profileRequest("/sessions" + (cursor?.let { "?cursor=${profileCursor(it)}" } ?: ""), ref), budget)

    internal open fun profileHistory(ref: String, session: String, cursor: String?, budget: ViewReadBudget): JSONObject =
        profileGet(profileCompactViewRequest(ref, session, cursor), budget)

    internal open fun profileSessionOperations(
        ref: String,
        sessionId: String,
        fromRowId: String,
        toRowId: String,
        offset: Int = 0,
        limit: Int = 30,
        budget: ViewReadBudget,
    ): JSONObject {
        require(fromRowId.length in 1..128 && MobileViewPages.opaque(fromRowId))
        require(toRowId.length in 1..128 && MobileViewPages.opaque(toRowId))
        require(offset in 0..5000 && limit in 1..100)
        return profileGet(
            profileRequest(
                "/sessions/${pathSegment(sessionId)}/operations" +
                    "?from_row_id=${segment(fromRowId)}" +
                    "&to_row_id=${segment(toRowId)}" +
                    "&offset=$offset&limit=$limit",
                ref,
            ),
            budget,
        )
    }

    internal open fun profileSubmit(
        ref: String,
        session: String,
        submissionId: String,
        text: String,
        attachments: List<String> = emptyList(),
        expectedVisibleHead: String? = null,
        onCallCreated: ((Call) -> Unit)? = null,
        onWireStart: (() -> Unit)? = null,
    ): JSONObject {
        require(validLocalProfileRef(ref))
        require(token.isNotBlank())
        require(session.length <= 2048 && session.isNotBlank() && MobileViewPages.opaque(session) && session != "." && session != "..")
        require(submissionId.length in 1..128 && MobileViewPages.opaque(submissionId) && submissionId != "." && submissionId != "..")
        require(text.isNotBlank())
        val attArray = org.json.JSONArray()
        attachments.forEach { attArray.put(it) }
        val payload = JSONObject()
            .put("submission_id", submissionId)
            .put("text", text)
            .put("attachments", attArray)
        if (!expectedVisibleHead.isNullOrBlank()) {
            payload.put("expected_visible_head", expectedVisibleHead)
        }
        val json = payload.toString().toRequestBody("application/json".toMediaType())
        val request = ordinaryRequest("/sessions/${pathSegment(session)}/submissions")
            .header("X-Hermes-Profile-Ref", ref)
            .post(oneShot(json))
            .build()
        val transport = client.newBuilder().connectionPool(ConnectionPool(0, 1, TimeUnit.SECONDS)).build()
        val call = transport.newCall(request)
        onCallCreated?.invoke(call)
        onWireStart?.invoke()
        return call.execute().use { response ->
            if (!response.isSuccessful) {
                val detail = runCatching {
                    JSONObject(String(response.body!!.byteStream().use { it.readBounded(16 * 1024) }, Charsets.UTF_8))
                }.getOrNull()?.opt("detail")
                val safe = submissionFailureDetail(response.code, detail, attachments.isNotEmpty())
                throw response.asHttpFailure(safe)
            }
            val bytes = requireNotNull(response.body).byteStream().use { it.readBounded(1024 * 1024) }
            JSONObject(String(bytes, Charsets.UTF_8))
        }
    }

    internal open fun profileReceipt(ref: String, submissionId: String, budget: ViewReadBudget): JSONObject {
        require(submissionId.length in 1..128)
        return profileGet(profileRequest("/submissions/${pathSegment(submissionId)}", ref), budget)
    }

    internal open fun profileCreateSession(
        ref: String,
        title: String,
        requestId: String,
        projectId: String? = null,
    ): JSONObject {
        require(validLocalProfileRef(ref) && token.isNotBlank())
        val payload = JSONObject().put("title", title).put("request_id", requestId)
        if (!projectId.isNullOrBlank()) {
            payload.put("project_id", projectId.trim())
        }
        val request = ordinaryRequest("/sessions")
            .header("X-Hermes-Profile-Ref", ref)
            .post(oneShot(payload.toString().toRequestBody("application/json".toMediaType())))
            .build()
        return executeProfileJson(request)
    }

    internal open fun profileProjects(ref: String, budget: ViewReadBudget): JSONObject {
        require(validLocalProfileRef(ref) && token.isNotBlank())
        return profileGet(profileRequest("/projects", ref), budget)
    }

    internal open fun profileSessionFiles(
        ref: String,
        sessionId: String,
        budget: ViewReadBudget,
    ): JSONObject {
        require(validLocalProfileRef(ref) && token.isNotBlank() && sessionId.isNotBlank())
        return profileGet(profileRequest("/sessions/${pathSegment(sessionId)}/files", ref), budget)
    }

    internal open fun profileDeleteArtifact(ref: String, artifactId: String) {
        require(validLocalProfileRef(ref) && token.isNotBlank() && artifactId.isNotBlank())
        val request = ordinaryRequest("/artifacts/${strictPathSegment(artifactId)}")
            .header("X-Hermes-Profile-Ref", ref)
            .delete()
            .build()
        client.newCall(request).execute().use { response ->
            if (!response.isSuccessful && response.code != 404) {
                throw response.asHttpFailure()
            }
        }
    }

    internal open fun pcHealth(budget: ViewReadBudget): JSONObject {
        require(token.isNotBlank())
        return profileGet(ordinaryRequest("/pc-health").get().build(), budget)
    }

    internal open fun openLiveStream(
        onMessage: (String) -> Unit,
        onConnected: () -> Unit,
        onClosed: (Int) -> Unit,
    ): WebSocket {
        require(token.isNotBlank() && !token.startsWith("wk1_")) {
            "Wymagany pełny token dostępu dla strumienia live"
        }
        val wsUrl = root.toString().trimEnd('/').replaceFirst("https://", "wss://") + "/mobile/v1/live"
        val request = Request.Builder()
            .url(wsUrl)
            .header("Authorization", "Bearer $token")
            .header("X-Hermes-Mobile-Protocol", MobileProtocol.CURRENT.toString())
            .build()
        val streamClient = backgroundStreamClient(root.toString(), pin)
        val closedOnce = java.util.concurrent.atomic.AtomicBoolean(false)
        fun notifyClosed(code: Int) {
            if (closedOnce.compareAndSet(false, true)) {
                onClosed(code)
            }
        }
        return streamClient.newWebSocket(request, object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                onConnected()
            }

            override fun onMessage(webSocket: WebSocket, text: String) {
                onMessage(text)
            }

            override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                runCatching { webSocket.close(1000, null) }
                notifyClosed(code)
            }

            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                notifyClosed(code)
            }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                notifyClosed(response?.code ?: 1006)
            }
        })
    }

    internal open fun profileRequests(ref: String, sessionId: String, budget: ViewReadBudget): JSONObject {
        require(validLocalProfileRef(ref) && sessionId.isNotBlank() && MobileViewPages.opaque(sessionId) && sessionId != "." && sessionId != "..")
        return profileGet(profileRequest("/requests?session_id=${segment(sessionId)}", ref), budget)
    }

    internal open fun profileSessionControls(
        ref: String,
        sessionId: String,
        budget: ViewReadBudget,
        forceRefresh: Boolean = false,
    ): JSONObject {
        require(validLocalProfileRef(ref))
        val query = if (forceRefresh) "?refresh=1" else ""
        return profileGet(profileRequest("/sessions/${pathSegment(sessionId)}/controls$query", ref), budget)
    }

    internal open fun profileUpdateSessionControls(
        ref: String,
        sessionId: String,
        model: String? = null,
        provider: String? = null,
        reasoningEffort: String? = null,
        confirm: String? = null,
        visibilityAction: String? = null,
        visibilityProvider: String? = null,
        visibilityModel: String? = null,
    ): JSONObject {
        require(validLocalProfileRef(ref))
        val payload = JSONObject()
        if (!model.isNullOrBlank()) payload.put("model", model.trim())
        if (!provider.isNullOrBlank()) payload.put("provider", provider.trim())
        if (!reasoningEffort.isNullOrBlank()) payload.put("reasoning_effort", reasoningEffort.trim())
        if (!confirm.isNullOrBlank()) payload.put("confirm", confirm.trim())
        if (!visibilityAction.isNullOrBlank()) payload.put("visibility_action", visibilityAction.trim())
        if (!visibilityProvider.isNullOrBlank()) payload.put("visibility_provider", visibilityProvider.trim())
        if (!visibilityModel.isNullOrBlank()) payload.put("visibility_model", visibilityModel.trim())
        val request = ordinaryRequest("/sessions/${pathSegment(sessionId)}/controls")
            .header("X-Hermes-Profile-Ref", ref)
            .post(oneShot(payload.toString().toRequestBody("application/json".toMediaType())))
            .build()
        return executeProfileJson(request)
    }

    internal open fun profileSteerSession(
        ref: String,
        sessionId: String,
        text: String,
        executionGeneration: Long? = null,
    ): JSONObject {
        require(validLocalProfileRef(ref) && text.isNotBlank())
        val payload = JSONObject().put("text", text.trim())
        if (executionGeneration != null && executionGeneration >= 0L) {
            payload.put("execution_generation", executionGeneration)
        }
        val request = ordinaryRequest("/sessions/${pathSegment(sessionId)}/steer")
            .header("X-Hermes-Profile-Ref", ref)
            .post(oneShot(payload.toString().toRequestBody("application/json".toMediaType())))
            .build()
        return executeProfileJson(request)
    }

    internal open fun profileCompactSession(ref: String, sessionId: String): JSONObject {
        require(validLocalProfileRef(ref))
        val request = ordinaryRequest("/sessions/${pathSegment(sessionId)}/compress")
            .header("X-Hermes-Profile-Ref", ref)
            .post(oneShot("{}".toRequestBody("application/json".toMediaType())))
            .build()
        return executeProfileJson(request, readTimeoutSec = 120L, callTimeoutSec = 150L)
    }

    internal open fun profileDecide(
        ref: String,
        requestId: String,
        sessionId: String,
        executionGeneration: Long,
        choice: String,
    ): JSONObject {
        require(validLocalProfileRef(ref) && choice in setOf("once", "deny"))
        val payload = JSONObject()
            .put("session_id", sessionId)
            .put("execution_generation", executionGeneration)
            .put("choice", choice)
        val request = ordinaryRequest("/requests/${strictPathSegment(requestId)}/decisions")
            .header("X-Hermes-Profile-Ref", ref)
            .post(oneShot(payload.toString().toRequestBody("application/json".toMediaType())))
            .build()
        return executeProfileJson(request)
    }

    internal open fun profileInterrupt(ref: String, sessionId: String, executionGeneration: Long): JSONObject {
        require(validLocalProfileRef(ref))
        val payload = JSONObject().put("execution_generation", executionGeneration)
        val request = ordinaryRequest("/sessions/${pathSegment(sessionId)}/interrupt")
            .header("X-Hermes-Profile-Ref", ref)
            .post(oneShot(payload.toString().toRequestBody("application/json".toMediaType())))
            .build()
        return executeProfileJson(request)
    }

    internal open fun profileUpload(
        ref: String,
        sessionId: String,
        bytes: ByteArray,
        mime: String,
        filename: String,
        onCallCreated: ((Call) -> Unit)? = null,
    ): JSONObject {
        require(validLocalProfileRef(ref) && token.isNotBlank() && sessionId.isNotBlank())
        val maxBytes = AttachmentPolicy.maxBytesForMime(mime)
        require(maxBytes != null && bytes.size in 1..maxBytes)
        val safeName = AttachmentPolicy.sanitizeFilename(filename, mime)
        val body = MultipartBody.Builder()
            .setType(MultipartBody.FORM)
            .addFormDataPart("session_id", sessionId)
            .addFormDataPart("file", safeName, bytes.toRequestBody(mime.toMediaType()))
            .build()
        val request = ordinaryRequest("/uploads")
            .header("X-Hermes-Profile-Ref", ref)
            .post(oneShot(body))
            .build()
        return executeProfileJson(request, onCallCreated, writeTimeoutSec = 90L, readTimeoutSec = 60L, callTimeoutSec = 180L)
    }

    internal open fun callWithHeader(
        path: String,
        headerName: String,
        headerValue: String,
        body: JSONObject? = null,
        method: String = if (body == null) "GET" else "POST",
    ): JSONObject {
        require(path.startsWith('/') && !path.contains(".."))
        val request = ordinaryRequest(path).header(headerName, headerValue)
        val built = when (method) {
            "GET" -> request.get().build()
            else -> request.method(method, oneShot((body ?: JSONObject()).toString().toRequestBody("application/json".toMediaType()))).build()
        }
        return executeProfileJson(built)
    }

    internal open fun profileArtifactBytes(ref: String, artifactId: String): ByteArray {
        require(validLocalProfileRef(ref) && token.isNotBlank())
        val request = ordinaryRequest("/artifacts/${strictPathSegment(artifactId)}")
            .header("X-Hermes-Profile-Ref", ref)
            .get()
            .build()
        val transport = getClient.newBuilder()
            .readTimeout(60, TimeUnit.SECONDS)
            .callTimeout(300, TimeUnit.SECONDS)
            .build()
        transport.newCall(request).execute().use { response ->
            if (!response.isSuccessful) throw response.asHttpFailure()
            return requireNotNull(response.body).byteStream().use { it.readBounded(25 * 1024 * 1024) }
        }
    }

    internal open fun profileReplyMedia(
        ref: String,
        mediaId: String,
        onCallCreated: ((Call) -> Unit)? = null,
    ): ByteArray {
        require(validLocalProfileRef(ref) && token.isNotBlank() && mediaId.matches(Regex("rm_[0-9a-f]{32}")))
        val request = ordinaryRequest("/reply-media/${strictPathSegment(mediaId)}")
            .header("X-Hermes-Profile-Ref", ref)
            .get()
            .build()
        val transport = getClient.newBuilder()
            .readTimeout(60, TimeUnit.SECONDS)
            .callTimeout(300, TimeUnit.SECONDS)
            .build()
        val call = transport.newCall(request)
        onCallCreated?.invoke(call)
        call.execute().use { response ->
            if (!response.isSuccessful) {
                val rawBody = runCatching {
                    String(response.body!!.byteStream().use { it.readBounded(16 * 1024) }, Charsets.UTF_8)
                }.getOrNull()
                val detail = rawBody?.let { runCatching { JSONObject(it) }.getOrNull()?.optJSONObject("detail") }
                val safe = detail?.let { value ->
                    JSONObject().also { target ->
                        for (key in listOf("code", "message")) {
                            if (value.has(key)) target.put(key, value.opt(key))
                        }
                    }
                }
                throw response.asHttpFailure(safe)
            }
            return requireNotNull(response.body).byteStream().use { it.readBounded(64 * 1024 * 1024) }
        }
    }

    internal open fun profileSkills(
        ref: String,
        sessionId: String?,
        budget: ViewReadBudget,
    ): JSONObject {
        require(validLocalProfileRef(ref) && token.isNotBlank())
        val query = if (!sessionId.isNullOrBlank()) "?session_id=${segment(sessionId)}" else ""
        return profileGet(profileRequest("/skills$query", ref), budget)
    }

    internal open fun sendTestPush(): JSONObject {
        require(token.isNotBlank())
        val request = ordinaryRequest("/push-test")
            .post(oneShot("{}".toRequestBody("application/json".toMediaType())))
            .build()
        return executeProfileJson(request)
    }

    internal open fun profileClarify(
        ref: String,
        requestId: String,
        sessionId: String,
        executionGeneration: Long,
        answer: String,
    ): JSONObject {
        require(validLocalProfileRef(ref) && token.isNotBlank() && answer.isNotBlank())
        val payload = JSONObject()
            .put("session_id", sessionId)
            .put("execution_generation", executionGeneration)
            .put("answer", answer)
        val request = ordinaryRequest("/requests/${strictPathSegment(requestId)}/clarify")
            .header("X-Hermes-Profile-Ref", ref)
            .post(oneShot(payload.toString().toRequestBody("application/json".toMediaType())))
            .build()
        return executeProfileJson(request)
    }

    internal open fun profileMutateSession(
        ref: String,
        sessionId: String,
        operation: String,
        title: String? = null,
        pinned: Boolean? = null,
    ): JSONObject {
        require(validLocalProfileRef(ref) && token.isNotBlank() && operation in setOf("rename", "sidebar"))
        val payload = JSONObject().put("operation", operation)
        if (title != null) payload.put("title", title)
        if (pinned != null) payload.put("pinned", pinned)
        val request = ordinaryRequest("/sessions/${pathSegment(sessionId)}/mutate")
            .header("X-Hermes-Profile-Ref", ref)
            .post(oneShot(payload.toString().toRequestBody("application/json".toMediaType())))
            .build()
        return executeProfileJson(request)
    }

    internal open fun appUpdateLatest(): JSONObject {
        require(token.isNotBlank())
        val request = ordinaryRequest("/app-update/latest").get().build()
        return executeProfileJson(request)
    }

    internal open fun downloadAppUpdateApk(
        expectedSha256: String,
        expectedSize: Long,
        destFile: java.io.File,
        onCallCreated: ((Call) -> Unit)? = null,
        onProgress: (Long, Long) -> Unit = { _, _ -> },
    ) {
        val normalizedSha = expectedSha256.lowercase()
        require(token.isNotBlank()) { "Brak tokenu autoryzacji" }
        require(normalizedSha.matches(Regex("[0-9a-f]{64}"))) { "Nieprawidłowy SHA-256 APK" }
        require(expectedSize in 1L..(64L * 1024L * 1024L)) { "Nieprawidłowy rozmiar APK" }
        val request = ordinaryRequest("/app-update/apk?sha256=$normalizedSha")
            .header("Accept-Encoding", "identity")
            .get()
            .build()
        val transport = client.newBuilder()
            .readTimeout(90, TimeUnit.SECONDS)
            .callTimeout(0, TimeUnit.MILLISECONDS)
            .build()
        try {
            val call = transport.newCall(request)
            onCallCreated?.invoke(call)
            call.execute().use { response ->
                if (!response.isSuccessful) throw response.asHttpFailure()
                require(response.code == 200) { "Oczekiwano HTTP 200 dla paczki APK" }
                val headerSha = response.header("X-Content-SHA256")
                require(headerSha != null && headerSha.equals(normalizedSha, ignoreCase = true)) {
                    "Niezgodny nagłówek SHA-256 paczki APK"
                }
                val body = response.body ?: throw java.io.IOException("Pusta odpowiedź APK")
                val declaredLen = body.contentLength()
                require(declaredLen == -1L || declaredLen == expectedSize) {
                    "Niezgodny rozmiar odpowiedzi APK"
                }
                destFile.parentFile?.mkdirs()
                val digest = java.security.MessageDigest.getInstance("SHA-256")
                val buffer = ByteArray(32 * 1024)
                val magic = ByteArray(4)
                var magicCount = 0
                var downloaded = 0L
                body.byteStream().use { input ->
                    java.io.FileOutputStream(destFile).use { output ->
                        while (true) {
                            val read = input.read(buffer)
                            if (read < 0) break
                            if (read == 0) continue
                            if (magicCount < 4) {
                                val take = minOf(4 - magicCount, read)
                                System.arraycopy(buffer, 0, magic, magicCount, take)
                                magicCount += take
                            }
                            downloaded += read.toLong()
                            require(downloaded <= expectedSize) { "Pobrany APK przekracza zadeklarowany rozmiar" }
                            digest.update(buffer, 0, read)
                            output.write(buffer, 0, read)
                            onProgress(downloaded, expectedSize)
                        }
                        output.flush()
                    }
                }
                require(
                    magicCount == 4 &&
                        magic[0] == 0x50.toByte() &&
                        magic[1] == 0x4B.toByte() &&
                        magic[2] == 0x03.toByte() &&
                        magic[3] == 0x04.toByte()
                ) { "Pobrany plik nie ma nagłówka APK/ZIP" }
                require(downloaded == expectedSize) { "Niepełny plik APK ($downloaded / $expectedSize B)" }
                val actualSha = digest.digest().joinToString("") { "%02x".format(it) }
                require(actualSha.equals(normalizedSha, ignoreCase = true)) {
                    "Błąd weryfikacji SHA-256 pobranego APK"
                }
            }
        } catch (failure: Throwable) {
            runCatching { destFile.delete() }
            throw failure
        }
    }

    internal open fun getVoiceProviders(budget: ViewReadBudget): JSONObject {
        require(token.isNotBlank())
        return profileGet(ordinaryRequest("/voice/providers").get().build(), budget)
    }

    internal open fun setVoiceProviders(sttProvider: String?, ttsProvider: String?): JSONObject {
        require(token.isNotBlank())
        val payload = JSONObject()
        if (sttProvider != null) payload.put("stt_provider", sttProvider)
        if (ttsProvider != null) payload.put("tts_provider", ttsProvider)
        val request = ordinaryRequest("/voice/providers")
            .put(oneShot(payload.toString().toRequestBody("application/json".toMediaType())))
            .build()
        return executeProfileJson(request)
    }

    internal open fun getPushPreferences(budget: ViewReadBudget): JSONObject {
        require(token.isNotBlank())
        return profileGet(ordinaryRequest("/push/preferences").get().build(), budget)
    }

    internal open fun updatePushPreferences(body: JSONObject): JSONObject {
        require(token.isNotBlank())
        val request = ordinaryRequest("/push/preferences")
            .put(oneShot(body.toString().toRequestBody("application/json".toMediaType())))
            .build()
        return executeProfileJson(request)
    }

    private fun validateVoiceId(id: String) {
        require(id.isNotBlank() && id != "." && id != ".." && id.length <= 128 && id.all { it.isLetterOrDigit() || it in "._-" }) {
            "Nieprawidłowy identyfikator audio"
        }
    }

    private fun validateVoiceWav(wav: ByteArray) {
        require(wav.size in 44..MAX_VOICE_WAV_BYTES) { "Nieprawidłowy rozmiar pliku WAV" }
        require(
            wav[0] == 'R'.code.toByte() && wav[1] == 'I'.code.toByte() &&
                wav[2] == 'F'.code.toByte() && wav[3] == 'F'.code.toByte() &&
                wav[8] == 'W'.code.toByte() && wav[9] == 'A'.code.toByte() &&
                wav[10] == 'V'.code.toByte() && wav[11] == 'E'.code.toByte(),
        ) { "Nieprawidłowy nagłówek WAV" }
    }

    internal open fun profileVoiceUpload(
        ref: String,
        sessionId: String,
        voiceId: String,
        wav: ByteArray,
        expectedProvider: String? = null,
        onCallCreated: ((Call) -> Unit)? = null,
    ): JSONObject {
        require(validLocalProfileRef(ref) && token.isNotBlank())
        validateVoiceId(voiceId)
        validateVoiceWav(wav)
        val builder = ordinaryRequest("/sessions/${pathSegment(sessionId)}/voice/${strictPathSegment(voiceId)}")
            .header("X-Hermes-Profile-Ref", ref)
            .post(oneShot(wav.toRequestBody("audio/wav".toMediaType())))
        if (!expectedProvider.isNullOrBlank()) {
            builder.header("X-Hermes-Expected-Voice-Provider", expectedProvider)
        }
        return executeProfileJson(builder.build(), onCallCreated, writeTimeoutSec = 90L, readTimeoutSec = 60L, callTimeoutSec = 180L)
    }

    internal open fun profileVoiceGet(ref: String, sessionId: String, voiceId: String, budget: ViewReadBudget): JSONObject {
        require(validLocalProfileRef(ref))
        validateVoiceId(voiceId)
        return profileGet(profileRequest("/sessions/${pathSegment(sessionId)}/voice/${strictPathSegment(voiceId)}", ref), budget)
    }

    internal open fun profileSpeechRequest(
        ref: String,
        sessionId: String,
        requestId: String,
        messageId: Any,
        expectedProvider: String? = null,
        onCallCreated: ((Call) -> Unit)? = null,
    ): JSONObject {
        require(validLocalProfileRef(ref) && token.isNotBlank())
        validateVoiceId(requestId)
        val payload = JSONObject().put("message_id", messageId)
        val builder = ordinaryRequest("/sessions/${pathSegment(sessionId)}/speech/${strictPathSegment(requestId)}")
            .header("X-Hermes-Profile-Ref", ref)
            .post(oneShot(payload.toString().toRequestBody("application/json".toMediaType())))
        if (!expectedProvider.isNullOrBlank()) {
            builder.header("X-Hermes-Expected-Voice-Provider", expectedProvider)
        }
        return executeProfileJson(builder.build(), onCallCreated, writeTimeoutSec = 90L, readTimeoutSec = 60L, callTimeoutSec = 180L)
    }

    internal open fun profileSpeechGet(ref: String, sessionId: String, requestId: String, budget: ViewReadBudget): JSONObject {
        require(validLocalProfileRef(ref))
        validateVoiceId(requestId)
        return profileGet(profileRequest("/sessions/${pathSegment(sessionId)}/speech/${strictPathSegment(requestId)}", ref), budget)
    }

    internal open fun profileSpeechAudio(
        ref: String,
        sessionId: String,
        requestId: String,
        onCallCreated: ((Call) -> Unit)? = null,
    ): ByteArray {
        require(validLocalProfileRef(ref) && token.isNotBlank())
        validateVoiceId(requestId)
        val request = ordinaryRequest("/sessions/${pathSegment(sessionId)}/speech/${strictPathSegment(requestId)}/audio")
            .header("X-Hermes-Profile-Ref", ref)
            .get()
            .build()
        val transport = getClient.newBuilder()
            .readTimeout(60, TimeUnit.SECONDS)
            .callTimeout(300, TimeUnit.SECONDS)
            .build()
        val call = transport.newCall(request)
        onCallCreated?.invoke(call)
        call.execute().use { response ->
            if (!response.isSuccessful) throw response.asHttpFailure()
            val bytes = requireNotNull(response.body).byteStream().use { it.readBounded(MAX_VOICE_WAV_BYTES) }
            validateVoiceWav(bytes)
            return bytes
        }
    }

    private fun executeProfileJson(
        request: Request,
        onCallCreated: ((Call) -> Unit)? = null,
        writeTimeoutSec: Long? = null,
        readTimeoutSec: Long? = null,
        callTimeoutSec: Long? = null,
    ): JSONObject {
        val builder = client.newBuilder().connectionPool(ConnectionPool(0, 1, TimeUnit.SECONDS))
        if (writeTimeoutSec != null) builder.writeTimeout(writeTimeoutSec, TimeUnit.SECONDS)
        if (readTimeoutSec != null) builder.readTimeout(readTimeoutSec, TimeUnit.SECONDS)
        if (callTimeoutSec != null) builder.callTimeout(callTimeoutSec, TimeUnit.SECONDS)
        val transport = builder.build()
        val call = transport.newCall(request)
        onCallCreated?.invoke(call)
        return call.execute().use { response ->
            if (!response.isSuccessful) {
                val detail = runCatching {
                    JSONObject(String(response.body!!.byteStream().use { it.readBounded(16 * 1024) }, Charsets.UTF_8))
                }.getOrNull()?.optJSONObject("detail")
                val safe = detail?.let { value ->
                    JSONObject().also { target ->
                        for (key in listOf("code", "message")) {
                            if (value.has(key)) target.put(key, value.opt(key))
                        }
                    }
                }
                throw response.asHttpFailure(safe)
            }
            val bytes = requireNotNull(response.body).byteStream().use { it.readBounded(2 * 1024 * 1024) }
            JSONObject(String(bytes, Charsets.UTF_8))
        }
    }

    internal open fun profileControl(path: String, budget: ViewReadBudget): JSONObject {
        require(token.isNotBlank() && path in setOf("/capabilities", "/profiles"))
        return profileGet(ordinaryRequest(path).get().build(), budget)
    }

    private fun profileGet(request: Request, budget: ViewReadBudget): JSONObject {
        val remaining = budget.remainingMillis().coerceAtMost(15_000)
        if (remaining < 1) throw ViewPageUnavailable("VIEW_BUDGET_EXHAUSTED")
        val call = getClient.newCall(request.newBuilder()
            .header("X-Hermes-Mobile-Read-Budget-Ms", remaining.toString()).build())
        budget.attach(call)
        try {
            return call.execute().use { response ->
                if (response.code != 200) {
                    val detail = runCatching {
                        JSONObject(String(response.body!!.byteStream().use { it.readBounded(16 * 1024) }, Charsets.UTF_8))
                    }.getOrNull()?.optJSONObject("detail")
                    val safe = detail?.let { value ->
                        JSONObject().also { target ->
                            for (key in listOf("code", "message")) {
                                if (value.has(key)) target.put(key, value.opt(key))
                            }
                        }
                    }
                    throw response.asHttpFailure(safe)
                }
                val bytes = requireNotNull(response.body).byteStream().use { it.readBounded(4 * 1024 * 1024) }
                JSONObject(String(bytes, Charsets.UTF_8))
            }
        } finally { budget.detach(call) }
    }

    private class Sent(val mark: () -> Unit)
    internal data class DeliveryHeaders(val scope: String? = null, val budget: ViewReadBudget? = null,
        val sent: (() -> Unit)? = null, val freshLiveHead: Boolean = false)

    companion object {
        private const val MAX_VOICE_WAV_BYTES = 24 * 1024 * 1024
        internal val deliveryHeaders = ThreadLocal<DeliveryHeaders?>()
        // Installed only for the passive read callback, including existing auth retry I/O.
        internal val viewReadBudget = ThreadLocal<ViewReadBudget?>()
        private val clients = object : LinkedHashMap<Pair<String, String>, OkHttpClient>(8, .75f, true) {
            override fun removeEldestEntry(eldest: MutableMap.MutableEntry<Pair<String, String>, OkHttpClient>?) = size > 4
        }
        private val getClients = object : LinkedHashMap<Pair<String, String>, OkHttpClient>(8, .75f, true) {
            override fun removeEldestEntry(eldest: MutableMap.MutableEntry<Pair<String, String>, OkHttpClient>?) = size > 4
        }
        internal fun isValidCertificatePin(pin: String): Boolean {
            if (!pin.startsWith("sha256/") || pin.length != 51) return false
            val decoded = runCatching {
                java.util.Base64.getDecoder().decode(pin.removePrefix("sha256/"))
            }.getOrNull() ?: return false
            return decoded.size == 32
        }

        @Synchronized
        internal fun sharedClient(root: String, host: String, pin: String): OkHttpClient {
            require(isValidCertificatePin(pin)) { "Wymagany prawidłowy pin certyfikatu TLS sha256/…" }
            return clients.getOrPut(root to pin) {
                OkHttpClient.Builder()
                    .connectionSpecs(
                        listOf(
                            ConnectionSpec.Builder(ConnectionSpec.MODERN_TLS)
                                .tlsVersions(TlsVersion.TLS_1_3)
                                .build()
                        )
                    )
                    .eventListener(object : EventListener() {
                        override fun requestHeadersEnd(call: Call, request: Request) { request.tag(Sent::class.java)?.mark?.invoke() }
                    })
                    .connectTimeout(15, TimeUnit.SECONDS).readTimeout(30, TimeUnit.SECONDS)
                    .followRedirects(false).followSslRedirects(false)
                    .retryOnConnectionFailure(false).callTimeout(45, TimeUnit.SECONDS)
                    .certificatePinner(CertificatePinner.Builder().add(host, pin).build())
                    .build()
            }
        }

        @Synchronized
        internal fun sharedGetClient(root: String, host: String, pin: String): OkHttpClient {
            val base = sharedClient(root, host, pin)
            return getClients.getOrPut(root to pin) {
                base.newBuilder()
                    .connectionPool(ConnectionPool(5, 25, TimeUnit.SECONDS))
                    .retryOnConnectionFailure(true)
                    .build()
            }
        }

        /** Long-lived pinned client for the notification WebSocket (no call timeout, 25 s pings). */
        internal fun backgroundStreamClient(base: String, pin: String): OkHttpClient {
            val root = base.trimEnd('/').toHttpUrl()
            require(root.isHttps && root.username.isEmpty() && root.password.isEmpty() &&
                root.query == null && root.fragment == null) { "Wymagany adres HTTPS bez loginu i parametrów" }
            return sharedClient(root.toString(), root.host, pin).newBuilder()
                .callTimeout(0, TimeUnit.MILLISECONDS)
                .readTimeout(0, TimeUnit.MILLISECONDS)
                .pingInterval(25, TimeUnit.SECONDS)
                .followRedirects(false).followSslRedirects(false)
                .retryOnConnectionFailure(false)
                .build()
        }

        @Synchronized
        internal fun evictIdleConnections() {
            clients.values.forEach { runCatching { it.connectionPool.evictAll() } }
            getClients.values.forEach { runCatching { it.connectionPool.evictAll() } }
        }

        fun segment(value: String): String =
            java.net.URLEncoder.encode(value, "UTF-8").replace("+", "%20")

        internal fun pathSegment(value: String): String {
            require(
                value.isNotBlank() &&
                    value.length <= 2048 &&
                    MobileViewPages.opaque(value) &&
                    value != "." &&
                    value != ".." &&
                    value.none { it.code < 0x20 || it.code == 0x7f },
            ) { "Nieprawidłowy segment ścieżki" }
            return segment(value)
        }

        internal fun strictPathSegment(value: String): String {
            require(!value.contains('/') && !value.contains('\\')) { "Nieprawidłowy segment ścieżki" }
            return pathSegment(value)
        }
    }
}
