import AVFoundation
import Foundation
import VideoToolbox

/// Camera capture (ios/PLAN.md steps 3 and 5): a physical wide-angle camera (rear by default, front on
/// tap; never the virtual multi-lens device), stabilization off, BT.709 video-range frames, no mirroring.
///
/// Output is 1920×1080 landscape, upright (1280×720 while the phone is hot):
/// - phone in landscape: a 1920×1080 capture format, used whole (rotated 0° or 180° to stay upright);
/// - phone in portrait: a 3840×2160 format rotated upright (2160×3840), the centre 16:9 strip
///   (2160×1215) cut out and scaled to 1920×1080.
/// Which way the phone is held comes from AVCaptureDevice.RotationCoordinator (physical orientation).
final class CameraPipeline: NSObject, AVCaptureVideoDataOutputSampleBufferDelegate, @unchecked Sendable {
    enum Position: String, Sendable { case rear, front }
    enum Mounting: String, Sendable { case landscape, portrait }

    struct State: Equatable, Sendable {
        var camera: Position
        var orientation: Mounting
        /// Heat step-down (SPEC.md "Phone getting hot"): frames are scaled to 1280×720.
        var hot = false

        var width: Int32 { hot ? 1280 : CameraPipeline.width }
        var height: Int32 { hot ? 720 : CameraPipeline.height }
    }

    static let width: Int32 = 1920
    static let height: Int32 = 1080
    static let fps: Int32 = 30
    /// In dim light exposure may stretch to 1/24 s instead of raising sensor gain (SPEC.md "Dim room").
    static let minFps: Int32 = 24

    /// Every frame, upright at `state.width`×`state.height`, on the capture queue. `changed` is true for the first frame after a
    /// camera or orientation change: send FORMAT and force a keyframe with it.
    var onFrame: @Sendable (_ pixels: CVPixelBuffer, _ pts: CMTime, _ state: State, _ changed: Bool) -> Void = { _, _, _, _ in }

    let previewLayer: AVCaptureVideoPreviewLayer

    private let session = AVCaptureSession()
    private let sessionQueue = DispatchQueue(label: "iceperch.camera.session")
    private let outputQueue = DispatchQueue(label: "iceperch.camera.frames", qos: .userInteractive)
    private let output = AVCaptureVideoDataOutput()
    private var input: AVCaptureDeviceInput?
    private var coordinator: AVCaptureDevice.RotationCoordinator?
    private var angleObservation: NSKeyValueObservation?
    private var previewObservation: NSKeyValueObservation?
    private var configured = false

    // Read on the output queue, written on the session queue under the lock.
    private let lock = NSLock()
    private var _state: State
    private var _changed = true
    private var cropToPortraitStrip = false
    private var transfer: VTPixelTransferSession?
    private var pool: CVPixelBufferPool?
    private var poolSize: (Int32, Int32) = (0, 0)

    private static let cameraKey = "camera"
    /// Hidden debug override (launch argument `-iceperchForceOrientation portrait|landscape`).
    private static let forceOrientationKey = "iceperchForceOrientation"

    override init() {
        let saved = UserDefaults.standard.string(forKey: Self.cameraKey).flatMap(Position.init) ?? .rear
        _state = State(camera: saved, orientation: .landscape)
        previewLayer = AVCaptureVideoPreviewLayer(session: session)
        previewLayer.videoGravity = .resizeAspect
        super.init()
    }

    var state: State { lock.withLock { _state } }

    /// Asks for camera access if needed, then starts. Calls back with false if access is denied.
    func start(completion: @escaping @Sendable (Bool) -> Void) {
        AVCaptureDevice.requestAccess(for: .video) { granted in
            guard granted else { completion(false); return }
            self.sessionQueue.async {
                if !self.configured { self.configured = self.configure() }
                if self.configured && !self.session.isRunning { self.session.startRunning() }
                completion(self.configured)
            }
        }
    }

    func stop() {
        sessionQueue.async {
            if self.session.isRunning { self.session.stopRunning() }
        }
    }

    /// The app's one control: rear <-> front. Remembered across launches.
    func flipCamera() {
        sessionQueue.async {
            guard self.configured else { return }
            let next: Position = self.state.camera == .rear ? .front : .rear
            UserDefaults.standard.set(next.rawValue, forKey: Self.cameraKey)
            self.apply(camera: next, orientation: self.state.orientation)
        }
    }

    /// Heat step-down on/off. Takes effect on the next frame, which carries `changed`.
    func setHot(_ hot: Bool) {
        lock.withLock {
            guard _state.hot != hot else { return }
            _state.hot = hot
            _changed = true
        }
    }

    // MARK: configuration (session queue)

    private func configure() -> Bool {
        session.beginConfiguration()
        session.sessionPreset = .inputPriority
        session.automaticallyConfiguresCaptureDeviceForWideColor = false  // keep sRGB/BT.709, not P3
        output.videoSettings = [kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange]
        output.alwaysDiscardsLateVideoFrames = true
        output.setSampleBufferDelegate(self, queue: outputQueue)
        guard session.canAddOutput(output) else {
            session.commitConfiguration()
            NSLog("Iceperch: cannot add video output")
            return false
        }
        session.addOutput(output)
        session.commitConfiguration()
        return apply(camera: state.camera, orientation: .landscape, initial: true)
    }

    /// Switch camera and/or mounting. Reconfigures the session; the next frame carries `changed`.
    @discardableResult
    private func apply(camera: Position, orientation requested: Mounting, initial: Bool = false) -> Bool {
        let position: AVCaptureDevice.Position = camera == .rear ? .back : .front
        guard let device = AVCaptureDevice.default(.builtInWideAngleCamera, for: .video, position: position) else {
            NSLog("Iceperch: no %@ wide-angle camera", camera.rawValue)
            return false
        }
        session.beginConfiguration()
        defer { session.commitConfiguration() }

        if input?.device != device {
            if let input { session.removeInput(input) }
            guard let newInput = try? AVCaptureDeviceInput(device: device), session.canAddInput(newInput) else {
                NSLog("Iceperch: cannot add %@ camera input", camera.rawValue)
                return false
            }
            session.addInput(newInput)
            input = newInput
            watchRotation(of: device)
        }

        let orientation = forcedOrientation ?? (initial ? mounting(for: captureAngle) : requested)
        guard let format = Self.pickFormat(device, portrait: orientation == .portrait) else {
            NSLog("Iceperch: no suitable format for %@ %@", camera.rawValue, orientation.rawValue)
            return false
        }
        do {
            try device.lockForConfiguration()
            device.activeFormat = format
            if format.supportedColorSpaces.contains(.sRGB) { device.activeColorSpace = .sRGB }
            device.activeVideoMinFrameDuration = CMTime(value: 1, timescale: Self.fps)
            device.activeVideoMaxFrameDuration = Self.supports(format, fps: Self.minFps)
                ? CMTime(value: 1, timescale: Self.minFps) : CMTime(value: 1, timescale: Self.fps)
            Self.tuneImageQuality(device, format: format)
            device.unlockForConfiguration()
        } catch {
            NSLog("Iceperch: lockForConfiguration failed: %@", String(describing: error))
            return false
        }

        if let connection = output.connection(with: .video) {
            if connection.isVideoStabilizationSupported { connection.preferredVideoStabilizationMode = .off }
            if connection.isVideoMirroringSupported {
                connection.automaticallyAdjustsVideoMirroring = false
                connection.isVideoMirrored = false  // meeting apps mirror the self-view themselves
            }
            let angle = Self.uprightAngle(captureAngle, for: orientation)
            if connection.isVideoRotationAngleSupported(angle) { connection.videoRotationAngle = angle }
        }

        lock.withLock {
            _state = State(camera: camera, orientation: orientation, hot: _state.hot)
            cropToPortraitStrip = orientation == .portrait
            _changed = true
        }
        NSLog("Iceperch: %@ camera, %@, format %@", camera.rawValue, orientation.rawValue, format.description)
        return true
    }

    /// SPEC.md "Automatic image quality": let Apple's processing work, steered toward faces.
    /// Called with the device locked.
    private static func tuneImageQuality(_ device: AVCaptureDevice, format: AVCaptureDevice.Format) {
        if device.isFocusModeSupported(.continuousAutoFocus) { device.focusMode = .continuousAutoFocus }
        if device.isExposureModeSupported(.continuousAutoExposure) { device.exposureMode = .continuousAutoExposure }
        if device.isWhiteBalanceModeSupported(.continuousAutoWhiteBalance) {
            device.whiteBalanceMode = .continuousAutoWhiteBalance
        }
        // Face in frame -> exposure and focus follow the face (the system default; made explicit).
        device.automaticallyAdjustsFaceDrivenAutoExposureEnabled = true
        device.automaticallyAdjustsFaceDrivenAutoFocusEnabled = true
        // Window behind you -> video HDR, wherever this format supports it. Output stays SDR BT.709.
        if format.isVideoHDRSupported {
            device.automaticallyAdjustsVideoHDREnabled = false
            device.isVideoHDREnabled = true
        }
        // Dim room -> longer exposure (down to 24 fps above), not the gain-raising low-light boost.
        if device.isLowLightBoostSupported { device.automaticallyEnablesLowLightBoostWhenAvailable = false }
        NSLog("Iceperch: image: video HDR %@, frame rate %d-%d fps",
              format.isVideoHDRSupported ? "on" : "unsupported",
              device.activeVideoMaxFrameDuration.timescale, device.activeVideoMinFrameDuration.timescale)
    }

    private static func supports(_ format: AVCaptureDevice.Format, fps: Int32) -> Bool {
        format.videoSupportedFrameRateRanges.contains { $0.minFrameRate <= Double(fps) && Double(fps) <= $0.maxFrameRate }
    }

    // MARK: orientation

    private var captureAngle: CGFloat { coordinator?.videoRotationAngleForHorizonLevelCapture ?? 0 }

    private var forcedOrientation: Mounting? {
        UserDefaults.standard.string(forKey: Self.forceOrientationKey).flatMap(Mounting.init)
    }

    private func mounting(for angle: CGFloat) -> Mounting {
        let a = Int((angle.truncatingRemainder(dividingBy: 360) + 360).rounded()) % 360
        return (a == 90 || a == 270) ? .portrait : .landscape
    }

    /// The coordinator's horizon-level angle, or (when the mounting is forced for debugging) the nearest
    /// angle that gives that mounting.
    private static func uprightAngle(_ angle: CGFloat, for mounting: Mounting) -> CGFloat {
        let a = Int((angle.truncatingRemainder(dividingBy: 360) + 360).rounded()) % 360
        let isPortrait = a == 90 || a == 270
        if (mounting == .portrait) == isPortrait { return CGFloat(a) }
        return CGFloat((a + 90) % 360)
    }

    private func watchRotation(of device: AVCaptureDevice) {
        let coordinator = AVCaptureDevice.RotationCoordinator(device: device, previewLayer: previewLayer)
        self.coordinator = coordinator
        angleObservation = coordinator.observe(\.videoRotationAngleForHorizonLevelCapture, options: [.new]) { [weak self] _, _ in
            guard let self else { return }
            self.sessionQueue.async { self.rotationChanged() }
        }
        previewObservation = coordinator.observe(\.videoRotationAngleForHorizonLevelPreview, options: [.initial, .new]) { [weak self] coordinator, _ in
            let angle = coordinator.videoRotationAngleForHorizonLevelPreview
            DispatchQueue.main.async {
                guard let connection = self?.previewLayer.connection, connection.isVideoRotationAngleSupported(angle) else { return }
                connection.videoRotationAngle = angle
            }
        }
    }

    private func rotationChanged() {
        guard configured, forcedOrientation == nil else { return }
        let mounting = mounting(for: captureAngle)
        if mounting != state.orientation {
            apply(camera: state.camera, orientation: mounting)
        } else if let connection = output.connection(with: .video) {
            // Same mounting, other way up (e.g. landscape turned 180°): only the rotation changes.
            let angle = Self.uprightAngle(captureAngle, for: mounting)
            if connection.videoRotationAngle != angle, connection.isVideoRotationAngleSupported(angle) {
                connection.videoRotationAngle = angle
                lock.withLock { _changed = true }  // a keyframe right away, so the flip is clean
            }
        }
    }

    /// The format for a mounting: 1920×1080 for landscape, 3840×2160 for portrait (the crop source),
    /// 420v, 30 fps, preferring video HDR support, then full-sensor readout over binned.
    private static func pickFormat(_ device: AVCaptureDevice, portrait: Bool) -> AVCaptureDevice.Format? {
        let (w, h): (Int32, Int32) = portrait ? (3840, 2160) : (width, height)
        let candidates = device.formats.filter { format in
            let dims = CMVideoFormatDescriptionGetDimensions(format.formatDescription)
            let subtype = CMFormatDescriptionGetMediaSubType(format.formatDescription)
            return dims.width == w && dims.height == h
                && subtype == kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange
                && supports(format, fps: fps)
        }
        return candidates.first { $0.isVideoHDRSupported && !$0.isVideoBinned }
            ?? candidates.first { $0.isVideoHDRSupported }
            ?? candidates.first { !$0.isVideoBinned }
            ?? candidates.first
    }

    // MARK: frames (output queue)

    func captureOutput(_ output: AVCaptureOutput, didOutput sampleBuffer: CMSampleBuffer,
                       from connection: AVCaptureConnection) {
        guard let pixels = CMSampleBufferGetImageBuffer(sampleBuffer) else { return }
        let pts = CMSampleBufferGetPresentationTimeStamp(sampleBuffer)
        let (state, changed, crop) = lock.withLock {
            let c = _changed
            _changed = false
            return (_state, c, cropToPortraitStrip)
        }
        let w = CVPixelBufferGetWidth(pixels), h = CVPixelBufferGetHeight(pixels)
        if !crop && w == Int(state.width) && h == Int(state.height) {
            onFrame(pixels, pts, state, changed)
        } else if let scaled = cropAndScale(pixels, to: (state.width, state.height)) {
            onFrame(scaled, pts, state, changed)
        }
    }

    /// Centre 16:9 strip of an upright frame, scaled to `size` (portrait: 2160×3840 -> 2160×1215 -> 1920×1080).
    private func cropAndScale(_ source: CVPixelBuffer, to size: (Int32, Int32)) -> CVPixelBuffer? {
        if transfer == nil {
            var session: VTPixelTransferSession?
            VTPixelTransferSessionCreate(allocator: nil, pixelTransferSessionOut: &session)
            if let session {
                VTSessionSetProperty(session, key: kVTPixelTransferPropertyKey_ScalingMode,
                                     value: kVTScalingMode_CropSourceToCleanAperture)
            }
            transfer = session
        }
        if pool == nil || poolSize != size {
            pool = nil
            poolSize = size
            let attrs: [CFString: Any] = [
                kCVPixelBufferPixelFormatTypeKey: kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange,
                kCVPixelBufferWidthKey: size.0,
                kCVPixelBufferHeightKey: size.1,
                kCVPixelBufferIOSurfacePropertiesKey: [:] as CFDictionary,
            ]
            CVPixelBufferPoolCreate(nil, nil, attrs as CFDictionary, &pool)
        }
        guard let transfer, let pool else { return nil }
        var out: CVPixelBuffer?
        guard CVPixelBufferPoolCreatePixelBuffer(nil, pool, &out) == kCVReturnSuccess, let out else { return nil }

        let w = CVPixelBufferGetWidth(source), h = CVPixelBufferGetHeight(source)
        // Largest 16:9 rectangle, centred (clean aperture offsets are from the centre).
        let cropW = min(w, h * 16 / 9), cropH = min(h, w * 9 / 16)
        let aperture: [CFString: Any] = [
            kCVImageBufferCleanApertureWidthKey: cropW,
            kCVImageBufferCleanApertureHeightKey: cropH,
            kCVImageBufferCleanApertureHorizontalOffsetKey: 0,
            kCVImageBufferCleanApertureVerticalOffsetKey: 0,
        ]
        CVBufferSetAttachment(source, kCVImageBufferCleanApertureKey, aperture as CFDictionary, .shouldNotPropagate)
        guard VTPixelTransferSessionTransferImage(transfer, from: source, to: out) == noErr else { return nil }
        for key in [kCVImageBufferColorPrimariesKey, kCVImageBufferTransferFunctionKey, kCVImageBufferYCbCrMatrixKey] {
            if let value = CVBufferCopyAttachment(source, key, nil) {
                CVBufferSetAttachment(out, key, value, .shouldPropagate)
            }
        }
        return out
    }
}
