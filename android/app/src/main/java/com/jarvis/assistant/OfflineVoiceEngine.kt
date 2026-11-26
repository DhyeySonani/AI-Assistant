package com.jarvis.assistant

import android.annotation.SuppressLint
import android.content.Context
import android.content.Intent
import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.AudioTrack
import android.media.MediaRecorder
import android.provider.Settings
import android.speech.tts.TextToSpeech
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
            """^\s*(?:hey|ok|okay|hi|hello)?[\s,]*(?:jarvis|jarvish|jarves|jervis|jarviz)\b[\s,.:;!?-]*""",
            RegexOption.IGNORE_CASE
        )
    }

    private val running = AtomicBoolean(false)
    private val speaking = AtomicBoolean(false)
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

    fun start() {
        if (!running.compareAndSet(false, true)) return

        systemTts = TextToSpeech(context.applicationContext) { status ->
            systemTtsReady = (status == TextToSpeech.SUCCESS)
        }

        worker.execute {
            try {
                onStatusUpdate("Loading offline Whisper, Silero VAD, and Piper ONNX...")
                val am = context.assets
                if (MobileModelManager.hasSpeechModels(context)) {
                    vad = Vad(
                        assetManager = am,
                        config = VadModelConfig(
                            sileroVadModelConfig = SileroVadModelConfig(
                                model = "mobile_models/silero_vad.int8.onnx",
                                threshold = 0.40f,
                                minSilenceDuration = 0.55f,
                                minSpeechDuration = 0.25f,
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
                                    encoder = "mobile_models/whisper-small/encoder.int8.onnx",
                                    decoder = "mobile_models/whisper-small/decoder.int8.onnx",
                                    language = "",
                                    task = "transcribe",
                                ),
                                tokens = "mobile_models/whisper-small/tokens.txt",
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
                val readyMsg = buildString {
                    append("Offline AI Ready — Say 'Jarvis'")
                    if (whisper == null) append(" (mic speech models missing)")
                    if (hasNllb) append(" • NLLB-200 loaded on demand")
                }
                onStatusUpdate(readyMsg)
                if (vad != null && whisper != null) {
                    startAudioLoop()
                }
            } catch (t: Throwable) {
                onStatusUpdate("Offline voice init error: ${t.message}")
            }
        }
    }

    @SuppressLint("MissingPermission")
    private fun startAudioLoop() {
        recordThread = Thread({
            val minBuf = AudioRecord.getMinBufferSize(
                SAMPLE_RATE,
                AudioFormat.CHANNEL_IN_MONO,
                AudioFormat.ENCODING_PCM_16BIT,
            ).coerceAtLeast(VAD_WINDOW_SAMPLES * 4)

            val recorder = try {
                AudioRecord(
                    MediaRecorder.AudioSource.VOICE_RECOGNITION,
                    SAMPLE_RATE,
                    AudioFormat.CHANNEL_IN_MONO,
                    AudioFormat.ENCODING_PCM_16BIT,
                    minBuf * 2,
                )
            } catch (e: SecurityException) {
                onStatusUpdate("Microphone permission required for offline wake word.")
                running.set(false)
                return@Thread
            }

            if (recorder.state != AudioRecord.STATE_INITIALIZED) {
                onStatusUpdate("AudioRecord failed to initialize.")
                recorder.release()
                running.set(false)
                return@Thread
            }

            val pcmShort = ShortArray(VAD_WINDOW_SAMPLES)
            val pcmFloat = FloatArray(VAD_WINDOW_SAMPLES)
            recorder.startRecording()
            try {
                while (running.get()) {
                    val read = recorder.read(pcmShort, 0, VAD_WINDOW_SAMPLES)
                    if (read <= 0) continue

                    val now = System.currentTimeMillis()
                    if (speaking.get() || now < suppressUntilMs) {
                        continue
                    }

                    val activeVad = vad ?: break
                    val len = read
                    val chunk = if (len == VAD_WINDOW_SAMPLES) {
                        for (i in 0 until len) pcmFloat[i] = pcmShort[i] / 32768.0f
                        pcmFloat
                    } else {
                        FloatArray(len) { i -> pcmShort[i] / 32768.0f }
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
            playWakeBeep()
            speak("Yes, I am listening.", "en")
            onStatusUpdate("Awake — listening for command")
            return
        }

        dispatchTextCommand(stripped, detectedLang)
    }

    fun processManualText(text: String) {
        val clean = text.trim()
        if (clean.isEmpty()) return
        worker.execute {
            dispatchTextCommand(clean, "en")
        }
    }

    private fun dispatchTextCommand(text: String, whisperLang: String) {
        try {
            val py = Python.getInstance()
            val mod = py.getModule("android_entry")
            val jsonStr = mod.callAttr(
                "process_voice_command",
                text,
                whisperLang,
                lastSourceNllbLang,
            ).toString()
            val cmd = JSONObject(jsonStr)
            val action = cmd.optString("action", "chat")
            val reply = cmd.optString("reply", "")
            val replyLang = cmd.optString("reply_lang", "en")

            when (action) {
                "sleep" -> {
                    activeUntilMs = 0L
                    speak(reply.ifEmpty { "Going back to wake word standby." }, "en")
                    onStatusUpdate("Standby — Say 'Jarvis'")
                }
                "translate" -> {
                    val sourceText = cmd.optString("source_text", text)
                    val srcNllb = cmd.optString("src_nllb", "eng_Latn")
                    val tgtNllb = cmd.optString("tgt_nllb", "hin_Deva")
                    val tgtShort = cmd.optString("tgt_short", "hi")
                    val tgtLabel = cmd.optString("tgt_label", tgtShort)

                    if (!MobileModelManager.hasNllbModels(context)) {
                        speak("Offline NLLB translation model is not bundled in this build.", "en")
                        return
                    }
                    onStatusUpdate("Translating to $tgtLabel offline...")
                    val translated = translator.translate(sourceText, srcNllb, tgtNllb) { msg ->
                        onStatusUpdate(msg)
                    }
                    lastSourceNllbLang = srcNllb
                    onTranscriptUpdate("Translated ($tgtLabel): $translated")
                    speak(translated, tgtShort)
                    onStatusUpdate("Translated ($tgtLabel) — Listening")
                }
                "wifi_settings" -> {
                    openAndroidSettings(Settings.ACTION_WIFI_SETTINGS)
                    speak(reply.ifEmpty { "Opening Wi-Fi settings." }, "en")
                }
                "bluetooth_settings" -> {
                    openAndroidSettings(Settings.ACTION_BLUETOOTH_SETTINGS)
                    speak(reply.ifEmpty { "Opening Bluetooth settings." }, "en")
                }
                "open_app" -> {
                    val pkgHint = cmd.optString("app_query", "")
                    val launched = launchInstalledAppByName(pkgHint)
                    val spoken = if (launched) {
                        "Opening $pkgHint"
                    } else {
                        "Could not find installed app $pkgHint"
                    }
                    onTranscriptUpdate(spoken)
                    speak(spoken, "en")
                }
                else -> {
                    val finalReply = reply.ifEmpty { "Heard: $text" }
                    onTranscriptUpdate("Jarvis: $finalReply")
                    speak(finalReply, replyLang)
                }
            }
        } catch (t: Throwable) {
            onStatusUpdate("Command error: ${t.message}")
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
