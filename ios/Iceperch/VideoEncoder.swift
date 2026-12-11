import CoreMedia
import Foundation
import IceperchProtocol
import VideoToolbox

/// Hardware H.264 for PROTOCOL.md: real-time, low-latency rate control, no frame reordering (no B-frames),
/// a keyframe every 2 s and on request. Output is Annex B with SPS/PPS before every IDR.
///
/// Colour: BT.709 as the camera delivers it, or BT.601 when the laptop asks (PROTOCOL.md CLIENT), converted
/// here on the GPU (VTPixelTransferSession) and tagged in the SPS VUI as 6/1/6. A change takes effect by
/// rebuilding the session, so the new matrix starts with an IDR.
final class VideoEncoder: @unchecked Sendable {
    struct Output: Sendable {
        var annexB: Data
        var keyframe: Bool
        var ptsUs: UInt64
    }

    struct Size: Equatable, Sendable {
        var width: Int32
        var height: Int32
        var bitrate: Int
    }

    let fps: Int32
    var width: Int32 { size.width }
    var height: Int32 { size.height }
    var bitrate: Int { size.bitrate }
    /// Current output size and bitrate; change it with `resize`.
    var size: Size { lock.withLock { _size } }
    var onOutput: @Sendable (Output) -> Void = { _ in }

    private let lock = NSLock()
    private var session: VTCompressionSession?
    private var keyframePending = true
    private var _size: Size
    /// The matrix the laptop asked for, and the one the current session encodes.
    private var wantedMatrix: ColourMatrix = .bt709
    private var sessionMatrix: ColourMatrix = .bt709
    // BT.709 -> BT.601 conversion; used only on the capture queue (encode()).
    private var transfer: VTPixelTransferSession?
    private var pool: CVPixelBufferPool?
    private var poolSize = (width: 0, height: 0)

    init(width: Int32, height: Int32, fps: Int32, bitrate: Int) {
        _size = Size(width: width, height: height, bitrate: bitrate)
        self.fps = fps
    }

    /// New output size/bitrate (heat step-down). The session is rebuilt; the next frame is an IDR.
    func resize(_ size: Size) {
        guard size != self.size else { return }
        invalidate()
        lock.withLock { _size = size }
    }

    deinit { invalidate() }

    /// The next encoded frame will be an IDR.
    func requestKeyframe() {
        lock.withLock { keyframePending = true }
    }

    /// Colour matrix for the stream (CLIENT). Takes effect at the next frame, which is an IDR.
    func setMatrix(_ matrix: ColourMatrix) {
        lock.withLock { wantedMatrix = matrix }
    }

    func invalidate() {
        lock.withLock { invalidateLocked() }
    }

    private func invalidateLocked() {
        if let session {
            VTCompressionSessionCompleteFrames(session, untilPresentationTimeStamp: .invalid)
            VTCompressionSessionInvalidate(session)
        }
        session = nil
        keyframePending = true
    }

    /// Called on the capture queue for every frame that should be sent (upright, at `size`).
    func encode(_ pixelBuffer: CVPixelBuffer, pts: CMTime, forceKeyframe: Bool = false) {
        let (session, forceKey, matrix): (VTCompressionSession?, Bool, ColourMatrix) = lock.withLock {
            if wantedMatrix != sessionMatrix {
                invalidateLocked()  // new tags in the SPS; the new session starts with an IDR
                sessionMatrix = wantedMatrix
                NSLog("Iceperch: colour matrix -> %@", sessionMatrix.rawValue)
            }
            if session == nil { session = makeSession(_size, matrix: sessionMatrix) }
            let force = keyframePending || forceKeyframe
            keyframePending = false
            return (session, force, sessionMatrix)
        }
        guard let session else { return }
        var pixelBuffer = pixelBuffer
        if matrix == .bt601 {
            guard let converted = convertToBT601(pixelBuffer) else { return }
            pixelBuffer = converted
        }

        let props: CFDictionary? = forceKey
            ? [kVTEncodeFrameOptionKey_ForceKeyFrame: kCFBooleanTrue] as CFDictionary
            : nil
        let status = VTCompressionSessionEncodeFrame(
            session, imageBuffer: pixelBuffer, presentationTimeStamp: pts, duration: .invalid,
            frameProperties: props, infoFlagsOut: nil
        ) { [weak self] status, _, sample in
            guard status == noErr, let sample else { return }
            self?.emit(sample, pts: pts)
        }
        if status != noErr {
            NSLog("Iceperch: encode failed (%d); rebuilding the encoder", status)
            invalidate()
        }
    }

    /// The camera's BT.709 Y'CbCr re-expressed with the BT.601 matrix, on the GPU. Only the matrix changes:
    /// primaries and transfer are not converted (the laptop's own 709->601 step does the same), then the
    /// buffer is labelled as the SPS VUI will be (SMPTE 170M primaries; vapostproc mishandles a 601 matrix
    /// with BT.709 primaries, see linux tests/test_colour.py).
    private func convertToBT601(_ source: CVPixelBuffer) -> CVPixelBuffer? {
        if transfer == nil {
            var session: VTPixelTransferSession?
            VTPixelTransferSessionCreate(allocator: nil, pixelTransferSessionOut: &session)
            if let session {
                VTSessionSetProperty(session, key: kVTPixelTransferPropertyKey_DestinationYCbCrMatrix,
                                     value: kCVImageBufferYCbCrMatrix_ITU_R_601_4)
            }
            transfer = session
        }
        let w = CVPixelBufferGetWidth(source), h = CVPixelBufferGetHeight(source)
        if pool == nil || poolSize != (w, h) {
            pool = nil
            poolSize = (w, h)
            let attrs: [CFString: Any] = [
                kCVPixelBufferPixelFormatTypeKey: kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange,
                kCVPixelBufferWidthKey: w,
                kCVPixelBufferHeightKey: h,
                kCVPixelBufferIOSurfacePropertiesKey: [:] as CFDictionary,
            ]
            CVPixelBufferPoolCreate(nil, nil, attrs as CFDictionary, &pool)
        }
        guard let transfer, let pool else { return nil }
        var out: CVPixelBuffer?
        guard CVPixelBufferPoolCreatePixelBuffer(nil, pool, &out) == kCVReturnSuccess, let out else { return nil }
        // The source is BT.709; say so if the camera did not, so the transfer knows what it converts from.
        if CVBufferCopyAttachment(source, kCVImageBufferYCbCrMatrixKey, nil) == nil {
            CVBufferSetAttachment(source, kCVImageBufferYCbCrMatrixKey, kCVImageBufferYCbCrMatrix_ITU_R_709_2,
                                  .shouldPropagate)
        }
        let status = VTPixelTransferSessionTransferImage(transfer, from: source, to: out)
        guard status == noErr else {
            NSLog("Iceperch: BT.601 conversion failed (%d)", status)
            return nil
        }
        let tags: [(CFString, CFString)] = [
            (kCVImageBufferYCbCrMatrixKey, kCVImageBufferYCbCrMatrix_ITU_R_601_4),
            (kCVImageBufferColorPrimariesKey, kCVImageBufferColorPrimaries_SMPTE_C),
            (kCVImageBufferTransferFunctionKey, kCVImageBufferTransferFunction_ITU_R_709_2),
        ]
        for (key, value) in tags { CVBufferSetAttachment(out, key, value, .shouldPropagate) }
        return out
    }

    private func makeSession(_ size: Size, matrix: ColourMatrix) -> VTCompressionSession? {
        let (width, height, bitrate) = (size.width, size.height, size.bitrate)
        let spec = [kVTVideoEncoderSpecification_EnableLowLatencyRateControl: kCFBooleanTrue] as CFDictionary
        var session: VTCompressionSession?
        let status = VTCompressionSessionCreate(
            allocator: nil, width: width, height: height, codecType: kCMVideoCodecType_H264,
            encoderSpecification: spec, imageBufferAttributes: nil, compressedDataAllocator: nil,
            outputCallback: nil, refcon: nil, compressionSessionOut: &session)
        guard status == noErr, let session else {
            NSLog("Iceperch: VTCompressionSessionCreate failed (%d)", status)
            return nil
        }
        let props: [CFString: Any] = [
            kVTCompressionPropertyKey_RealTime: true,
            // Low-latency rate control supports Constrained Baseline/High; Constrained High has no B-frames.
            kVTCompressionPropertyKey_ProfileLevel: kVTProfileLevel_H264_ConstrainedHigh_AutoLevel,
            kVTCompressionPropertyKey_AllowFrameReordering: false,
            kVTCompressionPropertyKey_ExpectedFrameRate: fps,
            kVTCompressionPropertyKey_MaxKeyFrameInterval: fps * 2,
            kVTCompressionPropertyKey_MaxKeyFrameIntervalDuration: 2.0,
            kVTCompressionPropertyKey_AverageBitRate: bitrate,
            // Written into the SPS VUI. BT.709: standard HD, 1/1/1; the laptop converts for Firefox on its
            // GPU. BT.601 (laptop decodes in software, CLIENT): 6/1/6, already converted (convertToBT601).
            kVTCompressionPropertyKey_ColorPrimaries: matrix == .bt601
                ? kCVImageBufferColorPrimaries_SMPTE_C : kCVImageBufferColorPrimaries_ITU_R_709_2,
            kVTCompressionPropertyKey_TransferFunction: kCVImageBufferTransferFunction_ITU_R_709_2,
            kVTCompressionPropertyKey_YCbCrMatrix: matrix == .bt601
                ? kCVImageBufferYCbCrMatrix_ITU_R_601_4 : kCVImageBufferYCbCrMatrix_ITU_R_709_2,
        ]
        for (key, value) in props {
            let s = VTSessionSetProperty(session, key: key, value: value as CFTypeRef)
            if s != noErr { NSLog("Iceperch: encoder property %@ not set (%d)", key as String, s) }
        }
        VTCompressionSessionPrepareToEncodeFrames(session)
        NSLog("Iceperch: encoder ready %dx%d@%d, %d bit/s, %@", width, height, fps, bitrate, matrix.rawValue)
        return session
    }

    private func emit(_ sample: CMSampleBuffer, pts: CMTime) {
        let attachments = CMSampleBufferGetSampleAttachmentsArray(sample, createIfNecessary: false)
            as? [[CFString: Any]]
        let notSync = attachments?.first?[kCMSampleAttachmentKey_NotSync] as? Bool ?? false
        let keyframe = !notSync

        guard let block = CMSampleBufferGetDataBuffer(sample),
              let format = CMSampleBufferGetFormatDescription(sample) else { return }
        var length = 0
        var pointer: UnsafeMutablePointer<CChar>?
        guard CMBlockBufferGetDataPointer(block, atOffset: 0, lengthAtOffsetOut: nil, totalLengthOut: &length,
                                          dataPointerOut: &pointer) == noErr, let pointer else { return }
        let avcc = Data(bytes: pointer, count: length)

        var parameterSets: [Data] = []
        var nalLengthSize: Int32 = 4
        if keyframe {
            var count = 0
            CMVideoFormatDescriptionGetH264ParameterSetAtIndex(
                format, parameterSetIndex: 0, parameterSetPointerOut: nil, parameterSetSizeOut: nil,
                parameterSetCountOut: &count, nalUnitHeaderLengthOut: &nalLengthSize)
            for i in 0..<count {
                var setPointer: UnsafePointer<UInt8>?
                var setSize = 0
                if CMVideoFormatDescriptionGetH264ParameterSetAtIndex(
                    format, parameterSetIndex: i, parameterSetPointerOut: &setPointer,
                    parameterSetSizeOut: &setSize, parameterSetCountOut: nil, nalUnitHeaderLengthOut: nil) == noErr,
                    let setPointer {
                    parameterSets.append(Data(bytes: setPointer, count: setSize))
                }
            }
        } else {
            CMVideoFormatDescriptionGetH264ParameterSetAtIndex(
                format, parameterSetIndex: 0, parameterSetPointerOut: nil, parameterSetSizeOut: nil,
                parameterSetCountOut: nil, nalUnitHeaderLengthOut: &nalLengthSize)
        }

        do {
            let annexB = try AnnexB.fromAVCC(avcc, nalLengthSize: Int(nalLengthSize), parameterSets: parameterSets)
            // pts is on the host clock (mach time), the same clock as Clock.nowUs().
            let ptsUs = UInt64(max(0, CMTimeGetSeconds(pts) * 1_000_000))
            onOutput(Output(annexB: annexB, keyframe: keyframe, ptsUs: ptsUs))
        } catch {
            NSLog("Iceperch: AVCC to Annex B failed: %@", String(describing: error))
        }
    }
}
