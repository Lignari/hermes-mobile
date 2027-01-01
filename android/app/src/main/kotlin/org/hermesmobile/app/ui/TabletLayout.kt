package org.hermesmobile.app.ui

import androidx.compose.runtime.Composable
import androidx.compose.runtime.Immutable
import androidx.compose.ui.platform.LocalConfiguration

internal enum class WindowWidthTier {
    COMPACT,
    MEDIUM,
    EXPANDED,
    WIDE_DESKTOP,
}

@Immutable
internal data class AdaptiveLayoutMetrics(
    val tier: WindowWidthTier,
    val widthDp: Int,
    val heightDp: Int,
    val isLandscape: Boolean,
    val showSplitView: Boolean,
    val sidebarWidthDp: Int,
    val chatMaxWidthDp: Int,
    val useDockedFilesPanel: Boolean,
    val useTwoPaneSettings: Boolean,
    val centerNarrowForms: Boolean,
)

internal fun computeAdaptiveLayout(widthDp: Int, heightDp: Int): AdaptiveLayoutMetrics {
    val isLandscape = widthDp > heightDp
    return when {
        widthDp < 600 -> AdaptiveLayoutMetrics(
            tier = WindowWidthTier.COMPACT,
            widthDp = widthDp,
            heightDp = heightDp,
            isLandscape = isLandscape,
            showSplitView = false,
            sidebarWidthDp = 0,
            chatMaxWidthDp = widthDp.coerceAtLeast(360),
            useDockedFilesPanel = false,
            useTwoPaneSettings = false,
            centerNarrowForms = false,
        )
        widthDp < 840 -> AdaptiveLayoutMetrics(
            tier = WindowWidthTier.MEDIUM,
            widthDp = widthDp,
            heightDp = heightDp,
            isLandscape = isLandscape,
            showSplitView = widthDp >= 680,
            sidebarWidthDp = 288,
            chatMaxWidthDp = 760,
            useDockedFilesPanel = false,
            useTwoPaneSettings = false,
            centerNarrowForms = true,
        )
        widthDp < 1100 -> AdaptiveLayoutMetrics(
            tier = WindowWidthTier.EXPANDED,
            widthDp = widthDp,
            heightDp = heightDp,
            isLandscape = isLandscape,
            showSplitView = true,
            sidebarWidthDp = 340,
            chatMaxWidthDp = 860,
            useDockedFilesPanel = false,
            useTwoPaneSettings = true,
            centerNarrowForms = true,
        )
        else -> AdaptiveLayoutMetrics(
            tier = WindowWidthTier.WIDE_DESKTOP,
            widthDp = widthDp,
            heightDp = heightDp,
            isLandscape = isLandscape,
            showSplitView = true,
            sidebarWidthDp = 360,
            chatMaxWidthDp = 920,
            useDockedFilesPanel = true,
            useTwoPaneSettings = true,
            centerNarrowForms = true,
        )
    }
}

@Composable
internal fun rememberAdaptiveLayout(): AdaptiveLayoutMetrics {
    val cfg = LocalConfiguration.current
    return computeAdaptiveLayout(cfg.screenWidthDp, cfg.screenHeightDp)
}
