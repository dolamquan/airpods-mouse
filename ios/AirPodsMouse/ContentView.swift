import SwiftUI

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
