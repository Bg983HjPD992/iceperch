// VideoToolbox emits H.264 in AVCC form (each NAL unit prefixed by its big-endian length) with SPS/PPS
// kept in the format description. PROTOCOL.md wants Annex B (start codes) with SPS and PPS in front of
// every IDR, so the laptop can join at any keyframe.

import Foundation

public enum AnnexB {
    public static let startCode: [UInt8] = [0, 0, 0, 1]

    public enum ConversionError: Error, Equatable {
        case badLengthSize(Int)
        case truncated(offset: Int)
    }

    /// One access unit in Annex B. `parameterSets` (SPS, PPS) are written first when given: pass them for
    /// every keyframe.
    public static func fromAVCC(_ avcc: Data, nalLengthSize: Int = 4, parameterSets: [Data] = []) throws -> Data {
        guard [1, 2, 4].contains(nalLengthSize) else { throw ConversionError.badLengthSize(nalLengthSize) }
        var out = Data(capacity: avcc.count + parameterSets.reduce(0) { $0 + $1.count + 4 } + 16)
        for set in parameterSets {
            out.append(contentsOf: startCode)
            out.append(set)
        }
        var i = avcc.startIndex
        while i < avcc.endIndex {
            guard avcc.endIndex - i >= nalLengthSize else { throw ConversionError.truncated(offset: i - avcc.startIndex) }
            var length = 0
            for k in 0..<nalLengthSize { length = length << 8 | Int(avcc[i + k]) }
            i += nalLengthSize
            guard avcc.endIndex - i >= length else { throw ConversionError.truncated(offset: i - avcc.startIndex) }
            out.append(contentsOf: startCode)
            out.append(avcc[i..<(i + length)])
            i += length
        }
        return out
    }

    /// NAL unit types (low 5 bits of each NAL header) in an Annex B buffer. For tests and checks.
    public static func nalTypes(_ annexB: Data) -> [UInt8] {
        var types: [UInt8] = []
        let bytes = [UInt8](annexB)
        var i = 0
        while i + 3 < bytes.count {
            if bytes[i] == 0, bytes[i + 1] == 0, bytes[i + 2] == 1 {
                types.append(bytes[i + 3] & 0x1F)
                i += 3
            } else {
                i += 1
            }
        }
        return types
    }
}
