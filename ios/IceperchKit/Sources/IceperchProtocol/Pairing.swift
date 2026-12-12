// Pairing and the per-connection proof (PROTOCOL.md "Pairing and authentication", proto 2).
// Mirrors linux/iceperch/pairing.py byte for byte; PairingTests checks the shared vectors.

import CryptoKit
import Foundation

public enum PairingCrypto {
    public static let nonceLength = 32
    public static let keyLength = 32

    /// Length-prefixed field (u16 BE length + bytes), so concatenations are unambiguous.
    static func enc(_ field: Data) -> Data {
        precondition(field.count <= 0xFFFF)
        var out = Data()
        out.appendBigEndian(UInt16(field.count))
        out.append(field)
        return out
    }

    static func enc(_ text: String) -> Data { enc(Data(text.utf8)) }

    public static func commitment(laptopPub: Data, laptopNonce: Data) -> Data {
        Data(SHA256.hash(data: Data("iceperch-commit-1".utf8) + enc(laptopPub) + enc(laptopNonce)))
    }

    public static func transcript(phoneID: String, laptopID: String, name: String, phoneNonce: Data,
                                  laptopNonce: Data, laptopPub: Data, phonePub: Data) -> Data {
        let parts = Data("iceperch-pair-1".utf8) + enc(phoneID) + enc(laptopID) + enc(name) + enc(phoneNonce)
            + enc(laptopNonce) + enc(laptopPub) + enc(phonePub)
        return Data(SHA256.hash(data: parts))
    }

    static func hkdf(_ shared: Data, salt: Data, info: String, count: Int) -> Data {
        let key = HKDF<SHA256>.deriveKey(inputKeyMaterial: SymmetricKey(data: shared), salt: salt,
                                         info: Data(info.utf8), outputByteCount: count)
        return key.withUnsafeBytes { Data($0) }
    }

    /// The 6-digit code both sides show (as "482 193": see `spaced`).
    public static func code(shared: Data, transcript: Data) -> String {
        let bytes = hkdf(shared, salt: transcript, info: "iceperch code", count: 4)
        let n = bytes.reduce(UInt32(0)) { $0 << 8 | UInt32($1) }
        return String(format: "%06u", n % 1_000_000)
    }

    /// "482193" → "482 193", for reading and comparing.
    public static func spaced(_ code: String) -> String {
        code.count == 6 ? String(code.prefix(3)) + " " + String(code.suffix(3)) : code
    }

    public static func key(shared: Data, transcript: Data) -> Data {
        hkdf(shared, salt: transcript, info: "iceperch key", count: keyLength)
    }

    public static func pairOKMac(key: Data, transcript: Data) -> Data {
        Data(HMAC<SHA256>.authenticationCode(for: Data("iceperch-pair-ok".utf8) + transcript,
                                             using: SymmetricKey(data: key)))
    }

    /// AUTH (role "laptop") and AUTH_OK (role "phone").
    public static func authMac(key: Data, role: String, phoneID: String, laptopID: String, phoneNonce: Data,
                               laptopNonce: Data) -> Data {
        let message = Data("iceperch-auth-\(role)".utf8) + enc(phoneID) + enc(laptopID) + enc(phoneNonce)
            + enc(laptopNonce)
        return Data(HMAC<SHA256>.authenticationCode(for: message, using: SymmetricKey(data: key)))
    }

    /// The (phone → laptop, laptop → phone) keys for one connection (PROTOCOL.md "Encryption"): from the
    /// pairing key and this connection's AUTH nonces, so every connection has its own.
    public static func trafficKeys(key: Data, phoneID: String, laptopID: String, phoneNonce: Data,
                                   laptopNonce: Data) -> TrafficKeys {
        let ids = enc(phoneID) + enc(laptopID)
        func derive(_ label: String) -> Data {
            HKDF<SHA256>.deriveKey(inputKeyMaterial: SymmetricKey(data: key), salt: phoneNonce + laptopNonce,
                                   info: Data(label.utf8) + ids, outputByteCount: 32)
                .withUnsafeBytes { Data($0) }
        }
        return TrafficKeys(toLaptop: derive("iceperch-traffic-phone"), fromLaptop: derive("iceperch-traffic-laptop"))
    }

    /// X25519. Throws for a public value that gives an all-zero secret (a low-order point).
    public static func sharedSecret(_ privateKey: Curve25519.KeyAgreement.PrivateKey, _ peerPublic: Data) throws -> Data {
        let peer = try Curve25519.KeyAgreement.PublicKey(rawRepresentation: peerPublic)
        let shared = try privateKey.sharedSecretFromKeyAgreement(with: peer).withUnsafeBytes { Data($0) }
        guard shared.contains(where: { $0 != 0 }) else { throw PairingError.bad("public key") }
        return shared
    }

    /// Constant-time comparison.
    public static func equal(_ a: Data, _ b: Data) -> Bool {
        guard a.count == b.count else { return false }
        return zip(a, b).reduce(UInt8(0)) { $0 | ($1.0 ^ $1.1) } == 0
    }

    public static func randomBytes(_ count: Int) -> Data {
        var g = SystemRandomNumberGenerator()
        return Data((0..<count).map { _ in UInt8.random(in: .min ... .max, using: &g) })
    }

    /// 16 random bytes as lowercase hex: a phone or laptop id.
    public static func newID() -> String { randomBytes(16).hex }

    /// What the prompt shows of a laptop's name: printable characters only, at most 63 of them.
    public static func displayName(_ raw: String) -> String {
        let kept = raw.unicodeScalars.filter { scalar in
            switch scalar.properties.generalCategory {
            case .control, .format, .surrogate, .privateUse, .unassigned, .lineSeparator, .paragraphSeparator:
                return false
            case .spaceSeparator:
                return scalar == " "
            default:
                return true
            }
        }
        let words = String(String.UnicodeScalarView(kept)).split(separator: " ").joined(separator: " ")
        let short = String(words.prefix(63))
        return short.isEmpty ? "computer" : short
    }
}

public enum PairingError: Error, Equatable {
    case bad(String)
}

extension Data {
    public var hex: String { map { String(format: "%02x", $0) }.joined() }

    /// Lowercase hex only, `count` bytes. Checked on UTF-8 bytes: counting Characters would let a digit
    /// followed by combining marks pass as one character (review 2026-12-11).
    public init?(hex: String, count: Int) {
        let utf8 = Array(hex.utf8)
        guard utf8.count == count * 2 else { return nil }
        func nibble(_ c: UInt8) -> UInt8? {
            switch c {
            case UInt8(ascii: "0")...UInt8(ascii: "9"): return c - UInt8(ascii: "0")
            case UInt8(ascii: "a")...UInt8(ascii: "f"): return c - UInt8(ascii: "a") + 10
            default: return nil
            }
        }
        var out = Data(capacity: count)
        for k in stride(from: 0, to: utf8.count, by: 2) {
            guard let hi = nibble(utf8[k]), let lo = nibble(utf8[k + 1]) else { return nil }
            out.append(hi << 4 | lo)
        }
        self = out
    }
}

/// A laptop this phone is paired with (kept in the Keychain by the app).
public struct PairedLaptop: Codable, Equatable, Sendable {
    public var id: String
    public var name: String
    public var key: Data
    public var paired: Date

    public init(id: String, name: String, key: Data, paired: Date = Date()) {
        self.id = id
        self.name = name
        self.key = key
        self.paired = paired
    }
}

/// The phone's side of one connection's handshake: HELLO out, then pairing and/or AUTH in, before anything
/// else. Pure logic (no I/O, no clock): StreamServer feeds it messages and carries out the actions.
public final class PhoneHandshake {
    public enum Action: Equatable {
        case send(Data)
        /// Send, then close the connection.
        case refuse(Data)
        /// Show "Pair with <name>? Code <code>" and wait for the user (`answer`). `replaces`: this laptop
        /// id is already paired here; pairing again replaces its key (say so: the id is not secret).
        case prompt(name: String, code: String, replaces: Bool)
        /// The laptop proved it holds the key: from now on seal what is sent and open what arrives with
        /// `keys` (after the AUTH_OK just sent), then send FORMAT and start serving video.
        case authenticated(laptopID: String, keys: TrafficKeys)
    }

    public enum Refusal: String {
        case busy, declined, timeout, unknown, badMac = "bad-mac", proto
    }

    public let phoneID: String
    public let nonce: Data
    public private(set) var authenticatedLaptop: String?
    /// Why the last `.refuse` was sent.
    public private(set) var lastRefusal: Refusal?
    /// The laptop has sent PAIR_REQ on this connection (it holds the slot while the user decides).
    public var isPairing: Bool { request != nil }
    public var isPrompting: Bool { code != nil && !answered }
    /// The laptop got our PAIR_KEY but never revealed a value matching its commitment: what a go-between
    /// grinding for a code would do (PAIRING.md "Rate limits"). Counts against `PairingLimiter`.
    public var abortedBeforePrompt: Bool { request != nil && code == nil }

    private let keyFor: (String) -> Data?
    private let makePrivateKey: () -> Curve25519.KeyAgreement.PrivateKey
    private var request: (laptopID: String, rawName: String, name: String, commit: Data)?
    private var privateKey: Curve25519.KeyAgreement.PrivateKey?
    private var code: String?
    private var key: Data?
    private var transcript: Data?
    private var answered = false
    private var failedAuth = false

    /// `keyFor`: the key stored for a laptop id, if paired.
    public init(phoneID: String, nonce: Data = PairingCrypto.randomBytes(PairingCrypto.nonceLength),
                keyFor: @escaping (String) -> Data?,
                makePrivateKey: @escaping () -> Curve25519.KeyAgreement.PrivateKey = { .init() }) {
        self.phoneID = phoneID
        self.nonce = nonce
        self.keyFor = keyFor
        self.makePrivateKey = makePrivateKey
    }

    /// The first message: no device details until the laptop has passed AUTH.
    public func hello(app: String) -> Data {
        Encode.object(.hello, ["proto": Wire.protoVersion, "app": app, "id": phoneID, "nonce": nonce.hex])
    }

    private func refuse(_ reason: Refusal, retryS: Double? = nil) -> Action {
        lastRefusal = reason
        return .refuse(Self.refusal(reason, retryS: retryS))
    }

    public static func refusal(_ reason: Refusal, retryS: Double? = nil) -> Data {
        var fields: [String: Any] = ["reason": reason.rawValue]
        if let retryS { fields["retry_s"] = retryS }
        return Encode.object(.refused, fields)
    }

    /// A message received before AUTH. `pairWait` is asked when a PAIR_REQ comes in: seconds before one may
    /// be taken (another prompt is up, or `PairingLimiter` says wait); above 0 refuses it as busy with
    /// that `retry_s`. Throws on a malformed message: close.
    public func handle(_ message: Message, pairWait: () -> TimeInterval) throws -> [Action] {
        guard authenticatedLaptop == nil else { return [] }
        switch message.knownType {
        case .auth:
            return try handleAuth(Decode.object(message.payload))
        case .pairRequest where request == nil:
            let wait = pairWait()
            guard wait <= 0 else { return [refuse(.busy, retryS: wait.rounded(.up))] }
            let body = try Decode.object(message.payload)
            guard body["proto"] as? Int == Wire.protoVersion else { return [refuse(.proto)] }
            let laptopID = try Self.id(body["id"])
            guard let raw = body["name"] as? String, !raw.isEmpty, raw.utf8.count <= 255 else {
                throw PairingError.bad("name")
            }
            let commit = try Self.bytes(body["commit"], 32, "commitment")
            request = (laptopID, raw, PairingCrypto.displayName(raw), commit)
            let privateKey = makePrivateKey()
            self.privateKey = privateKey
            return [.send(Encode.object(.pairKey, ["pub": privateKey.publicKey.rawRepresentation.hex]))]
        case .pairReveal where request != nil && code == nil:
            guard let request, let privateKey else { return [] }
            let body = try Decode.object(message.payload)
            let laptopPub = try Self.bytes(body["pub"], 32, "public key")
            let laptopNonce = try Self.bytes(body["nonce"], PairingCrypto.nonceLength, "nonce")
            guard PairingCrypto.equal(PairingCrypto.commitment(laptopPub: laptopPub, laptopNonce: laptopNonce),
                                      request.commit) else {
                throw PairingError.bad("PAIR_REVEAL does not match the commitment")
            }
            let shared = try PairingCrypto.sharedSecret(privateKey, laptopPub)
            let transcript = PairingCrypto.transcript(
                phoneID: phoneID, laptopID: request.laptopID, name: request.rawName, phoneNonce: nonce,
                laptopNonce: laptopNonce, laptopPub: laptopPub, phonePub: privateKey.publicKey.rawRepresentation)
            let code = PairingCrypto.code(shared: shared, transcript: transcript)
            self.code = code
            self.key = PairingCrypto.key(shared: shared, transcript: transcript)
            self.transcript = transcript
            self.privateKey = nil
            return [.prompt(name: request.name, code: code, replaces: keyFor(request.laptopID) != nil)]
        default:
            return []  // anything else before AUTH is skipped (PROTOCOL.md)
        }
    }

    /// The user's answer to the prompt. Pair: the laptop to keep, and PAIR_OK. Otherwise a refusal to send
    /// (declined, or timeout when the prompt gave up).
    public func answer(accept: Bool, timedOut: Bool = false) -> (PairedLaptop?, Action)? {
        guard isPrompting, let request, let key, let transcript else { return nil }
        answered = true
        guard accept else { return (nil, refuse(timedOut ? .timeout : .declined)) }
        let laptop = PairedLaptop(id: request.laptopID, name: request.name, key: key)
        return (laptop, .send(Encode.object(.pairOK, ["mac": PairingCrypto.pairOKMac(key: key, transcript: transcript).hex])))
    }

    private func handleAuth(_ body: [String: Any]) throws -> [Action] {
        guard body["proto"] as? Int == Wire.protoVersion else { return [refuse(.proto)] }
        let laptopID = try Self.id(body["id"])
        let laptopNonce = try Self.bytes(body["nonce"], PairingCrypto.nonceLength, "nonce")
        let mac = try Self.bytes(body["mac"], 32, "mac")
        guard let key = keyFor(laptopID) else { return authFailed(.unknown) }
        let want = PairingCrypto.authMac(key: key, role: "laptop", phoneID: phoneID, laptopID: laptopID,
                                         phoneNonce: nonce, laptopNonce: laptopNonce)
        guard PairingCrypto.equal(mac, want) else { return authFailed(.badMac) }
        authenticatedLaptop = laptopID
        let reply = PairingCrypto.authMac(key: key, role: "phone", phoneID: phoneID, laptopID: laptopID,
                                          phoneNonce: nonce, laptopNonce: laptopNonce)
        let keys = PairingCrypto.trafficKeys(key: key, phoneID: phoneID, laptopID: laptopID, phoneNonce: nonce,
                                             laptopNonce: laptopNonce)
        return [.send(Encode.object(.authOK, ["mac": reply.hex])), .authenticated(laptopID: laptopID, keys: keys)]
    }

    /// The first failed AUTH on a connection is answered with REFUSED and the connection stays open, so the
    /// laptop can pair on it (it does so only once its user has allowed pairing there). A second failed
    /// AUTH, or one after pairing, closes it.
    private func authFailed(_ reason: Refusal) -> [Action] {
        guard !failedAuth, request == nil else { return [refuse(reason)] }
        failedAuth = true
        lastRefusal = reason
        return [.send(Self.refusal(reason))]
    }

    /// 32 lowercase hex digits, checked on UTF-8 bytes (see `Data(hex:)`): every field that goes into
    /// `enc` is bounded by these checks, so its length precondition cannot be reached from the wire.
    static func id(_ value: Any?) throws -> String {
        guard let text = value as? String, Data(hex: text, count: 16) != nil else { throw PairingError.bad("id") }
        return text
    }

    static func bytes(_ value: Any?, _ count: Int, _ what: String) throws -> Data {
        guard let text = value as? String, let data = Data(hex: text, count: count) else { throw PairingError.bad(what) }
        return data
    }
}


/// The phone's limit on pairing attempts (PAIRING.md "Rate limits"). A go-between that plays the laptop
/// can work out the phone's code as soon as it has our PAIR_KEY, and hang up before revealing if the code
/// is not the one it wants; without a limit it could try every code in seconds, unseen, since the prompt
/// only appears after the reveal. So each such attempt makes the next PAIR_REQ wait: 3 s, doubling, up to
/// 5 minutes; the count is forgotten after 10 quiet minutes. A real laptop reveals at once and never pays
/// this. A prompt that ends (Pair, Cancel, timeout) also holds off the next one for 3 s.
public struct PairingLimiter: Sendable, Codable {
    public static let gap: TimeInterval = 3
    public static let maxWait: TimeInterval = 300
    public static let forgetAfter: TimeInterval = 600

    private var notBefore = Date.distantPast
    private var strikes = 0
    private var lastAbort = Date.distantPast

    public init() {}

    /// Seconds before a PAIR_REQ may be taken; 0 = now.
    public func wait(now: Date = Date()) -> TimeInterval {
        max(0, notBefore.timeIntervalSince(now))
    }

    public mutating func promptEnded(now: Date = Date()) {
        notBefore = max(notBefore, now.addingTimeInterval(Self.gap))
    }

    public mutating func aborted(now: Date = Date()) {
        if now.timeIntervalSince(lastAbort) > Self.forgetAfter { strikes = 0 }
        strikes += 1
        lastAbort = now
        let wait = min(Self.gap * pow(2, Double(strikes - 1)), Self.maxWait)
        notBefore = max(notBefore, now.addingTimeInterval(wait))
    }
}
