package org.hermesmobile.app.data

object MobileSafety {
    fun pcOnline(running: Boolean, configured: Boolean, connected: Boolean) =
        running && configured && connected

    fun mobileDecision(kind: String, choices: List<String>, choice: String) =
        kind == "approval" &&
            choice in setOf("once", "deny") &&
            choice in choices

    fun validRequestRef(ref: String) = Regex("[a-f0-9]{64}").matches(ref)

    fun unsettled(status: String) =
        status !in setOf("accepted", "running", "completed", "failed", "interrupted", "cancelled", "cancelled_local", "rejected", "terminal")
}
