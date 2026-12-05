package com.jarvis.assistant

import android.Manifest
import android.annotation.SuppressLint
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.AudioTrack
import android.media.MediaRecorder
import android.provider.Settings
import android.speech.tts.TextToSpeech
import androidx.core.content.ContextCompat
import com.chaquo.python.Python
import com.k2fsa.sherpa.onnx.FeatureConfig
import com.k2fsa.sherpa.onnx.OfflineModelConfig
import com.k2fsa.sherpa.onnx.OfflineRecognizer
import com.k2fsa.sherpa.onnx.OfflineRecognizerConfig
import com.k2fsa.sherpa.onnx.OfflineTts
import com.k2fsa.sherpa.onnx.OfflineTtsConfig
import com.k2fsa.sherpa.onnx.OfflineTtsModelConfig
import com.k2fsa.sherpa.onnx.OfflineTtsVitsModelConfig
import com.k2fsa.sherpa.onnx.OfflineWhisperModelConfig
import com.k2fsa.sherpa.onnx.SileroVadModelConfig
import com.k2fsa.sherpa.onnx.Vad
import com.k2fsa.sherpa.onnx.VadModelConfig
import org.json.JSONObject
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicBoolean
import kotlin.math.PI
import kotlin.math.sin

class OfflineVoiceEngine(
    private val context: Context,
    private val onStatusUpdate: (String) -> Unit,
    private val onTranscriptUpdate: (String) -> Unit,
) {
    companion object {
        private const val SAMPLE_RATE = 16000
        private const val VAD_WINDOW_SAMPLES = 512
        private const val AWAKE_WINDOW_MS = 20_000L
        private val WAKE_REGEX = Regex(
            """\b(?:(?:hey|ok|okay|hi|hello)[\s,]+)?(?:jarvis|jarvish|jarves|jervis|javis|jarviz|charvis|garvis|jarvus|travis|javas|java's|jarv\s+is|jar\s+is|jadwis|jardis|jeremy)\b[\s,.:;!?-]*""",
            RegexOption.IGNORE_CASE
        )
        private val FALLBACK_LANGS = mapOf(
            "english" to Triple("en", "eng_Latn", "English"),
            "hindi" to Triple("hi", "hin_Deva", "Hindi"),
            "gujarati" to Triple("gu", "guj_Gujr", "Gujarati"),
            "spanish" to Triple("es", "spa_Latn", "Spanish"),
            "french" to Triple("fr", "fra_Latn", "French"),
            "german" to Triple("de", "deu_Latn", "German"),
            "tamil" to Triple("ta", "tam_Taml", "Tamil"),
            "telugu" to Triple("te", "tel_Telu", "Telugu"),
            "marathi" to Triple("mr", "mar_Deva", "Marathi"),
            "bengali" to Triple("bn", "ben_Beng", "Bengali"),
            "japanese" to Triple("ja", "jpn_Jpan", "Japanese"),
            "arabic" to Triple("ar", "arb_Arab", "Arabic"),
        )
    }

    private val running = AtomicBoolean(false)
    private val speaking = AtomicBoolean(false)
    private val muted = AtomicBoolean(false)
    @Volatile
    private var suppressUntilMs = 0L
    @Volatile
    private var activeUntilMs = 0L
    @Volatile
    private var lastSourceNllbLang = "eng_Latn"

    private val worker = Executors.newSingleThreadExecutor()
    private val translator = NllbOnnxTranslator(context)

    private var vad: Vad? = null
    private var whisper: OfflineRecognizer? = null
    private var piperEn: OfflineTts? = null
    private var systemTts: TextToSpeech? = null
    @Volatile
    private var systemTtsReady = false

    private var recordThread: Thread? = null

    private fun reportStatus(mode: String, detail: String) {
        AssistantStateBus.setStatus(mode, detail, muted.get())
        onStatusUpdate(detail)
    }

    fun start() {
        if (!running.compareAndSet(false, true)) return

        systemTts = TextToSpeech(context.applicationContext) { status ->
            systemTtsReady = (status == TextToSpeech.SUCCESS)
        }

        reportStatus("IDLE", "Foreground ready — starting Jarvis in background...")
        worker.execute {
            try {
                android.os.Process.setThreadPriority(android.os.Process.THREAD_PRIORITY_BACKGROUND)
                Thread.sleep(500L)
            } catch (_: Throwable) {
            }
            try {
                val am = context.assets
                if (MobileModelManager.hasSpeechModels(context)) {
                    vad = Vad(
                        assetManager = am,
                        config = VadModelConfig(
                            sileroVadModelConfig = SileroVadModelConfig(
                                model = "mobile_models/silero_vad.int8.onnx",
                                threshold = 0.38f,
                                minSilenceDuration = 0.55f,
                                minSpeechDuration = 0.22f,
                                windowSize = VAD_WINDOW_SAMPLES,
                                maxSpeechDuration = 12.0f,
                            ),
                            sampleRate = SAMPLE_RATE,
                            numThreads = 1,
                        ),
                    )
                    whisper = OfflineRecognizer(
                        assetManager = am,
                        config = OfflineRecognizerConfig(
                            featConfig = FeatureConfig(sampleRate = SAMPLE_RATE, featureDim = 80),
                            modelConfig = OfflineModelConfig(
                                whisper = OfflineWhisperModelConfig(
                                    encoder = "mobile_models/whisper-medium/encoder.int8.onnx",
                                    decoder = "mobile_models/whisper-medium/decoder.int8.onnx",
                                    language = "",
                                    task = "transcribe",
                                ),
                                tokens = "mobile_models/whisper-medium/tokens.txt",
                                numThreads = 2,
                                modelType = "whisper",
                            ),
                        ),
                    )
                }

                if (MobileModelManager.hasPiperModels(context)) {
                    piperEn = OfflineTts(
                        assetManager = am,
                        config = OfflineTtsConfig(
                            model = OfflineTtsModelConfig(
                                vits = OfflineTtsVitsModelConfig(
                                    model = "mobile_models/piper-en/model.onnx",
                                    lexicon = "mobile_models/piper-en/lexicon.txt",
                                    tokens = "mobile_models/piper-en/tokens.txt",
                                ),
                                numThreads = 2,
                            )
                        ),
                    )
                }

                val hasNllb = MobileModelManager.hasNllbModels(context)
                if (vad != null && whisper != null) {
                    val standbyText = if (hasNllb) {
                        "PASSIVE MODE — SAY 'JARVIS' (NLLB READY)"
                    } else {
                        "PASSIVE MODE — SAY 'JARVIS'"
                    }
                    reportStatus("IDLE", standbyText)
                    AssistantStateBus.addCard(
                        "Offline Voice Engine Ready",
                        "Silero VAD + Whisper Small INT8${if (piperEn != null) " + Piper TTS" else ""}${if (hasNllb) " + NLLB-200" else ""} initialized. Say 'Jarvis' or tap Wake anytime.",
                        isUser = false
                    )
                    startAudioLoop()
                } else {
                    reportStatus("PAUSED", "Offline speech models missing in APK")
                    AssistantStateBus.addCard(
                        "Offline Speech Models Missing",
                        "Mic wake-word & Whisper speech models were not bundled in this APK (for example, a stub debug build). Install the CI release APK with mobile_models bundled, or type commands below.",
                        isUser = false
                    )
                    running.set(false)
                }
            } catch (t: Throwable) {
                reportStatus("PAUSED", "Offline voice init error: ${t.message}")
                AssistantStateBus.addCard(
                    "Voice Engine Error",
                    "Failed to initialize offline speech engine: ${t.message ?: t.javaClass.simpleName}",
                    isUser = false
                )
                running.set(false)
            }
        }
    }

    fun wakeNow() {
        muted.set(false)
        activeUntilMs = System.currentTimeMillis() + AWAKE_WINDOW_MS
        reportStatus("LISTENING", "LISTENING — SPEAK COMMAND")
        worker.execute {
            playWakeBeep()
        }
    }

    fun toggleMute() {
        val nowMuted = !muted.get()
        muted.set(nowMuted)
        if (nowMuted) {
            activeUntilMs = 0L
            reportStatus("PAUSED", "MUTED — TAP MIC TO RESUME")
        } else {
            val isAwake = System.currentTimeMillis() < activeUntilMs
            if (isAwake) {
                reportStatus("LISTENING", "LISTENING — SPEAK COMMAND")
            } else {
                reportStatus("IDLE", "PASSIVE MODE — SAY 'JARVIS'")
            }
        }
    }

    @SuppressLint("MissingPermission")
    private fun createAudioRecorder(minBuf: Int): AudioRecord? {
        val sources = listOf(
            MediaRecorder.AudioSource.VOICE_RECOGNITION,
            MediaRecorder.AudioSource.MIC,
        )
        for (src in sources) {
            val candidate = try {
                AudioRecord(
                    src,
                    SAMPLE_RATE,
                    AudioFormat.CHANNEL_IN_MONO,
                    AudioFormat.ENCODING_PCM_16BIT,
                    minBuf * 2,
                )
            } catch (_: SecurityException) {
                return null
            } catch (_: IllegalArgumentException) {
                null
            }
            if (candidate != null) {
                if (candidate.state == AudioRecord.STATE_INITIALIZED) {
                    return candidate
                }
                try {
                    candidate.release()
                } catch (_: Exception) {
                }
            }
        }
        return null
    }

    private fun startAudioLoop() {
        if (ContextCompat.checkSelfPermission(context, Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
            reportStatus("PAUSED", "Microphone permission required — tap Allow")
            running.set(false)
            return
        }

        recordThread = Thread({
            try {
                android.os.Process.setThreadPriority(android.os.Process.THREAD_PRIORITY_AUDIO)
            } catch (_: Throwable) {
            }
            val minBuf = AudioRecord.getMinBufferSize(
                SAMPLE_RATE,
                AudioFormat.CHANNEL_IN_MONO,
                AudioFormat.ENCODING_PCM_16BIT,
            ).coerceAtLeast(VAD_WINDOW_SAMPLES * 4)

            val recorder = createAudioRecorder(minBuf)
            if (recorder == null) {
                reportStatus("PAUSED", "Microphone unavailable or permission denied")
                AssistantStateBus.addCard(
                    "Microphone Unavailable",
                    "Could not open Android AudioRecord. Grant Microphone permission and tap Mic/Restart.",
                    isUser = false
                )
                running.set(false)
                return@Thread
            }

            val pcmShort = ShortArray(VAD_WINDOW_SAMPLES)
            val pcmFloat = FloatArray(VAD_WINDOW_SAMPLES)
            try {
                recorder.startRecording()
            } catch (t: Throwable) {
                reportStatus("PAUSED", "Recording start failed: ${t.message}")
                recorder.release()
                running.set(false)
                return@Thread
            }

            try {
                while (running.get()) {
                    val read = recorder.read(pcmShort, 0, VAD_WINDOW_SAMPLES)
                    if (read <= 0) continue

                    val now = System.currentTimeMillis()
                    if (muted.get() || speaking.get() || now < suppressUntilMs) {
                        continue
                    }

                    val activeVad = vad ?: break
                    val chunk = if (read == VAD_WINDOW_SAMPLES) {
                        for (i in 0 until read) pcmFloat[i] = pcmShort[i] / 32768.0f
                        pcmFloat
                    } else {
                        FloatArray(read) { i -> pcmShort[i] / 32768.0f }
                    }
                    activeVad.acceptWaveform(chunk)

                    while (!activeVad.empty() && running.get()) {
                        val seg = activeVad.front()
                        activeVad.pop()
                        handleSpeechSegment(seg.samples)
                    }
                }
            } finally {
                try {
                    recorder.stop()
                } catch (_: Exception) {
                }
                recorder.release()
            }
        }, "JarvisOfflineAudio").apply {
            isDaemon = true
            start()
        }
    }

    private fun handleSpeechSegment(samples: FloatArray) {
        if (samples.size < SAMPLE_RATE / 5) return
        val rec = whisper ?: return
        val stream = rec.createStream()
        val text: String
        val detectedLang: String
        try {
            stream.acceptWaveform(samples, SAMPLE_RATE)
            rec.decode(stream)
            val res = rec.getResult(stream)
            text = res.text.trim()
            detectedLang = res.lang.trim()
        } finally {
            stream.release()
        }
        if (text.isEmpty()) return

        onTranscriptUpdate("Heard [$detectedLang]: $text")
        val now = System.currentTimeMillis()
        val hasWakeWord = WAKE_REGEX.containsMatchIn(text)
        val isAwake = hasWakeWord || now < activeUntilMs

        if (!isAwake) {
            return
        }

        activeUntilMs = now + AWAKE_WINDOW_MS
        val stripped = if (hasWakeWord) WAKE_REGEX.replaceFirst(text, "").trim() else text

        if (stripped.isEmpty()) {
            reportStatus("LISTENING", "LISTENING — HOW CAN I HELP?")
            AssistantStateBus.addCard("Wake Word Detected", "Yes, I am listening.", isUser = false)
            playWakeBeep()
            speak("Yes, I am listening.", "en")
            if (!muted.get()) {
                reportStatus("LISTENING", "LISTENING — SPEAK COMMAND")
            }
            return
        }

        AssistantStateBus.addCard("You Said", stripped, isUser = true)
        dispatchTextCommand(stripped, detectedLang)
    }

    fun processManualText(text: String) {
        val clean = text.trim()
        if (clean.isEmpty()) return
        AssistantStateBus.addCard("You Asked", clean, isUser = true)
        worker.execute {
            dispatchTextCommand(clean, "en")
        }
    }

    private fun resolveCommandJson(text: String, whisperLang: String): JSONObject {
        try {
            if (Python.isStarted()) {
                val py = Python.getInstance()
                val mod = py.getModule("android_entry")
                val jsonStr = mod.callAttr(
                    "process_voice_command",
                    text,
                    whisperLang,
                    lastSourceNllbLang,
                ).toString()
                return JSONObject(jsonStr)
            }
        } catch (_: Throwable) {
        }
        return routeOfflineFallback(text)
    }

    private fun routeOfflineFallback(text: String): JSONObject {
        val clean = text.trim()
        val lower = clean.lowercase(Locale.ROOT).replace(Regex("""[^\w\s]"""), "").trim()
        if (lower in setOf("stop", "exit", "quit", "sleep", "go to sleep", "goodbye")) {
            return JSONObject().put("action", "sleep").put("reply", "Standing by. Say Jarvis anytime.")
        }
        if ("wifi" in lower || "wi fi" in lower || "wlan" in lower) {
            return JSONObject().put("action", "wifi_settings").put("reply", "Opening Wi-Fi settings.")
        }
        if ("bluetooth" in lower) {
            return JSONObject().put("action", "bluetooth_settings").put("reply", "Opening Bluetooth settings.")
        }
        if ("time" in lower || "clock" in lower) {
            val now = SimpleDateFormat("h:mm a", Locale.getDefault()).format(Date())
            return JSONObject().put("action", "chat").put("reply", "The current time is $now.").put("reply_lang", "en")
        }
        if ("date" in lower || "today" in lower) {
            val today = SimpleDateFormat("EEEE, MMMM d, yyyy", Locale.getDefault()).format(Date())
            return JSONObject().put("action", "chat").put("reply", "Today is $today.").put("reply_lang", "en")
        }
        for ((name, triple) in FALLBACK_LANGS) {
            val re = Regex("""\b(?:to|into|in)\s+$name\s*[.?!]*$""", RegexOption.IGNORE_CASE)
            if (re.containsMatchIn(clean)) {
                var body = re.replace(clean, "").trim()
                body = body.replace(Regex("""^\s*(?:please\s+)?(?:translate|how do you say|say)\s+""", RegexOption.IGNORE_CASE), "").trim()
                body = body.trim('"', '\'', '“', '”', '‘', '’')
                if (body.isNotEmpty()) {
                    return JSONObject()
                        .put("action", "translate")
                        .put("source_text", body)
                        .put("src_nllb", lastSourceNllbLang)
                        .put("tgt_nllb", triple.second)
                        .put("tgt_short", triple.first)
                        .put("tgt_label", triple.third)
                }
            }
        }
        val appMatch = Regex("""^\s*(?:open|launch|start)\s+(.+)$""", RegexOption.IGNORE_CASE).find(lower)
        if (appMatch != null) {
            return JSONObject().put("action", "open_app").put("app_query", appMatch.groupValues[1].trim())
        }
        return JSONObject()
            .put("action", "chat")
            .put("reply", "Heard: \"$clean\". Try 'translate hello to Hindi', 'what time is it', or 'open Settings'.")
            .put("reply_lang", "en")
    }

    private fun dispatchTextCommand(text: String, whisperLang: String) {
        reportStatus("THINKING", "THINKING...")
        try {
            val cmd = resolveCommandJson(text, whisperLang)
            val action = cmd.optString("action", "chat")
            val reply = cmd.optString("reply", "")
            val replyLang = cmd.optString("reply_lang", "en")

            when (action) {
                "sleep" -> {
                    activeUntilMs = 0L
                    val msg = reply.ifEmpty { "Going back to wake word standby." }
                    AssistantStateBus.addCard("Standby", msg, isUser = false)
                    speak(msg, "en")
                    reportStatus(if (muted.get()) "PAUSED" else "IDLE", if (muted.get()) "MUTED" else "PASSIVE MODE — SAY 'JARVIS'")
                }
                "translate" -> {
                    val sourceText = cmd.optString("source_text", text)
                    val srcNllb = cmd.optString("src_nllb", "eng_Latn")
                    val tgtNllb = cmd.optString("tgt_nllb", "hin_Deva")
                    val tgtShort = cmd.optString("tgt_short", "hi")
                    val tgtLabel = cmd.optString("tgt_label", tgtShort)

                    if (!MobileModelManager.hasNllbModels(context)) {
                        val msg = "Offline NLLB translation model is not bundled in this build."
                        AssistantStateBus.addCard("Translation Unavailable", msg, isUser = false)
                        speak(msg, "en")
                        restorePostActionStatus()
                        return
                    }
                    reportStatus("THINKING", "Translating to $tgtLabel offline...")
                    val translated = translator.translate(sourceText, srcNllb, tgtNllb) { msg ->
                        reportStatus("THINKING", msg)
                    }
                    lastSourceNllbLang = srcNllb
                    onTranscriptUpdate("Translated ($tgtLabel): $translated")
                    AssistantStateBus.addCard("Offline Translation ($tgtLabel)", translated, isUser = false)
                    speak(translated, tgtShort)
                    restorePostActionStatus()
                }
                "wifi_settings" -> {
                    val msg = reply.ifEmpty { "Opening Wi-Fi settings." }
                    AssistantStateBus.addCard("Device Action", msg, isUser = false)
                    openAndroidSettings(Settings.ACTION_WIFI_SETTINGS)
                    speak(msg, "en")
                    restorePostActionStatus()
                }
                "bluetooth_settings" -> {
                    val msg = reply.ifEmpty { "Opening Bluetooth settings." }
                    AssistantStateBus.addCard("Device Action", msg, isUser = false)
                    openAndroidSettings(Settings.ACTION_BLUETOOTH_SETTINGS)
                    speak(msg, "en")
                    restorePostActionStatus()
                }
                "open_app" -> {
                    val pkgHint = cmd.optString("app_query", "")
                    val launched = launchInstalledAppByName(pkgHint)
                    val spoken = if (launched) {
                        "Opening $pkgHint"
                    } else {
                        "Could not find installed app '$pkgHint'"
                    }
                    onTranscriptUpdate(spoken)
                    AssistantStateBus.addCard("App Launcher", spoken, isUser = false)
                    speak(spoken, "en")
                    restorePostActionStatus()
                }
                else -> {
                    val finalReply = reply.ifEmpty { "Heard: $text" }
                    onTranscriptUpdate("Jarvis: $finalReply")
                    AssistantStateBus.addCard("Assistant Response", finalReply, isUser = false)
                    speak(finalReply, replyLang)
                    restorePostActionStatus()
                }
            }
        } catch (t: Throwable) {
            AssistantStateBus.addCard("Command Error", t.message ?: "Unknown error", isUser = false)
            reportStatus("PAUSED", "Command error: ${t.message}")
        }
    }

    private fun restorePostActionStatus() {
        when {
            muted.get() -> reportStatus("PAUSED", "MUTED — TAP MIC TO RESUME")
            System.currentTimeMillis() < activeUntilMs -> reportStatus("LISTENING", "LISTENING — SPEAK COMMAND")
            else -> reportStatus("IDLE", "PASSIVE MODE — SAY 'JARVIS'")
        }
    }

    private fun openAndroidSettings(action: String) {
        try {
            val i = Intent(action).apply { addFlags(Intent.FLAG_ACTIVITY_NEW_TASK) }
            context.startActivity(i)
        } catch (_: Exception) {
            try {
                context.startActivity(
                    Intent(Settings.ACTION_SETTINGS).apply {
                        addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                    }
                )
            } catch (_: Exception) {
            }
        }
    }

    private fun launchInstalledAppByName(query: String): Boolean {
        val clean = query.lowercase(Locale.ROOT).trim()
        if (clean.isEmpty()) return false
        val pm = context.packageManager
        val mainIntent = Intent(Intent.ACTION_MAIN, null).apply {
            addCategory(Intent.CATEGORY_LAUNCHER)
        }
        val apps = pm.queryIntentActivities(mainIntent, 0)
        for (info in apps) {
            val label = info.loadLabel(pm).toString().lowercase(Locale.ROOT)
            val pkg = info.activityInfo.packageName.lowercase(Locale.ROOT)
            if (label == clean || label.contains(clean) || pkg.contains(clean)) {
                val launch = pm.getLaunchIntentForPackage(info.activityInfo.packageName) ?: continue
                launch.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                context.startActivity(launch)
                return true
            }
        }
        return false
    }

    fun speak(text: String, langCode: String = "en") {
        val clean = text.trim()
        if (clean.isEmpty()) return
        speaking.set(true)
        reportStatus("SPEAKING", "SPEAKING")
        try {
            val usePiper = langCode.startsWith("en", ignoreCase = true) && piperEn != null
            if (usePiper) {
                val tts = piperEn!!
                val audio = tts.generate(text = clean, sid = 0, speed = 1.0f)
                if (audio.samples.isNotEmpty()) {
                    playFloatPcm(audio.samples, audio.sampleRate)
                    return
                }
            }
            if (systemTtsReady && systemTts != null) {
                val tts = systemTts!!
                tts.language = Locale.forLanguageTag(langCode)
                tts.speak(clean, TextToSpeech.QUEUE_FLUSH, null, "jarvis_tts")
                Thread.sleep((clean.length * 65L).coerceIn(700L, 6000L))
            }
        } catch (_: Exception) {
        } finally {
            vad?.clear()
            suppressUntilMs = System.currentTimeMillis() + 350L
            speaking.set(false)
        }
    }

    private fun playFloatPcm(samples: FloatArray, sampleRate: Int) {
        val pcm16 = ShortArray(samples.size) { i ->
            (samples[i].coerceIn(-1.0f, 1.0f) * 32767.0f).toInt().toShort()
        }
        val track = AudioTrack.Builder()
            .setAudioAttributes(
                AudioAttributes.Builder()
                    .setUsage(AudioAttributes.USAGE_ASSISTANT)
                    .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
                    .build()
            )
            .setAudioFormat(
                AudioFormat.Builder()
                    .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                    .setSampleRate(sampleRate)
                    .setChannelMask(AudioFormat.CHANNEL_OUT_MONO)
                    .build()
            )
            .setBufferSizeInBytes((pcm16.size * 2).coerceAtLeast(sampleRate))
            .setTransferMode(AudioTrack.MODE_STATIC)
            .build()
        try {
            track.write(pcm16, 0, pcm16.size)
            track.play()
            val durationMs = (pcm16.size * 1000L) / sampleRate.coerceAtLeast(1)
            Thread.sleep(durationMs + 120L)
        } finally {
            try {
                track.stop()
            } catch (_: Exception) {
            }
            track.release()
        }
    }

    private fun playWakeBeep() {
        val sr = 16000
        val count = (sr * 0.14).toInt()
        val tone = FloatArray(count) { i ->
            (0.20 * sin(2.0 * PI * 880.0 * i / sr)).toFloat()
        }
        playFloatPcm(tone, sr)
    }

    fun stop() {
        running.set(false)
        recordThread?.interrupt()
        recordThread = null
        worker.execute {
            vad?.release()
            vad = null
            whisper?.release()
            whisper = null
            piperEn?.release()
            piperEn = null
            translator.unload()
        }
        try {
            systemTts?.stop()
            systemTts?.shutdown()
        } catch (_: Exception) {
        }
        worker.shutdown()
    }
}
