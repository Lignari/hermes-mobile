package org.hermesmobile.app.ui.components

import android.provider.Settings
import androidx.compose.animation.core.Animatable
import androidx.compose.animation.core.FastOutSlowInEasing
import androidx.compose.animation.core.LinearEasing
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.tween
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.widthIn
import androidx.compose.material3.Button
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlin.math.PI
import kotlin.math.cos
import kotlin.math.pow
import kotlinx.coroutines.delay
import org.hermesmobile.app.R
import org.hermesmobile.app.ui.AccentSelection
import org.hermesmobile.app.ui.ActiveAccentPalette
import org.hermesmobile.app.ui.ActiveChatAccent
import org.hermesmobile.app.ui.tr

/** Adaptive launch window (UI_DESIGN_SYSTEM §2): >= 1200 ms, waits for pinned prefetch, never beyond 1800 ms. */
internal object SplashTiming {
    const val MIN_DISPLAY_MS = 1_200L
    const val PREFETCH_WAIT_CAP_MS = 1_800L
    const val FADE_OUT_MS = 250

    fun canFinish(
        elapsedMs: Long,
        pinnedPrefetchDone: Boolean,
        minMs: Long = MIN_DISPLAY_MS,
        capMs: Long = PREFETCH_WAIT_CAP_MS,
    ): Boolean = elapsedMs >= minMs && (pinnedPrefetchDone || elapsedMs >= capMs)

    /** R15-54: Start fade-out early enough so total splash duration (including FADE_OUT_MS) stays <= capMs. */
    fun fadeStartCapMs(capMs: Long = PREFETCH_WAIT_CAP_MS, reducedMotion: Boolean = false): Long =
        if (reducedMotion) capMs else (capMs - FADE_OUT_MS).coerceAtLeast(MIN_DISPLAY_MS)
}

/** Preset overload kept for existing call sites. */
@Composable
internal fun HermesLaunchOverlay(
    light: Boolean,
    accent: ActiveChatAccent,
    versionLabel: String,
    hydrated: Boolean,
    skipImmediately: Boolean = false,
    pinnedPrefetchDone: Boolean = true,
    minDisplayMs: Long = SplashTiming.MIN_DISPLAY_MS,
    prefetchWaitCapMs: Long = SplashTiming.PREFETCH_WAIT_CAP_MS,
    onFinished: () -> Unit,
) = HermesLaunchOverlay(
    light = light,
    palette = AccentSelection.Preset(accent).palette(light),
    versionLabel = versionLabel,
    hydrated = hydrated,
    skipImmediately = skipImmediately,
    pinnedPrefetchDone = pinnedPrefetchDone,
    minDisplayMs = minDisplayMs,
    prefetchWaitCapMs = prefetchWaitCapMs,
    onFinished = onFinished,
)

/**
 * Splash v6 ("Impuls fali"): the cut-out silhouette sits on the top layer (z-30, 100% opaque, no card, ring or
 * shadow); a full-screen canvas behind it (z-0) draws a pulsing halo and two smooth concentric energy waves in the
 * user's accent. Static halo under Reduced Motion; skipped (0 ms) on push deep-link / Share-in.
 */
@Composable
internal fun HermesLaunchOverlay(
    light: Boolean,
    palette: ActiveAccentPalette,
    versionLabel: String,
    hydrated: Boolean,
    skipImmediately: Boolean = false,
    pinnedPrefetchDone: Boolean = true,
    minDisplayMs: Long = SplashTiming.MIN_DISPLAY_MS,
    prefetchWaitCapMs: Long = SplashTiming.PREFETCH_WAIT_CAP_MS,
    onFinished: () -> Unit,
) {
    val context = LocalContext.current
    val reducedMotion = remember(context) {
        runCatching {
            Settings.Global.getFloat(context.contentResolver, Settings.Global.ANIMATOR_DURATION_SCALE, 1f) <= 0f
        }.getOrDefault(false)
    }
    val enterAlpha = remember { Animatable(if (reducedMotion || skipImmediately) 1f else 0f) }
    val exitAlpha = remember { Animatable(1f) }
    val startedAtMonoMs = remember { System.nanoTime() / 1_000_000L }
    val isHydrated by rememberUpdatedState(hydrated)
    val prefetchDone by rememberUpdatedState(pinnedPrefetchDone)

    LaunchedEffect(skipImmediately) {
        if (skipImmediately) {
            onFinished()
            return@LaunchedEffect
        }
        if (!reducedMotion && enterAlpha.value < 1f) {
            enterAlpha.animateTo(1f, tween(300, easing = FastOutSlowInEasing))
        }
        val effectiveCapMs = SplashTiming.fadeStartCapMs(prefetchWaitCapMs, reducedMotion)
        while (true) {
            val elapsed = (System.nanoTime() / 1_000_000L) - startedAtMonoMs
            val readyToFinish = isHydrated && SplashTiming.canFinish(elapsed, prefetchDone, minDisplayMs, effectiveCapMs)
            if (readyToFinish || elapsed >= effectiveCapMs) break
            delay(20L)
        }
        if (!reducedMotion) {
            val elapsed = (System.nanoTime() / 1_000_000L) - startedAtMonoMs
            val fadeMs = (prefetchWaitCapMs - elapsed).coerceIn(0L, SplashTiming.FADE_OUT_MS.toLong()).toInt()
            if (fadeMs > 0) {
                exitAlpha.animateTo(0f, tween(fadeMs, easing = FastOutSlowInEasing))
            }
        }
        onFinished()
    }

    val bgColor = if (light) Color(0xFFFAFAFA) else Color(0xFF0E0F12)
    val titleColor = if (light) Color(0xFF141414) else Color(0xFFF5F5F5)
    val mutedColor = if (light) Color(0xFF686868) else Color(0xFFAAAAAA)

    Box(
        modifier = Modifier
            .fillMaxSize()
            .background(bgColor)
            .graphicsLayer { alpha = exitAlpha.value }
            .statusBarsPadding()
            .navigationBarsPadding()
            .testTag("HermesLaunchOverlay"),
        contentAlignment = Alignment.Center,
    ) {
        // z-0: halo + two energy waves strictly behind the silhouette.
        ImpulseWaveCanvas(palette = palette, reducedMotion = reducedMotion, modifier = Modifier.fillMaxSize().testTag("LaunchOverlayWaves"))
        Column(
            modifier = Modifier.padding(horizontal = 32.dp).alpha(enterAlpha.value),
            horizontalAlignment = Alignment.CenterHorizontally,
            verticalArrangement = Arrangement.Center,
        ) {
            // z-30: cut-out silhouette, 100% opaque, no card / frame / ring / shadow.
            Image(
                painter = painterResource(if (light) R.drawable.ic_hermes_splash_light else R.drawable.ic_hermes_splash_dark),
                contentDescription = "Hermes Mobile",
                modifier = Modifier.size(176.dp).testTag("LaunchOverlayCutout"),
                contentScale = ContentScale.Fit,
                alpha = 1f,
            )
            Spacer(Modifier.height(24.dp))
            Text(
                text = "Hermes Mobile",
                color = titleColor,
                style = MaterialTheme.typography.headlineSmall.copy(
                    fontSize = 24.sp,
                    fontWeight = FontWeight.SemiBold,
                    letterSpacing = (-0.4).sp,
                ),
                modifier = Modifier.testTag("LaunchOverlayTitle"),
            )
            Spacer(Modifier.height(6.dp))
            Text(
                text = tr(R.string.splash_slogan),
                color = mutedColor,
                style = MaterialTheme.typography.bodyMedium.copy(fontSize = 14.sp),
                modifier = Modifier.testTag("LaunchOverlaySlogan"),
            )
        }
        Text(
            text = versionLabel,
            color = mutedColor.copy(alpha = 0.8f),
            style = MaterialTheme.typography.labelMedium.copy(fontSize = 12.sp),
            modifier = Modifier
                .align(Alignment.BottomCenter)
                .padding(bottom = 28.dp)
                .testTag("LaunchOverlayVersion"),
        )
    }
}

/**
 * Hardware Vault lock screen matching HermesLaunchOverlay visually,
 * replacing the bottom version label with the Unlock button.
 */
@Composable
internal fun HermesLockScreen(
    light: Boolean,
    palette: ActiveAccentPalette,
    onUnlock: () -> Unit,
) {
    val context = LocalContext.current
    val reducedMotion = remember(context) {
        runCatching {
            Settings.Global.getFloat(context.contentResolver, Settings.Global.ANIMATOR_DURATION_SCALE, 1f) <= 0f
        }.getOrDefault(false)
    }
    val bgColor = if (light) Color(0xFFFAFAFA) else Color(0xFF0E0F12)
    val titleColor = if (light) Color(0xFF141414) else Color(0xFFF5F5F5)
    val mutedColor = if (light) Color(0xFF686868) else Color(0xFFAAAAAA)

    Box(
        modifier = Modifier
            .fillMaxSize()
            .background(bgColor)
            .statusBarsPadding()
            .navigationBarsPadding()
            .testTag("HermesLockScreen"),
        contentAlignment = Alignment.Center,
    ) {
        ImpulseWaveCanvas(palette = palette, reducedMotion = reducedMotion, modifier = Modifier.fillMaxSize())
        Column(
            modifier = Modifier.padding(horizontal = 32.dp),
            horizontalAlignment = Alignment.CenterHorizontally,
            verticalArrangement = Arrangement.Center,
        ) {
            Image(
                painter = painterResource(if (light) R.drawable.ic_hermes_splash_light else R.drawable.ic_hermes_splash_dark),
                contentDescription = "Hermes Mobile",
                modifier = Modifier.size(176.dp),
                contentScale = ContentScale.Fit,
                alpha = 1f,
            )
            Spacer(Modifier.height(24.dp))
            Text(
                text = "Hermes Mobile",
                color = titleColor,
                style = MaterialTheme.typography.headlineSmall.copy(
                    fontSize = 24.sp,
                    fontWeight = FontWeight.SemiBold,
                    letterSpacing = (-0.4).sp,
                ),
            )
            Spacer(Modifier.height(6.dp))
            Text(
                text = tr(R.string.splash_slogan),
                color = mutedColor,
                style = MaterialTheme.typography.bodyMedium.copy(fontSize = 14.sp),
            )
        }
        Button(
            onClick = onUnlock,
            modifier = Modifier
                .align(Alignment.BottomCenter)
                .widthIn(max = 420.dp)
                .fillMaxWidth()
                .padding(horizontal = 32.dp, vertical = 28.dp)
                .heightIn(min = 52.dp)
                .testTag("BankLockUnlockButton"),
        ) {
            Text(tr(R.string.bank_lock_btn))
        }
    }
}

@Composable
private fun ImpulseWaveCanvas(palette: ActiveAccentPalette, reducedMotion: Boolean, modifier: Modifier) {
    val phase = if (reducedMotion) 0f else {
        rememberInfiniteTransition(label = "impulse-wave").animateFloat(
            initialValue = 0f,
            targetValue = 1f,
            animationSpec = infiniteRepeatable(tween(2800, easing = LinearEasing)),
            label = "wave-phase",
        ).value
    }
    Canvas(modifier) {
        val maxRadius = size.minDimension * 0.62f
        val breathe = if (reducedMotion) 0f else 0.5f - 0.5f * cos(2.0 * PI * phase).toFloat()
        val coreRadius = maxRadius * (0.52f + 0.08f * breathe)
        drawCircle(
            brush = Brush.radialGradient(
                colors = listOf(palette.bloom.copy(alpha = 0.34f + 0.10f * breathe), palette.halo, Color.Transparent),
                center = center,
                radius = coreRadius,
            ),
            radius = coreRadius,
            center = center,
        )
        if (reducedMotion) return@Canvas
        for (shift in floatArrayOf(0f, 0.5f)) {
            val p = (phase + shift) % 1f
            val ringRadius = maxRadius * (0.30f + 0.70f * p)
            val band = maxRadius * 0.16f
            val fadeIn = (p / 0.12f).coerceIn(0f, 1f)
            val strength = (1f - p).pow(1.6f) * fadeIn * 0.55f
            val outer = ringRadius + band
            val inner = ((ringRadius - band) / outer).coerceIn(0f, 0.98f)
            val peak = (ringRadius / outer).coerceIn(inner + 0.01f, 0.99f)
            drawCircle(
                brush = Brush.radialGradient(
                    0f to Color.Transparent,
                    inner to Color.Transparent,
                    peak to palette.core.copy(alpha = strength),
                    1f to Color.Transparent,
                    center = center,
                    radius = outer,
                ),
                radius = outer,
                center = center,
            )
        }
    }
}
