package org.hermesmobile.app.ui

import java.time.Instant
import java.time.LocalDate
import java.time.LocalDateTime
import java.time.OffsetDateTime
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.time.temporal.ChronoUnit
import java.util.Locale
import org.json.JSONObject

/** Pure date/time formatting helpers for chat day separators, message timestamps, and list recency (FR-043, FR-044). */
internal object ChatTimelineFormatting {
    private val polishLocale = Locale("pl", "PL")
    private val timeHmFormatter: DateTimeFormatter = DateTimeFormatter.ofPattern("HH:mm", polishLocale)
    private val timeHmsFormatter: DateTimeFormatter = DateTimeFormatter.ofPattern("HH:mm:ss", Locale.ROOT)
    private val sameYearDayFormatters: Map<AppLanguage, DateTimeFormatter> =
        AppLanguage.entries.associateWith { DateTimeFormatter.ofPattern("d MMMM", Locale.forLanguageTag(it.localeTag)) }
    private val otherYearDayFormatters: Map<AppLanguage, DateTimeFormatter> =
        AppLanguage.entries.associateWith { DateTimeFormatter.ofPattern("d MMMM yyyy", Locale.forLanguageTag(it.localeTag)) }
    private val shortDateFormatters: Map<AppLanguage, DateTimeFormatter> =
        AppLanguage.entries.associateWith { DateTimeFormatter.ofPattern("d MMM", Locale.forLanguageTag(it.localeTag)) }

    fun extractMessageInstant(row: JSONObject, zone: ZoneId = ZoneId.systemDefault()): Instant? {
        for (field in listOf("created_at", "timestamp", "ts", "updated_at")) {
            val raw = row.opt(field) ?: continue
            if (raw == JSONObject.NULL) continue
            parseInstant(raw, zone)?.let { return it }
        }
        return null
    }

    fun parseInstant(raw: Any?, zone: ZoneId = ZoneId.systemDefault()): Instant? = when (raw) {
        is Number -> {
            val v = raw.toDouble()
            if (!v.isFinite() || v <= 0.0) null
            else if (v > 1_000_000_000_000.0) Instant.ofEpochMilli(v.toLong())
            else Instant.ofEpochMilli((v * 1000.0).toLong())
        }
        is String -> {
            val s = raw.trim()
            if (s.isEmpty()) null
            else s.toDoubleOrNull()?.let { parseInstant(it, zone) }
                ?: runCatching { Instant.parse(s) }.getOrNull()
                ?: runCatching { OffsetDateTime.parse(s).toInstant() }.getOrNull()
                ?: runCatching { LocalDateTime.parse(s).atZone(zone).toInstant() }.getOrNull()
        }
        else -> null
    }

    private fun localeFor(language: AppLanguage): Locale = Locale.forLanguageTag(language.localeTag)

    private fun todayWord(language: AppLanguage): String = when (language) {
        AppLanguage.PL -> "Dzisiaj"
        AppLanguage.EN_UK -> "Today"
        AppLanguage.DE -> "Heute"
        AppLanguage.ES -> "Hoy"
        AppLanguage.FR -> "Aujourd'hui"
    }

    private fun yesterdayWord(language: AppLanguage): String = when (language) {
        AppLanguage.PL -> "Wczoraj"
        AppLanguage.EN_UK -> "Yesterday"
        AppLanguage.DE -> "Gestern"
        AppLanguage.ES -> "Ayer"
        AppLanguage.FR -> "Hier"
    }

    private fun nowWord(language: AppLanguage): String = when (language) {
        AppLanguage.PL -> "teraz"
        AppLanguage.EN_UK -> "now"
        AppLanguage.DE -> "jetzt"
        AppLanguage.ES -> "ahora"
        AppLanguage.FR -> "maintenant"
    }

    fun formatDaySeparator(date: LocalDate, today: LocalDate, language: AppLanguage = AppLanguage.PL): String = when {
        date == today -> todayWord(language)
        date == today.minusDays(1) -> yesterdayWord(language)
        date.year == today.year -> date.format(sameYearDayFormatters.getValue(language))
        else -> date.format(otherYearDayFormatters.getValue(language))
    }

    fun formatTimeHm(instant: Instant, zone: ZoneId = ZoneId.systemDefault()): String =
        instant.atZone(zone).format(timeHmFormatter)

    fun formatTimeHms(instant: Instant, zone: ZoneId = ZoneId.systemDefault()): String =
        instant.atZone(zone).format(timeHmsFormatter)

    fun formatTimeRangeHm(firstRaw: Any?, lastRaw: Any?, zone: ZoneId = ZoneId.systemDefault()): String? {
        val first = parseInstant(firstRaw, zone)
        val last = parseInstant(lastRaw, zone)
        return when {
            first != null && last != null -> {
                val a = formatTimeHm(first, zone)
                val b = formatTimeHm(last, zone)
                if (a == b) a else "$a–$b"
            }
            first != null -> formatTimeHm(first, zone)
            last != null -> formatTimeHm(last, zone)
            else -> null
        }
    }

    fun formatDurationShort(startedAtRaw: Any?, finishedAtRaw: Any?, zone: ZoneId = ZoneId.systemDefault()): String? {
        val start = parseInstant(startedAtRaw, zone) ?: return null
        val end = parseInstant(finishedAtRaw, zone) ?: return null
        val ms = ChronoUnit.MILLIS.between(start, end)
        if (ms < 0L) return null
        return when {
            ms < 1_000L -> "${ms}ms"
            ms < 60_000L -> String.format(Locale.US, "%.1fs", ms / 1000.0)
            else -> "${ms / 60_000L}m ${(ms % 60_000L) / 1_000L}s"
        }
    }

    fun formatRelativeActivity(
        epochSecondsOrMillis: Double,
        now: Instant = Instant.now(),
        zone: ZoneId = ZoneId.systemDefault(),
        language: AppLanguage = AppLanguage.PL,
    ): String? {
        if (!epochSecondsOrMillis.isFinite() || epochSecondsOrMillis <= 0.0) return null
        val instant = parseInstant(epochSecondsOrMillis, zone) ?: return null
        val diffSec = ChronoUnit.SECONDS.between(instant, now)
        if (diffSec < 60 && diffSec >= -60) return nowWord(language)
        if (diffSec in 60 until 3600) return "${diffSec / 60} min"
        val date = instant.atZone(zone).toLocalDate()
        val today = now.atZone(zone).toLocalDate()
        return when {
            date == today -> formatTimeHm(instant, zone)
            date == today.minusDays(1) -> yesterdayWord(language)
            else -> date.format(shortDateFormatters.getValue(language)).trimEnd('.')
        }
    }
}
