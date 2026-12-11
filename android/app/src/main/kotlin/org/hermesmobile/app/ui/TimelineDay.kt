package org.hermesmobile.app.ui

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.platform.LocalContext
import androidx.core.content.ContextCompat
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LifecycleEventEffect
import java.time.Clock
import java.time.Duration
import java.time.LocalDate
import java.time.ZoneId
import kotlinx.coroutines.delay

internal data class TimelineDay(val date: LocalDate, val zone: ZoneId) {
    fun millisUntilTomorrow(clock: Clock): Long {
        val midnight = date.plusDays(1).atStartOfDay(zone).toInstant()
        return Duration.between(clock.instant(), midnight).toMillis().coerceAtLeast(1L)
    }

    companion object {
        fun read(clock: Clock) = TimelineDay(LocalDate.now(clock), clock.zone)
    }
}

@Composable
internal fun rememberTimelineDay(clock: () -> Clock = { Clock.systemDefaultZone() }): TimelineDay {
    val context = LocalContext.current
    var generation by remember { mutableIntStateOf(0) }
    var day by remember { mutableStateOf(TimelineDay.read(clock())) }
    LifecycleEventEffect(Lifecycle.Event.ON_RESUME) { generation++ }
    DisposableEffect(context) {
        val changes = object : BroadcastReceiver() {
            override fun onReceive(context: Context, intent: Intent) { generation++ }
        }
        val filter = IntentFilter().apply {
            addAction(Intent.ACTION_TIME_CHANGED)
            addAction(Intent.ACTION_TIMEZONE_CHANGED)
            addAction(Intent.ACTION_DATE_CHANGED)
        }
        ContextCompat.registerReceiver(context, changes, filter, ContextCompat.RECEIVER_NOT_EXPORTED)
        onDispose { context.unregisterReceiver(changes) }
    }
    LaunchedEffect(generation) {
        while (true) {
            val current = clock()
            day = TimelineDay.read(current)
            delay(day.millisUntilTomorrow(current))
        }
    }
    return day
}
