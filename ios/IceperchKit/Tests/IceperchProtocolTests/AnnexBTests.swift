import Foundation
import Testing
@testable import IceperchProtocol

@Suite struct AnnexBTests {
    let sps = Data([0x67, 0x64, 0x00, 0x28])
    let pps = Data([0x68, 0xEE, 0x3C, 0x80])
    let idr = Data([0x65, 0x88, 0x84, 0x00, 0x33])
    let sei = Data([0x06, 0x05, 0x01])
    let slice = Data([0x41, 0x9A, 0x02])

    func avcc(_ nals: [Data], lengthSize: Int = 4) -> Data {
        var out = Data()
        for nal in nals {
            let n = nal.count
            for k in stride(from: lengthSize - 1, through: 0, by: -1) { out.append(UInt8((n >> (8 * k)) & 0xFF)) }
            out.append(nal)
        }
        return out
    }

    @Test func keyframeGetsParameterSetsFirst() throws {
        let out = try AnnexB.fromAVCC(avcc([sei, idr]), parameterSets: [sps, pps])
        var expected = Data()
        for nal in [sps, pps, sei, idr] { expected.append(contentsOf: AnnexB.startCode); expected.append(nal) }
        #expect(out == expected)
        #expect(AnnexB.nalTypes(out) == [7, 8, 6, 5])
    }

    @Test func deltaFrameHasNoParameterSets() throws {
        let out = try AnnexB.fromAVCC(avcc([slice]))
        #expect(out == Data(AnnexB.startCode) + slice)
        #expect(AnnexB.nalTypes(out) == [1])
    }

    @Test func otherLengthSizes() throws {
        for size in [1, 2] {
            let out = try AnnexB.fromAVCC(avcc([slice, slice], lengthSize: size), nalLengthSize: size)
            #expect(AnnexB.nalTypes(out) == [1, 1])
        }
    }

    @Test func worksOnSlicedData() throws {
        // Data slices keep their parent's indices; the converter must not assume startIndex == 0.
        let whole = Data([0xFF, 0xFF]) + avcc([slice])
        let out = try AnnexB.fromAVCC(whole.dropFirst(2))
        #expect(out == Data(AnnexB.startCode) + slice)
    }

    @Test func truncatedInputThrows() {
        var bad = avcc([idr])
        bad.removeLast()
        #expect(throws: AnnexB.ConversionError.self) { try AnnexB.fromAVCC(bad) }
        #expect(throws: AnnexB.ConversionError.badLengthSize(3)) { try AnnexB.fromAVCC(Data(), nalLengthSize: 3) }
    }
}
