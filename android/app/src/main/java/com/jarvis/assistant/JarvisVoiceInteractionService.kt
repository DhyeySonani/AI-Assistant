package com.jarvis.assistant

import android.content.Intent
import android.os.Bundle
import android.service.voice.VoiceInteractionService
import android.service.voice.VoiceInteractionSession
import android.service.voice.VoiceInteractionSessionService
import androidx.core.content.ContextCompat

/**
 * Triggered when user long-presses Power button after setting Jarvis as Default Digital Assistant.
 */
class JarvisVoiceInteractionService : VoiceInteractionService() {
    override fun onReady() {
        super.onReady()
        val svc = Intent(this, AssistantForegroundService::class.java).apply {
            action = AssistantForegroundService.ACTION_START
        }
        ContextCompat.startForegroundService(this, svc)
    }
}

class JarvisVoiceInteractionSessionService : VoiceInteractionSessionService() {
    override fun onNewSession(args: Bundle?): VoiceInteractionSession {
        return object : VoiceInteractionSession(this) {
            override fun onShow(args: Bundle?, showFlags: Int) {
                super.onShow(args, showFlags)
                val svc = Intent(context, AssistantForegroundService::class.java).apply {
                    action = AssistantForegroundService.ACTION_RESTART
                }
                ContextCompat.startForegroundService(context, svc)

                val launchMain = Intent(context, MainActivity::class.java).apply {
                    addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP)
                    action = AssistantForegroundService.ACTION_RESTART
                }
                context.startActivity(launchMain)
                finish()
            }
        }
    }
}
