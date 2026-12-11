package org.hermesmobile.app.data

import org.hermesmobile.app.ui.BackgroundSyncPolicy

/** Background refresh settings (FR-054): master switch plus independent Wi-Fi / mobile-data policies. */
internal data class BackgroundPrefetchConfig(
    val enabled: Boolean = true,
    val wifiPolicy: BackgroundSyncPolicy = BackgroundSyncPolicy.PINNED_PLUS_5,
    val cellularPolicy: BackgroundSyncPolicy = BackgroundSyncPolicy.PINNED,
) {
    fun policyFor(transport: PrefetchTransport): BackgroundSyncPolicy = when {
        !enabled -> BackgroundSyncPolicy.OFF
        transport == PrefetchTransport.WIFI -> wifiPolicy
        transport == PrefetchTransport.CELLULAR -> cellularPolicy
        else -> BackgroundSyncPolicy.OFF
    }
}

internal enum class PrefetchTransport { WIFI, CELLULAR, UNKNOWN }

// Billing capabilities say nothing about the physical transport selected by the user.
// Wi-Fi or Ethernet takes precedence over simultaneous Cellular (e.g. Tailscale VPN / multipath handover).
internal fun prefetchTransport(wifi: Boolean, cellular: Boolean, ethernet: Boolean = false): PrefetchTransport = when {
    ethernet || wifi -> PrefetchTransport.WIFI
    cellular -> PrefetchTransport.CELLULAR
    else -> PrefetchTransport.UNKNOWN
}

/**
 * Pure planner for the strict priority order of UI_DESIGN_SYSTEM §8.1: ALL pinned conversations first
 * (newest to oldest), then - only for `PINNED_PLUS_5` - a hard maximum of 5 newest non-pinned ones.
 */
internal object BackgroundPrefetchPlanner {
    const val MAX_RECENT_PREFETCH = 5

    fun plan(
        rows: List<ProfileConversation>,
        config: BackgroundPrefetchConfig,
        transport: PrefetchTransport,
    ): List<ProfileConversation> {
        val policy = config.policyFor(transport)
        if (policy == BackgroundSyncPolicy.OFF) return emptyList()
        val pinned = rows.filter { it.isPinned() }.sortedByDescending { it.lastActiveEpoch() }
        if (policy == BackgroundSyncPolicy.PINNED) return pinned
        val recent = rows.filter { !it.isPinned() }.sortedByDescending { it.lastActiveEpoch() }.take(MAX_RECENT_PREFETCH)
        return pinned + recent
    }

    /** Smart-skip (0 KB): the cached copy was stored after the conversation's last activity. */
    fun isUpToDate(cachedAtMs: Long?, lastActiveEpochSeconds: Double): Boolean =
        cachedAtMs != null && lastActiveEpochSeconds > 0.0 && cachedAtMs >= (lastActiveEpochSeconds * 1000.0).toLong()
}
