import Foundation
import Testing
@testable import IceperchProtocol

@Suite struct EncodeTests {
    @Test func headerLayout() {
        let data = Encode.message(.keyframeRequest)
        #expect(Array(data) == [0x50, 0x43, 0x10, 0x00, 0, 0, 0, 0])
    }

    @Test func lengthIsBigEndian() {
        let data = Encode.message(.hello, payload: Data(repeating: 0xAA, count: 0x0102))
        #expect(Array(data.prefix(8)) == [0x50, 0x43, 0x01, 0x00, 0x00, 0x00, 0x01, 0x02])
        #expect(data.count == 8 + 0x0102)
    }

    @Test func frameCarriesPtsFlagAndAccessUnit() {
        let au = Data([0, 0, 0, 1, 0x65, 0x88])
        let data = Encode.frame(ptsUs: 0x0102_0304_0506_0708, accessUnit: au, keyframe: true)
        #expect(Array(data.prefix(8)) == [0x50, 0x43, 0x02, 0x01, 0, 0, 0, 14])
        #expect(Array(data[8..<16]) == [1, 2, 3, 4, 5, 6, 7, 8])
        #expect(Data(data[16...]) == au)
        let delta = Encode.frame(ptsUs: 0, accessUnit: au, keyframe: false)
        #expect(delta[3] == 0)
    }

    @Test func pingPongRoundTrip() throws {
        let ping = Encode.ping(123_456_789)
        var reader = MessageReader()
        reader.feed(ping)
        let msg = try #require(try reader.next())
        #expect(msg.knownType == .ping)
        #expect(try Decode.u64(msg.payload) == 123_456_789)
        let pong = Encode.pong(echo: msg.payload)
        #expect(pong[2] == MessageType.pong.rawValue)
        #expect(Data(pong[8...]) == msg.payload)
    }

    /// The exact JSON the Python side (linux/iceperch/protocol.py) parses: keys from PROTOCOL.md.
    @Test func helloJSONKeys() throws {
        let info = FormatInfo(app: "0.1.0", device: "iPhone15,2", camera: "rear", orientation: "portrait",
                              width: 1920, height: 1080, fps: 30, bitrate: 25_000_000)
        let obj = try #require(try JSONSerialization.jsonObject(with: info.jsonData()) as? [String: Any])
        #expect(Set(obj.keys) == ["proto", "app", "device", "camera", "orientation", "width", "height",
                                  "fps", "codec", "bitrate", "rev"])
        #expect(obj["proto"] as? Int == 2)
        #expect(obj["codec"] as? String == "h264")
        #expect(obj["device"] as? String == "iPhone15,2")
        #expect(obj["width"] as? Int == 1920)
    }
}

@Suite struct ReaderTests {
    @Test func byteAtATime() throws {
        let stream = Encode.message(.hello, payload: Data("{}".utf8)) + Encode.ping(7) + Encode.message(.keyframeRequest)
        var reader = MessageReader()
        var got: [Message] = []
        for byte in stream {
            reader.feed(Data([byte]))
            got += try reader.drain()
        }
        #expect(got.map(\.type) == [0x01, 0x20, 0x10])
        #expect(got[0].payload == Data("{}".utf8))
        #expect(reader.buffered == 0)
    }

    @Test func partialMessageWaits() throws {
        let msg = Encode.ping(1)
        var reader = MessageReader()
        reader.feed(msg.prefix(10))
        #expect(try reader.next() == nil)
        reader.feed(msg.suffix(from: 10))
        #expect(try reader.next()?.knownType == .ping)
    }

    @Test func unknownTypeIsPassedThroughAndSkippable() throws {
        var unknown = Encode.message(.hello, payload: Data([1, 2, 3]))
        unknown[2] = 0x7F
        var reader = MessageReader()
        reader.feed(unknown + Encode.message(.keyframeRequest))
        let msgs = try reader.drain()
        #expect(msgs.count == 2)
        #expect(msgs[0].knownType == nil)
        #expect(msgs[0].payload.count == 3)
        #expect(msgs[1].knownType == .keyframeRequest)
    }

    @Test func badMagicThrows() {
        var reader = MessageReader()
        reader.feed(Data([0x50, 0x44, 0x01, 0, 0, 0, 0, 0]))
        #expect(throws: ProtocolError.badMagic) { try reader.next() }
    }

    @Test func oversizeLengthThrows() {
        var reader = MessageReader()
        // 16 MiB + 1, checked from the header alone, before any payload arrives.
        reader.feed(Data([0x50, 0x43, 0x02, 0, 0x01, 0x00, 0x00, 0x01]))
        #expect(throws: ProtocolError.payloadTooLarge(16 * 1024 * 1024 + 1)) { try reader.next() }
    }

    @Test func maxPayloadIsAllowed() throws {
        var reader = MessageReader()
        reader.feed(Data([0x50, 0x43, 0x02, 0, 0x01, 0x00, 0x00, 0x00]))
        #expect(try reader.next() == nil)  // waits for the payload rather than throwing
    }

    @Test func shortU64Throws() {
        #expect(throws: ProtocolError.payloadTooShort) { try Decode.u64(Data([1, 2, 3])) }
    }
}

@Suite struct ClientTests {
    /// The bytes linux/iceperch/receiver.py sends: pack_json(CLIENT, {"matrix": ...}).
    @Test func parsesLaptopClient() throws {
        var reader = MessageReader()
        reader.feed(Data([0x50, 0x43, 0x11, 0x00, 0, 0, 0, 19]) + Data(#"{"matrix":"bt601"}"#.utf8) + Data(" ".utf8))
        let msg = try #require(try reader.next())
        #expect(msg.knownType == .client)
        #expect(try ClientInfo(json: msg.payload).matrix == .bt601)
    }

    @Test func revDefaultsToOne() throws {
        #expect(try ClientInfo(json: Data(#"{"matrix":"bt601"}"#.utf8)).rev == 1)
        #expect(try ClientInfo(json: Data(#"{"matrix":"bt601","rev":2}"#.utf8)).rev == 2)
    }

    @Test func pauseAndResumeTypes() throws {
        var reader = MessageReader()
        reader.feed(Data([0x50, 0x43, 0x12, 0, 0, 0, 0, 0, 0x50, 0x43, 0x13, 0, 0, 0, 0, 0]))
        #expect(try reader.drain().map(\.knownType) == [.pause, .resume])
    }

    @Test func formatCarriesProtoTwoAndRev() throws {
        let info = FormatInfo(app: "0", device: "d", camera: "rear", orientation: "landscape",
                              width: 1920, height: 1080, fps: 30, bitrate: 1)
        let json = try #require(try JSONSerialization.jsonObject(with: info.jsonData()) as? [String: Any])
        #expect(json["proto"] as? Int == 2)  // proto 2: FORMAT after AUTH carries what HELLO did in proto 1
        #expect(json["rev"] as? Int == 2)
    }

    @Test func unknownFieldsAndValuesAreIgnored() throws {
        #expect(try ClientInfo(json: Data(#"{"matrix":"bt709","future":[1]}"#.utf8)).matrix == .bt709)
        #expect(try ClientInfo(json: Data(#"{"matrix":"bt2020"}"#.utf8)).matrix == nil)
        #expect(try ClientInfo(json: Data("{}".utf8)).matrix == nil)
    }

    @Test func nonObjectIsAnError() {
        #expect(throws: ProtocolError.badJSON) { try ClientInfo(json: Data("[1]".utf8)) }
        #expect(throws: ProtocolError.badJSON) { try ClientInfo(json: Data("{nope".utf8)) }
    }
}
