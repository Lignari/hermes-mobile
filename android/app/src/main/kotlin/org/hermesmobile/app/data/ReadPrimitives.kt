package org.hermesmobile.app.data

import okhttp3.Call
import org.json.JSONArray
import org.json.JSONObject

/** One monotonic budget, including mutex/auth waits and every retry, never renewed per page. */
internal class ViewReadBudget(timeoutMs: Long = DEFAULT_READ_BUDGET_MS) {
    @Volatile private var deadlineNanos = System.nanoTime() + timeoutMs.coerceIn(500L, 60_000L) * 1_000_000L
    @Volatile private var cancelled = false
    private val calls = mutableSetOf<Call>()
    private var pages = 0

    companion object {
        const val DEFAULT_READ_BUDGET_MS = 15_000L
        const val AUTH_GRANT_BUDGET_MS = 20_000L
    }

    fun remainingMillis(): Long = ((deadlineNanos - System.nanoTime()) / 1_000_000).coerceAtLeast(0)
    fun expired(): Boolean = System.nanoTime() >= deadlineNanos
    fun canRead(reserveLastSlot: Boolean = false): Boolean =
        pages + (if (reserveLastSlot) 1 else 0) < 4 && !cancelled && remainingMillis() > 0

    fun claimPage() {
        if (!canRead()) throw ViewPageUnavailable("VIEW_BUDGET_EXHAUSTED")
        pages++
    }

    @Synchronized
    fun attach(call: Call) {
        if (cancelled || expired()) {
            call.cancel()
            throw ViewPageUnavailable("VIEW_BUDGET_EXHAUSTED")
        }
        val timeout = call.timeout()
        if (timeout.timeoutNanos() > 0) deadlineNanos = minOf(deadlineNanos, System.nanoTime() + timeout.timeoutNanos())
        if (timeout.hasDeadline()) deadlineNanos = minOf(deadlineNanos, timeout.deadlineNanoTime())
        timeout.deadlineNanoTime(deadlineNanos)
        calls.add(call)
    }

    @Synchronized
    fun detach(call: Call) {
        calls.remove(call)
    }

    @Synchronized
    fun cancel() {
        cancelled = true
        calls.forEach { it.cancel() }
    }
}

data class SourceCoverage(
    val label: String = "Brak dowodu pełnego źródła",
    val complete: Boolean = false,
    val hasMore: Boolean = true,
    val cursor: String? = null,
) {
    companion object {
        fun read(value: JSONObject) = SourceCoverage(
            value.opt("coverage")?.toString() ?: "Nieznany zakres źródła",
            value.opt("complete") == true,
            value.opt("has_more") != false,
            (value.opt("next_cursor") as? String)?.takeIf { it.isNotEmpty() },
        )
    }
}

object PageCoverage {
    fun read(page: JSONObject, previousCursor: String? = null): SourceCoverage {
        require(page.opt("has_more") is Boolean && page.opt("complete") is Boolean && page.opt("coverage") is String)
        val more = page.getBoolean("has_more")
        val cursor = page.opt("next_cursor")
        require(page.has("next_cursor") && (cursor == JSONObject.NULL || cursor is String && cursor.isNotBlank()))
        require(!more || cursor is String && cursor != previousCursor) { "Źródło nie przesunęło kursora" }
        require(!page.getBoolean("complete") || !more) { "Sprzeczny zakres źródła" }
        return SourceCoverage.read(page)
    }
}

fun literalStrings(value: JSONArray?): List<String>? {
    if (value == null) return null
    val result = (0 until value.length()).map { value.opt(it) as? String ?: return null }
    return result.takeIf { it.size == it.toSet().size }
}
