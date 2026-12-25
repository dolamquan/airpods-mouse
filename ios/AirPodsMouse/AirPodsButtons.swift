import AVFoundation
import MediaPlayer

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
