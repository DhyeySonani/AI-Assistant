package com.jarvis.assistant

import android.annotation.SuppressLint
import android.app.Service
import android.content.Context
import android.content.Intent
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.graphics.PixelFormat
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.os.Build
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.provider.Settings
import android.util.TypedValue
import android.view.Gravity
import android.view.MotionEvent
import android.view.View
import android.view.WindowManager
import android.view.inputmethod.EditorInfo
import android.widget.Button
import android.widget.EditText
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import androidx.core.content.ContextCompat
import kotlin.math.abs

/**
 * True system-wide Windows-style Floating Bubble & Mini Overlay Card for Android (Kotlin).
 * Mirrors SpeechAssistantOverlay (Qt.WindowStaysOnTopHint) from src/overlay_ui.py on top of all apps.
 */
class JarvisFloatingOverlayService : Service(), AssistantStateBus.Listener {

    private var windowManager: WindowManager? = null
    private var rootView: View? = null
    private var layoutParams: WindowManager.LayoutParams? = null
    private var bubbleView: FrameLayout? = null
    private var cardView: LinearLayout? = null
    private var bubbleRing: GradientDrawable? = null
    private var bubbleDot: OverlayDotView? = null
    private var cardDot: OverlayDotView? = null
    private var statusTitle: TextView? = null
    private var statusBody: TextView? = null
    private var expanded = false

    private fun dp(v: Int): Int = TypedValue.applyDimension(
        TypedValue.COMPLEX_UNIT_DIP, v.toFloat(), resources.displayMetrics
    ).toInt()

    override fun onCreate() {
        super.onCreate()
        if (!Settings.canDrawOverlays(this)) {
            stopSelf()
            return
        }
        windowManager = getSystemService(Context.WINDOW_SERVICE) as? WindowManager
        attachOverlay()
        AssistantStateBus.addListener(this)
    }

    @SuppressLint("ClickableViewAccessibility")
    private fun attachOverlay() {
        val wm = windowManager ?: return
        val type = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY
        } else {
            @Suppress("DEPRECATION")
            WindowManager.LayoutParams.TYPE_PHONE
        }

        val params = WindowManager.LayoutParams(
            WindowManager.LayoutParams.WRAP_CONTENT,
            WindowManager.LayoutParams.WRAP_CONTENT,
            type,
            WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN,
            PixelFormat.TRANSLUCENT
        ).apply {
            gravity = Gravity.TOP or Gravity.START
            x = dp(20)
            y = dp(180)
        }
        layoutParams = params

        val container = FrameLayout(this)

        // 1. Collapsed Circular Bubble (62dp matching BubbleFrame in overlay_ui.py)
        val ring = GradientDrawable().apply {
            shape = GradientDrawable.OVAL
            setColor(Color.parseColor("#F00F172A"))
            setStroke(dp(3), Color.parseColor("#22D3EE"))
        }
        bubbleRing = ring
        val bDot = OverlayDotView(this).apply {
            layoutParams = FrameLayout.LayoutParams(dp(28), dp(28), Gravity.CENTER)
        }
        bubbleDot = bDot
        val bubble = FrameLayout(this).apply {
            background = ring
            elevation = dp(10).toFloat()
            layoutParams = FrameLayout.LayoutParams(dp(62), dp(62))
            addView(bDot)
        }
        bubbleView = bubble

        // 2. Expanded Floating Mini-Card (matching MainCardFrame in overlay_ui.py)
        val cardBg = GradientDrawable().apply {
            shape = GradientDrawable.RECTANGLE
            setColor(Color.parseColor("#F20F172A"))
            setStroke(dp(2), Color.parseColor("#0284C7"))
            cornerRadius = dp(16).toFloat()
        }
        val card = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            background = cardBg
            elevation = dp(12).toFloat()
            setPadding(dp(12), dp(10), dp(12), dp(10))
            layoutParams = FrameLayout.LayoutParams(dp(290), FrameLayout.LayoutParams.WRAP_CONTENT)
            visibility = View.GONE
        }

        val header = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
        }
        val cDot = OverlayDotView(this).apply {
            layoutParams = LinearLayout.LayoutParams(dp(18), dp(18)).apply { marginEnd = dp(8) }
        }
        cardDot = cDot
        val sTitle = TextView(this).apply {
            text = "PASSIVE MODE"
            setTextColor(Color.parseColor("#22D3EE"))
            setTypeface(Typeface.DEFAULT_BOLD)
            textSize = 11.5f
            layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
        }
        statusTitle = sTitle

        val wakeChip = TextView(this).apply {
            text = "⚡"
            setTextColor(Color.parseColor("#22D3EE"))
            textSize = 14f
            setPadding(dp(6), dp(2), dp(6), dp(2))
            setOnClickListener {
                val i = Intent(this@JarvisFloatingOverlayService, AssistantForegroundService::class.java).apply {
                    action = AssistantForegroundService.ACTION_WAKE_NOW
                }
                ContextCompat.startForegroundService(this@JarvisFloatingOverlayService, i)
            }
        }
        val openChip = TextView(this).apply {
            text = "⤢"
            setTextColor(Color.parseColor("#38BDF8"))
            textSize = 14f
            setPadding(dp(6), dp(2), dp(6), dp(2))
            setOnClickListener {
                startActivity(
                    Intent(this@JarvisFloatingOverlayService, MainActivity::class.java).apply {
                        addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP)
                    }
                )
                setExpanded(false)
            }
        }
        val minChip = TextView(this).apply {
            text = "💬"
            setTextColor(Color.parseColor("#A78BFA"))
            textSize = 13f
            setPadding(dp(6), dp(2), dp(6), dp(2))
            setOnClickListener { setExpanded(false) }
        }

        header.addView(cDot)
        header.addView(sTitle)
        header.addView(wakeChip)
        header.addView(openChip)
        header.addView(minChip)
        card.addView(header)

        val body = TextView(this).apply {
            text = "Say 'Jarvis' anytime"
            setTextColor(Color.WHITE)
            textSize = 12f
            setPadding(0, dp(8), 0, dp(6))
        }
        statusBody = body
        val bodyScroll = ScrollView(this).apply {
            layoutParams = LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, dp(130))
            addView(body)
        }
        card.addView(bodyScroll)

        // Interactive command bar inside the system-wide floating overlay (same as Windows)
        val cmdRow = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding(0, dp(6), 0, 0)
        }
        val cmdInput = EditText(this).apply {
            hint = "Ask Jarvis..."
            setHintTextColor(Color.parseColor("#94A3B8"))
            setTextColor(Color.WHITE)
            textSize = 12f
            isSingleLine = true
            imeOptions = EditorInfo.IME_ACTION_SEND
            setBackgroundColor(Color.parseColor("#1E293B"))
            setPadding(dp(8), dp(6), dp(8), dp(6))
            layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f).apply {
                marginEnd = dp(6)
            }
        }
        val sendBtn = Button(this).apply {
            text = "Send"
            isAllCaps = false
            textSize = 11.5f
            setTextColor(Color.WHITE)
            setBackgroundColor(Color.parseColor("#0284C7"))
            setPadding(dp(10), dp(4), dp(10), dp(4))
            minHeight = 0
            minimumHeight = 0
            setOnClickListener {
                val txt = cmdInput.text?.toString()?.trim().orEmpty()
                if (txt.isNotEmpty()) {
                    cmdInput.setText("")
                    val i = Intent(this@JarvisFloatingOverlayService, AssistantForegroundService::class.java).apply {
                        action = AssistantForegroundService.ACTION_PROCESS_TEXT
                        putExtra(AssistantForegroundService.EXTRA_TEXT, txt)
                    }
                    ContextCompat.startForegroundService(this@JarvisFloatingOverlayService, i)
                }
            }
        }
        cmdRow.addView(cmdInput)
        cmdRow.addView(sendBtn)
        card.addView(cmdRow)

        cardView = card

        container.addView(bubble)
        container.addView(card)

        var startX = 0
        var startY = 0
        var rawStartX = 0f
        var rawStartY = 0f
        var moved = false

        val dragListener = View.OnTouchListener { _, ev ->
            when (ev.actionMasked) {
                MotionEvent.ACTION_DOWN -> {
                    startX = params.x
                    startY = params.y
                    rawStartX = ev.rawX
                    rawStartY = ev.rawY
                    moved = false
                    true
                }
                MotionEvent.ACTION_MOVE -> {
                    val dx = (ev.rawX - rawStartX).toInt()
                    val dy = (ev.rawY - rawStartY).toInt()
                    if (abs(dx) > 10 || abs(dy) > 10) moved = true
                    if (moved) {
                        params.x = startX + dx
                        params.y = startY + dy
                        try {
                            wm.updateViewLayout(container, params)
                        } catch (_: Exception) {
                        }
                    }
                    true
                }
                MotionEvent.ACTION_UP -> {
                    if (!moved && !expanded) {
                        setExpanded(true)
                    }
                    true
                }
                else -> false
            }
        }
        bubble.setOnTouchListener(dragListener)
        header.setOnTouchListener(dragListener)

        rootView = container
        try {
            wm.addView(container, params)
        } catch (_: Exception) {
            stopSelf()
        }
    }

    private fun setExpanded(open: Boolean) {
        expanded = open
        bubbleView?.visibility = if (open) View.GONE else View.VISIBLE
        cardView?.visibility = if (open) View.VISIBLE else View.GONE
        val wm = windowManager ?: return
        val lp = layoutParams ?: return
        val rv = rootView ?: return
        lp.flags = if (open) {
            WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN
        } else {
            WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN
        }
        try {
            wm.updateViewLayout(rv, lp)
        } catch (_: Exception) {
        }
    }

    override fun onSnapshotChanged(snapshot: AssistantStateBus.Snapshot) {
        val color = when (snapshot.mode.uppercase()) {
            "LISTENING" -> Color.parseColor("#06B6D4")
            "THINKING", "PROCESSING" -> Color.parseColor("#F59E0B")
            "SPEAKING" -> Color.parseColor("#10B981")
            "PAUSED" -> Color.parseColor("#F43F5E")
            else -> Color.parseColor("#64748B")
        }
        val active = snapshot.mode != "IDLE" && snapshot.mode != "PAUSED"
        bubbleDot?.setColor(color, active)
        cardDot?.setColor(color, active)
        bubbleRing?.setStroke(dp(3), color)
        statusTitle?.setTextColor(color)
        statusTitle?.text = snapshot.mode
        val latest = snapshot.cards.lastOrNull()?.body ?: snapshot.detail
        statusBody?.text = latest
    }

    override fun onDestroy() {
        AssistantStateBus.removeListener(this)
        rootView?.let { v ->
            try {
                windowManager?.removeView(v)
            } catch (_: Exception) {
            }
        }
        rootView = null
        super.onDestroy()
    }

    override fun onBind(intent: Intent?): IBinder? = null

    private class OverlayDotView(context: Context) : View(context) {
        private var color = Color.parseColor("#64748B")
        private var animated = false
        private var factor = 0f
        private var dir = 1f
        private val paint = Paint(Paint.ANTI_ALIAS_FLAG)
        private val h = Handler(Looper.getMainLooper())
        private val tick = object : Runnable {
            override fun run() {
                if (!animated) return
                factor += 0.1f * dir
                if (factor >= 1f) { factor = 1f; dir = -1f } else if (factor <= 0f) { factor = 0f; dir = 1f }
                invalidate()
                h.postDelayed(this, 60L)
            }
        }

        fun setColor(c: Int, animate: Boolean) {
            color = c
            animated = animate
            h.removeCallbacks(tick)
            if (animate) h.post(tick) else factor = 0f
            invalidate()
        }

        override fun onDraw(canvas: Canvas) {
            super.onDraw(canvas)
            val cx = width / 2f
            val cy = height / 2f
            val r = minOf(cx, cy) * 0.45f
            paint.color = Color.argb((90 - factor * 45).toInt(), Color.red(color), Color.green(color), Color.blue(color))
            canvas.drawCircle(cx, cy, r + factor * r * 0.7f, paint)
            paint.color = color
            canvas.drawCircle(cx, cy, maxOf(5f, r * 0.72f), paint)
        }
    }
}
