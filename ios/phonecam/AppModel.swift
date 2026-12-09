import Foundation
import Observation
import PhonecamProtocol
import UIKit

/// Owns the camera, encoder and stream server, and turns their state into the app's one status line.
@MainActor @Observable
final class AppModel {
    private(set) var status = "Waiting for laptop"
    private(set) var detail = ""

    private let server: StreamServer
    private let camera = CameraPipeline()
    private let encoder = VideoEncoder(width: CameraPipeline.width, height: CameraPipeline.height,
                                       fps: CameraPipeline.fps, bitrate: 25_000_000)
    private var cameraDenied = false

    init() {
        let device = Self.deviceModel()
        let appVersion = Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? "0"
        let encoder = self.encoder
        // Landscape rear camera only until step 5 (orientation, flip).
        server = StreamServer {
            FormatInfo(app: appVersion, device: device, camera: "rear", orientation: "landscape",
                       width: Int(encoder.width), height: Int(encoder.height), fps: Int(encoder.fps),
                       bitrate: encoder.bitrate)
        }
        let server = self.server
        server.onKeyframeRequest = { encoder.requestKeyframe() }
        server.onStateChange = { [weak self] state in
            Task { @MainActor in self?.show(state) }
        }
        // Encode only while a laptop is connected: it keeps the phone cooler, and every new connection
        // starts with a keyframe anyway.
        camera.onFrame = { sample in
            if server.hasClient { encoder.encode(sample) }
        }
        encoder.onOutput = { out in
            server.send(Encode.frame(ptsUs: out.ptsUs, accessUnit: out.annexB, keyframe: out.keyframe))
        }
    }

    /// The app is foreground-only: iOS stops the camera and kills sockets in the background.
    func setActive(_ active: Bool) {
        if active {
            server.start()
            camera.start { ok in
                Task { @MainActor in
                    self.cameraDenied = !ok
                    if !ok { self.status = "Camera access needed"; self.detail = "Settings → phonecam → Camera" }
                }
            }
        } else {
            camera.stop()
            server.stop()
            encoder.invalidate()
        }
    }

    private func show(_ state: StreamServer.State) {
        guard !cameraDenied else { return }
        switch state {
        case .stopped, .waiting:
            status = "Waiting for laptop"
            detail = ""
        case .connected(let rtt):
            status = "Live via USB"
            detail = rtt.map { String(format: "round trip %.1f ms", $0) } ?? ""
        case .failed(let why):
            status = "Waiting for laptop"
            detail = why
        }
    }

    /// e.g. "iPhone15,2" for the 14 Pro.
    nonisolated static func deviceModel() -> String {
        var info = utsname()
        uname(&info)
        return withUnsafeBytes(of: &info.machine) { raw in
            String(decoding: raw.prefix(while: { $0 != 0 }), as: UTF8.self)
        }
    }
}
