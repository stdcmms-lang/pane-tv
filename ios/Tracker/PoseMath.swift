import Foundation
import simd

// T_A<-B maps column vectors expressed in B to A. Camera's raw basis never follows UI rotation.
enum PoseMath {
    static let imageFromScreen = simd_float4x4(columns: (
        SIMD4<Float>(1, 0, 0, 0), SIMD4<Float>(0, 0, -1, 0),
        SIMD4<Float>(0, 1, 0, 0), SIMD4<Float>(0, 0, 0, 1)))

    static func eye(worldFromScreen: simd_float4x4, worldFromCamera: simd_float4x4,
                    offset: SIMD3<Float>) -> SIMD3<Float> {
        let p = simd_inverse(worldFromScreen) * worldFromCamera * SIMD4<Float>(offset, 1)
        return SIMD3(p.x, p.y, p.z)
    }

    static func position(_ t: simd_float4x4) -> SIMD3<Float> {
        SIMD3(t.columns.3.x, t.columns.3.y, t.columns.3.z)
    }

    static func angle(_ a: simd_float4x4, _ b: simd_float4x4) -> Float {
        2 * acos(min(1, abs(simd_dot(simd_quatf(a).vector, simd_quatf(b).vector))))
    }

    static func average(_ poses: [simd_float4x4]) -> simd_float4x4 {
        precondition(!poses.isEmpty)
        let reference = simd_quatf(poses[0]).vector
        var translation = SIMD3<Float>.zero, quaternion = SIMD4<Float>.zero
        for pose in poses {
            translation += position(pose)
            let q = simd_quatf(pose).vector
            quaternion += simd_dot(q, reference) < 0 ? -q : q
        }
        // Hemisphere-aligned unit quaternion mean; valid for this tightly gated local cluster.
        var result = simd_float4x4(simd_quatf(vector: simd_normalize(quaternion)))
        result.columns.3 = SIMD4<Float>(translation / Float(poses.count), 1)
        return result
    }

    struct Fit {
        let transform: simd_float4x4
        let kept: Int
        let translationRMS: Float
        let angleRMS: Float
    }

    static func robustFit(_ poses: [simd_float4x4]) -> Fit? {
        guard poses.count >= 3 else { return nil }
        // A medoid is robust to gross translations AND orientation outliers, including quaternion signs.
        let medoid = poses.min { a, b in
            func cost(_ p: simd_float4x4) -> Float {
                poses.reduce(0) { $0 + min(0.2, simd_distance(position(p), position($1))) + min(0.2, angle(p, $1)) }
            }
            return cost(a) < cost(b)
        }!
        let kept = poses.filter { simd_distance(position($0), position(medoid)) < 0.03 && angle($0, medoid) < 2 * .pi / 180 }
        guard kept.count >= max(3, Int(ceil(Double(poses.count) * 0.8))) else { return nil }
        let mean = average(kept)
        let tr = sqrt(kept.reduce(Float(0)) { $0 + simd_length_squared(position($1) - position(mean)) } / Float(kept.count))
        let ar = sqrt(kept.reduce(Float(0)) { $0 + pow(angle($1, mean), 2) } / Float(kept.count))
        guard tr < 0.015, ar < 0.8 * .pi / 180 else { return nil }
        return Fit(transform: mean, kept: kept.count, translationRMS: tr, angleRMS: ar)
    }
}

struct EyeHistory {
    private var samples: [(Double, SIMD3<Float>)] = []
    mutating func clear() { samples.removeAll(keepingCapacity: true) }
    mutating func add(_ point: SIMD3<Float>, at time: Double) -> SIMD3<Float> {
        if let last = samples.last, time <= last.0 || time - last.0 > 0.1 { clear() }
        samples.append((time, point))
        samples.removeAll { time - $0.0 > 0.085 }
        guard samples.count >= 3 else { return .zero }
        // Least-squares slope of unpredicted eye positions; includes the rotating eye-offset arc.
        let t0 = samples[0].0
        let meanT = samples.reduce(0) { $0 + ($1.0 - t0) } / Double(samples.count)
        let meanP = samples.reduce(SIMD3<Float>.zero) { $0 + $1.1 } / Float(samples.count)
        var numerator = SIMD3<Float>.zero
        var denominator: Double = 0
        for (t, p) in samples {
            let dt = t - t0 - meanT
            numerator += (p - meanP) * Float(dt)
            denominator += dt * dt
        }
        guard denominator > 1e-7 else { return .zero }
        let v = numerator / Float(denominator)
        return simd_length(v) <= 8 ? v : .zero
    }
}

// AR-independent calibration rules, shared by the device and native XCTest suite.
struct CalibrationCollector {
    private(set) var samples: [(Double, simd_float4x4)] = []
    private(set) var fits: [simd_float4x4] = []
    private(set) var viewpoints: [SIMD3<Float>] = []
    private(set) var reason = "hold_still"
    private(set) var text = "Hold roughly still for 0.5 s; capture starts automatically."
    private(set) var quality = ""
    private var motion: [(Double, simd_float4x4)] = []
    private var origin: SIMD3<Float>?
    private var retryAt = 0.0

    var collecting: Bool { origin != nil }
    var progress: Double {
        guard let first = samples.first, let last = samples.last else { return 0 }
        // Both elapsed span and good-frame count must be satisfied. Gaps don't advance progress.
        return min(1, min((last.0 - first.0) / 1.0, Double(samples.count) / 30))
    }

    private mutating func feedback(_ code: String, _ message: String) {
        reason = code; text = message
    }

    private mutating func restart(at time: Double, reason: String, text: String) {
        samples = []; origin = nil; motion = []
        // Keep rejection/restart explanations readable before automatically trying this view again.
        retryAt = time + 1.5
        feedback(reason, text)
    }

    mutating func update(at time: Double, camera: simd_float4x4?, screen: simd_float4x4?,
                         trackingNormal: Bool, acknowledged: Bool, manual: Bool = false) {
        guard fits.count < 3 else { return }
        if trackingNormal, let camera {
            if let last = motion.last, time <= last.0 || time - last.0 > 0.1 { motion = [] }
            motion.append((time, camera))
            // Keep one sample at/before the window boundary to prove a full 0.5 s of stillness.
            while motion.count > 1 && time - motion[1].0 >= 0.5 { motion.removeFirst() }
        } else { motion = [] }
        guard manual || time >= retryAt else { return }
        if let last = samples.last, time - last.0 > 0.4 {
            restart(at: time, reason: "sample_gap", text: "No good marker samples for 0.4 s. Hold still; this view will retry.")
            return
        }
        guard trackingNormal, let camera else {
            feedback("tracking", "Waiting for normal AR tracking. Point at well-lit stationary room features."); return
        }
        guard acknowledged else {
            feedback("wait_tv", "Waiting for TV marker acknowledgement. Check phone mode and Wi-Fi."); return
        }
        let position = PoseMath.position(camera)
        guard viewpoints.allSatisfy({ simd_distance($0, position) >= 0.18 }) else {
            samples = []; origin = nil; motion = []
            feedback("move_view", "Move at least 18 cm from each previous view, including sideways, then hold still."); return
        }
        if let origin, simd_distance(origin, position) > 0.06 {
            restart(at: time, reason: "hand_drift", text: "Moved more than 6 cm during capture. Settle here; this view will retry."); return
        }
        guard let screen else {
            feedback(collecting ? "marker_dropout" : "marker_missing", collecting
                ? "Marker briefly lost; keeping samples. Keep the whole marker visible."
                : "Point at the whole TV marker. Reduce glare if it stays untracked.")
            return
        }
        let distance = PoseMath.eye(worldFromScreen: screen, worldFromCamera: camera, offset: .zero).z
        guard distance > 0.4 && distance < 5 else {
            feedback("distance", "Hold the phone 0.4 to 5 m in front of the marker."); return
        }
        if !collecting {
            let still = motion.count > 1 && time - motion[0].0 >= 0.5 && motion.allSatisfy {
                simd_distance(PoseMath.position($0.1), position) < 0.02 && PoseMath.angle($0.1, camera) < 2 * .pi / 180
            }
            guard manual || still else {
                feedback("hold_still", "Hold roughly still for 0.5 s; capture starts automatically (or tap Capture)."); return
            }
            origin = position; samples = []
        }
        guard samples.last.map({ time > $0.0 }) ?? true else { return }
        samples.append((time, screen))
        feedback("capturing", String(format: "View %d/3: %.1f / 1.0 s, %d / 30 good samples. Hold still.",
                                     fits.count + 1, min(1, time - samples[0].0), samples.count))
        guard progress >= 1 else { return }
        guard let fit = PoseMath.robustFit(samples.map({ $0.1 })) else {
            restart(at: time, reason: "unstable_fit", text: "Marker pose unstable. Reduce glare and hold still; retrying only this view."); return
        }
        // Independently average each viewpoint; compare against every accepted view.
        guard fits.allSatisfy({ simd_distance(PoseMath.position($0), PoseMath.position(fit.transform)) <= 0.05 &&
                               PoseMath.angle($0, fit.transform) <= 3 * .pi / 180 }) else {
            restart(at: time, reason: "view_disagreement", text: "View differs by >5 cm / 3 deg. Earlier views kept; check glare/marker size, then retry."); return
        }
        fits.append(fit.transform); viewpoints.append(origin!)
        quality = String(format: "%d/%d inliers · RMS %.1f mm / %.2f° (precision, not absolute accuracy)",
                         fit.kept, samples.count, fit.translationRMS * 1000, fit.angleRMS * 180 / .pi)
        samples = []; origin = nil; motion = []
        feedback(fits.count == 3 ? "verify_position" : "move_view", fits.count == 3
            ? "Move to a fourth position (>15 cm away), then check all four green screen edges."
            : "View accepted. Move at least 18 cm from earlier views, including sideways, then hold still.")
    }
}

struct MarkerTrackingWindow {
    private var frames: [(Double, Bool)] = []
    mutating func add(_ tracked: Bool, at time: Double) {
        if let last = frames.last, time <= last.0 { frames = [] }
        frames.append((time, tracked))
        frames.removeAll { time - $0.0 > 1 }
    }
    func ratio(at time: Double) -> Double {
        let recent = frames.filter { time - $0.0 <= 1 && time >= $0.0 }
        return recent.isEmpty ? 0 : Double(recent.filter { $0.1 }.count) / Double(recent.count)
    }
}
