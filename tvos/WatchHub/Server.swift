import Foundation
import Security

/// Where Home Assistant is and how to sign in to it.
struct Server: Codable, Equatable {
    let url: URL
    let token: String

    /// Accepts what people type: without a scheme, or with a page behind it.
    init?(address: String, token: String) {
        let address = address.trimmingCharacters(in: .whitespacesAndNewlines)
        let token = token.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !token.isEmpty,
              var parts = URLComponents(string: address.contains("://") ? address : "https://\(address)"),
              ["http", "https"].contains(parts.scheme?.lowercased()),
              parts.host?.isEmpty == false, parts.user == nil
        else { return nil }
        parts.path = ""
        parts.query = nil
        parts.fragment = nil
        guard let url = parts.url else { return nil }
        self.url = url
        self.token = token
    }

    var webSocketURL: URL {
        var parts = URLComponents(url: url, resolvingAgainstBaseURL: false)!
        parts.scheme = parts.scheme?.lowercased() == "http" ? "ws" : "wss"
        parts.path = "/api/websocket"
        return parts.url!
    }
}

/// Keeps the server in the keychain, as its token gives access to Home Assistant.
enum ServerStore {
    private static let query: [CFString: Any] = [
        kSecClass: kSecClassGenericPassword,
        kSecAttrService: "watch-hub",
        kSecAttrAccount: "home-assistant",
    ]

    static func load() -> Server? {
        var result: CFTypeRef?
        let query = query.merging([kSecReturnData: true]) { $1 }
        guard SecItemCopyMatching(query as CFDictionary, &result) == errSecSuccess,
              let data = result as? Data
        else { return nil }
        return try? JSONDecoder().decode(Server.self, from: data)
    }

    @discardableResult
    static func save(_ server: Server) -> Bool {
        guard let data = try? JSONEncoder().encode(server) else { return false }
        clear()
        let item = query.merging([
            kSecValueData: data,
            kSecAttrAccessible: kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly,
        ]) { $1 }
        return SecItemAdd(item as CFDictionary, nil) == errSecSuccess
    }

    static func clear() {
        SecItemDelete(query as CFDictionary)
    }
}
