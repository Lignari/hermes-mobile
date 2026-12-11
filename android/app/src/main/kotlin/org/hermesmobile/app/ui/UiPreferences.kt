package org.hermesmobile.app.ui

import android.content.Context
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.luminance
import kotlin.math.abs
import kotlin.math.max
import kotlin.math.min

/** 2-state application theme selector (the former "System" option was identical to Dark and was removed). */
enum class AppThemeMode(val wire: String, val labelPl: String) {
    DARK("dark", "Ciemny"),
    LIGHT("light", "Jasny");

    companion object {
        /** Legacy stored values (including "system") migrate to [DARK]. */
        fun fromWire(value: String?): AppThemeMode =
            if (value == LIGHT.wire) LIGHT else DARK
    }
}

/** Background prefetch policy per network type (FR-054). */
enum class BackgroundSyncPolicy(val wire: String) {
    OFF("off"),
    PINNED("pinned"),
    PINNED_PLUS_5("pinned_plus_5");

    companion object {
        fun fromWire(value: String?, default: BackgroundSyncPolicy): BackgroundSyncPolicy =
            entries.firstOrNull { it.wire == value } ?: default
    }
}

data class ActiveAccentPalette(
    val base: Color,
    val baseAlpha: Float,
    val bloom: Color,
    val core: Color,
    val tip: Color,
    val cardBg: Color,
    val edge: Color,
    val halo: Color,
    val ring: Color,
)

/** 7 Cyberpunk Tube Glow presets (FR-050, UI_DESIGN_SYSTEM §3.1, v6). */
enum class ActiveChatAccent(
    val id: String,
    val labelPl: String,
    val swatch: Color,
    val swatchRing: Color,
    val darkPalette: ActiveAccentPalette,
    val lightPalette: ActiveAccentPalette,
) {
    NEON_BLUE(
        id = "neon_blue",
        labelPl = "Deep Cyber Blue",
        swatch = Color(0xFF0052CC),
        swatchRing = Color(0xFF1F8BFF),
        darkPalette = ActiveAccentPalette(
            base = Color(0xFF003380), baseAlpha = 0.72f, bloom = Color(0xFF0062E6),
            core = Color(0xFF1F8BFF), tip = Color(0xFF7AC0FF), cardBg = Color(0xFF131419),
            edge = Color.Transparent, halo = Color(0x3B0062E6), ring = Color(0x701F8BFF),
        ),
        lightPalette = ActiveAccentPalette(
            base = Color(0xFF002B75), baseAlpha = 0.52f, bloom = Color(0xFF004CC7),
            core = Color(0xFF005CE6), tip = Color(0xFF002B75), cardBg = Color(0xFFF8FAFC),
            edge = Color.Transparent, halo = Color(0x1F004CC7), ring = Color(0x5C002B75),
        ),
    ),
    CRYSTAL_WHITE(
        id = "crystal_white",
        labelPl = "Kryształowa biel",
        swatch = Color(0xFFF8FAFC),
        swatchRing = Color(0xFFCBD5E1),
        darkPalette = ActiveAccentPalette(
            base = Color(0xFFFFFFFF), baseAlpha = 0.34f, bloom = Color(0xFFD6ECFF),
            core = Color(0xFFFFFFFF), tip = Color(0xFFFFFFFF), cardBg = Color(0xFF16181D),
            edge = Color.Transparent, halo = Color(0x2EE2F1FF), ring = Color(0x73FFFFFF),
        ),
        lightPalette = ActiveAccentPalette(
            base = Color(0xFF94A3B8), baseAlpha = 0.58f, bloom = Color(0xFFCBD5E1),
            core = Color(0xFFE2E8F0), tip = Color(0xFF475569), cardBg = Color(0xFFF1F5F9),
            edge = Color(0xFF475569), halo = Color(0x2E94A3B8), ring = Color(0x61475569),
        ),
    ),
    OBSIDIAN_BLACK(
        id = "obsidian_black",
        labelPl = "Futurystyczna czerń",
        swatch = Color(0xFF111318),
        swatchRing = Color(0xFF64748B),
        darkPalette = ActiveAccentPalette(
            base = Color(0xFF2B303A), baseAlpha = 0.92f, bloom = Color(0xFF475569),
            core = Color(0xFFCBD5E1), tip = Color(0xFFF8FAFC), cardBg = Color(0xFF090A0D),
            edge = Color(0xFF1F242D), halo = Color(0x2694A3B8), ring = Color(0x5C94A3B8),
        ),
        lightPalette = ActiveAccentPalette(
            base = Color(0xFF0D0F12), baseAlpha = 0.42f, bloom = Color(0xFF1E293B),
            core = Color(0xFF090B0E), tip = Color(0xFF000000), cardBg = Color(0xFFF8FAFC),
            edge = Color.Transparent, halo = Color(0x1A0F172A), ring = Color(0x660D0F12),
        ),
    ),
    NEON_GREEN(
        id = "neon_green",
        labelPl = "Deep Emerald Matrix",
        swatch = Color(0xFF008040),
        swatchRing = Color(0xFF00C464),
        darkPalette = ActiveAccentPalette(
            base = Color(0xFF02422E), baseAlpha = 0.76f, bloom = Color(0xFF008A47),
            core = Color(0xFF00C464), tip = Color(0xFF6BFFB3), cardBg = Color(0xFF131419),
            edge = Color.Transparent, halo = Color(0x33008A47), ring = Color(0x666BFFB3),
        ),
        lightPalette = ActiveAccentPalette(
            base = Color(0xFF024530), baseAlpha = 0.54f, bloom = Color(0xFF036648),
            core = Color(0xFF047D55), tip = Color(0xFF023827), cardBg = Color(0xFFF8FAFC),
            edge = Color.Transparent, halo = Color(0x1C026648), ring = Color(0x5C023827),
        ),
    ),
    NEON_YELLOW(
        id = "neon_yellow",
        labelPl = "Cyber Gold",
        swatch = Color(0xFFFFB800),
        swatchRing = Color(0xFFFFE566),
        darkPalette = ActiveAccentPalette(
            base = Color(0xFFB87300), baseAlpha = 0.65f, bloom = Color(0xFFFFB800),
            core = Color(0xFFFFE566), tip = Color(0xFFFFF9D6), cardBg = Color(0xFF131419),
            edge = Color.Transparent, halo = Color(0x33FFB800), ring = Color(0x6BFFE566),
        ),
        lightPalette = ActiveAccentPalette(
            base = Color(0xFFB45309), baseAlpha = 0.48f, bloom = Color(0xFFE08E00),
            core = Color(0xFFF59E0B), tip = Color(0xFF92400E), cardBg = Color(0xFFF8FAFC),
            edge = Color.Transparent, halo = Color(0x1CB45309), ring = Color(0x61B45309),
        ),
    ),
    NEON_RED(
        id = "neon_red",
        labelPl = "Crimson Laser",
        swatch = Color(0xFFFF173D),
        swatchRing = Color(0xFFFF6B81),
        darkPalette = ActiveAccentPalette(
            base = Color(0xFF99001C), baseAlpha = 0.72f, bloom = Color(0xFFFF173D),
            core = Color(0xFFFF6B81), tip = Color(0xFFFFE0E6), cardBg = Color(0xFF131419),
            edge = Color.Transparent, halo = Color(0x38FF173D), ring = Color(0x6BFF6B81),
        ),
        lightPalette = ActiveAccentPalette(
            base = Color(0xFFB91C1C), baseAlpha = 0.48f, bloom = Color(0xFFE11D48),
            core = Color(0xFFF43F5E), tip = Color(0xFF991B1B), cardBg = Color(0xFFF8FAFC),
            edge = Color.Transparent, halo = Color(0x1CB91C1C), ring = Color(0x61B91C1C),
        ),
    ),
    NEON_VIOLET(
        id = "neon_violet",
        labelPl = "Ultraviolet",
        swatch = Color(0xFF9D3BFF),
        swatchRing = Color(0xFFD59BFF),
        darkPalette = ActiveAccentPalette(
            base = Color(0xFF5B18C9), baseAlpha = 0.68f, bloom = Color(0xFF9D3BFF),
            core = Color(0xFFD59BFF), tip = Color(0xFFF4E5FF), cardBg = Color(0xFF131419),
            edge = Color.Transparent, halo = Color(0x389D3BFF), ring = Color(0x6BD59BFF),
        ),
        lightPalette = ActiveAccentPalette(
            base = Color(0xFF5B21B6), baseAlpha = 0.48f, bloom = Color(0xFF7C3AED),
            core = Color(0xFFA78BFA), tip = Color(0xFF4C1D95), cardBg = Color(0xFFF8FAFC),
            edge = Color.Transparent, halo = Color(0x1C5B21B6), ring = Color(0x615B21B6),
        ),
    );

    fun palette(light: Boolean): ActiveAccentPalette = if (light) lightPalette else darkPalette

    companion object {
        fun fromId(value: String?): ActiveChatAccent =
            entries.firstOrNull { it.id == value } ?: NEON_BLUE
    }
}

/** User-defined neon colour: hue 0..359 and neon depth (HSL lightness) 35%..62% (UI_DESIGN_SYSTEM §3.3). */
data class CustomAccentColor(val hue: Float, val lightness: Float) {
    val safeHue: Float get() = hue.coerceIn(0f, 359f)
    val safeLightness: Float get() = lightness.coerceIn(MIN_DEPTH, MAX_DEPTH)

    /** Deterministic HSL-derived palette with contrast clamping for #121212 (dark) and #FFFFFF (light). */
    fun toPalette(light: Boolean): ActiveAccentPalette {
        val h = safeHue
        val l = safeLightness
        return if (light) {
            val lc = min(l, 0.46f)
            ActiveAccentPalette(
                base = hsl(h, 0.85f, min(l, 0.38f) * 0.9f), baseAlpha = 0.5f,
                bloom = hsl(h, 0.9f, lc), core = hsl(h, 0.9f, min(l, 0.5f)),
                tip = hsl(h, 0.9f, min(l, 0.34f) * 0.8f), cardBg = Color(0xFFF8FAFC),
                edge = Color.Transparent, halo = hsl(h, 0.9f, lc).copy(alpha = 0.11f),
                ring = hsl(h, 0.9f, min(l, 0.34f) * 0.8f).copy(alpha = 0.38f),
            )
        } else {
            ActiveAccentPalette(
                base = hsl(h, 0.85f, l * 0.55f), baseAlpha = 0.68f,
                bloom = hsl(h, 0.95f, l), core = hsl(h, 0.95f, min(l + 0.14f, 0.72f)),
                tip = hsl(h, 0.9f, min(l + 0.32f, 0.88f)), cardBg = Color(0xFF131419),
                edge = Color.Transparent, halo = hsl(h, 0.95f, l).copy(alpha = 0.22f),
                ring = hsl(h, 0.95f, min(l + 0.14f, 0.72f)).copy(alpha = 0.42f),
            )
        }
    }

    companion object {
        const val MIN_DEPTH = 0.35f
        const val MAX_DEPTH = 0.62f

        fun hsl(hue: Float, saturation: Float, lightness: Float): Color {
            val h = ((hue % 360f) + 360f) % 360f
            val s = saturation.coerceIn(0f, 1f)
            val l = lightness.coerceIn(0f, 1f)
            val c = (1f - abs(2f * l - 1f)) * s
            val x = c * (1f - abs((h / 60f) % 2f - 1f))
            val m = l - c / 2f
            val (r1, g1, b1) = when {
                h < 60f -> Triple(c, x, 0f)
                h < 120f -> Triple(x, c, 0f)
                h < 180f -> Triple(0f, c, x)
                h < 240f -> Triple(0f, x, c)
                h < 300f -> Triple(x, 0f, c)
                else -> Triple(c, 0f, x)
            }
            return Color((r1 + m).coerceIn(0f, 1f), (g1 + m).coerceIn(0f, 1f), (b1 + m).coerceIn(0f, 1f), 1f)
        }
    }
}

/** WCAG relative contrast between two opaque colours. */
fun contrastRatio(a: Color, b: Color): Float {
    val la = a.luminance()
    val lb = b.luminance()
    return (max(la, lb) + 0.05f) / (min(la, lb) + 0.05f)
}

private fun lerpColor(from: Color, to: Color, t: Float) = Color(
    from.red + (to.red - from.red) * t,
    from.green + (to.green - from.green) * t,
    from.blue + (to.blue - from.blue) * t,
    1f,
)

/** Moves [color] toward white (dark background) or black (light background) until it reads on [background]. */
fun ensureReadableOn(color: Color, background: Color, minRatio: Float = 4.5f): Color {
    var current = color
    val target = if (background.luminance() < 0.5f) Color.White else Color.Black
    var steps = 0
    while (contrastRatio(current, background) < minRatio && steps < 40) {
        current = lerpColor(current, target, 0.06f)
        steps++
    }
    return current
}

/** Unified user-accent line for approval / clarify cards, NEEDS_INPUT badge and the working banner (§3.4). */
data class DecisionAccentTokens(
    val border: Color,
    val badgeBg: Color,
    val badgeText: Color,
    val ctaBg: Color,
    val ctaText: Color,
    val bannerAccent: Color,
) {
    companion object {
        val TextOnLight = Color(0xFF0F172A)

        fun from(selection: AccentSelection, light: Boolean): DecisionAccentTokens {
            val surface = if (light) Color.White else Color(0xFF121212)
            val preset = (selection as? AccentSelection.Preset)?.accent
            val palette = selection.palette(light)
            val accent: Color
            val badgeText: Color
            when {
                preset == ActiveChatAccent.CRYSTAL_WHITE && light -> {
                    accent = Color(0xFF334155); badgeText = Color(0xFF1E293B)
                }
                preset == ActiveChatAccent.OBSIDIAN_BLACK && !light -> {
                    accent = Color(0xFFE2E8F0); badgeText = Color(0xFFF1F5F9)
                }
                else -> {
                    accent = if (light) palette.bloom else palette.core
                    badgeText = ensureReadableOn(if (light) palette.tip else palette.core, surface)
                }
            }
            var ctaBg = accent
            var ctaText = if (contrastRatio(ctaBg, Color.White) >= contrastRatio(ctaBg, TextOnLight)) Color.White else TextOnLight
            var guard = 0
            while (contrastRatio(ctaBg, ctaText) < 4.5f && guard < 40) {
                ctaBg = lerpColor(ctaBg, if (ctaText == Color.White) Color.Black else Color.White, 0.06f)
                ctaText = if (contrastRatio(ctaBg, Color.White) >= contrastRatio(ctaBg, TextOnLight)) Color.White else TextOnLight
                guard++
            }
            return DecisionAccentTokens(
                border = accent,
                badgeBg = accent.copy(alpha = 0.18f),
                badgeText = badgeText,
                ctaBg = ctaBg,
                ctaText = ctaText,
                bannerAccent = accent,
            )
        }
    }
}

/** Preset or one of 3 user-defined accent slots. */
sealed class AccentSelection {
    abstract val id: String
    abstract fun palette(light: Boolean): ActiveAccentPalette
    fun decisionTokens(light: Boolean): DecisionAccentTokens = DecisionAccentTokens.from(this, light)

    data class Preset(val accent: ActiveChatAccent) : AccentSelection() {
        override val id: String get() = accent.id
        override fun palette(light: Boolean): ActiveAccentPalette = accent.palette(light)
    }

    data class Custom(val slot: Int, val color: CustomAccentColor) : AccentSelection() {
        override val id: String get() = "custom_$slot"
        override fun palette(light: Boolean): ActiveAccentPalette = color.toPalette(light)
    }
}

/** 4 active-chat border animations (FR-050). */
enum class ActiveChatAnimation(val id: String, val labelPl: String, val subtitlePl: String) {
    COMET("comet", "Kometa", "Zanikający ogon 2,4 s"),
    DUAL_ORBIT("dual_orbit", "Podwójny Impuls", "Dwa łuki 180° · 2,6 s"),
    BREATHING("breathing", "Oddech Neonowy", "Spokojny puls 3,0 s"),
    EDGE_SWEEP("edge_sweep", "Skaner", "Laserowa fala L→P");

    companion object {
        fun fromId(value: String?): ActiveChatAnimation =
            entries.firstOrNull { it.id == value } ?: COMET
    }
}

/** Non-sensitive local UI settings, independent of credentials and PC state (FR-049..FR-054). */
class UiPreferences(context: Context) {
    private val appContext = context.applicationContext
    private val preferences = appContext.getSharedPreferences("ui_preferences", Context.MODE_PRIVATE)

    var themeMode: AppThemeMode
        get() = AppThemeMode.fromWire(preferences.getString("theme_mode", null))
        set(value) { preferences.edit().putString("theme_mode", value.wire).apply() }

    /** Preset accent (kept for existing callers); selecting a preset also becomes the active selection. */
    var activeChatAccent: ActiveChatAccent
        get() = ActiveChatAccent.fromId(preferences.getString("active_chat_accent", null))
        set(value) {
            preferences.edit().putString("active_chat_accent", value.id).apply()
        }

    var activeChatAnimation: ActiveChatAnimation
        get() = ActiveChatAnimation.fromId(preferences.getString("active_chat_animation", null))
        set(value) { preferences.edit().putString("active_chat_animation", value.id).apply() }

    var appLanguage: AppLanguage
        get() = systemAppLanguage(appContext) ?: AppLanguage.fromTag(preferences.getString("app_language", null))
        set(value) { preferences.edit().putString("app_language", value.tag).apply() }

    /** `neon_blue`..`neon_violet` or `custom_0`..`custom_2`. */
    var selectedAccentId: String
        get() = preferences.getString("active_chat_accent", null) ?: ActiveChatAccent.NEON_BLUE.id
        set(value) { preferences.edit().putString("active_chat_accent", value).apply() }

    fun customAccent(slot: Int): CustomAccentColor? {
        if (slot !in 0..2) return null
        val raw = preferences.getString("custom_accent_$slot", null) ?: return null
        val parts = raw.split(':')
        if (parts.size != 2) return null
        val hue = parts[0].toFloatOrNull() ?: return null
        val depth = parts[1].toFloatOrNull() ?: return null
        return CustomAccentColor(hue, depth)
    }

    fun setCustomAccent(slot: Int, color: CustomAccentColor?) {
        if (slot !in 0..2) return
        val editor = preferences.edit()
        if (color == null) editor.remove("custom_accent_$slot")
        else editor.putString("custom_accent_$slot", "${color.safeHue}:${color.safeLightness}")
        editor.apply()
    }

    fun resolveAccentSelection(): AccentSelection {
        val id = selectedAccentId
        if (id.startsWith("custom_")) {
            val slot = id.removePrefix("custom_").toIntOrNull()
            val color = slot?.let { customAccent(it) }
            if (slot != null && color != null) return AccentSelection.Custom(slot, color)
        }
        return AccentSelection.Preset(ActiveChatAccent.fromId(id))
    }

    var backgroundSyncEnabled: Boolean
        get() = preferences.getBoolean("background_sync_enabled", true)
        set(value) { preferences.edit().putBoolean("background_sync_enabled", value).apply() }

    var wifiSyncPolicy: BackgroundSyncPolicy
        get() = BackgroundSyncPolicy.fromWire(preferences.getString("wifi_sync_policy", null), BackgroundSyncPolicy.PINNED_PLUS_5)
        set(value) { preferences.edit().putString("wifi_sync_policy", value.wire).apply() }

    var cellularSyncPolicy: BackgroundSyncPolicy
        get() = BackgroundSyncPolicy.fromWire(preferences.getString("cellular_sync_policy", null), BackgroundSyncPolicy.PINNED)
        set(value) { preferences.edit().putString("cellular_sync_policy", value.wire).apply() }

    /** Keeps the silent background stream that delivers lockscreen notifications over Tailscale. */
    var backgroundNotificationsEnabled: Boolean
        get() = preferences.getBoolean("background_notifications_enabled", true)
        set(value) { preferences.edit().putBoolean("background_notifications_enabled", value).apply() }

    /** Enables WindowManager.LayoutParams.FLAG_SECURE (blocks screenshots & Recents preview). Default: true. */
    var screenPrivacyEnabled: Boolean
        get() = preferences.getBoolean("screen_privacy_enabled", true)
        set(value) { preferences.edit().putBoolean("screen_privacy_enabled", value).apply() }

    private fun scopeHash(scopeKey: String): String {
        val clean = scopeKey.trim()
        if (clean.isEmpty()) return ""
        val digest = java.security.MessageDigest.getInstance("SHA-256").digest(clean.toByteArray(Charsets.UTF_8))
        return digest.take(8).joinToString("") { "%02x".format(it) }
    }

    private fun pinnedKeyFor(scopeKey: String): String =
        scopeHash(scopeKey).let { h -> if (h.isEmpty()) "pinned_models" else "pinned_models_$h" }

    private fun hiddenKeyFor(scopeKey: String): String =
        scopeHash(scopeKey).let { h -> if (h.isEmpty()) "hidden_desktop_models" else "hidden_desktop_models_$h" }

    private fun validModelPair(provider: String, model: String): String? {
        val p = provider.trim()
        val m = model.trim()
        if (p.isEmpty() || m.isEmpty() || p.length > 80 || m.length > 200) return null
        if (p.contains("::") || m.contains("::") || p.contains('\n') || p.contains('\r') || m.contains('\n') || m.contains('\r')) {
            return null
        }
        return "$p::$m"
    }

    private fun parseModelKeys(raw: String?): List<String> = raw
        ?.split('\n')
        ?.mapNotNull { line ->
            val idx = line.indexOf("::")
            if (idx <= 0) null else validModelPair(line.substring(0, idx), line.substring(idx + 2))
        }
        ?.distinct()
        ?.take(64)
        .orEmpty()

    /** User-pinned quick-pick models stored as `"provider::model"` keys (newest/first preserved, max 64). */
    var pinnedModels: List<String>
        get() = pinnedModelsFor("")
        set(value) {
            val cleaned = value.mapNotNull { line ->
                val idx = line.indexOf("::")
                if (idx <= 0) null else validModelPair(line.substring(0, idx), line.substring(idx + 2))
            }.distinct().take(64)
            preferences.edit().putString("pinned_models", cleaned.joinToString("\n")).apply()
        }

    /** Desktop-inherited visible models explicitly hidden on this phone (`"provider::model"`, max 64). */
    var hiddenDesktopModels: Set<String>
        get() = hiddenDesktopModelsFor("")
        set(value) {
            val cleaned = value.mapNotNull { line ->
                val idx = line.indexOf("::")
                if (idx <= 0) null else validModelPair(line.substring(0, idx), line.substring(idx + 2))
            }.distinct().take(64)
            preferences.edit().putString("hidden_desktop_models", cleaned.joinToString("\n")).apply()
        }

    fun pinnedModelsFor(scopeKey: String): List<String> =
        parseModelKeys(preferences.getString(pinnedKeyFor(scopeKey), null))

    fun hiddenDesktopModelsFor(scopeKey: String): Set<String> =
        parseModelKeys(preferences.getString(hiddenKeyFor(scopeKey), null)).toSet()

    fun clearAllModelPrefs() {
        val editor = preferences.edit()
        for (k in preferences.all.keys) {
            if (k == "pinned_models" || k.startsWith("pinned_models_") ||
                k == "hidden_desktop_models" || k.startsWith("hidden_desktop_models_")
            ) {
                editor.remove(k)
            }
        }
        editor.apply()
    }

    /** Clears Sealed profile classifications ONLY on confirmed unpair/logout (never during cold-start loading). */
    fun clearAllPrivateProfiles() {
        val editor = preferences.edit()
        for (k in preferences.all.keys) {
            if (k == "private_profiles" || k.startsWith("private_profiles_")) {
                editor.remove(k)
            }
        }
        editor.apply()
    }

    private fun privateProfilesKeyFor(scopeKey: String): String =
        scopeHash(scopeKey).let { h -> if (h.isEmpty()) "private_profiles" else "private_profiles_$h" }

    /** Profile refs marked as 100% Private (zero disk persistence, no clipboard copy) for a paired PC binding. */
    fun privateProfilesFor(scopeKey: String): Set<String> {
        val raw = preferences.getString(privateProfilesKeyFor(scopeKey), null) ?: return emptySet()
        return raw.split('\n')
            .map { it.trim() }
            .filter { it.isNotEmpty() && it.length <= 128 && !it.contains('\r') }
            .take(64)
            .toSet()
    }

    fun togglePrivateProfile(scopeKey: String, profileRef: String, enabled: Boolean): Set<String> {
        val clean = profileRef.trim()
        if (clean.isEmpty() || clean.length > 128 || clean.contains('\n') || clean.contains('\r')) {
            return privateProfilesFor(scopeKey)
        }
        val current = privateProfilesFor(scopeKey)
        val next = if (enabled) (current + clean).take(64).toSet() else current - clean
        preferences.edit().putString(privateProfilesKeyFor(scopeKey), next.joinToString("\n")).apply()
        return next
    }

    /** Union of all Sealed profile refs stored on this device (client-side defense-in-depth for background notifications). */
    fun allPrivateProfiles(): Set<String> {
        val out = LinkedHashSet<String>()
        for ((k, v) in preferences.all) {
            if ((k == "private_profiles" || k.startsWith("private_profiles_")) && v is String) {
                v.split('\n')
                    .map { it.trim() }
                    .filter { it.isNotEmpty() && it.length <= 128 && !it.contains('\r') }
                    .forEach { if (out.size < 128) out += it }
            }
        }
        return out
    }

    fun togglePinnedModel(provider: String, model: String, scopeKey: String = ""): List<String> {
        val key = validModelPair(provider, model) ?: return pinnedModelsFor(scopeKey)
        val current = pinnedModelsFor(scopeKey)
        val next = if (key in current) current.filterNot { it == key } else (listOf(key) + current).distinct().take(64)
        preferences.edit().putString(pinnedKeyFor(scopeKey), next.joinToString("\n")).apply()
        return next
    }

    fun addSelectedModel(
        provider: String,
        model: String,
        desktopVisible: Set<String> = emptySet(),
        scopeKey: String = "",
    ): Pair<List<String>, Set<String>> {
        val key = validModelPair(provider, model) ?: return pinnedModelsFor(scopeKey) to hiddenDesktopModelsFor(scopeKey)
        val nextHidden = hiddenDesktopModelsFor(scopeKey) - key
        val currentPinned = pinnedModelsFor(scopeKey)
        val nextPinned = if (key in desktopVisible) {
            currentPinned.filterNot { it == key }
        } else {
            (listOf(key) + currentPinned).distinct().take(64)
        }
        preferences.edit()
            .putString(pinnedKeyFor(scopeKey), nextPinned.joinToString("\n"))
            .putString(hiddenKeyFor(scopeKey), nextHidden.joinToString("\n"))
            .apply()
        return nextPinned to nextHidden
    }

    fun removeSelectedModel(
        provider: String,
        model: String,
        desktopVisible: Set<String> = emptySet(),
        scopeKey: String = "",
    ): Pair<List<String>, Set<String>> {
        val key = validModelPair(provider, model) ?: return pinnedModelsFor(scopeKey) to hiddenDesktopModelsFor(scopeKey)
        val nextPinned = pinnedModelsFor(scopeKey).filterNot { it == key }
        val currentHidden = hiddenDesktopModelsFor(scopeKey)
        val nextHidden = if (key in desktopVisible) {
            (listOf(key) + currentHidden.toList()).distinct().take(64).toSet()
        } else {
            currentHidden - key
        }
        preferences.edit()
            .putString(pinnedKeyFor(scopeKey), nextPinned.joinToString("\n"))
            .putString(hiddenKeyFor(scopeKey), nextHidden.joinToString("\n"))
            .apply()
        return nextPinned to nextHidden
    }

    var dismissedUpdateVersionCode: Long
        get() = preferences.getLong("dismissed_update_version_code", 0L)
        set(value) {
            preferences.edit().putLong("dismissed_update_version_code", value.coerceAtLeast(0L)).apply()
        }

    var cacheQuarantined: Boolean
        get() = preferences.getBoolean("cache_quarantined", false)
        set(value) {
            setCacheQuarantinedDurable(value)
        }

    fun setCacheQuarantinedDurable(value: Boolean): Boolean =
        preferences.edit().putBoolean("cache_quarantined", value).commit()
}
