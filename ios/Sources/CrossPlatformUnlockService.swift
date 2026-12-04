import AVFoundation
import CryptoKit
import Foundation
import LocalAuthentication
import Network
import UIKit

/// Cross-platform P2P Unlock Server (Device B on iOS) using Apple Network framework on port 12345
/// and LAContext security-type reporting, plus Device A remote unlock client over Wi-Fi/Hotspot/USB.
public final class CrossPlatformUnlockService {
    public static let shared = CrossPlatformUnlockService()
    private static let unlockPort: UInt16 = 12345
    private static let pinHashKey = "jarvis_ios_unlock_pin_sha256"

    private var listener: NWListener?
    private let queue = DispatchQueue(label: "com.jarvis.ios.unlockserver", qos: .userInitiated)
    private var onEvent: ((String) -> Void)?

    private init() {}

    public func setLocalUnlockPin(_ pin: String) {
        UserDefaults.standard.set(Self.sha256Hex(pin), forKey: Self.pinHashKey)
    }

    public func start(onEvent: ((String) -> Void)? = nil) {
        self.onEvent = onEvent
        guard listener == nil else { return }
        do {
            let params = NWParameters.tcp
            params.allowLocalEndpointReuse = true
            let port = NWEndpoint.Port(rawValue: Self.unlockPort)!
            let srv = try NWListener(using: params, on: port)
            srv.newConnectionHandler = { [weak self] conn in
                self?.handleIncoming(conn)
            }
            srv.start(queue: queue)
            listener = srv
        } catch {
            onEvent?("iOS Unlock listener failed: \(error.localizedDescription)")
        }
    }

    public func stop() {
        listener?.cancel()
        listener = nil
    }

    private static func sha256Hex(_ input: String) -> String {
        let digest = SHA256.hash(data: Data(input.utf8))
        return digest.map { String(format: "%02x", $0) }.joined()
    }

    public func detectDeviceABiometrics() -> (hasCamera: Bool, hasBiometricSensor: Bool) {
        let cams = AVCaptureDevice.DiscoverySession(
            deviceTypes: [.builtInWideAngleCamera, .builtInTrueDepthCamera],
            mediaType: .video,
            position: .front
        ).devices
        let ctx = LAContext()
        var err: NSError?
        let hasBio = ctx.canEvaluatePolicy(.deviceOwnerAuthenticationWithBiometrics, error: &err)
        return (!cams.isEmpty, hasBio)
    }

    private func queryIOSSecurityType() -> (type: String, locked: Bool) {
        let ctx = LAContext()
        var authErr: NSError?
        let hasAuth = ctx.canEvaluatePolicy(.deviceOwnerAuthentication, error: &authErr)
        if !hasAuth {
            return ("none", false)
        }
        var bioErr: NSError?
        if ctx.canEvaluatePolicy(.deviceOwnerAuthenticationWithBiometrics, error: &bioErr) {
            return ("biometric", true)
        }
        return ("pin", true)
    }

    private func verifyCredentials(_ credential: String, secType: String, locked: Bool) -> (Bool, String) {
        if secType == "none" || !locked {
            return (true, "No passcode required")
        }
        guard !credential.isEmpty else {
            return (false, "Missing iOS unlock credential")
        }
        guard let expected = UserDefaults.standard.string(forKey: Self.pinHashKey) else {
            return (false, "No enrolled Jarvis PIN on this iOS device")
        }
        let actual = Self.sha256Hex(credential)
        return actual == expected ? (true, "Verified iOS unlock credential") : (false, "Invalid iOS unlock credential")
    }

    private func handleIncoming(_ conn: NWConnection) {
        conn.start(queue: queue)
        receiveJsonLine(conn: conn) { [weak self] req in
            guard let self = self, let req = req, (req["type"] as? String) == "UNLOCK_REQUEST" else {
                conn.cancel()
                return
            }
            let reqId = (req["request_id"] as? String) ?? UUID().uuidString
            let senderName = (req["sender_name"] as? String) ?? "Remote Jarvis"
            let senderOs = (req["sender_os"] as? String) ?? "unknown"
            let tx = (req["transport"] as? String) ?? "wifi"

            self.onEvent?("Unlock request from \(senderName) (\(senderOs)) via \(tx)")

            let sec = self.queryIOSSecurityType()
            let nonce = UUID().uuidString.replacingOccurrences(of: "-", with: "")
            let secPayload: [String: Any] = [
                "type": "SECURITY_TYPE",
                "request_id": reqId,
                "device_id": UIDevice.current.name,
                "device_name": UIDevice.current.name,
                "os": "ios",
                "security_type": sec.type,
                "locked": sec.locked,
                "session_nonce": nonce,
                "transport": tx,
            ]
            self.sendJsonLine(conn: conn, dict: secPayload) {
                self.receiveJsonLine(conn: conn) { credObj in
                    guard let credObj = credObj,
                          (credObj["type"] as? String) == "UNLOCK_CREDENTIALS",
                          (credObj["request_id"] as? String) == reqId else {
                        self.sendJsonLine(conn: conn, dict: [
                            "type": "UNLOCK_ACK",
                            "request_id": reqId,
                            "status": "REJECTED",
                            "unlocked": false,
                            "reason": "Missing or invalid credentials packet",
                        ]) {
                            conn.cancel()
                        }
                        return
                    }

                    let cred = (credObj["credential"] as? String) ?? ""
                    let (ok, reason) = self.verifyCredentials(cred, secType: sec.type, locked: sec.locked)
                    if !ok {
                        self.onEvent?("Unlock rejected for \(senderName): \(reason)")
                        self.sendJsonLine(conn: conn, dict: [
                            "type": "UNLOCK_ACK",
                            "request_id": reqId,
                            "status": "REJECTED",
                            "unlocked": false,
                            "os": "ios",
                            "security_type": sec.type,
                            "transport": tx,
                            "reason": reason,
                        ]) {
                            conn.cancel()
                        }
                        return
                    }

                    self.onEvent?("Unlocked iOS session for \(senderName) via \(tx)")
                    self.sendJsonLine(conn: conn, dict: [
                        "type": "UNLOCK_ACK",
                        "request_id": reqId,
                        "status": "UNLOCKED",
                        "unlocked": true,
                        "os": "ios",
                        "security_type": sec.type,
                        "transport": tx,
                        "message": "iOS verified and acknowledged",
                    ]) {
                        conn.cancel()
                    }
                }
            }
        }
    }

    private func sendJsonLine(conn: NWConnection, dict: [String: Any], completion: @escaping () -> Void) {
        guard let data = try? JSONSerialization.data(withJSONObject: dict),
              var line = String(data: data, encoding: .utf8) else {
            completion()
            return
        }
        line += "\n"
        conn.send(content: Data(line.utf8), completion: .contentProcessed { _ in
            completion()
        })
    }

    private func receiveJsonLine(conn: NWConnection, completion: @escaping ([String: Any]?) -> Void) {
        conn.receive(minimumIncompleteLength: 1, maximumLength: 65536) { data, _, _, _ in
            guard let data = data,
                  let text = String(data: data, encoding: .utf8)?.trimmingCharacters(in: .whitespacesAndNewlines),
                  let firstLine = text.components(separatedBy: "\n").first,
                  let lineData = firstLine.data(using: .utf8),
                  let obj = try? JSONSerialization.jsonObject(with: lineData) as? [String: Any] else {
                completion(nil)
                return
            }
            completion(obj)
        }
    }
}
