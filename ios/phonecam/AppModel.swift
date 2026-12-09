import Foundation
import Observation
import PhonecamProtocol
import UIKit

/// Owns the stream server and turns its state into the app's one status line.
@MainActor @Observable
final class AppModel {
    private(set) var status = "Waiting for laptop"
    private(set) var detail = ""

    private let server: StreamServer

    init() {
        let device = Self.deviceModel()
        let appVersion = Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? "0"
        // Nominal format until capture exists (step 3); it will come from the camera pipeline.
        server = StreamServer {
            FormatInfo(app: appVersion, device: device, camera: "rear", orientation: "landscape",
                       width: 1920, height: 1080, fps: 30, bitrate: 25_000_000)
        }
        server.onStateChange = { [weak self] state in
            Task { @MainActor in self?.show(state) }
        }
    }

    /// The app is foreground-only: iOS kills sockets in the background, so serve only while active.
    func setActive(_ active: Bool) {
        if active { server.start() } else { server.stop() }
    }

    private func show(_ state: StreamServer.State) {
        switch state {
        case .stopped, .waiting:
            status = "Waiting for laptop"
            detail = ""
        case .connected(let rtt):
            status = "Laptop connected"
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
