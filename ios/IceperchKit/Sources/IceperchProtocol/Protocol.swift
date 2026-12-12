// Wire format from PROTOCOL.md (proto 2). Mirrors linux/iceperch/protocol.py.
//
// Every message: magic "PC" | type u8 | flags u8 | length u32 BE | payload.

import Foundation

public enum Wire {
    public static let magic: [UInt8] = [0x50, 0x43]  // "PC"
    public static let headerSize = 8
    public static let maxPayload = 16 * 1024 * 1024
    /// Before AUTH only small JSON messages are expected (the largest, PAIR_REQ, is well under 1 KiB):
    /// anything bigger closes the connection, so an unauthenticated peer cannot make us buffer 16 MiB.
    public static let maxPayloadBeforeAuth = 4096
    public static let port: UInt16 = 7341
    /// Breaking changes only: a laptop refuses any other value (PROTOCOL.md). 2 = pairing and AUTH first.
    public static let protoVersion = 2
    /// Additions a peer may ignore: 2 = CLIENT "rev", PAUSE/RESUME.
    public static let protoRev = 2
    public static let flagKeyframe: UInt8 = 0x01
}

public enum MessageType: UInt8, Sendable {
    case hello = 0x01
    case frame = 0x02
    case format = 0x03
    case keyframeRequest = 0x10
    case client = 0x11
    case pause = 0x12
    case resume = 0x13
    case ping = 0x20
    case pong = 0x21
    // Pairing and the per-connection proof (proto 2). Before AUTH the phone sends only HELLO, PING, PONG
    // and the pairing replies.
    case pairRequest = 0x30   // laptop → phone
    case pairKey = 0x31       // phone → laptop
    case pairReveal = 0x32    // laptop → phone
    case pairOK = 0x33        // phone → laptop
    case auth = 0x34          // laptop → phone
    case authOK = 0x35        // phone → laptop
    case refused = 0x36       // phone → laptop, then the phone closes
}

public struct Message: Equatable, Sendable {
    /// Raw type byte: unknown types are passed through so callers can skip them (PROTOCOL.md).
    public var type: UInt8
    public var flags: UInt8
    public var payload: Data

    public init(type: UInt8, flags: UInt8 = 0, payload: Data = Data()) {
        self.type = type
        self.flags = flags
        self.payload = payload
    }

    public var knownType: MessageType? { MessageType(rawValue: type) }
    public var isKeyframe: Bool { flags & Wire.flagKeyframe != 0 }
}

public enum ProtocolError: Error, Equatable {
    /// Bad magic or oversize length: the connection must be closed.
    case badMagic
    case payloadTooLarge(Int)
    case payloadTooShort
    /// A JSON payload that is not an object.
    case badJSON
}

// MARK: - Encoding

public enum Encode {
    public static func message(_ type: MessageType, flags: UInt8 = 0, payload: Data = Data()) -> Data {
        precondition(payload.count <= Wire.maxPayload, "payload too large: \(payload.count)")
        var out = Data(capacity: Wire.headerSize + payload.count)
        out.append(contentsOf: Wire.magic)
        out.append(type.rawValue)
        out.append(flags)
        out.appendBigEndian(UInt32(payload.count))
        out.append(payload)
        return out
    }

    public static func json(_ type: MessageType, _ info: FormatInfo) -> Data {
        message(type, payload: info.jsonData())
    }

    /// A small JSON object (pairing messages: strings and numbers only).
    public static func object(_ type: MessageType, _ fields: [String: Any]) -> Data {
        let data = (try? JSONSerialization.data(withJSONObject: fields, options: [.sortedKeys])) ?? Data("{}".utf8)
        return message(type, payload: data)
    }

    /// FRAME: u64 BE pts_us + one H.264 access unit in Annex B. Built in one buffer (no payload copy).
    public static func frame(ptsUs: UInt64, accessUnit: Data, keyframe: Bool) -> Data {
        let length = 8 + accessUnit.count
        precondition(length <= Wire.maxPayload, "frame too large: \(length)")
        var out = Data(capacity: Wire.headerSize + length)
        out.append(contentsOf: Wire.magic)
        out.append(MessageType.frame.rawValue)
        out.append(keyframe ? Wire.flagKeyframe : 0)
        out.appendBigEndian(UInt32(length))
        out.appendBigEndian(ptsUs)
        out.append(accessUnit)
        return out
    }

    public static func ping(_ timestampUs: UInt64) -> Data {
        var payload = Data(capacity: 8)
        payload.appendBigEndian(timestampUs)
        return message(.ping, payload: payload)
    }

    /// PONG echoes the PING payload unchanged.
    public static func pong(echo payload: Data) -> Data {
        message(.pong, payload: payload)
    }
}

// MARK: - Decoding

public enum Decode {
    /// A JSON object payload.
    public static func object(_ payload: Data) throws -> [String: Any] {
        guard let object = try? JSONSerialization.jsonObject(with: payload), let dict = object as? [String: Any] else {
            throw ProtocolError.badJSON
        }
        return dict
    }

    public static func u64(_ payload: Data) throws -> UInt64 {
        guard payload.count >= 8 else { throw ProtocolError.payloadTooShort }
        return payload.readBigEndianU64(at: payload.startIndex)
    }
}

/// Incremental parser. Feed it whatever the socket delivered; take complete messages out.
/// Partial messages stay buffered. After a ProtocolError the stream is unusable: close it.
public struct MessageReader: Sendable {
    private var buffer = Data()
    /// The largest payload accepted; a longer one throws `payloadTooLarge`.
    public var maxPayload = Wire.maxPayload

    public init() {}

    public var buffered: Int { buffer.count }

    public mutating func feed(_ data: Data) {
        buffer.append(data)
    }

    /// The next complete message, or nil if more bytes are needed.
    public mutating func next() throws -> Message? {
        guard buffer.count >= Wire.headerSize else { return nil }
        let base = buffer.startIndex
        guard buffer[base] == Wire.magic[0], buffer[base + 1] == Wire.magic[1] else {
            throw ProtocolError.badMagic
        }
        let length = Int(buffer.readBigEndianU32(at: base + 4))
        guard length <= maxPayload else { throw ProtocolError.payloadTooLarge(length) }
        let end = base + Wire.headerSize + length
        guard buffer.endIndex >= end else { return nil }
        let message = Message(type: buffer[base + 2], flags: buffer[base + 3],
                              payload: Data(buffer[(base + Wire.headerSize)..<end]))
        buffer = end == buffer.endIndex ? Data() : Data(buffer[end...])
        return message
    }

    /// All complete messages currently buffered.
    public mutating func drain() throws -> [Message] {
        var out: [Message] = []
        while let message = try next() { out.append(message) }
        return out
    }
}

// MARK: - HELLO / FORMAT

/// HELLO and FORMAT payload. Field names are the JSON keys in PROTOCOL.md.
public struct FormatInfo: Codable, Equatable, Sendable {
    public var proto: Int = Wire.protoVersion
    public var rev: Int = Wire.protoRev
    public var app: String
    public var device: String
    public var camera: String        // "rear" | "front"
    public var orientation: String   // "portrait" | "landscape"
    public var width: Int
    public var height: Int
    public var fps: Int
    public var codec: String = "h264"
    public var bitrate: Int

    public init(app: String, device: String, camera: String, orientation: String,
                width: Int, height: Int, fps: Int, bitrate: Int) {
        self.app = app
        self.device = device
        self.camera = camera
        self.orientation = orientation
        self.width = width
        self.height = height
        self.fps = fps
        self.bitrate = bitrate
    }

    public func jsonData() -> Data {
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.sortedKeys, .withoutEscapingSlashes]
        return (try? encoder.encode(self)) ?? Data("{}".utf8)
    }
}

// MARK: - CLIENT

/// Colour matrix of the stream (PROTOCOL.md CLIENT). The camera delivers BT.709; `.bt601` is converted on
/// the phone's GPU and tagged in the SPS VUI as 6/1/6 (SMPTE 170M primaries, BT.709 transfer, BT.601 matrix).
public enum ColourMatrix: String, Codable, Sendable {
    case bt709
    case bt601
}

/// CLIENT payload (laptop → phone). Fields may be added; unknown ones are ignored, and an unknown
/// `matrix` value reads as nil (keep sending what we send).
public struct ClientInfo: Equatable, Sendable {
    public var matrix: ColourMatrix?
    /// The laptop's protocol revision; 1 if it did not say (it does not send PAUSE/RESUME).
    public var rev: Int

    public init(matrix: ColourMatrix? = nil, rev: Int = 1) {
        self.matrix = matrix
        self.rev = rev
    }

    public init(json: Data) throws {
        guard let object = try? JSONSerialization.jsonObject(with: json), let dict = object as? [String: Any] else {
            throw ProtocolError.badJSON
        }
        matrix = (dict["matrix"] as? String).flatMap(ColourMatrix.init(rawValue:))
        rev = (dict["rev"] as? NSNumber)?.intValue ?? 1
    }
}

// MARK: - Big-endian helpers

extension Data {
    mutating func appendBigEndian<T: FixedWidthInteger>(_ value: T) {
        Swift.withUnsafeBytes(of: value.bigEndian) { append(contentsOf: $0) }
    }

    func readBigEndianU32(at index: Index) -> UInt32 {
        (0..<4).reduce(UInt32(0)) { $0 << 8 | UInt32(self[index + $1]) }
    }

    func readBigEndianU64(at index: Index) -> UInt64 {
        (0..<8).reduce(UInt64(0)) { $0 << 8 | UInt64(self[index + $1]) }
    }
}
