package com.jarvis.assistant

import android.Manifest
import android.annotation.SuppressLint
import android.app.AlertDialog
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.PowerManager
import android.provider.Settings
import android.util.TypedValue
import android.view.Gravity
import android.view.MotionEvent
import android.view.View
import android.view.inputmethod.EditorInfo
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Button
import android.widget.EditText
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.ProgressBar
import android.widget.ScrollView
import android.widget.TextView
import androidx.appcompat.app.AppCompatActivity
import androidx.core.app.ActivityCompat
import androidx.core.content.ContextCompat
import java.net.HttpURLConnection
import java.net.URL
import java.util.concurrent.atomic.AtomicBoolean
import kotlin.math.abs

class MainActivity : AppCompatActivity(), AssistantStateBus.Listener {

    private lateinit var rootContainer: FrameLayout
    private lateinit var cardContainer: LinearLayout
    private lateinit var bubbleContainer: FrameLayout
    private lateinit var headerDot: GlowingStatusDotView
    private lateinit var bubbleDot: GlowingStatusDotView
    private lateinit var statusTextView: TextView
    private lateinit var statusSubView: TextView
    private lateinit var muteButton: TextView
    private lateinit var scrollView: ScrollView
    private lateinit var cardsLayout: LinearLayout
    private lateinit var inputField: EditText
    private lateinit var bubbleRingDrawable: GradientDrawable

    private var isCollapsedBubble = false
    private var lastRenderedCardCount = -1
    private var lastCardIdRendered = -1L
    private var appInitialized = false
    private var promptedOverlayOnLaunch = false

    private val colorBg = Color.parseColor("#0B0C10")
    private val colorCard = Color.parseColor("#0F172A")
    private val colorResultCard = Color.parseColor("#1E293B")
    private val colorUserCard = Color.parseColor("#102A43")
    private val colorBorder = Color.parseColor("#0284C7")
    private val colorTitle = Color.parseColor("#38BDF8")
    private val colorMutedText = Color.parseColor("#94A3B8")

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        window.statusBarColor = colorBg
        window.navigationBarColor = colorBg

        if (!Settings.canDrawOverlays(this)) {
            showOverlayPermissionGate()
            if (!promptedOverlayOnLaunch) {
                promptedOverlayOnLaunch = true
                openOverlayPermissionSettings()
            }
            return
        }

        initializeJarvisApp(intent)
    }

    override fun onResume() {
        super.onResume()
        if (!appInitialized && Settings.canDrawOverlays(this)) {
            initializeJarvisApp(intent)
        }
    }

    private fun initializeJarvisApp(incomingIntent: Intent?) {
        if (appInitialized) return
        appInitialized = true

        setContentView(buildWindowsStyleOverlayUi())

        val askedPerms = requestRequiredPermissions()
        if (!askedPerms) {
            requestIgnoreBatteryOptimizations()
        }
        handleIntent(incomingIntent)
        AssistantStateBus.addListener(this)
    }

    private fun showOverlayPermissionGate() {
        val gate = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER
            setBackgroundColor(colorBg)
            setPadding(dp(24), dp(24), dp(24), dp(24))
        }
        val box = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER_HORIZONTAL
            background = makeBorderedBox(colorCard, colorBorder, strokeDp = 2, radiusDp = 16)
            setPadding(dp(20), dp(24), dp(20), dp(24))
        }
        box.addView(TextView(this).apply {
            text = "🪟 Display Over Other Apps Required"
            setTextColor(colorTitle)
            setTypeface(Typeface.DEFAULT_BOLD)
            textSize = 16f
            gravity = Gravity.CENTER
        })
        box.addView(TextView(this).apply {
            text = "Enable 'Display over other apps' for Jarvis Assistant so the floating bubble & overlay work like Windows before opening the app."
            setTextColor(Color.WHITE)
            textSize = 13f
            gravity = Gravity.CENTER
            setPadding(0, dp(12), 0, dp(18))
        })
        box.addView(Button(this).apply {
            text = "Enable Display Over Other Apps"
            isAllCaps = false
            setTextColor(Color.WHITE)
            setTypeface(Typeface.DEFAULT_BOLD)
            background = makeBorderedBox(Color.parseColor("#0284C7"), Color.parseColor("#38BDF8"), strokeDp = 1, radiusDp = 10)
            setPadding(dp(18), dp(10), dp(18), dp(10))
            setOnClickListener { openOverlayPermissionSettings() }
        })
        gate.addView(box)
        setContentView(gate)
    }

    private fun openOverlayPermissionSettings() {
        try {
            startActivity(
                Intent(
                    Settings.ACTION_MANAGE_OVERLAY_PERMISSION,
                    Uri.parse("package:$packageName")
                )
            )
        } catch (_: Exception) {
        }
    }

    override fun onStart() {
        super.onStart()
        if (appInitialized) {
            AssistantStateBus.addListener(this)
        }
    }

    override fun onStop() {
        AssistantStateBus.removeListener(this)
        super.onStop()
    }

    private fun dp(value: Int): Int = TypedValue.applyDimension(
        TypedValue.COMPLEX_UNIT_DIP,
        value.toFloat(),
        resources.displayMetrics
    ).toInt()

    private fun makeBorderedBox(
        fillColor: Int,
        strokeColor: Int,
        strokeDp: Int,
        radiusDp: Int,
    ): GradientDrawable {
        return GradientDrawable().apply {
            shape = GradientDrawable.RECTANGLE
            setColor(fillColor)
            cornerRadius = dp(radiusDp).toFloat()
            if (strokeDp > 0) {
                setStroke(dp(strokeDp), strokeColor)
            }
        }
    }

    @SuppressLint("ClickableViewAccessibility")
    private fun buildWindowsStyleOverlayUi(): View {
        rootContainer = FrameLayout(this).apply {
            setBackgroundColor(colorBg)
            setPadding(dp(12), dp(14), dp(12), dp(12))
        }

        // ---- 1. Expanded Windows Overlay Card (matches MainCardFrame in overlay_ui.py) ----
        cardContainer = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            background = makeBorderedBox(colorCard, colorBorder, strokeDp = 2, radiusDp = 16)
            setPadding(dp(14), dp(12), dp(14), dp(12))
        }

        // Header Row (StatusDot + Status Label + Action buttons)
        val headerRow = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding(0, 0, 0, dp(10))
        }

        headerDot = GlowingStatusDotView(this).apply {
            layoutParams = LinearLayout.LayoutParams(dp(22), dp(22)).apply {
                marginEnd = dp(8)
            }
        }
        headerRow.addView(headerDot)

        val titleStack = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
        }
        statusTextView = TextView(this).apply {
            text = "PASSIVE MODE"
            setTextColor(colorMutedText)
            textSize = 12f
            setTypeface(Typeface.DEFAULT_BOLD)
            letterSpacing = 0.06f
        }
        statusSubView = TextView(this).apply {
            text = "Say 'Jarvis' or tap ⚡"
            setTextColor(Color.parseColor("#22D3EE"))
            textSize = 11f
            maxLines = 1
        }
        titleStack.addView(statusTextView)
        titleStack.addView(statusSubView)
        headerRow.addView(titleStack)

        val wakeBtn = makeHeaderChip("⚡", "#22D3EE") {
            sendServiceAction(AssistantForegroundService.ACTION_WAKE_NOW)
        }
        muteButton = makeHeaderChip("🎙", "#E2E8F0") {
            sendServiceAction(AssistantForegroundService.ACTION_TOGGLE_MUTE)
        }
        val webBtn = makeHeaderChip("🌐", "#60A5FA") {
            openWebDashboardDialog()
        }
        val overlayBtn = makeHeaderChip("🪟", "#38BDF8") {
            toggleSystemFloatingOverlay()
        }
        val collapseBtn = makeHeaderChip("💬", "#A78BFA") {
            setBubbleCollapsed(true)
        }
        val clearBtn = makeHeaderChip("✕", "#F43F5E") {
            AssistantStateBus.clearCards()
        }

        headerRow.addView(wakeBtn)
        headerRow.addView(muteButton)
        headerRow.addView(webBtn)
        headerRow.addView(overlayBtn)
        headerRow.addView(collapseBtn)
        headerRow.addView(clearBtn)
        cardContainer.addView(headerRow)

        // Subtle Divider Line
        val divider = View(this).apply {
            setBackgroundColor(Color.parseColor("#18FFFFFF"))
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                dp(1)
            ).apply { bottomMargin = dp(10) }
        }
        cardContainer.addView(divider)

        // Scrollable Cards Area (matches ScrollArea + SearchResultCard in overlay_ui.py)
        scrollView = ScrollView(this).apply {
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                0,
                1f
            )
            isVerticalScrollBarEnabled = true
        }
        cardsLayout = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(0, dp(2), dp(2), dp(6))
        }
        scrollView.addView(cardsLayout)
        cardContainer.addView(scrollView)

        // Bottom Sleek Command Input Bar (matches CredentialPromptWidget in overlay_ui.py)
        val inputRow = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding(0, dp(10), 0, 0)
        }
        inputField = EditText(this).apply {
            hint = "Ask Jarvis or 'translate hello to Hindi'..."
            setHintTextColor(colorMutedText)
            setTextColor(Color.WHITE)
            textSize = 13.5f
            isSingleLine = true
            imeOptions = EditorInfo.IME_ACTION_SEND
            background = makeBorderedBox(colorResultCard, Color.parseColor("#334155"), strokeDp = 1, radiusDp = 10)
            setPadding(dp(12), dp(10), dp(12), dp(10))
            layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f).apply {
                marginEnd = dp(8)
            }
            setOnEditorActionListener { _, actionId, _ ->
                if (actionId == EditorInfo.IME_ACTION_SEND) {
                    submitManualCommand()
                    true
                } else {
                    false
                }
            }
        }
        val sendBtnBg = GradientDrawable(
            GradientDrawable.Orientation.LEFT_RIGHT,
            intArrayOf(Color.parseColor("#06B6D4"), Color.parseColor("#3B82F6"))
        ).apply {
            cornerRadius = dp(10).toFloat()
        }
        val runBtn = Button(this).apply {
            text = "Send"
            isAllCaps = false
            setTextColor(Color.WHITE)
            setTypeface(Typeface.DEFAULT_BOLD)
            textSize = 13f
            background = sendBtnBg
            setPadding(dp(16), dp(10), dp(16), dp(10))
            minHeight = 0
            minimumHeight = 0
            setOnClickListener { submitManualCommand() }
        }
        inputRow.addView(inputField)
        inputRow.addView(runBtn)
        cardContainer.addView(inputRow)

        rootContainer.addView(
            cardContainer,
            FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT,
                FrameLayout.LayoutParams.MATCH_PARENT
            )
        )

        // ---- 2. Collapsed Floating Circular Bubble (matches BubbleFrame in overlay_ui.py) ----
        bubbleRingDrawable = GradientDrawable().apply {
            shape = GradientDrawable.OVAL
            setColor(Color.parseColor("#F00F172A"))
            setStroke(dp(3), Color.parseColor("#22D3EE"))
        }
        bubbleDot = GlowingStatusDotView(this).apply {
            layoutParams = FrameLayout.LayoutParams(dp(32), dp(32), Gravity.CENTER)
        }
        bubbleContainer = FrameLayout(this).apply {
            background = bubbleRingDrawable
            elevation = dp(12).toFloat()
            visibility = View.GONE
            addView(bubbleDot)
        }
        val bubbleLp = FrameLayout.LayoutParams(dp(70), dp(70)).apply {
            gravity = Gravity.BOTTOM or Gravity.END
            setMargins(0, 0, dp(16), dp(24))
        }
        var downRawX = 0f
        var downRawY = 0f
        var dX = 0f
        var dY = 0f
        var dragging = false
        bubbleContainer.setOnTouchListener { v, event ->
            when (event.actionMasked) {
                MotionEvent.ACTION_DOWN -> {
                    downRawX = event.rawX
                    downRawY = event.rawY
                    dX = v.x - event.rawX
                    dY = v.y - event.rawY
                    dragging = false
                    true
                }
                MotionEvent.ACTION_MOVE -> {
                    if (abs(event.rawX - downRawX) > 10 || abs(event.rawY - downRawY) > 10) {
                        dragging = true
                    }
                    if (dragging) {
                        val maxX = (rootContainer.width - v.width).coerceAtLeast(0).toFloat()
                        val maxY = (rootContainer.height - v.height).coerceAtLeast(0).toFloat()
                        v.x = (event.rawX + dX).coerceIn(0f, maxX)
                        v.y = (event.rawY + dY).coerceIn(0f, maxY)
                    }
                    true
                }
                MotionEvent.ACTION_UP -> {
                    if (!dragging) {
                        setBubbleCollapsed(false)
                    }
                    true
                }
                else -> false
            }
        }
        rootContainer.addView(bubbleContainer, bubbleLp)

        return rootContainer
    }

    private fun makeHeaderChip(label: String, textColorHex: String, onClick: () -> Unit): TextView {
        return TextView(this).apply {
            text = label
            setTextColor(Color.parseColor(textColorHex))
            textSize = 14f
            gravity = Gravity.CENTER
            background = makeBorderedBox(
                Color.parseColor("#14FFFFFF"),
                Color.parseColor("#26FFFFFF"),
                strokeDp = 1,
                radiusDp = 8
            )
            setPadding(dp(8), dp(5), dp(8), dp(5))
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.WRAP_CONTENT,
                LinearLayout.LayoutParams.WRAP_CONTENT
            ).apply { marginStart = dp(5) }
            setOnClickListener { onClick() }
        }
    }

    private fun setBubbleCollapsed(collapse: Boolean) {
        isCollapsedBubble = collapse
        cardContainer.visibility = if (collapse) View.GONE else View.VISIBLE
        bubbleContainer.visibility = if (collapse) View.VISIBLE else View.GONE
    }

    private fun submitManualCommand() {
        val cmd = inputField.text?.toString()?.trim().orEmpty()
        if (cmd.isEmpty()) return
        inputField.setText("")
        val i = Intent(this, AssistantForegroundService::class.java).apply {
            action = AssistantForegroundService.ACTION_PROCESS_TEXT
            putExtra(AssistantForegroundService.EXTRA_TEXT, cmd)
        }
        ContextCompat.startForegroundService(this, i)
    }

    private fun sendServiceAction(actionName: String) {
        val i = Intent(this, AssistantForegroundService::class.java).apply {
            action = actionName
        }
        ContextCompat.startForegroundService(this, i)
    }

    override fun onSnapshotChanged(snapshot: AssistantStateBus.Snapshot) {
        val color = statusColorForMode(snapshot.mode)
        headerDot.setModeColor(color, animated = snapshot.mode != "IDLE" && snapshot.mode != "PAUSED")
        bubbleDot.setModeColor(color, animated = snapshot.mode != "IDLE" && snapshot.mode != "PAUSED")
        bubbleRingDrawable.setStroke(dp(3), color)

        statusTextView.text = when (snapshot.mode) {
            "LISTENING" -> "LISTENING"
            "THINKING" -> "THINKING..."
            "SPEAKING" -> "SPEAKING"
            "PAUSED" -> "MUTED / PAUSED"
            else -> "PASSIVE MODE"
        }
        statusTextView.setTextColor(color)
        statusSubView.text = snapshot.detail
        muteButton.text = if (snapshot.muted) "🔇" else "🎙"

        val latestId = snapshot.cards.lastOrNull()?.id ?: -1L
        val promptId = snapshot.credentialPrompt?.id ?: -1L
        if (snapshot.cards.size != lastRenderedCardCount || latestId != lastCardIdRendered || promptId != lastPromptIdRendered) {
            lastRenderedCardCount = snapshot.cards.size
            lastCardIdRendered = latestId
            lastPromptIdRendered = promptId
            renderCards(snapshot.cards, snapshot.credentialPrompt)
        }
    }

    private var lastPromptIdRendered = -1L

    private fun statusColorForMode(mode: String): Int = when (mode.uppercase()) {
        "LISTENING" -> Color.parseColor("#06B6D4")
        "THINKING", "PROCESSING" -> Color.parseColor("#F59E0B")
        "SPEAKING" -> Color.parseColor("#10B981")
        "PAUSED" -> Color.parseColor("#F43F5E")
        else -> Color.parseColor("#64748B")
    }

    private fun renderCards(
        items: List<AssistantStateBus.CardItem>,
        prompt: AssistantStateBus.CredentialPrompt? = null,
    ) {
        cardsLayout.removeAllViews()
        if (items.isEmpty() && prompt == null) {
            val welcome = TextView(this).apply {
                text = "Welcome! Speech assistant output will show here.\nSay 'Jarvis' or tap ⚡ to start listening."
                setTextColor(Color.WHITE)
                textSize = 13.5f
                setPadding(dp(4), dp(8), dp(4), dp(8))
            }
            cardsLayout.addView(welcome)
            return
        }

        for (item in items) {
            val card = LinearLayout(this).apply {
                orientation = LinearLayout.VERTICAL
                background = makeBorderedBox(
                    if (item.isUser) colorUserCard else colorResultCard,
                    colorBorder,
                    strokeDp = 2,
                    radiusDp = 12
                )
                setPadding(dp(12), dp(10), dp(12), dp(10))
                layoutParams = LinearLayout.LayoutParams(
                    LinearLayout.LayoutParams.MATCH_PARENT,
                    LinearLayout.LayoutParams.WRAP_CONTENT
                ).apply { bottomMargin = dp(10) }
            }

            val topRow = LinearLayout(this).apply {
                orientation = LinearLayout.HORIZONTAL
                gravity = Gravity.CENTER_VERTICAL
                setPadding(0, 0, 0, dp(4))
            }
            val titleView = TextView(this).apply {
                text = item.title
                setTextColor(colorTitle)
                setTypeface(Typeface.DEFAULT_BOLD)
                textSize = 13.5f
                setTextIsSelectable(true)
                layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
            }
            val timeView = TextView(this).apply {
                text = item.time
                setTextColor(colorMutedText)
                textSize = 10.5f
            }
            topRow.addView(titleView)
            topRow.addView(timeView)

            val bodyView = TextView(this).apply {
                text = item.body
                setTextColor(Color.WHITE)
                textSize = 13f
                setLineSpacing(dp(2).toFloat(), 1.15f)
                setTextIsSelectable(true)
            }

            card.addView(topRow)
            card.addView(bodyView)
            cardsLayout.addView(card)
        }

        if (prompt != null) {
            cardsLayout.addView(buildCredentialPromptCard(prompt))
        }

        scrollView.post {
            scrollView.fullScroll(View.FOCUS_DOWN)
        }
    }

    private fun buildCredentialPromptCard(prompt: AssistantStateBus.CredentialPrompt): View {
        val card = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            background = makeBorderedBox(colorCard, Color.parseColor("#06B6D4"), strokeDp = 2, radiusDp = 12)
            setPadding(dp(12), dp(10), dp(12), dp(10))
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT
            ).apply { bottomMargin = dp(10) }
        }
        card.addView(TextView(this).apply {
            text = "🔐 Authentication Required: ${prompt.deviceName}"
            setTextColor(Color.parseColor("#22D3EE"))
            setTypeface(Typeface.DEFAULT_BOLD)
            textSize = 13f
        })
        card.addView(TextView(this).apply {
            text = "🔒 Enter ${prompt.securityType} below to unlock:"
            setTextColor(Color.parseColor("#CBD5E1"))
            textSize = 11.5f
            setPadding(0, dp(4), 0, dp(8))
        })
        val credInput = EditText(this).apply {
            hint = "Enter PIN or Password..."
            setHintTextColor(colorMutedText)
            setTextColor(Color.WHITE)
            inputType = android.text.InputType.TYPE_CLASS_TEXT or android.text.InputType.TYPE_TEXT_VARIATION_PASSWORD
            background = makeBorderedBox(colorResultCard, Color.parseColor("#475569"), strokeDp = 1, radiusDp = 8)
            setPadding(dp(10), dp(8), dp(10), dp(8))
        }
        card.addView(credInput)

        val btnRow = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            setPadding(0, dp(8), 0, 0)
        }
        val unlockBtn = Button(this).apply {
            text = "Unlock"
            isAllCaps = false
            setTextColor(Color.WHITE)
            setTypeface(Typeface.DEFAULT_BOLD)
            background = GradientDrawable(
                GradientDrawable.Orientation.LEFT_RIGHT,
                intArrayOf(Color.parseColor("#06B6D4"), Color.parseColor("#3B82F6"))
            ).apply { cornerRadius = dp(8).toFloat() }
            setOnClickListener {
                val valText = credInput.text?.toString()?.trim().orEmpty()
                if (valText.isNotEmpty()) {
                    AssistantStateBus.clearCredentialPrompt()
                    prompt.onSubmit(valText)
                }
            }
        }
        val cancelBtn = Button(this).apply {
            text = "Use Device Screen"
            isAllCaps = false
            setTextColor(colorMutedText)
            background = makeBorderedBox(Color.TRANSPARENT, Color.parseColor("#475569"), strokeDp = 1, radiusDp = 8)
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.WRAP_CONTENT,
                LinearLayout.LayoutParams.WRAP_CONTENT
            ).apply { marginStart = dp(8) }
            setOnClickListener {
                AssistantStateBus.clearCredentialPrompt()
                prompt.onCancel()
            }
        }
        btnRow.addView(unlockBtn)
        btnRow.addView(cancelBtn)
        card.addView(btnRow)
        return card
    }

    private fun toggleSystemFloatingOverlay() {
        if (!Settings.canDrawOverlays(this)) {
            val intent = Intent(
                Settings.ACTION_MANAGE_OVERLAY_PERMISSION,
                Uri.parse("package:$packageName")
            )
            startActivity(intent)
            return
        }
        startService(Intent(this, JarvisFloatingOverlayService::class.java))
    }

    /**
     * Opens the Python Web Dashboard (http://127.0.0.1:8000) ONLY after verifying the local HTTP server
     * is bound and responding, eliminating "http://127.0.0.1:8000/ could not be loaded" error screens.
     */
    @SuppressLint("SetJavaScriptEnabled")
    private fun openWebDashboardDialog() {
        val container = FrameLayout(this).apply {
            setBackgroundColor(colorCard)
            setPadding(dp(8), dp(8), dp(8), dp(8))
        }
        val loadingBox = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER
            setPadding(dp(24), dp(36), dp(24), dp(36))
        }
        val spinner = ProgressBar(this)
        val loadingLabel = TextView(this).apply {
            text = "Connecting to local Jarvis Dashboard (:8000)..."
            setTextColor(Color.WHITE)
            textSize = 13f
            gravity = Gravity.CENTER
            setPadding(0, dp(12), 0, 0)
        }
        loadingBox.addView(spinner)
        loadingBox.addView(loadingLabel)

        val modalWeb = WebView(this).apply {
            visibility = View.GONE
            setBackgroundColor(colorBg)
            settings.javaScriptEnabled = true
            settings.domStorageEnabled = true
            webViewClient = WebViewClient()
        }
        container.addView(
            modalWeb,
            FrameLayout.LayoutParams(FrameLayout.LayoutParams.MATCH_PARENT, dp(480))
        )
        container.addView(loadingBox)

        val dlg = AlertDialog.Builder(this)
            .setTitle("Jarvis File Share & Dashboard")
            .setView(container)
            .setNegativeButton("Close", null)
            .create()
        dlg.show()

        val uiHandler = Handler(Looper.getMainLooper())
        val cancelled = AtomicBoolean(false)
        dlg.setOnDismissListener { cancelled.set(true) }

        Thread {
            var ready = false
            for (attempt in 1..20) {
                if (cancelled.get()) return@Thread
                try {
                    val conn = (URL("http://127.0.0.1:8000/").openConnection() as HttpURLConnection).apply {
                        connectTimeout = 500
                        readTimeout = 500
                        requestMethod = "GET"
                    }
                    val code = conn.responseCode
                    conn.disconnect()
                    if (code in 200..399) {
                        ready = true
                        break
                    }
                } catch (_: Exception) {
                }
                Thread.sleep(400)
            }
            uiHandler.post {
                if (cancelled.get()) return@post
                if (ready) {
                    loadingBox.visibility = View.GONE
                    modalWeb.visibility = View.VISIBLE
                    modalWeb.loadUrl("http://127.0.0.1:8000/")
                } else {
                    spinner.visibility = View.GONE
                    loadingLabel.text = "Embedded Python web server (:8000) is still starting or unavailable.\nOffline native voice & GUI remain active."
                }
            }
        }.start()
    }

    override fun onRequestPermissionsResult(
        requestCode: Int,
        permissions: Array<out String>,
        grantResults: IntArray,
    ) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode == 1001) {
            val micGranted = ContextCompat.checkSelfPermission(
                this,
                Manifest.permission.RECORD_AUDIO
            ) == PackageManager.PERMISSION_GRANTED
            if (micGranted) {
                sendServiceAction(AssistantForegroundService.ACTION_START_VOICE)
            } else {
                AssistantStateBus.setStatus("PAUSED", "Microphone permission denied", muted = true)
                AssistantStateBus.addCard(
                    "Microphone Permission Needed",
                    "Tap App Settings or allow Microphone so Jarvis can hear 'Jarvis' continuously.",
                    isUser = false
                )
            }
            requestIgnoreBatteryOptimizations()
        }
    }

    override fun onNewIntent(intent: Intent?) {
        super.onNewIntent(intent)
        handleIntent(intent)
    }

    private fun handleIntent(incoming: Intent?) {
        if (UnlockProtocolServer.handleUsbAccessoryIntent(this, incoming)) {
            return
        }
        if (Settings.canDrawOverlays(this)) {
            try {
                startService(Intent(this, JarvisFloatingOverlayService::class.java))
            } catch (_: Exception) {
            }
        }
        val action = incoming?.action
        val forceRestart = action == Intent.ACTION_ASSIST ||
            action == "android.intent.action.VOICE_COMMAND" ||
            action == AssistantForegroundService.ACTION_RESTART

        sendServiceAction(
            if (forceRestart) AssistantForegroundService.ACTION_RESTART else AssistantForegroundService.ACTION_START
        )
    }

    private fun requestRequiredPermissions(): Boolean {
        val perms = mutableListOf(Manifest.permission.RECORD_AUDIO)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            perms.add(Manifest.permission.POST_NOTIFICATIONS)
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            perms.add(Manifest.permission.BLUETOOTH_CONNECT)
            perms.add(Manifest.permission.BLUETOOTH_SCAN)
        }
        val missing = perms.filter {
            ContextCompat.checkSelfPermission(this, it) != PackageManager.PERMISSION_GRANTED
        }
        if (missing.isNotEmpty()) {
            ActivityCompat.requestPermissions(this, missing.toTypedArray(), 1001)
            return true
        }
        return false
    }

    private fun requestIgnoreBatteryOptimizations() {
        val pm = getSystemService(Context.POWER_SERVICE) as? PowerManager ?: return
        if (!pm.isIgnoringBatteryOptimizations(packageName)) {
            try {
                val i = Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS).apply {
                    data = Uri.parse("package:$packageName")
                }
                startActivity(i)
            } catch (_: Exception) {
            }
        }
    }

    /**
     * Exact Android port of StatusDot in src/overlay_ui.py:
     * pulsing soft translucent outer halo + solid glowing core circle.
     */
    private class GlowingStatusDotView(context: Context) : View(context) {
        private var dotColor = Color.parseColor("#64748B")
        private var animatedPulse = false
        private var glowRadiusFactor = 0f
        private var glowDir = 1f
        private val paint = Paint(Paint.ANTI_ALIAS_FLAG)
        private val pulseHandler = Handler(Looper.getMainLooper())
        private val pulseRunnable = object : Runnable {
            override fun run() {
                if (!animatedPulse) return
                glowRadiusFactor += 0.08f * glowDir
                if (glowRadiusFactor >= 1f) {
                    glowRadiusFactor = 1f
                    glowDir = -1f
                } else if (glowRadiusFactor <= 0f) {
                    glowRadiusFactor = 0f
                    glowDir = 1f
                }
                invalidate()
                pulseHandler.postDelayed(this, 50L)
            }
        }

        fun setModeColor(color: Int, animated: Boolean) {
            val changed = dotColor != color || animatedPulse != animated
            dotColor = color
            animatedPulse = animated
            pulseHandler.removeCallbacks(pulseRunnable)
            if (animated) {
                pulseHandler.post(pulseRunnable)
            } else {
                glowRadiusFactor = 0f
            }
            if (changed) invalidate()
        }

        override fun onDetachedFromWindow() {
            pulseHandler.removeCallbacks(pulseRunnable)
            super.onDetachedFromWindow()
        }

        override fun onDraw(canvas: Canvas) {
            super.onDraw(canvas)
            val cx = width / 2f
            val cy = height / 2f
            val baseR = minOf(cx, cy) * 0.45f

            val glowAlpha = (95 - (glowRadiusFactor * 55f)).toInt().coerceIn(18, 120)
            paint.color = Color.argb(
                glowAlpha,
                Color.red(dotColor),
                Color.green(dotColor),
                Color.blue(dotColor)
            )
            canvas.drawCircle(cx, cy, baseR + glowRadiusFactor * baseR * 0.8f, paint)

            paint.color = dotColor
            canvas.drawCircle(cx, cy, maxOf(6f, baseR * 0.72f), paint)
        }
    }
}
