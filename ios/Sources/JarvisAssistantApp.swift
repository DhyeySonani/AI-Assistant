import SwiftUI
import UIKit
import AVFoundation
import BackgroundTasks
import AppIntents
import WebKit

@main
struct JarvisAssistantApp: App {
    @UIApplicationDelegateAdaptor(AppDelegate.self) var appDelegate
    @StateObject private var voiceEngine = OfflineVoiceEngine()
    @State private var reloadToken = UUID()
    @State private var commandText = ""
    @State private var showWebSheet = false

    var body: some Scene {
        WindowGroup {
            NavigationView {
                VStack(alignment: .leading, spacing: 12) {
                    Text(voiceEngine.statusText)
                        .font(.subheadline)
                        .foregroundColor(.secondary)

                    HStack(spacing: 8) {
                        TextField("Offline command or 'translate hello to Hindi'", text: $commandText)
                            .textFieldStyle(.roundedBorder)
                        Button("Run") {
                            let cmd = commandText
                            commandText = ""
                            voiceEngine.processManualText(cmd)
                        }
                        .buttonStyle(.borderedProminent)
                    }

                    HStack(spacing: 12) {
                        Button("Restart Voice") {
                            voiceEngine.stop()
                            appDelegate.restartAssistantSession()
                            voiceEngine.start()
                        }
                        .buttonStyle(.bordered)

                        Button("Web UI") {
                            showWebSheet = true
                        }
                        .buttonStyle(.bordered)
                    }

                    List(voiceEngine.logLines.indices, id: \.self) { idx in
                        Text(voiceEngine.logLines[idx])
                            .font(.caption)
                    }
                    .listStyle(.plain)
                }
                .padding()
                .navigationTitle("Jarvis Offline AI")
            }
            .onAppear {
                voiceEngine.start()
            }
            .onReceive(NotificationCenter.default.publisher(for: Notification.Name("JarvisRestartRequested"))) { _ in
                voiceEngine.stop()
                voiceEngine.start()
                reloadToken = UUID()
            }
            .onOpenURL { url in
                if url.scheme == "jarvis", url.host == "restart" {
                    appDelegate.restartAssistantSession()
                    voiceEngine.stop()
                    voiceEngine.start()
                    reloadToken = UUID()
                }
            }
            .sheet(isPresented: $showWebSheet) {
                JarvisWebView(url: URL(string: "http://127.0.0.1:8000")!, reloadToken: reloadToken)
                    .ignoresSafeArea()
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
        // Maintain active background execution when iPhone/iPad display locks or turns OFF
        bgTask = application.beginBackgroundTask(withName: "JarvisAssistantKeepAlive") {
            application.endBackgroundTask(self.bgTask)
            self.bgTask = .invalid
        }
        configureBackgroundAudioSession()
    }

    func configureBackgroundAudioSession() {
        let session = AVAudioSession.sharedInstance()
        try? session.setCategory(.playAndRecord, mode: .default, options: [.allowBluetooth, .defaultToSpeaker, .mixWithOthers])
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

struct JarvisWebView: UIViewRepresentable {
    let url: URL
    let reloadToken: UUID

    func makeUIView(context: Context) -> WKWebView {
        let web = WKWebView()
        web.load(URLRequest(url: url))
        return web
    }

    func updateUIView(_ uiView: WKWebView, context: Context) {
        _ = reloadToken
        uiView.load(URLRequest(url: url))
    }
}

@available(iOS 16.0, *)
struct RestartAssistantIntent: AppIntent {
    static var title: LocalizedStringResource = "Restart Jarvis Assistant"
    static var description = IntentDescription("Restarts the Jarvis Assistant audio session and web interface.")
    static var openAppWhenRun: Bool = true

    func perform() async throws -> some IntentResult {
        await MainActor.run {
            NotificationCenter.default.post(name: Notification.Name("JarvisRestartRequested"), object: nil)
        }
        return .result()
    }
}
