import Foundation
import IceperchProtocol
import Security

/// The phone's pairing id and the laptops it is paired with, in the Keychain (PROTOCOL.md proto 2).
/// "This device only": keys never leave the phone, not even in an encrypted backup. Thread-safe.
final class PairingStore: @unchecked Sendable {
    private static let service = "com.iceperch.pairing"
    private static let idAccount = "phone-id"
    private static let laptopsAccount = "laptops"

    private let lock = NSLock()
    private var cachedID: String?
    private var cachedLaptops: [PairedLaptop]?

    /// This phone's pairing id: random, made on first use. Not tied to the device or the user.
    var phoneID: String {
        lock.withLock {
            if let cachedID { return cachedID }
            let id = Self.read(Self.idAccount).flatMap { String(data: $0, encoding: .utf8) } ?? {
                let new = PairingCrypto.newID()
                Self.write(Self.idAccount, Data(new.utf8))
                return new
            }()
            cachedID = id
            return id
        }
    }

    var laptops: [PairedLaptop] {
        lock.withLock { loadLaptops() }
    }

    func key(for laptopID: String) -> Data? {
        lock.withLock { loadLaptops().first { $0.id == laptopID }?.key }
    }

    /// Pairing again with a laptop replaces its old key.
    func add(_ laptop: PairedLaptop) {
        lock.withLock {
            var list = loadLaptops().filter { $0.id != laptop.id }
            list.append(laptop)
            save(list)
        }
    }

    func forget(_ laptopID: String) {
        lock.withLock { save(loadLaptops().filter { $0.id != laptopID }) }
    }

    // MARK: Keychain

    private func loadLaptops() -> [PairedLaptop] {
        if let cachedLaptops { return cachedLaptops }
        let list = Self.read(Self.laptopsAccount).flatMap { try? JSONDecoder().decode([PairedLaptop].self, from: $0) } ?? []
        cachedLaptops = list
        return list
    }

    private func save(_ list: [PairedLaptop]) {
        cachedLaptops = list
        guard let data = try? JSONEncoder().encode(list) else { return }
        Self.write(Self.laptopsAccount, data)
    }

    private static func query(_ account: String) -> [String: Any] {
        [kSecClass as String: kSecClassGenericPassword,
         kSecAttrService as String: service,
         kSecAttrAccount as String: account]
    }

    private static func read(_ account: String) -> Data? {
        var q = query(account)
        q[kSecReturnData as String] = true
        q[kSecMatchLimit as String] = kSecMatchLimitOne
        var out: CFTypeRef?
        guard SecItemCopyMatching(q as CFDictionary, &out) == errSecSuccess else { return nil }
        return out as? Data
    }

    private static func write(_ account: String, _ data: Data) {
        let attributes: [String: Any] = [kSecValueData as String: data,
                                         kSecAttrAccessible as String: kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly]
        let status = SecItemUpdate(query(account) as CFDictionary, attributes as CFDictionary)
        if status == errSecItemNotFound {
            let added = SecItemAdd(query(account).merging(attributes) { $1 } as CFDictionary, nil)
            if added != errSecSuccess { NSLog("Iceperch: keychain add failed: %d", added) }
        } else if status != errSecSuccess {
            NSLog("Iceperch: keychain update failed: %d", status)
        }
    }
}
