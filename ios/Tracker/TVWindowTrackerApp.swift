import SwiftUI
import ARKit

@main
struct TVWindowTrackerApp: App {
    @StateObject private var model = TrackerModel()
    @Environment(\.scenePhase) private var phase
    var body: some Scene {
        WindowGroup {
            TrackerView(model: model)
                .preferredColorScheme(.dark)
                .onAppear { model.activate() }
                .onChange(of: phase) { _, value in
                    if value == .active { model.activate() } else if value == .background { model.deactivate() }
                }
        }
    }
}

struct TrackerView: View {
    @ObservedObject var model: TrackerModel
    @State private var settings = false
    var body: some View {
        GeometryReader { geometry in
            ZStack(alignment: .topLeading) {
                Color.black.ignoresSafeArea()
                if model.hud.preview {
                    CalibrationPreview(model: model)
                    Path { path in
                        guard let first = model.hud.corners.first else { return }
                        path.move(to: first)
                        for point in model.hud.corners.dropFirst() { path.addLine(to: point) }
                        path.closeSubpath()
                    }.stroke(.green, lineWidth: 3).allowsHitTesting(false)
                }
                HStack(alignment: .top) {
                    VStack(alignment: .leading, spacing: 7) {
                        Text("Pane TV Tracker").font(.headline)
                        Text("\(model.hud.tracking) / \(model.hud.reason) · \(model.hud.calibration) rev \(model.hud.revision)")
                        Text(String(format: "frames %.1f Hz · sends %.1f/s · callback age %.1f ms", model.hud.fps, model.hud.sendRate, model.hud.captureAge))
                        Text(model.hud.acknowledgement)
                        Text("UDP: \(model.hud.network) · battery \(model.hud.battery) · thermal \(model.hud.thermal)")
                        Text(String(format: "eye [%.3f, %.3f, %.3f] m · %@", model.hud.eye.x, model.hud.eye.y, model.hud.eye.z, model.hud.format))
                        Text(model.hud.instruction).foregroundStyle(model.hud.preview ? .white : .gray)
                        if model.hud.preview && model.hud.calibration == "collecting" {
                            ProgressView(value: model.hud.progress).tint(.green).frame(maxWidth: 260)
                            Text(String(format: "view %d/3 · marker tracked %.0f%% of the last second · %@",
                                        model.hud.viewpoint + 1, model.hud.markerRatio * 100, model.hud.calibReason))
                        }
                        if !model.hud.quality.isEmpty { Text(model.hud.quality).font(.caption) }
                    }
                    .font(.system(size: 12, design: .monospaced))
                    .foregroundStyle(model.hud.preview ? Color.white : Color(white: 0.48))
                    .padding(12).background(.black.opacity(model.hud.preview ? 0.65 : 1))
                    .frame(maxWidth: geometry.size.width * 0.68, alignment: .leading)
                    Spacer()
                    VStack(spacing: 10) {
                        if model.hud.preview {
                            if model.hud.calibration == "verifying" {
                                Button("Accept alignment") { model.acceptCalibration() }.disabled(!model.hud.canAccept)
                                Button("Retry") { model.startCalibration() }
                            } else {
                                Button(model.hud.collecting ? "Capturing…" : "Capture now (\(model.hud.viewpoint + 1)/3)") { model.captureViewpoint() }
                                    .disabled(model.hud.collecting)
                            }
                            Button("Cancel") { model.cancelCalibration() }
                        } else {
                            Button("Recheck calibration") { model.startCalibration() }
                            Button("TV / eye offset") { settings = true }
                        }
                    }.buttonStyle(.bordered).tint(model.hud.preview ? .white : .gray)
                    .padding(12).background(.black.opacity(0.65))
                }.padding(10)
            }
        }
        .sheet(isPresented: $settings) { TrackerSettings(model: model) }
    }
}

struct TrackerSettings: View {
    let model: TrackerModel
    @Environment(\.dismiss) private var dismiss
    @State private var host = UserDefaults.standard.string(forKey: "tvIP") ?? "192.168.1.95"
    @State private var offset = (UserDefaults.standard.array(forKey: "eyeOffset") as? [Double] ?? [0, -0.08, 0.04]).map { $0 * 100 }
    var body: some View {
        NavigationStack {
            Form {
                TextField("TV IPv4 address", text: $host).keyboardType(.numbersAndPunctuation).autocorrectionDisabled()
                Text("Camera → eye midpoint in ARKit's fixed camera basis. +X right, +Y up in device landscapeLeft; +Z toward the phone display (behind the rear camera). Measure your mount, including lateral offset.").font(.caption)
                ForEach(0..<3) { axis in
                    Stepper(value: $offset[axis], in: -50...50, step: 0.5) {
                        HStack {
                            Text(["X", "Y", "Z"][axis] + " (cm)")
                            TextField("cm", value: $offset[axis], format: .number.precision(.fractionLength(1)))
                                .keyboardType(.numbersAndPunctuation).multilineTextAlignment(.trailing)
                        }
                    }
                }
                Text("A handheld phone is a transport/calibration test; the fixed eye offset is only valid in the measured rigid head mount. The last accepted calibration is saved with ARKit's map of the room and restored when the app reopens; recheck after moving the TV or rearranging the room.").font(.caption)
            }
            .navigationTitle("TV and mount")
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Apply") { model.configure(host: host.trimmingCharacters(in: .whitespaces), offsetCM: offset); dismiss() }
                        .disabled(host.isEmpty || !offset.allSatisfy { $0.isFinite && abs($0) <= 50 })
                }
            }
        }
    }
}

final class PreviewView: ARSCNView {
    var onLayout: ((CGSize, UIInterfaceOrientation) -> Void)?
    override func layoutSubviews() {
        super.layoutSubviews()
        onLayout?(bounds.size, window?.windowScene?.interfaceOrientation ?? .landscapeRight)
    }
}

struct CalibrationPreview: UIViewRepresentable {
    let model: TrackerModel
    func makeUIView(context: Context) -> PreviewView {
        let view = PreviewView(frame: .zero)
        view.session = model.session
        view.scene = SCNScene()
        view.preferredFramesPerSecond = 30
        view.automaticallyUpdatesLighting = false
        view.onLayout = { size, orientation in model.setViewport(size: size, orientation: orientation) }
        return view
    }
    func updateUIView(_ view: PreviewView, context: Context) {}
    static func dismantleUIView(_ view: PreviewView, coordinator: ()) {
        view.isPlaying = false
        view.onLayout = nil
        // Detach the preview without pausing the shared tracking session.
        view.session = ARSession()
    }
}
