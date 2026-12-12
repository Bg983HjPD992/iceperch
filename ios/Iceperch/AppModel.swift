import Foundation
import Observation
import IceperchProtocol
import UIKit

/// Owns the camera, encoder and stream server, the status line, and the screen dimming.
@MainActor @Observable
final class AppModel {
    static let dimAfter: TimeInterval = 20  // was 10 s: too quick in use (user, 2026-12-11)
    /// How long the phone charges with nobody connecting before the plugged-in hint shows.
    static let pluggedHintAfter: TimeInterval = 10
    nonisolated static let everConnectedKey = "everConnected"
    /// Heat step-down bitrate (1280×720); 1080p uses 25 Mbps.
    nonisolated static let hotBitrate = 8_000_000
    nonisolated static let normalBitrate = 25_000_000

    private(set) var status = "Waiting for laptop"
    private(set) var detail = ""
    private(set) var dimmed = false
    private(set) var cameraName = "rear"
    private(set) var hot = false
    /// An app on the laptop is viewing: video is being sent (between RESUME and PAUSE). Shown even dimmed.
    private(set) var live = false
    /// A laptop is connected (viewing or paused).
    private(set) var connected = false

    /// Whether this phone has ever been connected to a laptop (remembered). Until it has, the waiting line
    /// points to the setup page (V2-PLAN.md "The phone screen", first run). Test with `-everConnected NO`.
    private(set) var everConnected = UserDefaults.standard.bool(forKey: AppModel.everConnectedKey)
    /// Charging for ~10 s with no laptop connecting, on a phone that never has: plugged into a computer
    /// without Iceperch (or into a wall charger; the wording covers both).
    private(set) var pluggedNothingConnecting = false

    /// The first-run line, shown instead of the status while waiting on a phone that has never connected.
    var setupHint: String? {
        guard !everConnected, !connected, !cameraDenied, !needsUpdate else { return nil }
        return pluggedNothingConnecting
            ? "Plugged into a computer? Set up Iceperch on it: iceperch.com/linux"
            : "First time? On your computer, open iceperch.com/linux"
    }

    /// A laptop asks to pair: "Pair with <name>? Code 4821" (V2-PLAN.md "The phone screen").
    private(set) var pairPrompt: StreamServer.PairPrompt?
    /// The menu's "Paired with" list.
    private(set) var pairedLaptops: [PairedLaptop] = []
    /// The laptop's Iceperch or this app is too old for the other: the status line says which.
    private(set) var needsUpdate = false

    /// The one line on the dimmed screen.
    var dimmedLine: String {
        if live { return "● Live · tap to wake" }
        return connected ? "Connected · tap to wake" : "Tap to wake"
    }

    let camera = CameraPipeline()
    private let pairing = PairingStore()
    private let server: StreamServer
    private let encoder = VideoEncoder(width: CameraPipeline.width, height: CameraPipeline.height,
                                       fps: CameraPipeline.fps, bitrate: AppModel.normalBitrate)
    private var cameraDenied = false
    private var lastTouch = Date()
    private var dimTimer: Timer?
    private var savedBrightness: CGFloat?
    private var thermalObserver: NSObjectProtocol?
    private var thermalCycle: Timer?
    private var batteryObserver: NSObjectProtocol?
    private var chargingTimer: Timer?
    /// The menu or the setup card is open: don't dim under it.
    private var overlayOpen = false

    init() {
        let device = Self.deviceModel()
        let appVersion = Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? "0"
        let encoder = self.encoder
        let camera = self.camera
        let formatInfo: @Sendable () -> FormatInfo = {
            let state = camera.state
            return FormatInfo(app: appVersion, device: device, camera: state.camera.rawValue,
                              orientation: state.orientation.rawValue,
                              width: Int(encoder.width), height: Int(encoder.height), fps: Int(encoder.fps),
                              bitrate: encoder.bitrate)
        }
        server = StreamServer(store: pairing, formatInfo: formatInfo)
        let server = self.server
        server.onPrompt = { [weak self] prompt in
            Task { @MainActor in self?.showPrompt(prompt) }
        }
        server.onAuthenticated = { [weak self] _ in
            Task { @MainActor in self?.refreshPaired() }
        }
        server.onKeyframeRequest = { encoder.requestKeyframe() }
        server.onClient = { info in
            if let matrix = info.matrix { encoder.setMatrix(matrix) }  // unknown value: keep what we send
        }
        server.onStateChange = { [weak self] state in
            Task { @MainActor in self?.show(state) }
        }
        // Encode only while a laptop is connected: it keeps the phone cooler, and every new connection
        // starts with a keyframe anyway.
        camera.onFrame = { [weak self] pixels, pts, state, changed in
            if changed {
                // Heat step-down or recovery: rebuild the encoder at the frame's size before FORMAT goes out.
                encoder.resize(.init(width: state.width, height: state.height,
                                     bitrate: state.hot ? AppModel.hotBitrate : AppModel.normalBitrate))
                // PROTOCOL.md: FORMAT when camera/orientation changes; the next FRAME is a keyframe.
                server.send(Encode.json(.format, formatInfo()))
                Task { @MainActor in
                    self?.cameraName = state.camera.rawValue
                    self?.hot = state.hot
                }
            }
            // Paused (no app on the laptop has the camera open): the camera keeps running, so RESUME is
            // quick, but nothing is encoded. A change while paused still gets its IDR: RESUME asks for one.
            if server.wantsVideo { encoder.encode(pixels, pts: pts, forceKeyframe: changed) }
        }
        thermalObserver = NotificationCenter.default.addObserver(
            forName: ProcessInfo.thermalStateDidChangeNotification, object: nil, queue: .main
        ) { [weak self] _ in
            Task { @MainActor in self?.thermalChanged() }
        }
        thermalChanged()
        startThermalCycleIfAsked()
        refreshPaired()
        batteryObserver = NotificationCenter.default.addObserver(
            forName: UIDevice.batteryStateDidChangeNotification, object: nil, queue: .main
        ) { [weak self] _ in
            Task { @MainActor in self?.chargingChanged() }
        }
        encoder.onOutput = { out in
            server.sendFrame(Encode.frame(ptsUs: out.ptsUs, accessUnit: out.annexB, keyframe: out.keyframe),
                             keyframe: out.keyframe)
        }
    }

    /// The app is foreground-only: iOS stops the camera and kills sockets in the background.
    func setActive(_ active: Bool) {
        if active {
            server.start()
            camera.start { ok in
                Task { @MainActor in
                    self.cameraDenied = !ok
                    if !ok { self.status = "Camera access needed"; self.detail = "Settings → Iceperch → Camera" }
                }
            }
            UIDevice.current.isBatteryMonitoringEnabled = !everConnected
            chargingChanged()
            wake()
        } else {
            chargingTimer?.invalidate()
            chargingTimer = nil
            pluggedNothingConnecting = false
            camera.stop()
            server.stop()
            encoder.invalidate()
            dimTimer?.invalidate()
            restoreBrightness()
        }
    }

    /// Leaving the screen (swipe up, app switcher, Control Center): give the screen its brightness back now,
    /// while iOS still takes it. Streaming carries on; coming back wakes the screen (`setActive(true)`).
    func resigning() {
        dimTimer?.invalidate()
        if dimmed {
            dimmed = false
            restoreBrightness()
        }
    }

    /// A tap on the picture. Dimmed: wake the screen. Awake: flip front/rear. Not while the pairing prompt
    /// is up: a stray tap must not do anything then.
    func tapped() {
        if pairPrompt != nil {
            wake()
        } else if dimmed {
            wake()
        } else {
            camera.flipCamera()
            wake()
        }
    }

    /// Any other touch (the bar, a button, the dimmed screen): wake, never flip.
    func touched() { wake() }

    // MARK: pairing (V2-PLAN.md M4)

    func answerPrompt(_ prompt: StreamServer.PairPrompt, accept: Bool) {
        server.answerPrompt(prompt.id, accept: accept)
        wake()
    }

    func forget(_ laptop: PairedLaptop) {
        server.forget(laptop.id)
        pairedLaptops.removeAll { $0.id == laptop.id }
    }

    private func showPrompt(_ prompt: StreamServer.PairPrompt?) {
        pairPrompt = prompt
        refreshPaired()
        if prompt != nil {
            wake()
            dimTimer?.invalidate()  // stays up and bright while the user compares codes
        } else {
            wake()
        }
    }

    private func refreshPaired() {
        pairedLaptops = pairing.laptops.sorted { $0.paired < $1.paired }
    }

    func setOverlayOpen(_ open: Bool) {
        overlayOpen = open
        if open { dimTimer?.invalidate() } else { wake() }
    }

    // MARK: plugged in, nothing connecting (V2-PLAN.md "The phone screen")

    /// Only for a phone that has never connected: once one has, the hint never shows again.
    private func chargingChanged() {
        let state = UIDevice.current.batteryState
        let charging = state == .charging || state == .full
        guard charging, !everConnected else {
            chargingTimer?.invalidate()
            chargingTimer = nil
            pluggedNothingConnecting = false
            return
        }
        guard chargingTimer == nil, !pluggedNothingConnecting else { return }
        chargingTimer = Timer.scheduledTimer(withTimeInterval: Self.pluggedHintAfter, repeats: false) { [weak self] _ in
            Task { @MainActor in
                guard let self else { return }
                self.chargingTimer = nil
                let state = UIDevice.current.batteryState
                if (state == .charging || state == .full) && !self.connected && !self.everConnected {
                    self.pluggedNothingConnecting = true
                }
            }
        }
    }

    // MARK: heat (SPEC.md "Phone getting hot")

    /// "serious" or worse: 720p and a lower bitrate. Back to 1080p at "fair" or better; the gap between
    /// the two thresholds keeps it from flapping.
    private func thermalChanged() {
        guard thermalCycle == nil else { return }
        let state = ProcessInfo.processInfo.thermalState
        switch state {
        case .serious, .critical: setHot(true, why: "thermal state \(Self.name(state))")
        case .nominal, .fair: setHot(false, why: "thermal state \(Self.name(state))")
        @unknown default: break
        }
    }

    private func setHot(_ hot: Bool, why: String) {
        guard hot != camera.state.hot else { return }
        NSLog("Iceperch: %@: %@", why, hot ? "stepping down to 1280x720" : "back to 1920x1080")
        camera.setHot(hot)
    }

    /// Hidden test hook (launch argument `-iceperchThermalCycle SECONDS`): toggle hot/cool on a timer.
    private func startThermalCycleIfAsked() {
        let period = UserDefaults.standard.double(forKey: "iceperchThermalCycle")
        guard period > 0 else { return }
        thermalCycle = Timer.scheduledTimer(withTimeInterval: period, repeats: true) { [weak self] _ in
            Task { @MainActor in
                guard let self else { return }
                self.setHot(!self.camera.state.hot, why: "thermal test cycle")
            }
        }
    }

    private static func name(_ state: ProcessInfo.ThermalState) -> String {
        switch state {
        case .nominal: "nominal"
        case .fair: "fair"
        case .serious: "serious"
        case .critical: "critical"
        @unknown default: "unknown"
        }
    }

    // MARK: dimming (SPEC.md "Staying alive")

    private func wake() {
        lastTouch = Date()
        if dimmed {
            dimmed = false
            restoreBrightness()
        }
        dimTimer?.invalidate()
        dimTimer = Timer.scheduledTimer(withTimeInterval: Self.dimAfter, repeats: false) { [weak self] _ in
            Task { @MainActor in self?.dim() }
        }
    }

    private func dim() {
        guard !dimmed, !overlayOpen, pairPrompt == nil, Date().timeIntervalSince(lastTouch) >= Self.dimAfter - 0.5 else { return }
        dimmed = true
        if let screen = Self.screen {
            savedBrightness = screen.brightness
            screen.brightness = 0
        }
    }

    private func restoreBrightness() {
        if let saved = savedBrightness, let screen = Self.screen {
            screen.brightness = saved
        }
        savedBrightness = nil
    }

    private static var screen: UIScreen? {
        UIApplication.shared.connectedScenes.compactMap { ($0 as? UIWindowScene)?.screen }.first
    }

    // MARK: status

    private func show(_ state: StreamServer.State) {
        if case .connected(_, let viewing) = state {
            live = viewing && !cameraDenied
            connected = !cameraDenied
        } else {
            live = false
            connected = false
        }
        if connected && !everConnected {
            everConnected = true
            pluggedNothingConnecting = false
            UserDefaults.standard.set(true, forKey: Self.everConnectedKey)
            UIDevice.current.isBatteryMonitoringEnabled = false
        }
        // Not first-run setup any more: the computer is there, it needs an update or the user's click.
        needsUpdate = state == .laptopTooOld || state == .phoneTooOld || state == .confirmOnComputer
        guard !cameraDenied else { return }
        switch state {
        case .stopped, .waiting:
            status = "Waiting for laptop"
            detail = ""
        case .connected(let rtt, let viewing):
            status = viewing ? "Live via USB" : "Connected via USB"
            detail = rtt.map { String(format: "round trip %.1f ms", $0) } ?? ""
            if hot { detail += detail.isEmpty ? "hot: 720p" : " · hot: 720p" }
        case .failed(let why):
            status = "Waiting for laptop"
            detail = why
        case .laptopTooOld:
            status = "Update Iceperch on the computer"
            detail = "this app is newer · iceperch.com/linux"
        case .phoneTooOld:
            status = "Update this app"
            detail = "the computer's Iceperch is newer · App Store"
        case .confirmOnComputer:
            status = "Confirm on the computer"
            detail = "click Pair in its notification · nothing there? ⋯ → Help"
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
