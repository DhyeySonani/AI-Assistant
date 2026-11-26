package com.jarvis.assistant

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.net.wifi.WifiManager
import android.os.Build
import android.os.IBinder
import android.os.PowerManager
import androidx.core.app.NotificationCompat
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
        const val EXTRA_TEXT = "extra_text"
    }

    private val pythonExecutor = Executors.newSingleThreadExecutor()
    private var wakeLock: PowerManager.WakeLock? = null
    private var wifiLock: WifiManager.WifiLock? = null
    @Volatile
    private var voiceEngine: OfflineVoiceEngine? = null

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
            if (isRestart) {
                "Restarting offline AI + Chaquopy..."
            } else {
                "Offline Whisper/Piper/NLLB active (display-off ready)"
            }
        )
        startForeground(NOTIF_ID, notif)

        pythonExecutor.execute {
            runEmbeddedPython(restart = isRestart)
            ensureVoiceEngineStarted(forceRestart = isRestart || action == ACTION_START_VOICE)
            if (!manualText.isNullOrBlank()) {
                voiceEngine?.processManualText(manualText)
            }
        }
        return START_STICKY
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
        } catch (_: Exception) {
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
                    Python.getInstance().getModule("android_entry").callAttr("publish_event", "status", status)
                } catch (_: Exception) {
                }
            },
            onTranscriptUpdate = { line ->
                try {
                    Python.getInstance().getModule("android_entry").callAttr("publish_event", "system", line)
                } catch (_: Exception) {
                }
            },
        )
        voiceEngine = engine
        engine.start()
    }

    private fun buildNotification(text: String): Notification {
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
            .setOngoing(true)
            .addAction(android.R.drawable.ic_menu_rotate, "Restart", piRestart)
            .build()
    }

    private fun createNotificationChannel() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val mgr = getSystemService(NotificationManager::class.java)
            mgr?.createNotificationChannel(
                NotificationChannel(CHANNEL_ID, "Jarvis Background Service", NotificationManager.IMPORTANCE_LOW)
            )
        }
    }

    private fun releaseLocks() {
        try { if (wakeLock?.isHeld == true) wakeLock?.release() } catch (_: Exception) {}
        try { if (wifiLock?.isHeld == true) wifiLock?.release() } catch (_: Exception) {}
    }

    override fun onDestroy() {
        voiceEngine?.stop()
        voiceEngine = null
        releaseLocks()
        pythonExecutor.shutdownNow()
        super.onDestroy()
    }

    override fun onBind(intent: Intent?): IBinder? = null
}
