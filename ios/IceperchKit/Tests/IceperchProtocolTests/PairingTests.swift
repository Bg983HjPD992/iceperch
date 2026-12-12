import CryptoKit
import Foundation
import Testing
@testable import IceperchProtocol

/// The same fixed vectors as linux/tests/test_pairing.py: both sides must compute identical bytes.
enum Vectors {
    static let laptopPriv = Data(1...32)
    static let phonePriv = Data(101...132)
    static let phoneID = "00112233445566778899aabbccddeeff"
    static let laptopID = "ffeeddccbbaa99887766554433221100"
    static let name = "latitude"
    static let phoneNonce = Data(repeating: 0xA5, count: 32)
    static let laptopNonce = Data(repeating: 0x5A, count: 32)
    static let authNonce = Data(repeating: 0x3C, count: 32)

    static let laptopPub = "07a37cbc142093c8b755dc1b10e86cb426374ad16aa853ed0bdfc0b2b86d1c7c"
    static let phonePub = "5714769d116bf76436ae74bc793d2c30ad1903c59ac5273805c7e2698b410c36"
    static let shared = "c9ea6a3f79a000b60b076d4afc990b272f3f0b5aaa3f0b8713c209273e363863"
    static let commit = "cc1bf1c8c342414d9d662ed9fe1fbdf3b9f8382ca5ad0b4b4c97d24403ee2fe8"
    static let transcript = "39f55a65dfdf5b1597ccd7bf561efaa7474df917c491af52e46cbc56ff25cd8c"
    static let code = "746061"
    static let key = "f77eebce55aaeead751e34914ea82b534fd81fd065586b8bdafb9ad6b5eb6aa3"
    static let pairOKMac = "7f8d980037d1f5bd2e8f0871fff78c17d0477950acb33792ed4346cc992b790c"
    static let authLaptop = "2d20610ad8f8b9b505a080d11df9f43b811bb78f71c18f498ef9d139240192ef"
    static let authPhone = "998775febd17316251e3dda34b35dce59124cf9810acb165c7bf82b034482b1e"

    static func bytes(_ hex: String) -> Data { Data(hex: hex, count: hex.count / 2)! }
}

@Suite struct PairingCryptoTests {
    @Test func matchesPythonVectors() throws {
        let laptop = try Curve25519.KeyAgreement.PrivateKey(rawRepresentation: Vectors.laptopPriv)
        let phone = try Curve25519.KeyAgreement.PrivateKey(rawRepresentation: Vectors.phonePriv)
        #expect(laptop.publicKey.rawRepresentation.hex == Vectors.laptopPub)
        #expect(phone.publicKey.rawRepresentation.hex == Vectors.phonePub)
        let shared = try PairingCrypto.sharedSecret(phone, laptop.publicKey.rawRepresentation)
        #expect(shared.hex == Vectors.shared)
        #expect(PairingCrypto.commitment(laptopPub: Vectors.bytes(Vectors.laptopPub),
                                         laptopNonce: Vectors.laptopNonce).hex == Vectors.commit)
        let t = PairingCrypto.transcript(phoneID: Vectors.phoneID, laptopID: Vectors.laptopID, name: Vectors.name,
                                         phoneNonce: Vectors.phoneNonce, laptopNonce: Vectors.laptopNonce,
                                         laptopPub: Vectors.bytes(Vectors.laptopPub),
                                         phonePub: Vectors.bytes(Vectors.phonePub))
        #expect(t.hex == Vectors.transcript)
        #expect(PairingCrypto.code(shared: shared, transcript: t) == Vectors.code)
        let key = PairingCrypto.key(shared: shared, transcript: t)
        #expect(key.hex == Vectors.key)
        #expect(PairingCrypto.pairOKMac(key: key, transcript: t).hex == Vectors.pairOKMac)
        let laptopMac = PairingCrypto.authMac(key: key, role: "laptop", phoneID: Vectors.phoneID,
                                              laptopID: Vectors.laptopID, phoneNonce: Vectors.phoneNonce,
                                              laptopNonce: Vectors.authNonce)
        #expect(laptopMac.hex == Vectors.authLaptop)
        let phoneMac = PairingCrypto.authMac(key: key, role: "phone", phoneID: Vectors.phoneID,
                                             laptopID: Vectors.laptopID, phoneNonce: Vectors.phoneNonce,
                                             laptopNonce: Vectors.authNonce)
        #expect(phoneMac.hex == Vectors.authPhone)
    }

    @Test func lowOrderPointIsRefused() {
        let phone = Curve25519.KeyAgreement.PrivateKey()
        #expect(throws: (any Error).self) { try PairingCrypto.sharedSecret(phone, Data(count: 32)) }
    }

    @Test func displayNameDropsControlAndFormatCharacters() {
        #expect(PairingCrypto.displayName("lap\u{0}top\n\u{202E} evil") == "laptop evil")
        #expect(PairingCrypto.displayName(String(repeating: "x", count: 300)).count == 63)
        #expect(PairingCrypto.displayName("\u{0}") == "computer")
    }
}

@Suite struct PhoneHandshakeTests {
    var keys: [String: Data] = [:]

    func handshake(keys: [String: Data] = [:]) -> PhoneHandshake {
        PhoneHandshake(phoneID: Vectors.phoneID, nonce: Vectors.phoneNonce, keyFor: { keys[$0] },
                       makePrivateKey: { try! .init(rawRepresentation: Vectors.phonePriv) })
    }

    func message(_ type: MessageType, _ fields: [String: Any]) -> Message {
        var reader = MessageReader()
        reader.feed(Encode.object(type, fields))
        return try! reader.next()!
    }

    func sent(_ action: PhoneHandshake.Action?) -> (MessageType?, [String: Any]) {
        guard case .send(let data)? = action else { return (nil, [:]) }
        var reader = MessageReader()
        reader.feed(data)
        let m = try! reader.next()!
        return (m.knownType, try! Decode.object(m.payload))
    }

    func refusal(_ actions: [PhoneHandshake.Action]) -> String? {
        guard case .refuse(let data)? = actions.first else { return nil }
        var reader = MessageReader()
        reader.feed(data)
        return try! Decode.object(reader.next()!.payload)["reason"] as? String
    }

    var pairRequest: Message {
        message(.pairRequest, ["proto": 2, "id": Vectors.laptopID, "name": Vectors.name, "commit": Vectors.commit])
    }

    var reveal: Message {
        message(.pairReveal, ["pub": Vectors.laptopPub, "nonce": Vectors.laptopNonce.hex])
    }

    var auth: Message {
        message(.auth, ["proto": 2, "id": Vectors.laptopID, "nonce": Vectors.authNonce.hex, "mac": Vectors.authLaptop])
    }

    @Test func helloSaysNothingAboutThePhone() throws {
        var reader = MessageReader()
        reader.feed(handshake().hello(app: "0.2.0"))
        let hello = try Decode.object(reader.next()!.payload)
        #expect(Set(hello.keys) == ["proto", "app", "id", "nonce"])
        #expect(hello["proto"] as? Int == 2)
    }

    @Test func pairsThenAuthenticatesWithTheVectors() throws {
        let h = handshake()
        let keyReply = sent(try h.handle(pairRequest, pairWait: { 0 }).first)
        #expect(keyReply.0 == .pairKey)
        #expect(keyReply.1["pub"] as? String == Vectors.phonePub)
        #expect(h.isPairing)
        #expect(try h.handle(reveal, pairWait: { 0 }) == [.prompt(name: "latitude", code: Vectors.code, replaces: false)])
        #expect(h.isPrompting)
        let (laptop, ok) = try #require(h.answer(accept: true))
        #expect(laptop?.key.hex == Vectors.key)
        #expect(laptop?.id == Vectors.laptopID)
        let okReply = sent(ok)
        #expect(okReply.0 == .pairOK)
        #expect(okReply.1["mac"] as? String == Vectors.pairOKMac)

        // AUTH, now with the key the app would have stored.
        let stored = handshake(keys: [Vectors.laptopID: laptop!.key])
        let actions = try stored.handle(auth, pairWait: { 0 })
        #expect(sent(actions.first).1["mac"] as? String == Vectors.authPhone)
        #expect(actions.last == .authenticated(laptopID: Vectors.laptopID))
        #expect(stored.authenticatedLaptop == Vectors.laptopID)
    }

    /// REFUSED sent without closing (the first failed AUTH on a connection).
    func openRefusal(_ actions: [PhoneHandshake.Action]) -> String? {
        guard case .send(let data)? = actions.first, actions.count == 1 else { return nil }
        var reader = MessageReader()
        reader.feed(data)
        guard let m = try? reader.next(), m.knownType == .refused else { return nil }
        return try? Decode.object(m.payload)["reason"] as? String
    }

    @Test func unknownLaptopAndWrongKeyAreRefusedButMayPairOnTheSameConnection() throws {
        let unknown = handshake()
        #expect(openRefusal(try unknown.handle(auth, pairWait: { 0 })) == "unknown")
        let wrong = handshake(keys: [Vectors.laptopID: Data(repeating: 7, count: 32)])
        #expect(openRefusal(try wrong.handle(auth, pairWait: { 0 })) == "bad-mac")
        #expect(wrong.authenticatedLaptop == nil)
        // Still open: the laptop pairs on it.
        _ = try wrong.handle(pairRequest, pairWait: { 0 })
        #expect(try wrong.handle(reveal, pairWait: { 0 }).count == 1)
        // A second failed AUTH on one connection closes it.
        let twice = handshake()
        _ = try twice.handle(auth, pairWait: { 0 })
        #expect(refusal(try twice.handle(auth, pairWait: { 0 })) == "unknown")
    }

    @Test func busyWhilePromptNotAllowed() throws {
        let actions = try handshake().handle(pairRequest, pairWait: { 47.2 })
        #expect(refusal(actions) == "busy")
        guard case .refuse(let data)? = actions.first else { Issue.record("no refusal"); return }
        var reader = MessageReader()
        reader.feed(data)
        #expect(try Decode.object(reader.next()!.payload)["retry_s"] as? Double == 48)
    }

    @Test func abortedBeforePromptIsOnlyAfterPairKey() throws {
        let h = handshake()
        #expect(!h.abortedBeforePrompt)  // connected, nothing sent: not a pairing attempt
        _ = try h.handle(pairRequest, pairWait: { 0 })
        #expect(h.abortedBeforePrompt)  // has our PAIR_KEY, no reveal yet: a grind attempt if it ends here
        _ = try h.handle(reveal, pairWait: { 0 })
        #expect(!h.abortedBeforePrompt)  // the prompt is up: the user sees this one
    }

    @Test func limiterDoublesUpToFiveMinutesAndForgets() {
        var l = PairingLimiter()
        let t0 = Date(timeIntervalSince1970: 1_000_000)
        #expect(l.wait(now: t0) == 0)
        var waits: [TimeInterval] = []
        var t = t0
        for _ in 0..<9 {
            l.aborted(now: t)
            let w = l.wait(now: t)
            waits.append(w)
            t = t.addingTimeInterval(w)  // the attacker comes back the moment it may
            #expect(l.wait(now: t) == 0)
        }
        #expect(waits == [3, 6, 12, 24, 48, 96, 192, 300, 300])
        // Within the 3 minutes a laptop shows its code, a grinder gets this many tries:
        var tries = 0, elapsed: TimeInterval = 0
        for w in waits where elapsed <= 180 { tries += 1; elapsed += w }
        #expect(tries <= 7)
        // Ten quiet minutes later, a cable pulled mid-pairing costs only 3 s again.
        l.aborted(now: t.addingTimeInterval(601))
        #expect(l.wait(now: t.addingTimeInterval(601)) == 3)
    }

    @Test func limiterGapAfterPrompt() {
        var l = PairingLimiter()
        let t0 = Date(timeIntervalSince1970: 1_000_000)
        l.promptEnded(now: t0)
        #expect(l.wait(now: t0) == 3)
        #expect(l.wait(now: t0.addingTimeInterval(3)) == 0)
        l.aborted(now: t0)
        l.aborted(now: t0)
        l.promptEnded(now: t0)  // a prompt never shortens a wait already earned
        #expect(l.wait(now: t0) == 6)
    }

    @Test func combiningMarksInAnIdAreRefusedNotCrashing() throws {
        // Review 2026-12-11: "0" + 2100 U+0301 is one Character and sorted inside "0"..."9", so a Character
        // check passed 32 of them (134 KB) and enc() trapped on the 64 KiB precondition at PAIR_REVEAL.
        let huge = String(repeating: "0" + String(repeating: "\u{0301}", count: 2100), count: 32)
        let bad = message(.pairRequest, ["proto": 2, "id": huge, "name": "x", "commit": Vectors.commit])
        #expect(throws: PairingError.self) { try handshake().handle(bad, pairWait: { 0 }) }
        for text in ["+f" + String(repeating: "0", count: 30), String(repeating: "A", count: 32),
                     String(repeating: "0", count: 31) + " ", String(repeating: "0", count: 32) + "\n"] {
            #expect(Data(hex: text, count: 16) == nil, "\(text)")
        }
        #expect(Data(hex: String(repeating: "0f", count: 16), count: 16) == Data(repeating: 15, count: 16))
    }

    @Test func promptSaysWhenItReplacesAPairing() throws {
        let h = handshake(keys: [Vectors.laptopID: Data(repeating: 1, count: 32)])
        _ = try h.handle(pairRequest, pairWait: { 0 })
        #expect(try h.handle(reveal, pairWait: { 0 }) == [.prompt(name: "latitude", code: Vectors.code, replaces: true)])
    }

    @Test func readerCapsPayloadBeforeAuth() throws {
        var reader = MessageReader()
        reader.maxPayload = Wire.maxPayloadBeforeAuth
        reader.feed(Encode.object(.pairRequest, ["pad": String(repeating: "x", count: 5000)]))
        #expect(throws: ProtocolError.self) { try reader.next() }
    }

    @Test func limiterSurvivesARelaunch() throws {
        var l = PairingLimiter()
        let t0 = Date()
        l.aborted(now: t0)
        l.aborted(now: t0)
        let restored = try JSONDecoder().decode(PairingLimiter.self, from: JSONEncoder().encode(l))
        #expect(abs(restored.wait(now: t0) - 6) < 0.001)
        var again = restored
        again.aborted(now: t0)  // the count carried over too: 12 s, not 3
        #expect(abs(again.wait(now: t0) - 12) < 0.001)
    }

    @Test func codeIsSixDigitsAndSpaced() {
        #expect(Vectors.code.count == 6)
        #expect(PairingCrypto.spaced("746061") == "746 061")
        #expect(PairingCrypto.spaced("007") == "007")
    }

    @Test func revealMustMatchCommitment() throws {
        let h = handshake()
        _ = try h.handle(pairRequest, pairWait: { 0 })
        let other = message(.pairReveal, ["pub": Vectors.phonePub, "nonce": Vectors.laptopNonce.hex])
        #expect(throws: PairingError.self) { try h.handle(other, pairWait: { 0 }) }
    }

    @Test func cancelAndTimeoutRefuse() throws {
        for (timedOut, reason) in [(false, "declined"), (true, "timeout")] {
            let h = handshake()
            _ = try h.handle(pairRequest, pairWait: { 0 })
            _ = try h.handle(reveal, pairWait: { 0 })
            let (laptop, action) = try #require(h.answer(accept: false, timedOut: timedOut))
            #expect(laptop == nil)
            #expect(refusal([action]) == reason)
            #expect(h.answer(accept: true) == nil)  // only one answer
        }
    }

    @Test func otherMessagesBeforeAuthAreSkipped() throws {
        let h = handshake()
        #expect(try h.handle(Message(type: MessageType.keyframeRequest.rawValue), pairWait: { 0 }).isEmpty)
        #expect(try h.handle(Message(type: MessageType.resume.rawValue), pairWait: { 0 }).isEmpty)
    }
}
