import CryptoKit
import Foundation

/// PROTOCOL.md "Encryption": everything after AUTH_OK is sealed, both ways. ChaCha20-Poly1305, one key per
/// direction (`PairingCrypto.trafficKeys`), nonce = 4 zero bytes + u64 BE message counter, the 8-byte header
/// (with the sealed length) as associated data. Headers stay readable, so unknown types can still be skipped.
public struct TrafficKeys: Equatable, Sendable {
    public let toLaptop: Data
    public let fromLaptop: Data
}

public enum TrafficError: Error, Equatable {
    /// A message was changed, dropped, replayed or reordered: close the connection.
    case integrity
    case notAMessage
}

extension Wire {
    /// The AEAD tag on every sealed message.
    public static let sealOverhead = 16
}

private func trafficNonce(_ counter: UInt64) -> ChaChaPoly.Nonce {
    var bytes = Data(count: 4)
    bytes.appendBigEndian(counter)
    return try! ChaChaPoly.Nonce(data: bytes)  // 12 bytes: cannot fail
}

/// Seals whole messages in send order (one per call, as `Encode` builds them).
public struct TrafficSealer: Sendable {
    private let key: SymmetricKey
    public private(set) var counter: UInt64 = 0

    public init(key: Data) { self.key = SymmetricKey(data: key) }

    public mutating func seal(_ message: Data) throws -> Data {
        guard message.count >= Wire.headerSize else { throw TrafficError.notAMessage }
        let base = message.startIndex
        let length = Int(message.readBigEndianU32(at: base + 4))
        guard message.count == Wire.headerSize + length else { throw TrafficError.notAMessage }
        var header = Data(message[base..<(base + 4)])
        header.appendBigEndian(UInt32(length + Wire.sealOverhead))
        let box = try ChaChaPoly.seal(message[(base + Wire.headerSize)...], using: key,
                                      nonce: trafficNonce(counter), authenticating: header)
        counter += 1
        return header + box.ciphertext + box.tag
    }
}

/// The receiving half: turns a sealed message from `MessageReader` back into the plain one.
public struct TrafficOpener: Sendable {
    private let key: SymmetricKey
    public private(set) var counter: UInt64 = 0

    public init(key: Data) { self.key = SymmetricKey(data: key) }

    public mutating func open(_ message: Message) throws -> Message {
        guard message.payload.count >= Wire.sealOverhead else { throw TrafficError.integrity }
        var header = Data(Wire.magic)
        header.append(message.type)
        header.append(message.flags)
        header.appendBigEndian(UInt32(message.payload.count))
        let payload = message.payload
        let split = payload.endIndex - Wire.sealOverhead
        do {
            let box = try ChaChaPoly.SealedBox(nonce: trafficNonce(counter), ciphertext: payload[..<split],
                                               tag: payload[split...])
            let plain = try ChaChaPoly.open(box, using: key, authenticating: header)
            counter += 1
            return Message(type: message.type, flags: message.flags, payload: plain)
        } catch {
            throw TrafficError.integrity
        }
    }
}
