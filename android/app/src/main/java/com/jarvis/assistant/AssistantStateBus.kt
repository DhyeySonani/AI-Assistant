package com.jarvis.assistant

import android.os.Handler
import android.os.Looper
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.concurrent.CopyOnWriteArraySet

/**
 * Shared thread-safe UI state bus connecting OfflineVoiceEngine and AssistantForegroundService
 * directly to MainActivity and JarvisFloatingOverlayService (system-wide bubble + card).
 */
object AssistantStateBus {

    data class CardItem(
        val id: Long,
        val title: String,
        val body: String,
        val time: String,
        val isUser: Boolean = false,
    )

    data class CredentialPrompt(
        val id: Long,
        val deviceName: String,
        val securityType: String,
        val onSubmit: (String) -> Unit,
        val onCancel: () -> Unit,
    )

    data class Snapshot(
        val mode: String,      // IDLE, LISTENING, THINKING, SPEAKING, PAUSED
        val detail: String,
        val muted: Boolean,
        val cards: List<CardItem>,
        val credentialPrompt: CredentialPrompt? = null,
    )

    interface Listener {
        fun onSnapshotChanged(snapshot: Snapshot)
    }

    private val mainHandler = Handler(Looper.getMainLooper())
    private val listeners = CopyOnWriteArraySet<Listener>()
    private val lock = Any()

    private var currentMode = "IDLE"
    private var currentDetail = "Starting background AI..."
    private var isMuted = false
    private val cards = ArrayList<CardItem>()
    private var activePrompt: CredentialPrompt? = null
    private var nextId = 1L

    fun setStatus(mode: String, detail: String, muted: Boolean? = null) {
        val snap = synchronized(lock) {
            currentMode = mode.uppercase(Locale.ROOT)
            currentDetail = detail
            if (muted != null) isMuted = muted
            Snapshot(currentMode, currentDetail, isMuted, cards.toList(), activePrompt)
        }
        notifyListeners(snap)
    }

    fun addCard(title: String, body: String, isUser: Boolean = false) {
        val timeStr = SimpleDateFormat("hh:mm:ss a", Locale.getDefault()).format(Date())
        val snap = synchronized(lock) {
            cards.add(CardItem(nextId++, title, body, timeStr, isUser))
            if (cards.size > 80) {
                cards.removeAt(0)
            }
            Snapshot(currentMode, currentDetail, isMuted, cards.toList(), activePrompt)
        }
        notifyListeners(snap)
    }

    fun showCredentialPrompt(
        deviceName: String,
        securityType: String,
        onSubmit: (String) -> Unit,
        onCancel: () -> Unit,
    ) {
        val snap = synchronized(lock) {
            activePrompt = CredentialPrompt(nextId++, deviceName, securityType, onSubmit, onCancel)
            Snapshot(currentMode, currentDetail, isMuted, cards.toList(), activePrompt)
        }
        notifyListeners(snap)
    }

    fun clearCredentialPrompt() {
        val snap = synchronized(lock) {
            activePrompt = null
            Snapshot(currentMode, currentDetail, isMuted, cards.toList(), null)
        }
        notifyListeners(snap)
    }

    fun clearCards() {
        val snap = synchronized(lock) {
            cards.clear()
            Snapshot(currentMode, currentDetail, isMuted, emptyList(), activePrompt)
        }
        notifyListeners(snap)
    }

    fun getSnapshot(): Snapshot = synchronized(lock) {
        Snapshot(currentMode, currentDetail, isMuted, cards.toList(), activePrompt)
    }

    fun addListener(listener: Listener) {
        listeners.add(listener)
        val snap = getSnapshot()
        mainHandler.post { listener.onSnapshotChanged(snap) }
    }

    fun removeListener(listener: Listener) {
        listeners.remove(listener)
    }

    private fun notifyListeners(snap: Snapshot) {
        mainHandler.post {
            for (l in listeners) {
                try {
                    l.onSnapshotChanged(snap)
                } catch (_: Exception) {
                }
            }
        }
    }
}
