// AirPods Mouse - all-in-one file for Swift Playground on iPad.
// Paste this into ContentView, replacing everything. The template already
// has a (hidden) app file that shows ContentView, so this file has no app entry point.

import AVFoundation
import CoreMotion
import Foundation
import MediaPlayer
import Network
import SwiftUI
import UIKit

// ===== ContentView.swift =====

@MainActor
struct ContentView: View {
    @StateObject private var sender = HeadMotionSender()
    @AppStorage("pcHost") private var host = ""
    @AppStorage("pcPort") private var port = "5005"

    var body: some View {
        NavigationStack {
            Form {
                Section("Windows PC") {
                    TextField("PC IP address (e.g. 192.168.0.119)", text: $host)
                        .keyboardType(.decimalPad)
                        .disabled(sender.isRunning)
                    TextField("Port", text: $port)
                        .keyboardType(.numberPad)
                        .disabled(sender.isRunning)
                }

                Section {
                    Button(sender.isRunning ? "Stop" : "Start") {
                        sender.isRunning ? sender.stop() : sender.start(host: host, port: port)
                    }
                    .bold()
                    if sender.isRunning {
                        Button("Bring cursor to screen middle") { sender.recenter() }
                        Button(sender.isPaused ? "Resume mouse" : "Pause mouse") { sender.togglePause() }
                    }
                }

                if sender.isRunning {
                    Section("Click") {
                        HStack(spacing: 12) {
                            clickButton("Left click", "left_click")
                            clickButton("Right click", "right_click")
                        }
                        .buttonStyle(.borderless)
                        LabeledContent("Last click", value: sender.lastPress)
                    }
                }

                Section("Status") {
                    Label(sender.headphonesConnected ? "AirPods head tracking connected"
                                                     : "Waiting for AirPods…",
                          systemImage: sender.headphonesConnected ? "airpodspro" : "hourglass")
                    Text(sender.status).foregroundStyle(.secondary)
                    if sender.isRunning {
                        LabeledContent("Yaw (left/right)", value: degrees(sender.yawDegrees))
                        LabeledContent("Pitch (up/down)", value: degrees(sender.pitchDegrees))
                        LabeledContent("Roll (tilt)", value: degrees(sender.rollDegrees))
                    }
                }

                Section("How to use") {
                    Text("""
                    Turn head → move cursor (hold still = cursor stays)
                    Press AirPods stem once → left click
                    Press twice → right click
                    Press three times → double-click
                    Keep this app open, and don't play music while using it.
                    """)
                    .font(.callout)
                }
            }
            .navigationTitle("AirPods Mouse")
        }
    }

    private func clickButton(_ title: String, _ command: String) -> some View {
        Button(title) { sender.click(command) }
            .font(.title3.bold())
            .frame(maxWidth: .infinity, minHeight: 64)
            .background(Color.accentColor.opacity(0.15), in: RoundedRectangle(cornerRadius: 12))
    }

    private func degrees(_ value: Double) -> String {
        String(format: "%.1f°", value)
    }
}

// ===== HeadMotionSender.swift =====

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

// ===== AirPodsButtons.swift =====

/// Turns AirPods stem presses into mouse-click commands.
///
///   press once   -> "left_click"
///   press twice  -> "right_click"
///   press 3x     -> "double_click"
///
/// iOS only delivers AirPods button presses to the app that is currently
/// playing audio, so while active this plays silence (no sound comes out).
@MainActor
final class AirPodsButtons {
    private let engine = AVAudioEngine()
    private let player = AVAudioPlayerNode()
    private var targets: [(MPRemoteCommand, Any)] = []
    private var lastPress = Date.distantPast
    private let onPress: @MainActor (String) -> Void

    /// Some AirPods send both "play" and "toggle" for one press; ignore the echo.
    private let debounceSeconds = 0.25

    init(onPress: @escaping @MainActor (String) -> Void) {
        self.onPress = onPress
    }

    func start() throws {
        let session = AVAudioSession.sharedInstance()
        try session.setCategory(.playback, mode: .default, options: [])
        try session.setActive(true)
        try startSilence()
        registerCommands()
        MPNowPlayingInfoCenter.default().nowPlayingInfo = [
            MPMediaItemPropertyTitle: "AirPods Mouse",
            MPNowPlayingInfoPropertyPlaybackRate: 1.0,
        ]
    }

    func stop() {
        for (command, target) in targets { command.removeTarget(target) }
        targets.removeAll()
        player.stop()
        engine.stop()
        MPNowPlayingInfoCenter.default().nowPlayingInfo = nil
        try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
    }

    // MARK: - Internals

    private func startSilence() throws {
        guard let format = AVAudioFormat(standardFormatWithSampleRate: 44_100, channels: 2),
              let buffer = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: 44_100) else {
            throw NSError(domain: "AirPodsMouse", code: 1,
                          userInfo: [NSLocalizedDescriptionKey: "Couldn't create silent audio"])
        }
        buffer.frameLength = buffer.frameCapacity
        if let channels = buffer.floatChannelData {
            for channel in 0..<Int(format.channelCount) {
                channels[channel].update(repeating: 0, count: Int(buffer.frameLength))
            }
        }
        if engine.attachedNodes.contains(player) == false {
            engine.attach(player)
            engine.connect(player, to: engine.mainMixerNode, format: format)
        }
        player.scheduleBuffer(buffer, at: nil, options: .loops)
        try engine.start()
        player.play()
    }

    private func registerCommands() {
        let center = MPRemoteCommandCenter.shared()
        add(center.togglePlayPauseCommand, "left_click")
        add(center.playCommand, "left_click")
        add(center.pauseCommand, "left_click")
        add(center.nextTrackCommand, "right_click")
        add(center.previousTrackCommand, "double_click")
    }

    private func add(_ command: MPRemoteCommand, _ name: String) {
        command.isEnabled = true
        let target = command.addTarget { [weak self] _ in
            Task { @MainActor in self?.fire(name) }
            return .success
        }
        targets.append((command, target))
    }

    private func fire(_ name: String) {
        let now = Date()
        guard now.timeIntervalSince(lastPress) > debounceSeconds else { return }
        lastPress = now
        onPress(name)
    }
}
