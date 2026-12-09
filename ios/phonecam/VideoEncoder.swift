import CoreMedia
import Foundation
import PhonecamProtocol
import VideoToolbox

/// Hardware H.264 for PROTOCOL.md: real-time, low-latency rate control, no frame reordering (no B-frames),
/// a keyframe every 2 s and on request, BT.709 tags. Output is Annex B with SPS/PPS before every IDR.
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

    func invalidate() {
        lock.withLock {
            if let session {
                VTCompressionSessionCompleteFrames(session, untilPresentationTimeStamp: .invalid)
                VTCompressionSessionInvalidate(session)
            }
            session = nil
            keyframePending = true
        }
    }

    /// Called on the capture queue for every frame that should be sent (upright, at `size`).
    func encode(_ pixelBuffer: CVPixelBuffer, pts: CMTime, forceKeyframe: Bool = false) {
        let (session, forceKey): (VTCompressionSession?, Bool) = lock.withLock {
            if session == nil { session = makeSession(_size) }
            let force = keyframePending || forceKeyframe
            keyframePending = false
            return (session, force)
        }
        guard let session else { return }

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
            NSLog("phonecam: encode failed (%d); rebuilding the encoder", status)
            invalidate()
        }
    }

    private func makeSession(_ size: Size) -> VTCompressionSession? {
        let (width, height, bitrate) = (size.width, size.height, size.bitrate)
        let spec = [kVTVideoEncoderSpecification_EnableLowLatencyRateControl: kCFBooleanTrue] as CFDictionary
        var session: VTCompressionSession?
        let status = VTCompressionSessionCreate(
            allocator: nil, width: width, height: height, codecType: kCMVideoCodecType_H264,
            encoderSpecification: spec, imageBufferAttributes: nil, compressedDataAllocator: nil,
            outputCallback: nil, refcon: nil, compressionSessionOut: &session)
        guard status == noErr, let session else {
            NSLog("phonecam: VTCompressionSessionCreate failed (%d)", status)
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
            // Standard HD colour, written into the SPS VUI; the laptop converts for Firefox (ios/PLAN.md).
            kVTCompressionPropertyKey_ColorPrimaries: kCVImageBufferColorPrimaries_ITU_R_709_2,
            kVTCompressionPropertyKey_TransferFunction: kCVImageBufferTransferFunction_ITU_R_709_2,
            kVTCompressionPropertyKey_YCbCrMatrix: kCVImageBufferYCbCrMatrix_ITU_R_709_2,
        ]
        for (key, value) in props {
            let s = VTSessionSetProperty(session, key: key, value: value as CFTypeRef)
            if s != noErr { NSLog("phonecam: encoder property %@ not set (%d)", key as String, s) }
        }
        VTCompressionSessionPrepareToEncodeFrames(session)
        NSLog("phonecam: encoder ready %dx%d@%d, %d bit/s", width, height, fps, bitrate)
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
            NSLog("phonecam: AVCC to Annex B failed: %@", String(describing: error))
        }
    }
}
