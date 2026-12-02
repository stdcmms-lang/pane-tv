import XCTest
import simd
@testable import TVWindowTracker

final class PoseMathTests: XCTestCase {
    func transform(_ x: Float, _ y: Float, _ z: Float) -> simd_float4x4 {
        var t = matrix_identity_float4x4; t.columns.3 = SIMD4(x, y, z, 1); return t
    }
    func testImageAxes() {
        let t = PoseMath.imageFromScreen
        XCTAssertEqual(t * SIMD4<Float>(1, 0, 0, 0), SIMD4(1, 0, 0, 0))
        XCTAssertEqual(t * SIMD4<Float>(0, 1, 0, 0), SIMD4(0, 0, -1, 0))
        XCTAssertEqual(t * SIMD4<Float>(0, 0, 1, 0), SIMD4(0, 1, 0, 0))
    }
    func testScreenAxisSignsAndWorldInvariance() {
        var world = simd_float4x4(simd_quatf(angle: 0.7, axis: simd_normalize(SIMD3<Float>(1, 2, 3))))
        world.columns.3 = SIMD4(4, 5, 6, 1)
        for p: SIMD3<Float> in [SIMD3(0.2, 0, 2), SIMD3(0, 0.3, 2), SIMD3(0, 0, 1.5)] {
            let eye = PoseMath.eye(worldFromScreen: world, worldFromCamera: world * transform(p.x, p.y, p.z), offset: .zero)
            XCTAssertLessThan(simd_distance(eye, p), 0.00001)
        }
    }
    func testEyeOffsetRotatesWithCamera() {
        var camera = simd_float4x4(simd_quatf(angle: .pi / 2, axis: SIMD3<Float>(0, 1, 0)))
        camera.columns.3 = SIMD4(0, 0, 2, 1)
        let eye = PoseMath.eye(worldFromScreen: matrix_identity_float4x4, worldFromCamera: camera, offset: SIMD3(0, -0.08, 0.04))
        XCTAssertEqual(eye.x, 0.04, accuracy: 0.00001)
        XCTAssertEqual(eye.y, -0.08, accuracy: 0.00001)
        XCTAssertEqual(eye.z, 2, accuracy: 0.00001)
    }
    func testRobustRotationAverageAndOutlier() {
        let a = simd_float4x4(simd_quatf(angle: .pi - 0.001, axis: SIMD3<Float>(0, 1, 0)))
        let b = simd_float4x4(simd_quatf(angle: -.pi + 0.001, axis: SIMD3<Float>(0, 1, 0)))
        let fit = PoseMath.robustFit([a, b, a, b, transform(2, 0, 0)])!
        XCTAssertEqual(fit.kept, 4)
        XCTAssertLessThan(PoseMath.angle(fit.transform, a), 0.002)
        XCTAssertEqual(simd_determinant(fit.transform), 1, accuracy: 0.00001)
    }
    func testTimestampedVelocityAndReset() {
        var history = EyeHistory(), v = SIMD3<Float>.zero
        for i in 0..<10 { v = history.add(SIMD3(Float(i) * 0.02, 0, 2), at: 1000000 + Double(i) * 0.02) }
        XCTAssertEqual(v.x, 1, accuracy: 0.00001)
        history.clear()
        XCTAssertEqual(history.add(SIMD3(2, 0, 2), at: 1000001), .zero)
    }
}
