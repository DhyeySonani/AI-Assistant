import AVFoundation
import Combine
import Foundation
import SherpaOnnx

public final class OfflineVoiceEngine: ObservableObject {
    @Published public private(set) var statusText = "Initializing offline AI models..."
    @Published public private(set) var logLines: [String] = []
    @Published public var activePrompt: (id: UUID, deviceName: String, securityType: String, onSubmit: (String) -> Void, onCancel: () -> Void)? = nil

    public func clearLogs() {
        DispatchQueue.main.async {
            self.logLines.removeAll()
        }
    }

    private static let sampleRate: Double = 16000.0
    private static let wakePattern = #"\b(?:(?:hey|ok|okay|hi|hello)[\s,]+)?(?:jarvis|jarvish|jarves|jervis|javis|jarviz|charvis|garvis|jarvus|travis|javas|java's|jarv\s+is|jar\s+is|jadwis|jardis|jeremy)\b[\s,.:;!?-]*"#

    private static let languageMap: [String: (short: String, nllb: String, label: String)] = [
        "english": ("en", "eng_Latn", "English"),
        "hindi": ("hi", "hin_Deva", "Hindi"),
        "gujarati": ("gu", "guj_Gujr", "Gujarati"),
        "french": ("fr", "fra_Latn", "French"),
        "spanish": ("es", "spa_Latn", "Spanish"),
        "german": ("de", "deu_Latn", "German"),
        "japanese": ("ja", "jpn_Jpan", "Japanese"),
        "chinese": ("zh", "zho_Hans", "Chinese"),
        "arabic": ("ar", "arb_Arab", "Arabic"),
        "marathi": ("mr", "mar_Deva", "Marathi"),
        "tamil": ("ta", "tam_Taml", "Tamil"),
        "telugu": ("te", "tel_Telu", "Telugu"),
        "bengali": ("bn", "ben_Beng", "Bengali"),
        "punjabi": ("pa", "pan_Guru", "Punjabi"),
        "urdu": ("ur", "urd_Arab", "Urdu"),
        "russian": ("ru", "rus_Cyrl", "Russian"),
        "portuguese": ("pt", "por_Latn", "Portuguese"),
        "italian": ("it", "ita_Latn", "Italian"),
        "korean": ("ko", "kor_Hang", "Korean"),
    ]

    private let workerQueue = DispatchQueue(label: "com.jarvis.ios.offlinevoice", qos: .utility)
    private let translator = NllbOnnxTranslator()
    private let synth = AVSpeechSynthesizer()

    private var vad: SherpaOnnxVoiceActivityDetectorWrapper?
    private var whisper: SherpaOnnxOfflineRecognizer?
    private var piperEn: SherpaOnnxOfflineTtsWrapper?

    private var audioEngine: AVAudioEngine?
    private var playerNode: AVAudioPlayerNode?
    private var playerSampleRate: Double = 22050.0
    private var isSpeaking = false
    private var suppressUntil = Date.distantPast
    private var activeUntil = Date.distantPast
    private var lastSrcNllb = "eng_Latn"
    private var started = false

    public init() {}

    public func start() {
        guard !started else { return }
        started = true
        workerQueue.async { [weak self] in
            self?.initializeModelsAndAudio()
        }
    }

    public func stop() {
        audioEngine?.inputNode.removeTap(onBus: 0)
        audioEngine?.stop()
        audioEngine = nil
        started = false
    }

    public func processManualText(_ text: String) {
        let clean = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !clean.isEmpty else { return }
        appendLog("User: \(clean)")
        workerQueue.async { [weak self] in
            self?.routeCommand(clean, whisperLang: "en")
        }
    }

    private func updateStatus(_ msg: String) {
        DispatchQueue.main.async {
            self.statusText = msg
        }
    }

    private func appendLog(_ line: String) {
        DispatchQueue.main.async {
            self.logLines.append(line)
            if self.logLines.count > 100 {
                self.logLines.removeFirst()
            }
        }
    }

    private func initializeModelsAndAudio() {
        updateStatus("Loading offline Silero VAD, Whisper Small INT8, & Piper...")

        if MobileModelPaths.hasSpeechModels(),
           let vadURL = MobileModelPaths.fileURL("silero_vad.int8.onnx"),
           let encURL = MobileModelPaths.fileURL("whisper-medium/encoder.int8.onnx"),
           let decURL = MobileModelPaths.fileURL("whisper-medium/decoder.int8.onnx"),
           let tokURL = MobileModelPaths.fileURL("whisper-medium/tokens.txt") {
            let silero = sherpaOnnxSileroVadModelConfig(
                model: vadURL.path,
                threshold: 0.40,
                minSilenceDuration: 0.55,
                minSpeechDuration: 0.25,
                windowSize: 512,
                maxSpeechDuration: 12.0
            )
            var vadCfg = sherpaOnnxVadModelConfig(sileroVad: silero, sampleRate: 16000, numThreads: 1)
            vad = SherpaOnnxVoiceActivityDetectorWrapper(config: &vadCfg, buffer_size_in_seconds: 60)

            let feat = sherpaOnnxFeatureConfig(sampleRate: 16000, featureDim: 80)
            let wCfg = sherpaOnnxOfflineWhisperModelConfig(
                encoder: encURL.path,
                decoder: decURL.path,
                language: "",
                task: "transcribe"
            )
            let mCfg = sherpaOnnxOfflineModelConfig(
                tokens: tokURL.path,
                whisper: wCfg,
                numThreads: 2,
                modelType: "whisper"
            )
            var rCfg = sherpaOnnxOfflineRecognizerConfig(featConfig: feat, modelConfig: mCfg)
            whisper = SherpaOnnxOfflineRecognizer(config: &rCfg)
        }

        if MobileModelPaths.hasPiperModels(),
           let pModel = MobileModelPaths.fileURL("piper-en/model.onnx"),
           let pTok = MobileModelPaths.fileURL("piper-en/tokens.txt"),
           let pLex = MobileModelPaths.fileURL("piper-en/lexicon.txt") {
            let vits = sherpaOnnxOfflineTtsVitsModelConfig(
                model: pModel.path,
                lexicon: pLex.path,
                tokens: pTok.path
            )
            let mCfg = sherpaOnnxOfflineTtsModelConfig(vits: vits, numThreads: 2)
            var tCfg = sherpaOnnxOfflineTtsConfig(model: mCfg)
            piperEn = SherpaOnnxOfflineTtsWrapper(config: &tCfg)
        }

        setupAudioSessionAndMic()
    }

    private func setupAudioSessionAndMic() {
        #if os(iOS)
        do {
            let session = AVAudioSession.sharedInstance()
            try session.setCategory(
                .playAndRecord,
                mode: .voiceChat,
                options: [.defaultToSpeaker, .allowBluetooth, .mixWithOthers]
            )
            try session.setActive(true)
        } catch {
            updateStatus("Audio session setup failed: \(error.localizedDescription)")
            return
        }
        #endif

        let engine = AVAudioEngine()
        let player = AVAudioPlayerNode()
        engine.attach(player)
        let playerFormat = AVAudioFormat(
            commonFormat: .pcmFormatFloat32,
            sampleRate: 22050,
            channels: 1,
            interleaved: false
        )
        engine.connect(player, to: engine.mainMixerNode, format: playerFormat)
        playerNode = player

        if vad != nil && whisper != nil {
            let input = engine.inputNode
            let inputFmt = input.outputFormat(forBus: 0)
            let targetFmt = AVAudioFormat(
                commonFormat: .pcmFormatFloat32,
                sampleRate: Self.sampleRate,
                channels: 1,
                interleaved: false
            )!
            let converter = AVAudioConverter(from: inputFmt, to: targetFmt)

            input.installTap(onBus: 0, bufferSize: 1024, format: inputFmt) { [weak self] buffer, _ in
                guard let self, let converter else { return }
                let ratio = Self.sampleRate / inputFmt.sampleRate
                let cap = AVAudioFrameCount(Double(buffer.frameLength) * ratio + 32)
                guard let outBuf = AVAudioPCMBuffer(pcmFormat: targetFmt, frameCapacity: cap) else { return }
                var err: NSError?
                var consumed = false
                converter.convert(to: outBuf, error: &err) { _, outStatus in
                    if consumed {
                        outStatus.pointee = .noDataNow
                        return nil
                    }
                    consumed = true
                    outStatus.pointee = .haveData
                    return buffer
                }
                guard err == nil, let ptr = outBuf.floatChannelData?[0], outBuf.frameLength > 0 else { return }
                let samples = Array(UnsafeBufferPointer(start: ptr, count: Int(outBuf.frameLength)))
                self.workerQueue.async {
                    self.feedVadSamples(samples)
                }
            }
        }

        do {
            try engine.start()
            audioEngine = engine
            let nllbTag = MobileModelPaths.hasNllbModels() ? " • NLLB-200 ready" : ""
            if whisper != nil {
                updateStatus("Offline AI Ready — Say 'Jarvis'\(nllbTag)")
            } else {
                updateStatus("Audio Ready (bundle Whisper/NLLB models to enable speech)\(nllbTag)")
            }
        } catch {
            updateStatus("AudioEngine start error: \(error.localizedDescription)")
        }
    }

    private func feedVadSamples(_ samples: [Float]) {
        guard !isSpeaking, Date() >= suppressUntil, let vad else { return }
        vad.acceptWaveform(samples: samples)
        while !vad.isEmpty() {
            let segment = vad.front()
            let segSamples = segment.samples
            vad.pop()
            processSpeechSegment(segSamples)
        }
    }

    private func processSpeechSegment(_ samples: [Float]) {
        guard samples.count >= 3200, let whisper else { return }
        let res = whisper.decode(samples: samples, sampleRate: 16000)
        let text = res.text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty else { return }

        let lang = res.lang.trimmingCharacters(in: .whitespacesAndNewlines)
        appendLog("Heard [\(lang)]: \(text)")

        let wakeRange = text.range(of: Self.wakePattern, options: [.regularExpression, .caseInsensitive])
        let hasWake = wakeRange != nil
        let isAwake = hasWake || Date() < activeUntil
        guard isAwake else { return }

        activeUntil = Date().addingTimeInterval(20.0)
        let stripped = wakeRange.map { String(text[$0.upperBound...]) }?.trimmingCharacters(in: .whitespacesAndNewlines) ?? text

        if stripped.isEmpty {
            updateStatus("Awake — listening for command")
            speak("Yes, I am listening.", lang: "en")
            return
        }

        routeCommand(stripped, whisperLang: lang.isEmpty ? "en" : lang)
    }

    private func routeCommand(_ text: String, whisperLang: String) {
        let lower = text.lowercased()
            .components(separatedBy: CharacterSet.punctuationCharacters)
            .joined(separator: " ")
            .trimmingCharacters(in: .whitespacesAndNewlines)

        if ["stop", "exit", "quit", "sleep", "go to sleep", "goodbye"].contains(lower) {
            activeUntil = .distantPast
            speak("Standing by. Say Jarvis anytime.", lang: "en")
            updateStatus("Standby — Say 'Jarvis'")
            return
        }

        if let (tgt, sentence) = parseTranslationCommand(text, lower: lower) {
            guard MobileModelPaths.hasNllbModels() else {
                speak("Offline NLLB translation model is not bundled in this build.", lang: "en")
                return
            }
            let srcNllb = nllbCode(forWhisperLang: whisperLang) ?? lastSrcNllb
            updateStatus("Translating to \(tgt.label) offline...")
            do {
                let translated = try translator.translate(sentence, srcLang: srcNllb, tgtLang: tgt.nllb) { [weak self] msg in
                    self?.updateStatus(msg)
                }
                lastSrcNllb = srcNllb
                appendLog("Translated (\(tgt.label)): \(translated)")
                speak(translated, lang: tgt.short)
                updateStatus("Translated (\(tgt.label)) — Listening")
            } catch {
                appendLog("Translation error: \(error.localizedDescription)")
                updateStatus("Translation failed")
            }
            return
        }

        if lower.contains("status") || lower.contains("who are you") {
            let msg = "Jarvis Offline AI: Silero VAD, Whisper Small INT8, Piper EN TTS, and NLLB-200 ONNX."
            appendLog("Jarvis: \(msg)")
            speak(msg, lang: "en")
            return
        }

        let reply = "You said: \(text). Say 'translate hello to Hindi' anytime."
        appendLog("Jarvis: \(reply)")
        speak(reply, lang: "en")
    }

    private func parseTranslationCommand(_ original: String, lower: String) -> ((short: String, nllb: String, label: String), String)? {
        let sortedNames = Self.languageMap.keys.sorted { $0.count > $1.count }
        for name in sortedNames {
            for prep in ["to ", "into ", "in "] {
                if let range = lower.range(of: "\\b\(prep)\(name)\\b", options: .regularExpression),
                   let info = Self.languageMap[name] {
                    var sentence = original
                    if let lead = sentence.range(of: #"^\s*(?:please\s+)?(?:translate|how do you say|say)\s+"#, options: [.regularExpression, .caseInsensitive]) {
                        sentence.removeSubrange(lead)
                    }
                    let tailPattern = "\\s+(?:to|into|in)\\s+\(name)\\s*[.?!]*$"
                    if let tail = sentence.range(of: tailPattern, options: [.regularExpression, .caseInsensitive]) {
                        sentence.removeSubrange(tail)
                    }
                    let clean = sentence.trimmingCharacters(in: .whitespacesAndNewlines)
                    if !clean.isEmpty {
                        return (info, clean)
                    }
                    _ = range
                }
            }
        }
        return nil
    }

    private func nllbCode(forWhisperLang lang: String) -> String? {
        let base = lang.lowercased().split(separator: "-").first.map(String.init) ?? ""
        for (_, v) in Self.languageMap where v.short == base {
            return v.nllb
        }
        return nil
    }

    public func speak(_ text: String, lang: String = "en") {
        let clean = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !clean.isEmpty else { return }
        isSpeaking = true
        defer {
            vad?.clear()
            suppressUntil = Date().addingTimeInterval(0.35)
            isSpeaking = false
        }

        if lang.lowercased().hasPrefix("en"), let piperEn {
            let audio = piperEn.generate(text: clean, sid: 0, speed: 1.0)
            let samples = audio.samples
            let sr = Double(max(8000, audio.sampleRate))
            if !samples.isEmpty, playSamplesWithEngine(samples, sampleRate: sr) {
                return
            }
        }

        let utterance = AVSpeechUtterance(string: clean)
        utterance.voice = AVSpeechSynthesisVoice(language: lang)
        synth.speak(utterance)
        let approxSec = min(6.0, max(0.8, Double(clean.count) * 0.065))
        Thread.sleep(forTimeInterval: approxSec)
    }

    private func playSamplesWithEngine(_ samples: [Float], sampleRate: Double) -> Bool {
        guard let engine = audioEngine, let player = playerNode else { return false }
        if abs(playerSampleRate - sampleRate) > 1.0 {
            let newOutFmt = AVAudioFormat(
                commonFormat: .pcmFormatFloat32,
                sampleRate: sampleRate,
                channels: 1,
                interleaved: false
            )
            engine.disconnectNodeOutput(player)
            engine.connect(player, to: engine.mainMixerNode, format: newOutFmt)
            playerSampleRate = sampleRate
        }
        guard let srcFmt = AVAudioFormat(
            commonFormat: .pcmFormatFloat32,
            sampleRate: sampleRate,
            channels: 1,
            interleaved: false
        ) else { return false }
        guard let buf = AVAudioPCMBuffer(pcmFormat: srcFmt, frameCapacity: AVAudioFrameCount(samples.count)) else {
            return false
        }
        buf.frameLength = AVAudioFrameCount(samples.count)
        if let dst = buf.floatChannelData?[0] {
            samples.withUnsafeBufferPointer { src in
                if let base = src.baseAddress {
                    dst.update(from: base, count: samples.count)
                }
            }
        }
        if !engine.isRunning {
            try? engine.start()
        }
        let sem = DispatchSemaphore(value: 0)
        player.scheduleBuffer(buf, at: nil, options: []) {
            sem.signal()
        }
        player.play()
        _ = sem.wait(timeout: .now() + 15.0)
        return true
    }
}
