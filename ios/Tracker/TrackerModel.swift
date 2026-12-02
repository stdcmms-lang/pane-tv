import ARKit
import AVFoundation
import SwiftUI

struct MarkerInfo: Codable {
    let name: String
    let width: Float
    let height: Float
    let sha256: String
}

struct TrackerHUD {
    var tracking = "unavailable", reason = "starting", calibration = "invalid"
    var instruction = "Open Pane TV in phone mode (Blue), then calibrate."
    var quality = "", network = "connecting", acknowledgement = "Waiting for TV"
    var fps = 0.0, sendRate = 0.0, captureAge = 0.0
    var revision = 0, viewpoint = 0
    var collecting = false, preview = false, canAccept = false
    var corners: [CGPoint] = []
    var eye = SIMD3<Float>.zero
    var battery = "", thermal = "", format = ""
    var progress = 0.0, markerRatio = 0.0, calibReason = ""
}

final class TrackerModel: NSObject, ObservableObject, ARSessionDelegate {
    @Published var hud = TrackerHUD()
    let session = ARSession()
    let queue = DispatchQueue(label: "com.panetv.tracker.tracking", qos: .userInteractive)
    private lazy var transport = UDPTransport(queue: queue)
    private let marker: MarkerInfo
    private var referenceImages: Set<ARReferenceImage> = []
    private var sessionID = UUID().uuidString
    private var revision = 0, seq = 0
    private var calibration = "invalid", tracking = "unavailable", reason = "starting"
    private var instruction = "Open Pane TV in phone mode (Blue), then calibrate.", quality = ""
    private var active = false, preview = false, needsReset = true
    private var screenAnchorID: UUID?, screenTransform: simd_float4x4?, anchorPendingAt = 0.0
    private var previousCamera: (Double, simd_float4x4)?
    private var history = EyeHistory()
    private var offset: SIMD3<Float>
    private var screenW: Float = 1.43, screenH: Float = 0.80
    private var configOK = false, markerShown = false
    private var ack = "Waiting for TV", network = "connecting", format = ""
    private var ackAt = 0.0, lastFrameAt = 0.0, lastHUDAt = 0.0, lastControlAt = 0.0
    private var lastStatusAt = 0.0, markerVisible = false
    private var frames = 0, lastSent = 0, rateAt = 0.0, fps = 0.0, sendRate = 0.0
    private var eye = SIMD3<Float>.zero, captureAge = 0.0
    private var controlSeq = 0
    private var requestID: String?, requestAction = "hide", requestDone = false
    private var collector = CalibrationCollector(), markerWindow = MarkerTrackingWindow()
    private var manualCapture = false, markerRatio = 0.0, candidate: simd_float4x4?
    private var currentCamera: simd_float4x4?, canAccept = false
    private var viewport = CGSize(width: 844, height: 390), orientation: UIInterfaceOrientation = .landscapeRight
    private var projected: [CGPoint] = []
    private var timer: DispatchSourceTimer?
    private var originalBrightness: CGFloat?
    // The last accepted calibration survives the app closing: ARKit's map of the room, which holds the
    // "TV screen" anchor, and the TV size it was made for. A new AR session starts from it, and once ARKit
    // recognises the room the anchor is back where it was.
    private let mapURL = FileManager.default.urls(for: .documentDirectory, in: .userDomainMask)[0].appendingPathComponent("calibration.worldmap")
    private var restoring = false, savedScreen: SIMD2<Float>?, savingMap = false, nextMapSave = 0.0

    override init() {
        marker = try! JSONDecoder().decode(MarkerInfo.self, from: Data(contentsOf: Bundle.main.url(forResource: "Marker", withExtension: "json")!))
        let saved = UserDefaults.standard.array(forKey: "eyeOffset") as? [Double] ?? [0, -0.08, 0.04]
        offset = saved.count == 3 ? SIMD3(Float(saved[0]), Float(saved[1]), Float(saved[2])) : SIMD3(0, -0.08, 0.04)
        super.init()
        session.delegate = self
        session.delegateQueue = queue
        UIDevice.current.isBatteryMonitoringEnabled = true
        queue.async {
            self.transport.onMessage = { [weak self] p, at in self?.receive(p, at: at) }
            self.transport.onState = { [weak self] state in self?.network = state }
            self.transport.connect(host: UserDefaults.standard.string(forKey: "tvIP") ?? "192.168.1.95")
            let timer = DispatchSource.makeTimerSource(queue: self.queue)
            timer.schedule(deadline: .now(), repeating: .milliseconds(125))
            timer.setEventHandler { [weak self] in self?.heartbeat() }
            self.timer = timer
            timer.resume()
        }
    }

    func activate() {
        guard ARWorldTrackingConfiguration.isSupported else {
            hud.instruction = "AR world tracking is unavailable on this device."; return
        }
        AVCaptureDevice.requestAccess(for: .video) { allowed in
            DispatchQueue.main.async {
                guard allowed else {
                    self.hud.instruction = "Camera denied. Enable Camera in Settings → Pane TV Tracker."; return
                }
                guard UIApplication.shared.applicationState == .active else { return }
                UIApplication.shared.isIdleTimerDisabled = true
                if self.originalBrightness == nil { self.originalBrightness = UIScreen.main.brightness }
                UIScreen.main.brightness = 0.12
                self.queue.async {
                    guard !self.active else { return }
                    self.active = true
                    self.runConfiguration(reset: self.needsReset, detect: false)
                }
            }
        }
    }

    func deactivate() {
        UIApplication.shared.isIdleTimerDisabled = false
        if let brightness = originalBrightness { UIScreen.main.brightness = brightness; originalBrightness = nil }
        queue.async {
            self.active = false
            self.invalidate("Paused in the background.")
            self.session.pause(); self.needsReset = true
            self.tracking = "unavailable"; self.reason = "background"
            self.sendStatus(at: ProcessInfo.processInfo.systemUptime)
        }
    }

    func configure(host: String, offsetCM: [Double]) {
        guard !host.isEmpty, offsetCM.count == 3, offsetCM.allSatisfy({ $0.isFinite && abs($0) <= 50 }) else { return }
        UserDefaults.standard.set(host, forKey: "tvIP")
        let metres = offsetCM.map { $0 / 100 }
        UserDefaults.standard.set(metres, forKey: "eyeOffset")
        queue.async {
            self.invalidate("Settings applied. Recheck calibration with the current mount.")
            self.offset = SIMD3(Float(metres[0]), Float(metres[1]), Float(metres[2]))
            self.configOK = false; self.ackAt = 0; self.ack = "Waiting for TV"
            self.sessionID = UUID().uuidString; self.seq = 0
            self.transport.connect(host: host)
        }
    }

    private func runConfiguration(reset: Bool, detect: Bool, restore: Bool = true) {
        let c = ARWorldTrackingConfiguration()
        c.worldAlignment = .gravity
        c.planeDetection = []; c.frameSemantics = []
        c.sceneReconstruction = []; c.environmentTexturing = .none
        c.isLightEstimationEnabled = false; c.userFaceTrackingEnabled = false
        c.automaticImageScaleEstimationEnabled = false; c.isAutoFocusEnabled = true
        c.videoHDRAllowed = false
        let formats = ARWorldTrackingConfiguration.supportedVideoFormats.filter { $0.framesPerSecond == 60 }
        // Prefer roughly 1080p, avoiding 4K. If 60 Hz isn't available, expose the actual format.
        if let chosen = formats.min(by: { abs($0.imageResolution.width - 1920) < abs($1.imageResolution.width - 1920) }) { c.videoFormat = chosen }
        format = "\(Int(c.videoFormat.imageResolution.width))×\(Int(c.videoFormat.imageResolution.height)) @ \(c.videoFormat.framesPerSecond)"
        if detect {
            referenceImages = ARReferenceImage.referenceImages(inGroupNamed: "ScreenMarker", bundle: .main) ?? []
            guard referenceImages.count == 1, let image = referenceImages.first,
                  abs(Float(image.physicalSize.width) - marker.width) < 0.0001 else {
                invalidate("Marker resource missing or physical width mismatch."); return
            }
            image.validate { [weak self] error in
                guard let self, let error else { return }
                self.queue.async {
                    if self.preview { self.invalidate("ARKit rejected marker quality: \(error.localizedDescription)") }
                }
            }
            c.detectionImages = referenceImages
            c.maximumNumberOfTrackedImages = 1
        } else { c.maximumNumberOfTrackedImages = 0 }
        if reset {
            invalidate("New AR session — calibration required.")
            sessionID = UUID().uuidString; seq = 0; previousCamera = nil
            restoring = false
            if restore, !detect, let saved = savedCalibration() {
                c.initialWorldMap = saved.0; restoring = true; savedScreen = saved.1
                instruction = "Restoring the saved calibration: look at the TV and the room around it (or Recheck calibration to start over)."
            }
        }
        session.run(c, options: reset ? [.resetTracking, .removeExistingAnchors] : [])
        needsReset = false
    }

    func startCalibration() {
        queue.async {
            guard self.active else { return }
            if self.restoring { self.runConfiguration(reset: true, detect: false, restore: false) }  // give up on the saved room map
            self.invalidate("Look at stationary room features, then point at the TV marker.")
            self.preview = true; self.calibration = "collecting"
            self.collector = CalibrationCollector(); self.candidate = nil
            self.runConfiguration(reset: false, detect: true)
            guard self.calibration == "collecting" else { return }
            self.request("show")
            self.instruction = "View 1/3: point at the whole TV marker and hold roughly still; capture starts automatically."
            DispatchQueue.main.async { UIScreen.main.brightness = max(0.35, self.originalBrightness ?? 0.5) }
        }
    }

    func captureViewpoint() {
        // Starts a capture on the next frame even if the phone isn't perfectly still.
        queue.async { if self.calibration == "collecting" { self.manualCapture = true } }
    }

    func acceptCalibration() {
        queue.async {
            guard self.calibration == "verifying", self.canAccept, self.tracking == "normal",
                  self.configOK, self.markerShown, let transform = self.candidate else { return }
            let anchor = ARAnchor(name: "TV screen", transform: transform)
            self.session.add(anchor: anchor)
            self.screenAnchorID = anchor.identifier; self.screenTransform = nil
            self.anchorPendingAt = ProcessInfo.processInfo.systemUptime
            self.revision += 1; self.history.clear(); self.previousCamera = nil
            self.calibration = "valid"; self.preview = false; self.projected = []; self.nextMapSave = 0
            self.instruction = "Tracking. Recheck after moving the mount or if alignment drifts."
            self.request("hide"); self.runConfiguration(reset: false, detect: false)
            DispatchQueue.main.async { UIScreen.main.brightness = 0.12 }
        }
    }

    func cancelCalibration() {
        queue.async {
            self.invalidate("Calibration cancelled. Recheck to resume.")
            if self.active { self.runConfiguration(reset: false, detect: false) }
        }
    }

    private func invalidate(_ message: String) {
        if let id = screenAnchorID, let anchor = session.currentFrame?.anchors.first(where: { $0.identifier == id }) {
            session.remove(anchor: anchor)
        }
        screenAnchorID = nil; screenTransform = nil; history.clear(); previousCamera = nil
        revision += 1; calibration = "invalid"; candidate = nil; manualCapture = false
        collector = CalibrationCollector(); projected = []; canAccept = false
        instruction = message; preview = false; markerVisible = false
        request("hide")
        DispatchQueue.main.async { if self.originalBrightness != nil { UIScreen.main.brightness = 0.12 } }
    }

    private func savedCalibration() -> (ARWorldMap, SIMD2<Float>)? {
        guard let meta = UserDefaults.standard.dictionary(forKey: "calibrationMap"),
              meta["marker"] as? String == marker.sha256,
              let width = meta["screenW"] as? Double, let height = meta["screenH"] as? Double,
              let data = try? Data(contentsOf: mapURL),
              let map = try? NSKeyedUnarchiver.unarchivedObject(ofClass: ARWorldMap.self, from: data),
              map.anchors.contains(where: { $0.name == "TV screen" }) else { return nil }
        return (map, SIMD2(Float(width), Float(height)))
    }

    private func saveCalibration(at now: Double) {
        savingMap = true; nextMapSave = now + 120  // again later, as the map grows
        let revision = self.revision, width = Double(screenW), height = Double(screenH)
        session.getCurrentWorldMap { [weak self] map, _ in
            self?.queue.async {
                guard let self else { return }
                self.savingMap = false
                guard self.revision == revision, self.calibration == "valid", let map,
                      map.anchors.contains(where: { $0.name == "TV screen" }),
                      let data = try? NSKeyedArchiver.archivedData(withRootObject: map, requiringSecureCoding: true),
                      (try? data.write(to: self.mapURL, options: .atomic)) != nil else { return }
                UserDefaults.standard.set(["screenW": width, "screenH": height, "marker": self.marker.sha256], forKey: "calibrationMap")
            }
        }
    }

    private func request(_ action: String) {
        controlSeq += 1
        requestID = UUID().uuidString; requestAction = action; requestDone = false
        if action == "show" { markerShown = false }
        lastControlAt = 0
    }

    // JSON numbers arrive as NSNumber; `as? Float` returns nil for values like 1.43 that a Float
    // can't hold exactly, so convert explicitly.
    private func float(_ value: Any?) -> Float? {
        guard let number = value as? NSNumber, CFGetTypeID(number) != CFBooleanGetTypeID() else { return nil }
        return number.floatValue
    }

    private func receive(_ p: [String: Any], at now: Double) {
        guard p["v"] as? Int == 1, p["session"] as? String == sessionID, let type = p["type"] as? String else { return }
        if type == "phone_ping", let id = p["id"] as? String, id.count <= 64,
           let b1 = p["b1"] as? Double, b1.isFinite {
            transport.send(["type": "phone_pong", "v": 1, "session": sessionID, "id": id,
                            "b1": b1, "p2": now, "p3": ProcessInfo.processInfo.systemUptime])
            return
        }
        guard ["phone_config", "phone_ack", "calibration_ack"].contains(type),
              let width = float(p["screenW"]), let height = float(p["screenH"]),
              width.isFinite, height.isFinite, width > marker.width, width < 10, height >= marker.height, height < 10,
              let m = p["marker"] as? [String: Any], let mw = float(m["width"]),
              let mh = float(m["height"]) else { return }
        let markerOK = m["name"] as? String == marker.name && m["sha256"] as? String == marker.sha256 &&
            abs(mw - marker.width) < 0.0001 && abs(mh - marker.height) < 0.0001
        let matching = markerOK && p["source"] as? String == "phone"
        // The TV on its webcam (e.g. just reopened) moves nothing: the calibration waits for phone mode.
        if !markerOK || (ackAt > 0 && (abs(width - screenW) > 0.0001 || abs(height - screenH) > 0.0001)) {
            if calibration != "invalid" {
                invalidate("TV geometry/marker changed or mismatched. Recheck calibration.")
            }
        }
        configOK = matching; screenW = width; screenH = height; ackAt = now
        ack = matching ? "TV phone mode · seq \(p["seq"] as? Int ?? -1) · rev \(p["revision"] as? Int ?? -1)" : "TV source or marker mismatch"
        if type == "calibration_ack", p["requestID"] as? String == requestID,
           p["action"] as? String == requestAction {
            markerShown = p["shown"] as? Bool == true && matching
            requestDone = requestAction == "hide" ? !markerShown : markerShown
        }
    }

    private func packet(type: String, capture: Double) -> [String: Any] {
        seq += 1
        var p: [String: Any] = ["type": type, "v": 1, "session": sessionID, "revision": revision, "seq": seq,
                                "captureTime": capture, "sendTime": ProcessInfo.processInfo.systemUptime,
                                "tracking": tracking, "reason": reason, "calibration": calibration, "markerVisible": markerVisible]
        if calibration == "collecting" || calibration == "verifying" {
            // Calibration progress, so the TV (and its log) can show where it's stuck.
            p["calibStep"] = collector.fits.count; p["calibProgress"] = collector.progress
            p["calibReason"] = calibration == "verifying" ? "verify_position" : collector.reason
            p["calibText"] = String(instruction.prefix(120)); p["markerRatio"] = markerRatio
        }
        return p
    }

    private func sendStatus(at now: Double) {
        transport.send(packet(type: "phone_status", capture: now)); lastStatusAt = now
    }

    private func heartbeat() {
        let now = ProcessInfo.processInfo.systemUptime
        if now - lastFrameAt > 0.3 {
            tracking = "unavailable"; reason = active ? "noFrames" : "paused"
            history.clear(); markerVisible = false; canAccept = false
            if now - lastStatusAt > 0.2 { sendStatus(at: now) }
        }
        if let id = requestID, now - lastControlAt >= 1, !requestDone || requestAction == "show" {
            transport.send(["type": "calibration_request", "v": 1, "session": sessionID, "requestID": id, "action": requestAction, "controlSeq": controlSeq, "revision": revision])
            lastControlAt = now
        }
        if rateAt == 0 { rateAt = now }
        if now - rateAt >= 1 {
            fps = Double(frames) / (now - rateAt); frames = 0
            sendRate = Double(transport.sent - lastSent) / (now - rateAt)
            lastSent = transport.sent; rateAt = now
        }
        var value = TrackerHUD()
        value.tracking = tracking; value.reason = reason; value.calibration = calibration
        value.instruction = instruction; value.quality = quality; value.network = network
        value.acknowledgement = now - ackAt < 3 ? ack : "TV acknowledgement stale — check Wi-Fi, address and TV app"
        value.fps = fps; value.sendRate = sendRate; value.captureAge = captureAge
        value.revision = revision; value.viewpoint = collector.fits.count; value.collecting = collector.collecting
        value.progress = collector.progress; value.markerRatio = markerRatio; value.calibReason = collector.reason
        value.preview = preview; value.canAccept = canAccept; value.corners = projected
        value.eye = eye; value.format = format
        DispatchQueue.main.async {
            var snapshot = value
            let level = UIDevice.current.batteryLevel
            snapshot.battery = level < 0 ? "unknown" : "\(Int(level * 100))%"
            switch ProcessInfo.processInfo.thermalState {
            case .nominal: snapshot.thermal = "nominal"
            case .fair: snapshot.thermal = "fair"
            case .serious: snapshot.thermal = "serious"
            case .critical: snapshot.thermal = "critical"
            @unknown default: snapshot.thermal = "unknown"
            }
            self.hud = snapshot
        }
    }

    func setViewport(size: CGSize, orientation: UIInterfaceOrientation) {
        queue.async { self.viewport = size; self.orientation = orientation }
    }

    func session(_ session: ARSession, didUpdate frame: ARFrame) {
        guard active else { return }
        let now = ProcessInfo.processInfo.systemUptime
        lastFrameAt = now; frames += 1
        captureAge = (now - frame.timestamp) * 1000
        currentCamera = frame.camera.transform
        switch frame.camera.trackingState {
        case .normal: tracking = "normal"; reason = "none"
        case .notAvailable: tracking = "unavailable"; reason = "notAvailable"
        case .limited(let limitation):
            tracking = "limited"
            switch limitation {
            case .initializing: reason = "initializing"
            case .excessiveMotion: reason = "excessiveMotion"
            case .insufficientFeatures: reason = "insufficientFeatures"
            case .relocalizing:
                reason = "relocalizing"
                if calibration != "invalid" { invalidate("Relocalization — old world calibration discarded. Recheck.") }
            @unknown default: reason = "unknown"
            }
        }
        if tracking != "normal" { history.clear(); previousCamera = nil }
        if tracking == "normal", let prev = previousCamera, frame.timestamp - prev.0 < 0.15,
           simd_distance(PoseMath.position(prev.1), PoseMath.position(frame.camera.transform)) > 0.4 || PoseMath.angle(prev.1, frame.camera.transform) > 35 * .pi / 180 {
            if calibration != "invalid" { invalidate("Suspected world-pose jump — recheck calibration.") }
        }
        previousCamera = tracking == "normal" ? (frame.timestamp, frame.camera.transform) : nil
        let image = frame.anchors.compactMap { $0 as? ARImageAnchor }.first { $0.referenceImage.name == marker.name && $0.isTracked }
        markerVisible = preview && image != nil
        markerWindow.add(markerVisible, at: frame.timestamp); markerRatio = markerWindow.ratio(at: frame.timestamp)
        if calibration == "collecting" {
            collector.update(at: frame.timestamp, camera: frame.camera.transform,
                             screen: image.map { $0.transform * PoseMath.imageFromScreen },
                             trackingNormal: tracking == "normal", acknowledged: configOK && markerShown, manual: manualCapture)
            manualCapture = false
            instruction = collector.text; quality = collector.quality
            if collector.fits.count == 3 { candidate = PoseMath.average(collector.fits); calibration = "verifying" }
        }
        if calibration == "verifying", let candidate {
            canAccept = tracking == "normal" && markerVisible && collector.viewpoints.allSatisfy { simd_distance($0, PoseMath.position(frame.camera.transform)) > 0.15 }
            if now - lastHUDAt >= 0.125 {
                lastHUDAt = now
                let corners: [SIMD3<Float>] = [SIMD3(-screenW/2, screenH/2, 0), SIMD3(screenW/2, screenH/2, 0),
                                               SIMD3(screenW/2, -screenH/2, 0), SIMD3(-screenW/2, -screenH/2, 0)]
                projected = corners.map {
                    let p = candidate * SIMD4<Float>($0, 1)
                    return frame.camera.projectPoint(SIMD3(p.x, p.y, p.z), orientation: orientation, viewportSize: viewport)
                }
            }
        }
        // Restoring: ARKit has recognised the saved room (tracking is normal again) and the TV has told us its size.
        if restoring, tracking == "normal", ackAt > 0, let anchor = frame.anchors.first(where: { $0.name == "TV screen" }) {
            restoring = false
            if let saved = savedScreen, abs(saved.x - screenW) < 0.0001, abs(saved.y - screenH) < 0.0001 {
                screenAnchorID = anchor.identifier; screenTransform = nil; anchorPendingAt = now
                revision += 1; history.clear(); previousCamera = nil
                calibration = "valid"; nextMapSave = now + 120
                instruction = "Saved calibration restored. Recheck if the view looks misaligned."
            } else { instruction = "The TV's size changed since the saved calibration. Recheck calibration." }
        }
        var live: simd_float4x4?
        if let id = screenAnchorID {
            if let anchor = frame.anchors.first(where: { $0.identifier == id }) {
                live = anchor.transform
                if let old = screenTransform,
                   simd_distance(PoseMath.position(old), PoseMath.position(anchor.transform)) > 0.08 || PoseMath.angle(old, anchor.transform) > 5 * .pi / 180 {
                    invalidate("Screen anchor jumped — recheck calibration."); live = nil
                } else {
                    if let old = screenTransform,
                       simd_distance(PoseMath.position(old), PoseMath.position(anchor.transform)) > 0.001 || PoseMath.angle(old, anchor.transform) > 0.05 * .pi / 180 {
                        history.clear() // A screen-anchor correction must not become physical eye velocity.
                    }
                    screenTransform = anchor.transform
                }
            } else if now - anchorPendingAt > 1 { invalidate("Screen anchor lost — recheck calibration.") }
        }
        if calibration == "valid", tracking == "normal", screenTransform != nil, !savingMap, now >= nextMapSave,
           frame.worldMappingStatus == .mapped || frame.worldMappingStatus == .extending {
            saveCalibration(at: now)
        }
        if calibration == "valid", tracking == "normal", let live {
            let p = PoseMath.eye(worldFromScreen: live, worldFromCamera: frame.camera.transform, offset: offset)
            if p.x.isFinite && p.y.isFinite && p.z.isFinite && p.z >= 0.1 && simd_length(p) < 20 {
                eye = p
                let v = history.add(p, at: frame.timestamp)
                var message = packet(type: "phone_pose", capture: frame.timestamp)
                message["eye"] = [p.x, p.y, p.z]; message["velocity"] = [v.x, v.y, v.z]
                transport.send(message)
            } else {
                invalidate("Eye is behind/too close to the screen or invalid. Check calibration and mount offset.")
                transport.send(packet(type: "phone_status", capture: frame.timestamp))
            }
        } else {
            history.clear()
            transport.send(packet(type: "phone_status", capture: frame.timestamp))
        }
    }

    func sessionWasInterrupted(_ session: ARSession) {
        invalidate("AR session interrupted — recheck calibration.")
        tracking = "unavailable"; reason = "interrupted"; needsReset = true
    }
    func sessionInterruptionEnded(_ session: ARSession) {
        if active { runConfiguration(reset: true, detect: false) }
    }
    func session(_ session: ARSession, didFailWithError error: Error) {
        if restoring {  // don't fail the same way on every reopen
            restoring = false
            UserDefaults.standard.removeObject(forKey: "calibrationMap"); try? FileManager.default.removeItem(at: mapURL)
        }
        invalidate("AR error: \(error.localizedDescription). Background and reopen to restart.")
        tracking = "unavailable"; reason = "sessionFailed"; needsReset = true
    }
}
