package org.hermesmobile.app.ui

import org.json.JSONObject

enum class ConversationDot(val wire: String, val label: String) {
    NEEDS_INPUT("needs-input", "Wymaga decyzji"), WORKING("working", "Pracuje"), STALLED("stalled", "Pracuje — bez nowych danych"),
    BACKGROUND("background", "Praca w tle / delegacja"), UNREAD("unread", "Nieprzeczytane"), DRAFT("draft", "Szkic"), IDLE("idle", "Spoczynek");
    val bucket: String get() = if (this == STALLED || this == BACKGROUND) "working" else wire
}
data class SessionPresentation(
    val dot: ConversationDot?, val projectId: String?, val projectName: String?, val projectColor: String?,
    val runningArc: Boolean, val archived: Boolean?,
    val projectAvailable: Boolean = false, val effectiveColor: String? = null,
    val effectiveColorAvailable: Boolean = false, val colorOverride: String? = null,
    val pinned: Boolean? = null, val pinId: String? = null, val pinIndex: Long? = null,
    val manualOrderIndex: Long? = null,
)

fun sessionPresentation(row: JSONObject): SessionPresentation? =
    sessionPresentation(row, hasDraft = false, livePendingCount = 0)

/**
 * Resolves row presentation from full `desktop_presentation` when present, or bridges flat
 * multi-profile inventory fields (`local_profiles.py`) so healthy rows always have real status
 * dots and active-work frames without falling back to "Brak metadanych Desktopa" (UI_DESIGN_SYSTEM §4.1).
 */
fun sessionPresentation(
    row: JSONObject,
    hasDraft: Boolean = false,
    livePendingCount: Int = 0,
): SessionPresentation? {
    val value = row.optJSONObject("desktop_presentation")
    if (value != null && value.opt("available") == true && (value.opt("schema_version") as? Number)?.toDouble() == 1.0) {
        val baseDot = ConversationDot.entries.find { it.wire == value.optString("dot_state") }?.takeIf {
            value.optString("status_bucket") == it.bucket && value.opt("running_arc") is Boolean &&
                value.optBoolean("running_arc") == (it == ConversationDot.WORKING || it == ConversationDot.STALLED)
        }
        val dot = when {
            livePendingCount > 0 -> ConversationDot.NEEDS_INPUT
            baseDot == ConversationDot.IDLE && hasDraft -> ConversationDot.DRAFT
            else -> baseDot
        }
        fun nullable(key: String) = value.opt(key) as? String
        fun index(key: String): Long? = (value.opt(key) as? Number)?.let {
            it.toLong().takeIf { n -> n >= 0 && n.toDouble() == it.toDouble() }
        }
        val projectKnown = value.opt("project_available") == true &&
            listOf("project_id", "project_name", "project_color").all { value.has(it) && (value.isNull(it) || value.opt(it) is String) }
        return SessionPresentation(
            dot = dot,
            projectId = if (projectKnown) nullable("project_id") else null,
            projectName = if (projectKnown) nullable("project_name") else null,
            projectColor = if (projectKnown && value.opt("project_color_available") == true) nullable("project_color") else null,
            runningArc = dot != null && (value.opt("running_arc") == true || dot == ConversationDot.WORKING),
            archived = value.opt("is_archived") as? Boolean,
            projectAvailable = projectKnown,
            effectiveColor = nullable("effective_color"),
            effectiveColorAvailable = value.opt("effective_color_available") == true,
            colorOverride = nullable("color_override"),
            pinned = value.opt("pinned") as? Boolean,
            pinId = nullable("pin_id"),
            pinIndex = index("pin_index"),
            manualOrderIndex = index("manual_order_index"),
        )
    }
    if (!row.has("session_id") && !row.has("state")) return null
    val pendingCount = livePendingCount +
        row.optInt("pending_approvals", 0).coerceAtLeast(0) +
        row.optInt("pending_clarifies", 0).coerceAtLeast(0)
    val needsInput = pendingCount > 0 || row.optBoolean("needs_input", false)
    val state = row.optString("state")
    val unread = row.optBoolean("unread", false)
    val dot = when {
        needsInput -> ConversationDot.NEEDS_INPUT
        state == "running" -> ConversationDot.WORKING
        unread -> ConversationDot.UNREAD
        hasDraft -> ConversationDot.DRAFT
        else -> ConversationDot.IDLE
    }
    val projectId = (row.opt("project_id") as? String)?.takeIf { it.isNotBlank() }
    val projectName = (row.opt("project_name") as? String)?.takeIf { it.isNotBlank() }
    return SessionPresentation(
        dot = dot,
        projectId = projectId,
        projectName = projectName,
        projectColor = null,
        runningArc = dot == ConversationDot.WORKING,
        archived = row.opt("archived") as? Boolean,
        projectAvailable = true,
        pinned = row.opt("pinned") as? Boolean,
    )
}

fun sessionPinned(row: JSONObject): Boolean? = sessionPresentation(row)?.pinned ?: row.opt("pinned") as? Boolean
fun statusRank(value: SessionPresentation?): Int = when (value?.dot?.bucket) { "needs-input" -> 0; "working" -> 1; "unread" -> 2; "draft" -> 3; "idle" -> 4; else -> 5 }
