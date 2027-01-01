package org.hermesmobile.app.data

import java.io.IOException
import java.net.ConnectException
import java.net.SocketTimeoutException
import java.net.UnknownHostException
import java.util.UUID
import javax.net.ssl.SSLException
import org.hermesmobile.app.ui.AppLanguageRegistry

/** Translates low-level network and HTTP exceptions into clear, actionable diagnostics with correlation IDs (FR-048). */
internal object NetworkErrorFormatter {
    fun format(
        failure: Throwable,
        fallback: String = ErrorText.FALLBACK.text(),
        phoneOnline: Boolean = true,
    ): String = diagnose(failure, phoneOnline = phoneOnline, fallback = fallback).message

    fun diagnose(
        failure: Throwable,
        phoneOnline: Boolean = true,
        fallback: String = ErrorText.FALLBACK.text(),
    ): FormattedDiagnostic {
        val cause = unwrap(failure)
        val cid = (cause as? HttpFailure)?.correlationId?.takeIf { it.isNotBlank() }
            ?: "hm-local-${UUID.randomUUID().toString().replace("-", "").take(12)}"
        val (category, message) = when (cause) {
            is SocketTimeoutException, is ConnectException ->
                if (!phoneOnline) {
                    ErrorCategory.PHONE_OFFLINE to ErrorText.PHONE_OFFLINE.text()
                } else {
                    ErrorCategory.TAILSCALE_OR_PC_UNREACHABLE to ErrorText.PC_UNREACHABLE.text()
                }
            is UnknownHostException ->
                if (!phoneOnline) {
                    ErrorCategory.PHONE_OFFLINE to ErrorText.PHONE_OFFLINE.text()
                } else {
                    ErrorCategory.TAILSCALE_OR_PC_UNREACHABLE to ErrorText.HOST_NOT_FOUND.text()
                }
            is SSLException -> ErrorCategory.TLS_ERROR to ErrorText.TLS.text()
            is DeviceKeyUnavailable -> ErrorCategory.TOKEN_EXPIRED to (
                cause.message?.takeIf { it.isNotBlank() }
                    ?: ErrorText.HTTP_401.text()
                )
            is HttpFailure -> classifyHttp(cause)
            is IllegalStateException, is IllegalArgumentException ->
                ErrorCategory.UNKNOWN to
                    (cause.message?.trim()?.takeIf { it.isNotEmpty() }?.take(220) ?: fallback)
            is IOException ->
                if (!phoneOnline) {
                    ErrorCategory.PHONE_OFFLINE to ErrorText.PHONE_OFFLINE.text()
                } else {
                    ErrorCategory.TAILSCALE_OR_PC_UNREACHABLE to ErrorText.IO_ERROR.text()
                }
            else ->
                ErrorCategory.UNKNOWN to
                    (cause.message?.trim()?.takeIf { it.isNotEmpty() }?.take(220) ?: fallback)
        }
        val diag = FormattedDiagnostic(category = category, message = message, correlationId = cid)
        ClientDiagnostics.recordDiagnostic(diag)
        return diag
    }

    private fun classifyHttp(failure: HttpFailure): Pair<ErrorCategory, String> {
        val language = AppLanguageRegistry.current
        val code = failure.detail?.optString("code").orEmpty().uppercase()
        if (code.startsWith("VOICE_") || code.startsWith("STT_") || code.startsWith("TTS_") || code.startsWith("ELEVENLABS_")) {
            val msg = if (code.contains("ELEVENLABS")) ErrorText.VOICE_CLOUD.text(language, code)
            else ErrorText.VOICE_LOCAL.text(language, code)
            return ErrorCategory.VOICE_ERROR to msg
        }
        if (code in setOf("FULL_DESKTOP_SDK_REQUIRED", "BLOCKED_SDK_FEATURE_UNAVAILABLE", "LOCAL_PROFILES_TRANSPORT_UNAVAILABLE", "BACKEND_UNAVAILABLE")) {
            return ErrorCategory.DESKTOP_CLOSED to ErrorText.DESKTOP_CLOSED.text(language)
        }
        if (code == "ZIP_ARCHIVE_LIMIT_EXCEEDED") {
            return ErrorCategory.GATEWAY_ERROR to ErrorText.ZIP_ARCHIVE_LIMIT_EXCEEDED.text(language)
        }
        if (code == "UNSAFE_ZIP_MEMBER") {
            return ErrorCategory.GATEWAY_ERROR to ErrorText.UNSAFE_ZIP_MEMBER.text(language)
        }
        if (code == "LOCAL_PROFILES_GRANT_REQUIRED") {
            return ErrorCategory.PERMISSION_DENIED to ErrorText.LOCAL_PROFILES_GRANT_REQUIRED.text(language)
        }
        if (code == "BLOCKED_PROFILE_METHOD" || failure.code == 409) {
            return ErrorCategory.GATEWAY_ERROR to ErrorText.HTTP_409.text(language)
        }
        return when (failure.code) {
            401 -> ErrorCategory.TOKEN_EXPIRED to ErrorText.HTTP_401.text(language)
            403 -> ErrorCategory.PERMISSION_DENIED to ErrorText.HTTP_403.text(language)
            503 -> ErrorCategory.DESKTOP_CLOSED to ErrorText.HTTP_503.text(language)
            else -> ErrorCategory.GATEWAY_ERROR to ErrorText.HTTP_OTHER.text(language, failure.code)
        }
    }

    private fun unwrap(failure: Throwable): Throwable {
        var current = failure
        var depth = 0
        while (depth < 5) {
            if (current is SocketTimeoutException ||
                current is ConnectException ||
                current is UnknownHostException ||
                current is SSLException ||
                current is HttpFailure
            ) {
                return current
            }
            val next = current.cause ?: break
            if (next === current) break
            current = next
            depth++
        }
        return failure
    }
}
