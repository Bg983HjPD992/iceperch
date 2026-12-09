import AVFoundation
import Foundation

/// Camera capture for ios/PLAN.md step 3: the rear physical wide-angle camera (never the virtual
/// multi-lens device), 1920×1080 at 30 fps, stabilization off, BT.709 (sRGB colour space) video-range
/// frames, handed to `onFrame` on the capture queue.
final class CameraPipeline: NSObject, AVCaptureVideoDataOutputSampleBufferDelegate, @unchecked Sendable {
    static let width: Int32 = 1920
    static let height: Int32 = 1080
    static let fps: Int32 = 30

    var onFrame: @Sendable (CMSampleBuffer) -> Void = { _ in }

    private let session = AVCaptureSession()
    private let sessionQueue = DispatchQueue(label: "phonecam.camera.session")
    private let outputQueue = DispatchQueue(label: "phonecam.camera.frames", qos: .userInteractive)
    private var configured = false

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

    private func configure() -> Bool {
        guard let device = AVCaptureDevice.default(.builtInWideAngleCamera, for: .video, position: .back) else {
            NSLog("phonecam: no rear wide-angle camera")
            return false
        }
        session.beginConfiguration()
        defer { session.commitConfiguration() }
        session.sessionPreset = .inputPriority
        session.automaticallyConfiguresCaptureDeviceForWideColor = false  // keep sRGB/BT.709, not P3

        guard let input = try? AVCaptureDeviceInput(device: device), session.canAddInput(input) else {
            NSLog("phonecam: cannot add camera input")
            return false
        }
        session.addInput(input)

        let output = AVCaptureVideoDataOutput()
        output.videoSettings = [kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange]
        output.alwaysDiscardsLateVideoFrames = true
        output.setSampleBufferDelegate(self, queue: outputQueue)
        guard session.canAddOutput(output) else {
            NSLog("phonecam: cannot add video output")
            return false
        }
        session.addOutput(output)

        guard let format = Self.pickFormat(device) else {
            NSLog("phonecam: no 1920x1080 %d fps format", Self.fps)
            return false
        }
        do {
            try device.lockForConfiguration()
            device.activeFormat = format
            if format.supportedColorSpaces.contains(.sRGB) { device.activeColorSpace = .sRGB }
            let frame = CMTime(value: 1, timescale: Self.fps)
            device.activeVideoMinFrameDuration = frame
            device.activeVideoMaxFrameDuration = frame
            device.unlockForConfiguration()
        } catch {
            NSLog("phonecam: lockForConfiguration failed: %@", String(describing: error))
            return false
        }

        if let connection = output.connection(with: .video) {
            if connection.isVideoStabilizationSupported { connection.preferredVideoStabilizationMode = .off }
            connection.isVideoMirrored = false
        }
        NSLog("phonecam: camera %@ format %@", device.localizedName, format.description)
        return true
    }

    /// A 1920×1080 420v format that runs at 30 fps, preferring full-sensor readout over binned.
    private static func pickFormat(_ device: AVCaptureDevice) -> AVCaptureDevice.Format? {
        let candidates = device.formats.filter { format in
            let dims = CMVideoFormatDescriptionGetDimensions(format.formatDescription)
            let subtype = CMFormatDescriptionGetMediaSubType(format.formatDescription)
            return dims.width == width && dims.height == height
                && subtype == kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange
                && format.videoSupportedFrameRateRanges.contains { $0.minFrameRate <= Double(fps) && Double(fps) <= $0.maxFrameRate }
        }
        return candidates.first { !$0.isVideoBinned } ?? candidates.first
    }

    func captureOutput(_ output: AVCaptureOutput, didOutput sampleBuffer: CMSampleBuffer,
                       from connection: AVCaptureConnection) {
        onFrame(sampleBuffer)
    }
}
