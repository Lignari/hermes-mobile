package org.hermesmobile.app.voice

import android.content.Context
import android.graphics.Color
import android.graphics.PixelFormat
import android.graphics.drawable.GradientDrawable
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.util.TypedValue
import android.view.Gravity
import android.view.MotionEvent
import android.view.View
import android.view.WindowManager
import android.widget.Button
import android.widget.LinearLayout
import android.widget.ProgressBar
import android.widget.TextView
import org.hermesmobile.app.R
import org.hermesmobile.app.ui.AppLanguageRegistry
import org.hermesmobile.app.ui.LiveVoicePhase
import org.hermesmobile.app.ui.localizedContext

/**
 * Pure policy controlling when the floating Live Voice overlay bubble may be shown
 * and when the Live Voice ForegroundService must hold the microphone type (FR-061).
 */
internal object VoiceFloatingOverlayPolicy {
    fun shouldShowOverlay(
        isAppInBackground: Boolean,
        isScreenLocked: Boolean,
        isSealedProfile: Boolean,
        phase: LiveVoicePhase,
        hasOverlayPermission: Boolean,
    ): Boolean =
        isAppInBackground &&
            !isScreenLocked &&
            !isSealedProfile &&
            phase != LiveVoicePhase.IDLE &&
            hasOverlayPermission

    fun shouldIncludeMicInFgs(phase: LiveVoicePhase): Boolean =
        phase != LiveVoicePhase.IDLE && phase != LiveVoicePhase.PAUSED
}

/**
 * Compact draggable floating pill overlay (`SYSTEM_ALERT_WINDOW`) shown ONLY while the app is
 * minimized on an unlocked screen during an active non-Sealed Live Voice Chat session (FR-061).
 * Uses FLAG_NOT_FOCUSABLE | FLAG_SECURE and standard lightweight Android Views (zero Compose
 * WindowManager lifecycle overhead). Always dismissed on foreground return, stop, screen-off, or Sealed.
 */
internal class VoiceFloatingOverlay(
    private val context: Context,
    private val onToggleMute: () -> Unit,
    private val onEndCall: () -> Unit,
    private val onReturnToApp: () -> Unit,
) {
    private val mainHandler = Handler(Looper.getMainLooper())
    private val windowManager = context.applicationContext.getSystemService(WindowManager::class.java)
    private var rootView: View? = null
    private var layoutParams: WindowManager.LayoutParams? = null
    private var statusView: TextView? = null
    private var levelBar: ProgressBar? = null
    private var muteButton: Button? = null
    private var attached = false

    fun showOrUpdate(statusText: String, level: Float, paused: Boolean) {
        if (Looper.myLooper() != Looper.getMainLooper()) {
            mainHandler.post { showOrUpdate(statusText, level, paused) }
            return
        }
        val wm = windowManager ?: return
        val lctx = localizedContext(context.applicationContext, AppLanguageRegistry.current)
        if (!attached) {
            val view = buildPillView(lctx)
            val params = WindowManager.LayoutParams(
                WindowManager.LayoutParams.WRAP_CONTENT,
                WindowManager.LayoutParams.WRAP_CONTENT,
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                    WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY
                } else {
                    @Suppress("DEPRECATION")
                    WindowManager.LayoutParams.TYPE_PHONE
                },
                WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or
                    WindowManager.LayoutParams.FLAG_SECURE or
                    WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN,
                PixelFormat.TRANSLUCENT,
            ).apply {
                gravity = Gravity.TOP or Gravity.START
                x = dp(lctx, 16)
                y = dp(lctx, 120)
            }
            val added = runCatching {
                wm.addView(view, params)
                true
            }.getOrDefault(false)
            if (!added) return
            rootView = view
            layoutParams = params
            attached = true
        }
        statusView?.text = statusText
        levelBar?.progress = (level.coerceIn(0f, 1f) * 100f).toInt()
        muteButton?.text = lctx.getString(if (paused) R.string.live_overlay_resume_desc else R.string.live_overlay_mute_desc)
    }

    /** Lightweight level-only meter tick (zero IPC/permission/context overhead, L5). */
    fun updateLevel(level: Float) {
        if (!attached) return
        val pct = (level.coerceIn(0f, 1f) * 100f).toInt()
        if (Looper.myLooper() == Looper.getMainLooper()) {
            levelBar?.progress = pct
        } else {
            mainHandler.post { if (attached) levelBar?.progress = pct }
        }
    }

    fun dismiss() {
        if (Looper.myLooper() != Looper.getMainLooper()) {
            mainHandler.post { dismiss() }
            return
        }
        val view = rootView
        rootView = null
        layoutParams = null
        statusView = null
        levelBar = null
        muteButton = null
        if (attached && view != null) {
            attached = false
            runCatching { windowManager?.removeViewImmediate(view) }
        } else {
            attached = false
        }
    }

    private fun buildPillView(lctx: Context): View {
        val bg = GradientDrawable().apply {
            setColor(Color.parseColor("#EE1A1E26"))
            cornerRadius = dp(lctx, 20).toFloat()
            setStroke(dp(lctx, 1), Color.parseColor("#663B82F6"))
        }
        val container = LinearLayout(lctx).apply {
            orientation = LinearLayout.VERTICAL
            background = bg
            setPadding(dp(lctx, 14), dp(lctx, 10), dp(lctx, 14), dp(lctx, 10))
            elevation = dp(lctx, 8).toFloat()
        }
        val header = TextView(lctx).apply {
            text = lctx.getString(R.string.fgs_live_title)
            setTextColor(Color.WHITE)
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 12f)
            setTypeface(typeface, android.graphics.Typeface.BOLD)
            setOnClickListener { onReturnToApp() }
        }
        val status = TextView(lctx).apply {
            setTextColor(Color.parseColor("#CBD5E1"))
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 11f)
            maxLines = 1
            setOnClickListener { onReturnToApp() }
        }
        val progress = ProgressBar(lctx, null, android.R.attr.progressBarStyleHorizontal).apply {
            max = 100
            progress = 0
            layoutParams = LinearLayout.LayoutParams(dp(lctx, 190), dp(lctx, 6)).apply {
                topMargin = dp(lctx, 6)
                bottomMargin = dp(lctx, 6)
            }
        }
        val buttonsRow = LinearLayout(lctx).apply {
            orientation = LinearLayout.HORIZONTAL
        }
        val muteBtn = Button(lctx).apply {
            text = lctx.getString(R.string.live_overlay_mute_desc)
            isAllCaps = false
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 11f)
            setTextColor(Color.WHITE)
            setBackgroundColor(Color.parseColor("#334155"))
            minHeight = dp(lctx, 36)
            minimumHeight = dp(lctx, 36)
            setPadding(dp(lctx, 10), dp(lctx, 4), dp(lctx, 10), dp(lctx, 4))
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.WRAP_CONTENT,
                LinearLayout.LayoutParams.WRAP_CONTENT,
            ).apply {
                marginEnd = dp(lctx, 8)
            }
            setOnClickListener { onToggleMute() }
        }
        val endBtn = Button(lctx).apply {
            text = lctx.getString(R.string.live_overlay_end_desc)
            isAllCaps = false
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 11f)
            setTextColor(Color.WHITE)
            setBackgroundColor(Color.parseColor("#B91C1C"))
            minHeight = dp(lctx, 36)
            minimumHeight = dp(lctx, 36)
            setPadding(dp(lctx, 10), dp(lctx, 4), dp(lctx, 10), dp(lctx, 4))
            setOnClickListener { onEndCall() }
        }
        buttonsRow.addView(muteBtn)
        buttonsRow.addView(endBtn)
        container.addView(header)
        container.addView(status)
        container.addView(progress)
        container.addView(buttonsRow)

        var startX = 0
        var startY = 0
        var touchX = 0f
        var touchY = 0f
        container.setOnTouchListener { _, event ->
            val lp = layoutParams ?: return@setOnTouchListener false
            when (event.action) {
                MotionEvent.ACTION_DOWN -> {
                    startX = lp.x
                    startY = lp.y
                    touchX = event.rawX
                    touchY = event.rawY
                    true
                }
                MotionEvent.ACTION_MOVE -> {
                    val dm = lctx.resources.displayMetrics
                    val maxX = (dm.widthPixels - container.width.coerceAtLeast(dp(lctx, 120))).coerceAtLeast(0)
                    val maxY = (dm.heightPixels - container.height.coerceAtLeast(dp(lctx, 80))).coerceAtLeast(0)
                    lp.x = (startX + (event.rawX - touchX).toInt()).coerceIn(0, maxX)
                    lp.y = (startY + (event.rawY - touchY).toInt()).coerceIn(0, maxY)
                    runCatching { windowManager?.updateViewLayout(container, lp) }
                    true
                }
                else -> false
            }
        }

        statusView = status
        levelBar = progress
        muteButton = muteBtn
        return container
    }

    private fun dp(ctx: Context, value: Int): Int =
        TypedValue.applyDimension(TypedValue.COMPLEX_UNIT_DIP, value.toFloat(), ctx.resources.displayMetrics).toInt()
}
