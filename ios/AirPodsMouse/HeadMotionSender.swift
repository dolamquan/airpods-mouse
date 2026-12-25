import CoreMotion
import Foundation
import Network
import UIKit

/// One head reading, copied out of CoreMotion so it can safely cross threads.
struct MotionReading: Sendable {
    let t: Double
    let yaw: Double
    let pitch: Double
    let roll: Double
}

/// Reads AirPods head motion and streams it to the Windows receiver over UDP.
///
/// Packet format (one JSON object per UDP packet, angles in radians):
///   {"t": 12.34, "yaw": 0.1, "pitch": -0.05, "roll": 0.0}
///   {"cmd": "recenter"} | {"cmd": "pause"} | {"cmd": "resume"}
///   {"cmd": "left_click"} | {"cmd": "right_click"} | {"cmd": "double_click"}
///
/// Everything runs on the main thread (motion updates and the network
/// connection both use the main queue), which keeps Swift 6 strict
/// concurrency checking happy. 25 small packets a second is no load.
@MainActor
final class HeadMotionSender: NSObject, ObservableObject, CMHeadphoneMotionManagerDelegate {
    @Published private(set) var status = "Idle"
    @Published private(set) var isRunning = false
    @Published private(set) var isPaused = false
    @Published private(set) var headphonesConnected = false
    @Published private(set) var yawDegrees = 0.0
    @Published private(set) var pitchDegrees = 0.0
    @Published private(set) var rollDegrees = 0.0
    @Published private(set) var lastPress = "None yet"

    private let motion = CMHeadphoneMotionManager()
    private var connection: NWConnection?
    private lazy var buttons = AirPodsButtons { [weak self] name in self?.click(name) }

    override init() {
        super.init()
        motion.delegate = self
    }

    // MARK: - Controls

    func start(host: String, port: String) {
        let trimmedHost = host.trimmingCharacters(in: .whitespaces)
        guard !trimmedHost.isEmpty else { status = "Enter your PC's IP address"; return }
        guard let portNumber = UInt16(port), let nwPort = NWEndpoint.Port(rawValue: portNumber) else {
            status = "Port must be a number like 5005"; return
        }
        guard motion.isDeviceMotionAvailable else {
            status = "Head tracking isn't available on this device"; return
        }

        openConnection(host: trimmedHost, port: nwPort)
        startMotion()
        isRunning = true
        isPaused = false
        UIApplication.shared.isIdleTimerDisabled = true  // keep the screen awake
        status = "Streaming to \(trimmedHost):\(portNumber)"
        do {
            try buttons.start()
        } catch {
            status += " (AirPods presses unavailable: \(error.localizedDescription))"
        }
    }

    /// Send a click: "left_click", "right_click" or "double_click".
    func click(_ name: String) {
        send(["cmd": name])
        let labels = ["left_click": "Left click", "right_click": "Right click",
                      "double_click": "Double-click"]
        lastPress = labels[name] ?? name
    }

    func stop() {
        buttons.stop()
        motion.stopDeviceMotionUpdates()
        connection?.cancel()
        connection = nil
        isRunning = false
        UIApplication.shared.isIdleTimerDisabled = false
        status = "Stopped"
    }

    func recenter() { send(["cmd": "recenter"]) }

    func togglePause() {
        isPaused.toggle()
        send(["cmd": isPaused ? "pause" : "resume"])
    }

    // MARK: - Internals

    private func openConnection(host: String, port: NWEndpoint.Port) {
        connection?.cancel()
        let conn = NWConnection(host: NWEndpoint.Host(host), port: port, using: .udp)
        conn.stateUpdateHandler = { [weak self] state in
            guard case .failed(let error) = state else { return }
            let message = "Network error: \(error.localizedDescription)"
            Task { @MainActor in self?.status = message }
        }
        conn.start(queue: .main)
        connection = conn
    }

    private func startMotion() {
        motion.startDeviceMotionUpdates(to: .main) { [weak self] data, error in
            let errorText = error?.localizedDescription
            let reading = data.map {
                MotionReading(t: $0.timestamp, yaw: $0.attitude.yaw,
                              pitch: $0.attitude.pitch, roll: $0.attitude.roll)
            }
            Task { @MainActor in self?.handle(reading: reading, errorText: errorText) }
        }
    }

    private func handle(reading: MotionReading?, errorText: String?) {
        if let errorText {
            status = "Motion error: \(errorText)"
            return
        }
        guard let reading else { return }
        send(["t": reading.t, "yaw": reading.yaw, "pitch": reading.pitch, "roll": reading.roll])
        yawDegrees = reading.yaw * 180 / .pi
        pitchDegrees = reading.pitch * 180 / .pi
        rollDegrees = reading.roll * 180 / .pi
    }

    private func send(_ payload: [String: Any]) {
        guard let connection,
              let data = try? JSONSerialization.data(withJSONObject: payload) else { return }
        connection.send(content: data, completion: .contentProcessed { _ in })
    }

    // MARK: - CMHeadphoneMotionManagerDelegate

    nonisolated func headphoneMotionManagerDidConnect(_ manager: CMHeadphoneMotionManager) {
        Task { @MainActor in self.headphonesConnected = true }
    }

    nonisolated func headphoneMotionManagerDidDisconnect(_ manager: CMHeadphoneMotionManager) {
        Task { @MainActor in self.headphonesConnected = false }
    }
}
