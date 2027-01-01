import Foundation

/// One connection to Home Assistant's websocket.
@MainActor
final class HomeAssistant {
    enum Failure: LocalizedError {
        case signIn
        case closed
        case command(String)

        var errorDescription: String? {
            switch self {
            case .signIn: "Home Assistant doesn't accept this access token."
            case .closed: "The connection to Home Assistant was lost."
            case .command(let message): message
            }
        }
    }

    private struct Message: Decodable {
        struct Problem: Decodable { let message: String }

        let type: String
        let id: Int?
        let success: Bool?
        let error: Problem?
        let event: WatchMessage?
    }

    private struct Signed: Decodable {
        struct Result: Decodable { let path: String }

        let result: Result
    }

    private struct Played: Decodable {
        struct Result: Decodable { let openedTitle: Bool }

        let result: Result
    }

    private struct Registry: Decodable {
        struct Result: Decodable { let entities: [Entity] }
        /// Home Assistant shortens the names in this list.
        struct Entity: Decodable {
            let ei: String
            let pl: String?
        }

        let result: Result
    }

    private struct States: Decodable {
        struct State: Decodable {
            struct Attributes: Decodable { let friendlyName: String? }

            let entityId: String
            let attributes: Attributes
        }

        let result: [State]
    }

    private static let signedFor: TimeInterval = 24 * 60 * 60

    private let server: Server
    private let socket: URLSessionWebSocketTask
    private let decoder = JSONDecoder()
    private var lastID = 0
    private var waiting: [Int: CheckedContinuation<Data, Error>] = [:]
    private var signed: [String: (url: Task<URL?, Never>, until: Date)] = [:]
    private var closed = false

    init(_ server: Server) {
        self.server = server
        socket = URLSession.shared.webSocketTask(with: server.webSocketURL)
        // Long lists don't fit in the standard 1 MB
        socket.maximumMessageSize = 32 * 1024 * 1024
        decoder.keyDecodingStrategy = .convertFromSnakeCase
    }

    /// Signs in and passes on the lists, now and after each change, until the connection ends.
    func run(onLists: @escaping ([WatchService]) -> Void) async throws {
        defer { close() }
        try await withTaskCancellationHandler {
            socket.resume()
            try await signIn()
            let subscription = nextID()
            try await send(["type": "watch_hub/subscribe"], id: subscription)
            let pings = Task {
                while !Task.isCancelled {
                    try await Task.sleep(for: .seconds(30))
                    try await send(["type": "ping"], id: nextID())
                }
            }
            defer { pings.cancel() }
            while true {
                let data = try await receive()
                let message = try decoder.decode(Message.self, from: data)
                guard let id = message.id else { continue }
                if message.type == "event", id == subscription, let event = message.event {
                    onLists(event.services)
                } else if message.type == "result" {
                    let failure = message.success == false
                        ? Failure.command(message.error?.message ?? "Home Assistant refused the request.")
                        : nil
                    if id == subscription {
                        if failure != nil {
                            throw Failure.command("Watch Hub isn't running in this Home Assistant.")
                        }
                    } else if let failure {
                        waiting.removeValue(forKey: id)?.resume(throwing: failure)
                    } else {
                        waiting.removeValue(forKey: id)?.resume(returning: data)
                    }
                }
            }
        } onCancel: {
            socket.cancel(with: .goingAway, reason: nil)
        }
    }

    func setSeen(_ entry: Entry, _ seen: Bool) async throws {
        try await call([
            "type": "watch_hub/set_seen",
            "entry_id": entry.service.id,
            "item_id": entry.item.id,
            "seen": seen,
        ])
    }

    func refresh() async throws {
        try await call(["type": "call_service", "domain": "watch_hub", "service": "refresh"])
    }

    /// Opens a title on an Apple TV. False when only the app opened, without the title.
    func play(_ entry: Entry, on television: Television) async throws -> Bool {
        let data = try await call([
            "type": "watch_hub/play",
            "entry_id": entry.service.id,
            "item_id": entry.item.id,
            "entity_id": television.id,
        ])
        return try decoder.decode(Played.self, from: data).result.openedTitle
    }

    /// The media players of the Apple TV integration.
    func televisions() async throws -> [Television] {
        let registry = try await call(["type": "config/entity_registry/list_for_display"])
        let ids = try decoder.decode(Registry.self, from: registry).result.entities
            .filter { $0.pl == "apple_tv" && $0.ei.hasPrefix("media_player.") }
            .map(\.ei)
        guard !ids.isEmpty else { return [] }
        let states = try decoder.decode(States.self, from: await call(["type": "get_states"])).result
        return states
            .filter { ids.contains($0.entityId) }
            .map { Television(id: $0.entityId, name: $0.attributes.friendlyName ?? $0.entityId) }
            .sorted { $0.name.localizedStandardCompare($1.name) == .orderedAscending }
    }

    /// The address of a picture. Home Assistant's own pictures need a signed one, which
    /// keeps the token out of requests; the others are public.
    func pictureURL(_ source: String) async -> URL? {
        guard source.hasPrefix("/api/") else {
            let url = URL(string: source)
            return url?.scheme == "https" ? url : nil
        }
        if let known = signed[source], known.until > .now { return await known.url.value }
        let task = Task { () -> URL? in
            guard let data = try? await call([
                "type": "auth/sign_path", "path": source, "expires": Int(Self.signedFor),
            ]), let path = try? decoder.decode(Signed.self, from: data).result.path
            else { return nil }
            return URL(string: path, relativeTo: server.url)?.absoluteURL
        }
        signed[source] = (task, .now + Self.signedFor / 2)
        let url = await task.value
        if url == nil { signed[source] = nil }
        return url
    }

    // MARK: Messages

    private func signIn() async throws {
        while true {
            let message = try decoder.decode(Message.self, from: await receive())
            switch message.type {
            case "auth_required": try await send(["type": "auth", "access_token": server.token])
            case "auth_ok": return
            case "auth_invalid": throw Failure.signIn
            default: break
            }
        }
    }

    @discardableResult
    private func call(_ command: [String: Any]) async throws -> Data {
        guard !closed else { throw Failure.closed }
        let id = nextID()
        return try await withCheckedThrowingContinuation { continuation in
            waiting[id] = continuation
            Task {
                do {
                    try await send(command, id: id)
                } catch {
                    waiting.removeValue(forKey: id)?.resume(throwing: error)
                }
            }
        }
    }

    private func nextID() -> Int {
        lastID += 1
        return lastID
    }

    private func send(_ command: [String: Any], id: Int? = nil) async throws {
        var command = command
        command["id"] = id
        let data = try JSONSerialization.data(withJSONObject: command)
        try await socket.send(.string(String(decoding: data, as: UTF8.self)))
    }

    private func receive() async throws -> Data {
        switch try await socket.receive() {
        case .data(let data): data
        case .string(let text): Data(text.utf8)
        @unknown default: throw Failure.closed
        }
    }

    private func close() {
        closed = true
        socket.cancel(with: .goingAway, reason: nil)
        waiting.values.forEach { $0.resume(throwing: Failure.closed) }
        waiting = [:]
    }
}
