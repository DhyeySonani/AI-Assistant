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

class AssistantForegroundService : Service() {

    companion object {
        const val CHANNEL_ID = "jarvis_assistant_daemon"
        const val NOTIF_ID = 7001
        const val ACTION_START = "com.jarvis.assistant.ACTION_START"
        const val ACTION_RESTART = "com.jarvis.assistant.ACTION_RESTART"
    }

    private var wakeLock: PowerManager.WakeLock? = null
    private var wifiLock: WifiManager.WifiLock? = null

    override fun onCreate() {
        super.onCreate()
        createNotificationChannel()
        acquireLocks()
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val notif = buildNotification(
            if (intent?.action == ACTION_RESTART) {
                "Restarting assistant background engine..."
            } else {
                "Running in background (display-off active)"
            }
        )
        startForeground(NOTIF_ID, notif)

        if (intent?.action == ACTION_RESTART) {
            restartBackendBridge()
        } else {
            ensureBackendRunning()
        }
        // START_STICKY tells Android OS to restart service automatically if memory reclaimed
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

    private fun ensureBackendRunning() {
        triggerTermuxBridge(restart = false)
    }

    private fun restartBackendBridge() {
        releaseLocks()
        acquireLocks()
        triggerTermuxBridge(restart = true)
    }

    private fun triggerTermuxBridge(restart: Boolean) {
        try {
            val i = Intent("com.termux.RUN_COMMAND").apply {
                setClassName("com.termux", "com.termux.app.RunCommandService")
                putExtra("com.termux.RUN_COMMAND_PATH", "/data/data/com.termux/files/home/.termux/boot/jarvis-assistant.sh")
                if (restart) {
                    putExtra("com.termux.RUN_COMMAND_ARGUMENTS", arrayOf("--restart"))
                }
                putExtra("com.termux.RUN_COMMAND_BACKGROUND", true)
            }
            startService(i)
        } catch (_: Exception) {
        }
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
        releaseLocks()
        super.onDestroy()
    }

    override fun onBind(intent: Intent?): IBinder? = null
}
