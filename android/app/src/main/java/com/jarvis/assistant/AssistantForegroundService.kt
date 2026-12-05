package com.jarvis.assistant

import android.Manifest
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.content.pm.ServiceInfo
import android.net.wifi.WifiManager
import android.os.Build
import android.os.IBinder
import android.os.PowerManager
import androidx.core.app.NotificationCompat
import androidx.core.content.ContextCompat
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform
import java.util.concurrent.Executors

class AssistantForegroundService : Service() {

    companion object {
        const val CHANNEL_ID = "jarvis_assistant_daemon"
        const val NOTIF_ID = 7001
        const val ACTION_START = "com.jarvis.assistant.ACTION_START"
        const val ACTION_RESTART = "com.jarvis.assistant.ACTION_RESTART"
        const val ACTION_START_VOICE = "com.jarvis.assistant.ACTION_START_VOICE"
        const val ACTION_PROCESS_TEXT = "com.jarvis.assistant.ACTION_PROCESS_TEXT"
        const val ACTION_TOGGLE_MUTE = "com.jarvis.assistant.ACTION_TOGGLE_MUTE"
        const val ACTION_WAKE_NOW = "com.jarvis.assistant.ACTION_WAKE_NOW"
        const val EXTRA_TEXT = "extra_text"
    }

    private val pythonExecutor = Executors.newSingleThreadExecutor()
    private var wakeLock: PowerManager.WakeLock? = null
    private var wifiLock: WifiManager.WifiLock? = null
    @Volatile
    private var voiceEngine: OfflineVoiceEngine? = null
    @Volatile
    private var unlockServer: UnlockProtocolServer? = null

    override fun onCreate() {
        super.onCreate()
        createNotificationChannel()
        acquireLocks()
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val action = intent?.action
        val isRestart = action == ACTION_RESTART
        val manualText = if (action == ACTION_PROCESS_TEXT) intent.getStringExtra(EXTRA_TEXT) else null
        val notif = buildNotification(
            when {
                isRestart -> "Restarting offline AI + Chaquopy..."
                action == ACTION_WAKE_NOW -> "Listening for command..."
                else -> "Offline Whisper/Piper/NLLB active (display-off ready)"
            }
        )
        startForegroundCompat(notif)

        // Start native Kotlin voice engine & unlock server immediately without waiting on Chaquopy Python
        ensureVoiceEngineStarted(forceRestart = isRestart || action == ACTION_START_VOICE)
        if (unlockServer == null) {
            unlockServer = UnlockProtocolServer(this).also { it.start() }
        }
        if (android.provider.Settings.canDrawOverlays(this)) {
            try {
                startService(Intent(this, JarvisFloatingOverlayService::class.java))
            } catch (_: Exception) {
            }
        }
        when (action) {
            ACTION_TOGGLE_MUTE -> voiceEngine?.toggleMute()
            ACTION_WAKE_NOW -> voiceEngine?.wakeNow()
        }
        if (!manualText.isNullOrBlank()) {
            voiceEngine?.processManualText(manualText)
        }

        pythonExecutor.execute {
            try {
                // Prioritize foreground UI/OS first; run Jarvis background startup at recessed CPU priority
                android.os.Process.setThreadPriority(android.os.Process.THREAD_PRIORITY_BACKGROUND)
                if (!isRestart && action != ACTION_WAKE_NOW && manualText.isNullOrBlank()) {
                    Thread.sleep(600L)
                }
            } catch (_: Throwable) {
            }
            runEmbeddedPython(restart = isRestart)
        }
        return START_STICKY
    }

    private fun startForegroundCompat(notif: Notification) {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            val hasMic = Build.VERSION.SDK_INT >= Build.VERSION_CODES.R &&
                ContextCompat.checkSelfPermission(
                    this,
                    Manifest.permission.RECORD_AUDIO
                ) == PackageManager.PERMISSION_GRANTED
            val fgType = if (hasMic) {
                ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC or ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE
            } else {
                ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC
            }
            try {
                startForeground(NOTIF_ID, notif, fgType)
            } catch (_: SecurityException) {
                // Fallback to dataSync only so service never crashes before runtime permissions finish
                startForeground(NOTIF_ID, notif, ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC)
            }
        } else {
            startForeground(NOTIF_ID, notif)
        }
    }

    private fun acquireLocks() {
        val pm = getSystemService(Context.POWER_SERVICE) as? PowerManager
        if (pm != null && (wakeLock == null || wakeLock?.isHeld == false)) {
            wakeLock = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "JarvisAssistant::BgWakeLock").apply {
                setReferenceCounted(false)
                acquire()
            }
        }
        val wm = applicationContext.getSystemService(Context.WIFI_SERVICE) as? WifiManager
        if (wm != null && (wifiLock == null || wifiLock?.isHeld == false)) {
            val mode = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                WifiManager.WIFI_MODE_FULL_LOW_LATENCY
            } else {
                @Suppress("DEPRECATION")
                WifiManager.WIFI_MODE_FULL_HIGH_PERF
            }
            wifiLock = wm.createWifiLock(mode, "JarvisAssistant::WifiLock").apply {
                setReferenceCounted(false)
                acquire()
            }
        }
    }

    private fun runEmbeddedPython(restart: Boolean) {
        try {
            if (!Python.isStarted()) {
                Python.start(AndroidPlatform(this))
            }
            val py = Python.getInstance()
            val mod = py.getModule("android_entry")
            val fn = if (restart) "restart_services" else "start_services"
            mod.callAttr(fn, filesDir.absolutePath)
        } catch (t: Throwable) {
            AssistantStateBus.addCard(
                "Embedded Runtime Notice",
                "Background dashboard service notice: ${t.message ?: t.javaClass.simpleName}. Offline native voice remains active.",
                isUser = false
            )
        }
    }

    private fun ensureVoiceEngineStarted(forceRestart: Boolean) {
        if (forceRestart) {
            voiceEngine?.stop()
            voiceEngine = null
        }
        if (voiceEngine != null) return
        val engine = OfflineVoiceEngine(
            context = this,
            onStatusUpdate = { status ->
                try {
                    val mgr = getSystemService(Context.NOTIFICATION_SERVICE) as? NotificationManager
                    mgr?.notify(NOTIF_ID, buildNotification(status))
                    if (Python.isStarted()) {
                        Python.getInstance().getModule("android_entry").callAttr("publish_event", "status", status)
                    }
                } catch (_: Throwable) {
                }
            },
            onTranscriptUpdate = { line ->
                try {
                    if (Python.isStarted()) {
                        Python.getInstance().getModule("android_entry").callAttr("publish_event", "system", line)
                    }
                } catch (_: Throwable) {
                }
            },
        )
        voiceEngine = engine
        engine.start()
    }

    private fun buildNotification(text: String): Notification {
        val openIntent = Intent(this, MainActivity::class.java).apply {
            flags = Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP
        }
        val piOpen = PendingIntent.getActivity(
            this, 0, openIntent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )

        val wakeIntent = Intent(this, AssistantForegroundService::class.java).apply {
            action = ACTION_WAKE_NOW
        }
        val piWake = PendingIntent.getService(
            this, 2, wakeIntent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )

        val restartIntent = Intent(this, AssistantForegroundService::class.java).apply {
            action = ACTION_RESTART
        }
        val piRestart = PendingIntent.getService(
            this, 1, restartIntent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )

        return NotificationCompat.Builder(this, CHANNEL_ID)
            .setContentTitle("Jarvis Assistant")
            .setContentText(text)
            .setSmallIcon(android.R.drawable.ic_btn_speak_now)
            .setPriority(NotificationCompat.PRIORITY_HIGH)
            .setForegroundServiceBehavior(NotificationCompat.FOREGROUND_SERVICE_IMMEDIATE)
            .setContentIntent(piOpen)
            .setOngoing(true)
            .addAction(android.R.drawable.ic_btn_speak_now, "Listen", piWake)
            .addAction(android.R.drawable.ic_menu_rotate, "Restart", piRestart)
            .build()
    }

    private fun createNotificationChannel() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val mgr = getSystemService(NotificationManager::class.java)
            val channel = NotificationChannel(
                CHANNEL_ID,
                "Jarvis Background Service",
                NotificationManager.IMPORTANCE_DEFAULT
            ).apply {
                setSound(null, null)
                enableVibration(false)
            }
            mgr?.createNotificationChannel(channel)
        }
    }

    private fun releaseLocks() {
        try { if (wakeLock?.isHeld == true) wakeLock?.release() } catch (_: Exception) {}
        try { if (wifiLock?.isHeld == true) wifiLock?.release() } catch (_: Exception) {}
    }

    override fun onTaskRemoved(rootIntent: Intent?) {
        // Keep Jarvis running continuously + keep floating bubble alive even when user swipes app from Recents
        try {
            val restartIntent = Intent(applicationContext, AssistantForegroundService::class.java).apply {
                action = ACTION_START
            }
            val pi = PendingIntent.getService(
                applicationContext, 99, restartIntent,
                PendingIntent.FLAG_ONE_SHOT or PendingIntent.FLAG_IMMUTABLE
            )
            val am = getSystemService(Context.ALARM_SERVICE) as? android.app.AlarmManager
            am?.set(
                android.app.AlarmManager.ELAPSED_REALTIME_WAKEUP,
                android.os.SystemClock.elapsedRealtime() + 400L,
                pi
            )
        } catch (_: Exception) {
        }
        super.onTaskRemoved(rootIntent)
    }

    override fun onDestroy() {
        unlockServer?.stop()
        unlockServer = null
        voiceEngine?.stop()
        voiceEngine = null
        releaseLocks()
        pythonExecutor.shutdownNow()
        super.onDestroy()
    }

    override fun onBind(intent: Intent?): IBinder? = null
}
