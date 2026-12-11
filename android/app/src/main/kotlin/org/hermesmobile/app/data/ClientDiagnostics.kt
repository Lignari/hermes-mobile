package org.hermesmobile.app.data

import android.os.SystemClock
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow

/** Content-free, memory-only metrics: <=128 samples / 24h. Never an engine/model billing timer. */
enum class ErrorCategory(val labelPl: String) {
    PHONE_OFFLINE("Brak sieci na telefonie"),
    TAILSCALE_OR_PC_UNREACHABLE("Brak połączenia z PC / Tailscale"),
    DESKTOP_CLOSED("Hermes Desktop zamknięty"),
    TOKEN_EXPIRED("Wygasły lub cofnięty token"),
    TLS_ERROR("Błąd certyfikatu TLS"),
    VOICE_ERROR("Błąd usługi głosu"),
    PERMISSION_DENIED("Brak uprawnień"),
    GATEWAY_ERROR("Błąd bramy PC"),
    UNKNOWN("Nieznany błąd"),
}

data class FormattedDiagnostic(
    val category: ErrorCategory,
    val message: String,
    val correlationId: String,
    val observedAtMs: Long = System.currentTimeMillis(),
)

object ClientDiagnostics {
    enum class Stage { HTTP_HEADERS, DURABLE_ENQUEUE, ADMISSION_ACK_ROUNDTRIP, RECEIPT_WAIT_OBSERVATION, STT_LISTENING_WINDOW, MODEL_WAIT_WINDOW, TTS_PLAYBACK_WINDOW }
    data class Sample(val stage: Stage, val elapsedMs: Long, val observedAt: Long)
    private val mutable = MutableStateFlow<List<Sample>>(emptyList())
    val samples: StateFlow<List<Sample>> = mutable
    private val mutableDiagnostic = MutableStateFlow<FormattedDiagnostic?>(null)
    val lastDiagnostic: StateFlow<FormattedDiagnostic?> = mutableDiagnostic
    private val admissions = linkedMapOf<String, Long>()
    private var voicePhase: String? = null
    private var voiceStarted = 0L
    fun start(): Long = SystemClock.elapsedRealtime()
    fun recordDiagnostic(diag: FormattedDiagnostic) { mutableDiagnostic.value = diag }
    /** Disabled in production builds: never emit send metadata or identifiers to logcat. */
    @Suppress("UNUSED_PARAMETER")
    internal fun sendTrace(submissionId: String, stage: String) = Unit
    @Synchronized fun finish(stage: Stage, started: Long) {
        val now = start()
        if (started < 0 || started > now) return
        mutable.value = (mutable.value.filter { now - it.observedAt <= 86_400_000 } + Sample(stage, now - started, now)).takeLast(128)
    }
    @Synchronized fun receipt(submissionId: String, status: String) {
        val now = start()
        admissions.entries.removeAll { now - it.value > 86_400_000 }
        if (status in setOf("accepted", "running") && submissionId !in admissions) {
            if (admissions.size >= 128) admissions.remove(admissions.keys.first())
            admissions[submissionId] = now
        } else if (status in setOf("completed", "failed", "interrupted", "cancelled", "terminal", "rejected")) {
            admissions.remove(submissionId)?.let { finish(Stage.RECEIPT_WAIT_OBSERVATION, it) }
        }
    }
    @Synchronized fun voice(phase: String) {
        if (voicePhase == phase) return
        val stage = when (voicePhase) {
            "LISTENING" -> Stage.STT_LISTENING_WINDOW
            "THINKING" -> Stage.MODEL_WAIT_WINDOW
            "SPEAKING" -> Stage.TTS_PLAYBACK_WINDOW
            else -> null
        }
        if (stage != null) finish(stage, voiceStarted)
        voicePhase = phase; voiceStarted = start()
    }
    @Synchronized fun clear() { admissions.clear(); mutable.value = emptyList(); mutableDiagnostic.value = null; voicePhase = null; voiceStarted = start() }

    private val RE_TS_HOST = Regex("""\b[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9-]+)*\.ts\.net\b""", RegexOption.IGNORE_CASE)
    private val RE_TS_IP = Regex("""\b100\.(?:6[4-9]|[7-9][0-9]|1[01][0-9]|12[0-7])\.\d{1,3}\.\d{1,3}\b""")
    private val RE_LAN_IP = Regex("""\b(?:10\.\d{1,3}\.\d{1,3}\.\d{1,3}|192\.168\.\d{1,3}\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3})\b""")
    private val RE_PIN = Regex("""sha256/[A-Za-z0-9+/=]{20,}""")
    private val RE_BEARER = Regex("""\bBearer\s+[A-Za-z0-9._~+/=-]{8,}\b""", RegexOption.IGNORE_CASE)
    private val RE_SID = Regex("""\bS-1-5-21(?:-\d+){3,}\b""", RegexOption.IGNORE_CASE)
    private val RE_WIN_USER_BS = Regex("""([A-Za-z]:\\Users\\)[^\\\s/]+""", RegexOption.IGNORE_CASE)
    private val RE_WIN_USER_FS = Regex("""([A-Za-z]:/Users/)[^/\s\\]+""", RegexOption.IGNORE_CASE)
    private val RE_UNIX_HOME = Regex("""(/home/)[^/\s\\]+""")
    private val RE_CTRL = Regex("""[\u0000-\u001F\u007F]+""")

    /** Strictly redact private hosts, IPs, pins, tokens, SIDs, and user paths before copying for support. */
    fun redactSupportText(raw: String): String {
        var text = RE_CTRL.replace(raw, " ")
        text = RE_TS_HOST.replace(text, "<redacted>.ts.net")
        text = RE_TS_IP.replace(text, "100.x.x.<redacted>")
        text = RE_LAN_IP.replace(text, "<lan-ip>")
        text = RE_PIN.replace(text, "sha256/<redacted>")
        text = RE_BEARER.replace(text, "Bearer <redacted>")
        text = RE_SID.replace(text, "S-1-5-21-<redacted>")
        text = RE_WIN_USER_BS.replace(text, "$1<user>")
        text = RE_WIN_USER_FS.replace(text, "$1<user>")
        text = RE_UNIX_HOME.replace(text, "$1<user>")
        return text.trim().take(240)
    }

    /** Build a content-free, privacy-safe Markdown diagnostic block for manual GitHub Issue submission. */
    fun buildRedactedReport(
        appVersionName: String,
        appVersionCode: Long,
        androidRelease: String,
        androidSdkInt: Int,
        paired: Boolean,
        multiProfileEnabled: Boolean,
        writesEnabled: Boolean,
        sttProvider: String,
        ttsProvider: String,
        queuedCount: Int,
    ): String {
        val diag = lastDiagnostic.value
        val currentSamples = samples.value
        val sb = StringBuilder()
        sb.appendLine("### Hermes Mobile — Redacted Android Diagnostics")
        sb.appendLine("- **App:** `${redactSupportText(appVersionName)}` (code `$appVersionCode`)")
        sb.appendLine("- **Android:** `${redactSupportText(androidRelease)}` (API `$androidSdkInt`)")
        sb.appendLine("- **State:** paired=`$paired`, multi_profile=`$multiProfileEnabled`, writes=`$writesEnabled`, outbox_queued=`$queuedCount`")
        sb.appendLine("- **Voice:** stt=`${redactSupportText(sttProvider)}`, tts=`${redactSupportText(ttsProvider)}`")
        if (diag == null) {
            sb.appendLine("- **Last error:** none")
        } else {
            sb.appendLine("- **Last error category:** `${diag.category.name}`")
            sb.appendLine("- **Correlation ID:** `${redactSupportText(diag.correlationId)}`")
            sb.appendLine("- **Summary:** ${redactSupportText(diag.message)}")
        }
        if (currentSamples.isNotEmpty()) {
            sb.appendLine("- **Latency stages:**")
            currentSamples.groupBy { it.stage }.forEach { (stage, vals) ->
                sb.appendLine("  - `${stage.name}`: count=${vals.size}, last_ms=${vals.last().elapsedMs}")
            }
        }
        return sb.toString().trimEnd()
    }
}
