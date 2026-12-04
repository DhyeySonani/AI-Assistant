package com.jarvis.assistant

import android.Manifest
import android.annotation.SuppressLint
import android.app.KeyguardManager
import android.bluetooth.BluetoothManager
import android.bluetooth.BluetoothServerSocket
import android.bluetooth.BluetoothSocket
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.hardware.usb.UsbAccessory
import android.hardware.usb.UsbManager
import android.os.Build
import android.os.ParcelFileDescriptor
import android.os.PowerManager
import androidx.core.content.ContextCompat
import org.json.JSONObject
import java.io.BufferedReader
import java.io.FileInputStream
import java.io.FileOutputStream
import java.io.InputStreamReader
import java.io.OutputStreamWriter
import java.security.MessageDigest
import java.util.UUID
import java.util.concurrent.atomic.AtomicBoolean

/**
 * Native Android Bluetooth RFCOMM Unlock Server implementing the synchronized
 * 4-step cross-platform unlock handshake:
 *   UNLOCK_REQUEST -> SECURITY_TYPE -> UNLOCK_CREDENTIALS -> verify + unlock -> UNLOCK_ACK
 *
 * TCP (Wi-Fi / Hotspot / USB ADB-forward / USB Tethering) on port 12345 is handled
 * simultaneously by Chaquopy's file_transfer server calling src/device_manager/unlock_protocol.py.
 */
class UnlockProtocolServer(private val context: Context) {

    companion object {
        val SERVICE_UUID: UUID = UUID.fromString("0000a1a5-0000-1000-8000-00805f9b34fb")
        private const val PREF_NAME = "jarvis_unlock_prefs"
        private const val KEY_PIN_SHA256 = "unlock_pin_sha256"

        fun setLocalUnlockPin(context: Context, pin: String) {
            val prefs = context.getSharedPreferences(PREF_NAME, Context.MODE_PRIVATE)
            prefs.edit().putString(KEY_PIN_SHA256, sha256Hex(pin)).apply()
        }

        fun sha256Hex(input: String): String {
            val digest = MessageDigest.getInstance("SHA-256").digest(input.toByteArray(Charsets.UTF_8))
            return digest.joinToString("") { "%02x".format(it) }
        }

        fun detectDeviceABiometrics(context: Context): JSONObject {
            val pm = context.packageManager
            val hasCamera = pm.hasSystemFeature(PackageManager.FEATURE_CAMERA_FRONT) ||
                pm.hasSystemFeature(PackageManager.FEATURE_CAMERA_ANY)
            val hasFingerprint = pm.hasSystemFeature(PackageManager.FEATURE_FINGERPRINT)
            val hasFace = Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q &&
                pm.hasSystemFeature(PackageManager.FEATURE_FACE)
            return JSONObject()
                .put("has_camera", hasCamera)
                .put("has_fingerprint", hasFingerprint)
                .put("has_face", hasFace)
        }

        fun queryOsSecurity(context: Context): JSONObject {
            val km = context.getSystemService(Context.KEYGUARD_SERVICE) as? KeyguardManager
            val locked = km?.isKeyguardLocked ?: false
            val secure = km?.isDeviceSecure ?: false
            val pm = context.packageManager
            val hasBio = pm.hasSystemFeature(PackageManager.FEATURE_FINGERPRINT) ||
                (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q && pm.hasSystemFeature(PackageManager.FEATURE_FACE))
            val secType = when {
                !locked || !secure -> "none"
                hasBio -> "biometric"
                else -> "pin"
            }
            return JSONObject()
                .put("os", "android")
                .put("device_name", "${Build.MANUFACTURER} ${Build.MODEL}")
                .put("security_type", secType)
                .put("locked", locked)
                .put("secure", secure)
        }

        fun verifyCredential(context: Context, credential: String, secType: String, locked: Boolean): Pair<Boolean, String> {
            if (secType == "none" || !locked) {
                return true to "No lock credential required"
            }
            if (credential.isBlank()) {
                return false to "Missing unlock credential"
            }
            val prefs = context.getSharedPreferences(PREF_NAME, Context.MODE_PRIVATE)
            val expectedHash = prefs.getString(KEY_PIN_SHA256, null) ?: return false to "No enrolled local Jarvis PIN on this Android device"
            val actualHash = sha256Hex(credential)
            val ok = MessageDigest.isEqual(
                expectedHash.toByteArray(Charsets.UTF_8),
                actualHash.toByteArray(Charsets.UTF_8)
            )
            return if (ok) {
                true to "Verified Android unlock PIN"
            } else {
                false to "Invalid unlock PIN"
            }
        }

        @Suppress("DEPRECATION")
        fun wakeAndOpenAssistant(context: Context): Boolean {
            return try {
                val pm = context.getSystemService(Context.POWER_SERVICE) as? PowerManager
                val wl = pm?.newWakeLock(
                    PowerManager.SCREEN_BRIGHT_WAKE_LOCK or PowerManager.ACQUIRE_CAUSES_WAKEUP,
                    "JarvisAssistant::UnlockWake"
                )
                wl?.acquire(3000L)
                val i = Intent(context, MainActivity::class.java).apply {
                    addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP)
                }
                context.startActivity(i)
                true
            } catch (_: Exception) {
                false
            }
        }

        /**
         * Handle raw Android USB Accessory (AOA) cable unlock session when USB Tethering
         * is not supported and Developer Mode / ADB is disabled.
         */
        @Suppress("DEPRECATION")
        fun handleUsbAccessoryIntent(context: Context, intent: Intent?): Boolean {
            if (intent?.action != UsbManager.ACTION_USB_ACCESSORY_ATTACHED) return false
            val accessory: UsbAccessory = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                intent.getParcelableExtra(UsbManager.EXTRA_ACCESSORY, UsbAccessory::class.java)
            } else {
                intent.getParcelableExtra(UsbManager.EXTRA_ACCESSORY)
            } ?: return false

            val usbMgr = context.getSystemService(Context.USB_SERVICE) as? UsbManager ?: return false
            if (!usbMgr.hasPermission(accessory)) return false

            Thread({
                val pfd: ParcelFileDescriptor = usbMgr.openAccessory(accessory) ?: return@Thread
                pfd.use { fd ->
                    val reader = BufferedReader(InputStreamReader(FileInputStream(fd.fileDescriptor), Charsets.UTF_8))
                    val writer = OutputStreamWriter(FileOutputStream(fd.fileDescriptor), Charsets.UTF_8)
                    processUnlockStreamSession(context, reader, writer, defaultTransport = "usb")
                }
            }, "JarvisUsbAccessoryUnlock").start()
            return true
        }

        fun processUnlockStreamSession(
            context: Context,
            reader: BufferedReader,
            writer: OutputStreamWriter,
            defaultTransport: String,
        ) {
            try {
                val firstLine = reader.readLine() ?: return
                val req = JSONObject(firstLine)
                if (req.optString("type") != "UNLOCK_REQUEST") return

                val reqId = req.optString("request_id", UUID.randomUUID().toString())
                val senderName = req.optString("sender_name", "Remote Jarvis")
                val senderOs = req.optString("sender_os", "unknown")
                val activeTx = req.optString("transport", defaultTransport)

                AssistantStateBus.addCard(
                    "${activeTx.uppercase()} Unlock Request",
                    "Received from $senderName ($senderOs).",
                    isUser = false
                )

                val sec = queryOsSecurity(context)
                val secType = sec.optString("security_type", "pin")
                val locked = sec.optBoolean("locked", true)
                val nonce = UUID.randomUUID().toString().replace("-", "")

                val secResp = JSONObject()
                    .put("type", "SECURITY_TYPE")
                    .put("request_id", reqId)
                    .put("device_id", "${Build.MODEL}_android")
                    .put("device_name", "${Build.MANUFACTURER} ${Build.MODEL}")
                    .put("os", "android")
                    .put("security_type", secType)
                    .put("locked", locked)
                    .put("session_nonce", nonce)
                    .put("transport", activeTx)
                writer.write(secResp.toString() + "\n")
                writer.flush()

                for (attempt in 0 until 2) {
                    val credLine = reader.readLine() ?: return
                    val credObj = JSONObject(credLine)
                    if (credObj.optString("type") != "UNLOCK_CREDENTIALS" || credObj.optString("request_id") != reqId) {
                        val rej = JSONObject()
                            .put("type", "UNLOCK_ACK")
                            .put("request_id", reqId)
                            .put("status", "REJECTED")
                            .put("unlocked", false)
                            .put("retry_allowed", false)
                            .put("reason", "Mismatched credentials packet")
                        writer.write(rej.toString() + "\n")
                        writer.flush()
                        return
                    }

                    val credential = credObj.optString("credential", "")
                    val (verified, reason) = verifyCredential(context, credential, secType, locked)
                    if (verified) {
                        val woken = wakeAndOpenAssistant(context)
                        AssistantStateBus.addCard(
                            "${activeTx.uppercase()} Unlock Confirmed",
                            "Unlocked for $senderName ($senderOs).",
                            isUser = false
                        )
                        val ack = JSONObject()
                            .put("type", "UNLOCK_ACK")
                            .put("request_id", reqId)
                            .put("status", if (woken) "UNLOCKED" else "FAILED")
                            .put("unlocked", woken)
                            .put("retry_allowed", false)
                            .put("os", "android")
                            .put("security_type", secType)
                            .put("transport", activeTx)
                            .put("message", if (woken) "Android device verified and awakened" else "Wake failed")
                        writer.write(ack.toString() + "\n")
                        writer.flush()
                        return
                    }

                    val canRetry = attempt == 0
                    AssistantStateBus.addCard("${activeTx.uppercase()} Unlock Rejected", reason, isUser = false)
                    val rej = JSONObject()
                        .put("type", "UNLOCK_ACK")
                        .put("request_id", reqId)
                        .put("status", "REJECTED")
                        .put("unlocked", false)
                        .put("retry_allowed", canRetry)
                        .put("session_nonce", nonce)
                        .put("os", "android")
                        .put("security_type", secType)
                        .put("transport", activeTx)
                        .put("reason", reason)
                    writer.write(rej.toString() + "\n")
                    writer.flush()
                    if (!canRetry) return
                }
            } catch (_: Throwable) {
            }
        }
    }

    private val running = AtomicBoolean(false)
    private var btThread: Thread? = null
    private var serverSocket: BluetoothServerSocket? = null

    fun start() {
        if (!running.compareAndSet(false, true)) return
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            val granted = ContextCompat.checkSelfPermission(
                context, Manifest.permission.BLUETOOTH_CONNECT
            ) == PackageManager.PERMISSION_GRANTED
            if (!granted) {
                running.set(false)
                return
            }
        }

        btThread = Thread({
            listenBluetoothLoop()
        }, "JarvisBtUnlockServer").apply {
            isDaemon = true
            start()
        }
    }

    @SuppressLint("MissingPermission")
    private fun listenBluetoothLoop() {
        try {
            val mgr = context.getSystemService(Context.BLUETOOTH_SERVICE) as? BluetoothManager ?: return
            val adapter = mgr.adapter ?: return
            if (!adapter.isEnabled) return

            val srv = adapter.listenUsingRfcommWithServiceRecord("JarvisUnlock", SERVICE_UUID)
            serverSocket = srv
            while (running.get()) {
                val client = try {
                    srv.accept()
                } catch (_: Exception) {
                    break
                } ?: break
                Thread({ handleBtClient(client) }, "JarvisBtUnlockClient").start()
            }
        } catch (_: Throwable) {
        } finally {
            running.set(false)
        }
    }

    private fun handleBtClient(sock: BluetoothSocket) {
        sock.use { s ->
            val reader = BufferedReader(InputStreamReader(s.inputStream, Charsets.UTF_8))
            val writer = OutputStreamWriter(s.outputStream, Charsets.UTF_8)
            processUnlockStreamSession(context, reader, writer, defaultTransport = "bluetooth")
        }
    }

    fun stop() {
        running.set(false)
        try {
            serverSocket?.close()
        } catch (_: Exception) {
        }
        serverSocket = null
        btThread?.interrupt()
        btThread = null
    }
}
