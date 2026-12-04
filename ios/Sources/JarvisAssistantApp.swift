import SwiftUI
import UIKit
import AVFoundation
import BackgroundTasks
import AppIntents

@main
struct JarvisAssistantApp: App {
    @UIApplicationDelegateAdaptor(AppDelegate.self) var appDelegate
    @StateObject private var voiceEngine = OfflineVoiceEngine()
    @State private var commandText = ""
    @State private var collapsedBubble = false
    @State private var bubbleOffset: CGSize = .zero
    @State private var credInputText = ""
    @State private var revealCred = false
    @State private var showInfoSheet = false
    @State private var pulseScale: CGFloat = 1.0

    private let colorBg = Color(red: 11/255, green: 12/255, blue: 16/255)
    private let colorCard = Color(red: 15/255, green: 23/255, blue: 42/255)
    private let colorResultCard = Color(red: 30/255, green: 41/255, blue: 59/255)
    private let colorBorder = Color(red: 2/255, green: 132/255, blue: 199/255)
    private let colorTitle = Color(red: 56/255, green: 189/255, blue: 248/255)

    private var statusColor: Color {
        let low = voiceEngine.statusText.lowercased()
        if low.contains("speaking") {
            return Color(red: 16/255, green: 185/255, blue: 129/255)
        }
        if low.contains("translating") || low.contains("loading") || low.contains("thinking") {
            return Color(red: 245/255, green: 158/255, blue: 11/255)
        }
        if low.contains("listening") || low.contains("awake") || low.contains("ready") {
            return Color(red: 6/255, green: 182/255, blue: 212/255)
        }
        if low.contains("error") || low.contains("missing") || low.contains("denied") {
            return Color(red: 244/255, green: 63/255, blue: 94/255)
        }
        return Color(red: 100/255, green: 116/255, blue: 139/255)
    }

    var body: some Scene {
        WindowGroup {
            ZStack {
                colorBg.ignoresSafeArea()

                if collapsedBubble {
                    VStack {
                        Spacer()
                        HStack {
                            Spacer()
                            Button {
                                withAnimation(.spring()) { collapsedBubble = false }
                            } label: {
                                ZStack {
                                    Circle()
                                        .fill(colorCard.opacity(0.95))
                                        .frame(width: 68, height: 68)
                                        .overlay(Circle().stroke(statusColor, lineWidth: 2.5))
                                        .shadow(color: statusColor.opacity(0.45), radius: 10)
                                    Circle()
                                        .fill(statusColor.opacity(0.3))
                                        .frame(width: 30, height: 30)
                                        .scaleEffect(pulseScale)
                                    Circle()
                                        .fill(statusColor)
                                        .frame(width: 14, height: 14)
                                }
                            }
                            .offset(bubbleOffset)
                            .gesture(
                                DragGesture()
                                    .onChanged { value in
                                        bubbleOffset = value.translation
                                    }
                            )
                            .padding(24)
                        }
                    }
                } else {
                    VStack(spacing: 0) {
                        // Windows Overlay Card Header
                        HStack(spacing: 8) {
                            ZStack {
                                Circle()
                                    .fill(statusColor.opacity(0.28))
                                    .frame(width: 22, height: 22)
                                    .scaleEffect(pulseScale)
                                Circle()
                                    .fill(statusColor)
                                    .frame(width: 11, height: 11)
                            }
                            VStack(alignment: .leading, spacing: 2) {
                                Text("JARVIS OFFLINE AI")
                                    .font(.caption.bold())
                                    .foregroundColor(statusColor)
                                Text(voiceEngine.statusText)
                                    .font(.caption2)
                                    .foregroundColor(.cyan)
                                    .lineLimit(1)
                            }
                            Spacer()
                            Button {
                                appDelegate.restartAssistantSession()
                                voiceEngine.stop()
                                voiceEngine.start()
                            } label: {
                                Text("↻")
                                    .font(.subheadline.bold())
                                    .foregroundColor(.cyan)
                                    .padding(6)
                                    .background(Color.white.opacity(0.08))
                                    .cornerRadius(8)
                            }
                            Button {
                                showInfoSheet = true
                            } label: {
                                Text("ⓘ")
                                    .font(.subheadline.bold())
                                    .foregroundColor(.blue)
                                    .padding(6)
                                    .background(Color.white.opacity(0.08))
                                    .cornerRadius(8)
                            }
                            Button {
                                withAnimation(.spring()) { collapsedBubble = true }
                            } label: {
                                Text("💬")
                                    .font(.subheadline)
                                    .foregroundColor(Color(red: 167/255, green: 139/255, blue: 250/255))
                                    .padding(6)
                                    .background(Color.white.opacity(0.08))
                                    .cornerRadius(8)
                            }
                            Button {
                                voiceEngine.clearLogs()
                            } label: {
                                Text("✕")
                                    .font(.subheadline.bold())
                                    .foregroundColor(Color(red: 244/255, green: 63/255, blue: 94/255))
                                    .padding(6)
                                    .background(Color.white.opacity(0.08))
                                    .cornerRadius(8)
                            }
                        }
                        .padding(.bottom, 10)

                        Rectangle()
                            .fill(Color.white.opacity(0.08))
                            .frame(height: 1)
                            .padding(.bottom, 10)

                        ScrollViewReader { proxy in
                            ScrollView {
                                LazyVStack(alignment: .leading, spacing: 10) {
                                    if voiceEngine.logLines.isEmpty {
                                        Text("Welcome! Say 'Jarvis' or enter an offline command below.")
                                            .font(.subheadline)
                                            .foregroundColor(.white)
                                            .padding(.vertical, 6)
                                    } else {
                                        ForEach(voiceEngine.logLines.indices, id: \.self) { idx in
                                            VStack(alignment: .leading, spacing: 4) {
                                                Text("Assistant Log")
                                                    .font(.caption.bold())
                                                    .foregroundColor(colorTitle)
                                                Text(voiceEngine.logLines[idx])
                                                    .font(.subheadline)
                                                    .foregroundColor(.white)
                                                    .textSelection(.enabled)
                                            }
                                            .frame(maxWidth: .infinity, alignment: .leading)
                                            .padding(12)
                                            .background(colorResultCard)
                                            .cornerRadius(12)
                                            .overlay(
                                                RoundedRectangle(cornerRadius: 12)
                                                    .stroke(colorBorder, lineWidth: 2)
                                            )
                                            .id(idx)
                                        }
                                    }
                                    if let prompt = voiceEngine.activePrompt {
                                        VStack(alignment: .leading, spacing: 8) {
                                            Text("🔐 Authentication Required: \(prompt.deviceName)")
                                                .font(.caption.bold())
                                                .foregroundColor(.cyan)
                                            Text("🔒 Enter \(prompt.securityType) below to unlock:")
                                                .font(.caption2)
                                                .foregroundColor(.gray)
                                            HStack(spacing: 6) {
                                                Group {
                                                    if revealCred {
                                                        TextField("Enter PIN or Password...", text: $credInputText)
                                                    } else {
                                                        SecureField("Enter PIN or Password...", text: $credInputText)
                                                    }
                                                }
                                                .foregroundColor(.white)
                                                .padding(8)
                                                .background(colorResultCard)
                                                .cornerRadius(6)
                                                Button(revealCred ? "🙈" : "👁️") {
                                                    revealCred.toggle()
                                                }
                                            }
                                            HStack(spacing: 8) {
                                                Button("Unlock") {
                                                    let val = credInputText.trimmingCharacters(in: .whitespacesAndNewlines)
                                                    if !val.isEmpty {
                                                        credInputText = ""
                                                        voiceEngine.activePrompt = nil
                                                        prompt.onSubmit(val)
                                                    }
                                                }
                                                .font(.caption.bold())
                                                .foregroundColor(.white)
                                                .padding(.horizontal, 12)
                                                .padding(.vertical, 6)
                                                .background(Color.cyan)
                                                .cornerRadius(6)

                                                Button("Use Device Screen") {
                                                    credInputText = ""
                                                    voiceEngine.activePrompt = nil
                                                    prompt.onCancel()
                                                }
                                                .font(.caption)
                                                .foregroundColor(.gray)
                                                .padding(.horizontal, 10)
                                                .padding(.vertical, 6)
                                                .overlay(RoundedRectangle(cornerRadius: 6).stroke(Color.gray.opacity(0.4), lineWidth: 1))
                                            }
                                        }
                                        .padding(12)
                                        .background(colorCard)
                                        .cornerRadius(12)
                                        .overlay(RoundedRectangle(cornerRadius: 12).stroke(Color.cyan, lineWidth: 2))
                                    }
                                }
                            }
                            .onChange(of: voiceEngine.logLines.count) { count in
                                if count > 0 {
                                    withAnimation { proxy.scrollTo(count - 1, anchor: .bottom) }
                                }
                            }
                        }

                        HStack(spacing: 8) {
                            TextField("Ask Jarvis or 'translate hello to Hindi'...", text: $commandText)
                                .foregroundColor(.white)
                                .padding(10)
                                .background(colorResultCard)
                                .cornerRadius(10)
                                .overlay(
                                    RoundedRectangle(cornerRadius: 10)
                                        .stroke(Color.white.opacity(0.18), lineWidth: 1)
                                )
                            Button("Send") {
                                let cmd = commandText
                                commandText = ""
                                voiceEngine.processManualText(cmd)
                            }
                            .font(.subheadline.bold())
                            .foregroundColor(.white)
                            .padding(.horizontal, 16)
                            .padding(.vertical, 10)
                            .background(
                                LinearGradient(
                                    colors: [
                                        Color(red: 6/255, green: 182/255, blue: 212/255),
                                        Color(red: 59/255, green: 130/255, blue: 246/255)
                                    ],
                                    startPoint: .leading,
                                    endPoint: .trailing
                                )
                            )
                            .cornerRadius(10)
                        }
                        .padding(.top, 10)
                    }
                    .padding(14)
                    .background(colorCard)
                    .cornerRadius(16)
                    .overlay(
                        RoundedRectangle(cornerRadius: 16)
                            .stroke(colorBorder, lineWidth: 2)
                    )
                    .padding(12)
                }
            }
            .onAppear {
                // Prioritize Foreground SwiftUI draw first; launch Jarvis background service smoothly after render
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) {
                    voiceEngine.start()
                    CrossPlatformUnlockService.shared.start()
                }
                withAnimation(.easeInOut(duration: 1.0).repeatForever(autoreverses: true)) {
                    pulseScale = 1.25
                }
            }
            .onReceive(NotificationCenter.default.publisher(for: Notification.Name("JarvisRestartRequested"))) { _ in
                voiceEngine.stop()
                voiceEngine.start()
            }
            .onOpenURL { url in
                if url.scheme == "jarvis", url.host == "restart" {
                    appDelegate.restartAssistantSession()
                    voiceEngine.stop()
                    voiceEngine.start()
                }
            }
            .sheet(isPresented: $showInfoSheet) {
                VStack(alignment: .leading, spacing: 12) {
                    Text("Jarvis iOS Offline Runtime")
                        .font(.title3.bold())
                        .foregroundColor(colorTitle)
                    Text("• Wake Word & ASR: Sherpa-ONNX Silero VAD + Whisper Small INT8")
                        .foregroundColor(.white)
                    Text("• Text-to-Speech: Piper ONNX + AVSpeechSynthesizer")
                        .foregroundColor(.white)
                    Text("• Offline Translation: NLLB-200 ONNX Runtime C API")
                        .foregroundColor(.white)
                    Spacer()
                }
                .padding(20)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(colorCard.ignoresSafeArea())
            }
        }
    }
}

final class AppDelegate: NSObject, UIApplicationDelegate {
    private var bgTask: UIBackgroundTaskIdentifier = .invalid

    func application(
        _ application: UIApplication,
        didFinishLaunchingWithOptions launchOptions: [UIApplication.LaunchOptionsKey: Any]? = nil
    ) -> Bool {
        configureBackgroundAudioSession()
        registerBackgroundRefresh()
        return true
    }

    func applicationDidEnterBackground(_ application: UIApplication) {
        bgTask = application.beginBackgroundTask(withName: "JarvisAssistantKeepAlive") {
            application.endBackgroundTask(self.bgTask)
            self.bgTask = .invalid
        }
        configureBackgroundAudioSession()
    }

    func configureBackgroundAudioSession() {
        let session = AVAudioSession.sharedInstance()
        try? session.setCategory(.playAndRecord, mode: .default, options: [.allowBluetoothHFP, .defaultToSpeaker, .mixWithOthers])
        try? session.setActive(true)
    }

    func restartAssistantSession() {
        let session = AVAudioSession.sharedInstance()
        try? session.setActive(false)
        configureBackgroundAudioSession()
        NotificationCenter.default.post(name: Notification.Name("JarvisRestartRequested"), object: nil)
    }

    private func registerBackgroundRefresh() {
        BGTaskScheduler.shared.register(forTaskWithIdentifier: "com.jarvis.assistant.keepalive", using: nil) { task in
            self.configureBackgroundAudioSession()
            task.setTaskCompleted(success: true)
        }
    }
}

@available(iOS 16.0, *)
struct RestartAssistantIntent: AppIntent {
    static var title: LocalizedStringResource = "Restart Jarvis Assistant"
    static var description = IntentDescription("Restarts the Jarvis Assistant audio session.")
    static var openAppWhenRun: Bool = true

    func perform() async throws -> some IntentResult {
        await MainActor.run {
            NotificationCenter.default.post(name: Notification.Name("JarvisRestartRequested"), object: nil)
        }
        return .result()
    }
}
