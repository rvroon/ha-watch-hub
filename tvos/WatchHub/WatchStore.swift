import Foundation
import Observation
import UIKit

/// Holds the lists, from Home Assistant or made up, and what is shown of them.
@MainActor
@Observable
final class WatchStore {
    private(set) var services: [WatchService] = []
    private(set) var loaded = false
    private(set) var refreshing = false
    var message: String?

    var serviceFilter: String?
    var typeFilter: WatchItem.Kind?
    var bestRatedFirst = false
    var showSeen = false

    private(set) var server: Server?
    private(set) var connecting = false
    /// Why the lists aren't up to date.
    private(set) var problem: String?
    var editingServer = false

    private(set) var televisions: [Television] = []
    var choosingTelevision = false
    private var televisionID = UserDefaults.standard.string(forKey: televisionKey)
    @ObservationIgnored private var chosenFor: Entry?
    @ObservationIgnored private var opening: Entry?
    private static let televisionKey = "television"

    @ObservationIgnored private var connection: Task<Void, Never>?
    private var homeAssistant: HomeAssistant?

    // MARK: Connection

    func start() {
        guard connection == nil, !loaded else { return }
        #if DEBUG
        // Given by connect-simulator.sh
        let environment = ProcessInfo.processInfo.environment
        if let address = environment["WATCH_HUB_URL"], let token = environment["WATCH_HUB_TOKEN"] {
            if let server = Server(address: address, token: token) {
                connect(to: server)
            } else {
                problem = "The address or access token isn't complete."
                editingServer = true
            }
            return
        }
        #endif
        if let server = ServerStore.load() {
            connect(to: server)
        } else {
            editingServer = true
        }
    }

    func connect(to server: Server) {
        connection?.cancel()
        self.server = server
        televisions = []
        problem = nil
        connecting = true
        connection = Task { await stayConnected(to: server) }
    }

    func useSamples() {
        connection?.cancel()
        connection = nil
        homeAssistant = nil
        televisions = []
        connecting = false
        problem = nil
        show(Self.sample())
        editingServer = false
    }

    private func stayConnected(to server: Server) async {
        var pause = 2.0
        while !Task.isCancelled {
            let homeAssistant = HomeAssistant(server)
            do {
                try await homeAssistant.run { [weak self] services in
                    guard let self, !Task.isCancelled else { return }
                    if self.homeAssistant !== homeAssistant {
                        self.homeAssistant = homeAssistant
                        if !ServerStore.save(server) {
                            message = "The sign-in couldn't be saved on this Apple TV."
                        }
                        editingServer = false
                        Task { await self.findTelevisions(homeAssistant) }
                    }
                    pause = 2
                    connecting = false
                    problem = nil
                    show(services)
                }
            } catch {
                guard !Task.isCancelled else { return }
                self.homeAssistant = nil
                connecting = false
                problem = error.localizedDescription
                if case HomeAssistant.Failure.signIn = error {
                    editingServer = true
                    return
                }
                if !loaded { editingServer = true }
            }
            try? await Task.sleep(for: .seconds(pause))
            pause = min(pause * 2, 60)
        }
    }

    private func show(_ services: [WatchService]) {
        self.services = services
        loaded = true
        if !services.contains(where: { $0.id == serviceFilter }) { serviceFilter = nil }
        if seenCount == 0 { showSeen = false }
    }

    private static func sample() -> [WatchService] {
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        guard let url = Bundle.main.url(forResource: "SampleData", withExtension: "json"),
              let data = try? Data(contentsOf: url),
              let message = try? decoder.decode(WatchMessage.self, from: data)
        else {
            preconditionFailure("SampleData.json is missing or invalid")
        }
        return message.services
    }

    // MARK: Lists

    /// The last watched first. Titles of which that isn't known come after them.
    var watching: [Entry] {
        entries(.watching).sorted { ($0.item.lastWatched ?? 0) > ($1.item.lastWatched ?? 0) }
    }

    var saved: [Entry] {
        let entries = entries(showSeen ? .seen : .watchlist)
        guard bestRatedFirst else { return entries }
        return entries.sorted { ($0.item.imdbRating ?? -1) > ($1.item.imdbRating ?? -1) }
    }

    var seenCount: Int { entries(.seen).count }

    /// What to tell above the lists.
    var notice: String? {
        if let problem { return "\(problem) Showing the last known lists." }
        if services.isEmpty { return "No services yet. Add one to Watch Hub in Home Assistant." }
        let stale = services.filter { !$0.available }.map(\.name)
        return stale.isEmpty
            ? nil
            : "Couldn't update \(stale.joined(separator: ", ")). Showing the last known lists."
    }

    /// The services take turns, so a long list doesn't push out the others.
    private func entries(_ list: ListKind) -> [Entry] {
        let lists = services
            .filter { serviceFilter == nil || $0.id == serviceFilter }
            .map { service in
                service[keyPath: list.keyPath]
                    .filter { typeFilter == nil || $0.type == typeFilter }
                    .map { Entry(item: $0, service: service, list: list) }
            }
        let longest = lists.map(\.count).max() ?? 0
        return (0..<longest).flatMap { index in
            lists.filter { index < $0.count }.map { $0[index] }
        }
    }

    func pictureURL(_ source: String) async -> URL? {
        await homeAssistant?.pictureURL(source)
    }

    // MARK: Actions

    /// Opens the choice from the settings, without a title to play after it.
    func changeTelevision() {
        chosenFor = nil
        choosingTelevision = true
    }

    /// The Apple TV to play on: the chosen one, or else the only one.
    var television: Television? {
        televisions.first { $0.id == televisionID } ?? (televisions.count == 1 ? televisions[0] : nil)
    }

    func play(_ entry: Entry) {
        guard connection != nil else {
            message = "These are sample titles. Connect to Home Assistant to play your own."
            return
        }
        // Home Assistant presses select on the remote for a title that is being watched.
        // If this app is still in front on that Apple TV, the press lands here and would
        // play the title again.
        guard opening == nil else { return }
        guard let homeAssistant else {
            message = "There is no connection to Home Assistant."
            return
        }
        opening = entry
        Task {
            var asked = true
            if televisions.isEmpty { asked = await findTelevisions(homeAssistant) }
            if let television {
                await open(entry, on: television, homeAssistant)
            } else if !asked {
                message = "Couldn't ask Home Assistant for its Apple TVs. Try again."
            } else if televisions.isEmpty {
                message = "Home Assistant has no Apple TV. Add the Apple TV integration there."
            } else {
                chosenFor = entry
                choosingTelevision = true
            }
            opening = nil
        }
    }

    /// Remembers the Apple TV, and plays the title that was waiting for the choice.
    func choose(_ television: Television) {
        televisionID = television.id
        UserDefaults.standard.set(television.id, forKey: Self.televisionKey)
        let entry = chosenFor
        chosenFor = nil
        if let entry { play(entry) }
    }

    private func open(_ entry: Entry, on television: Television, _ homeAssistant: HomeAssistant) async {
        let title = entry.item.title, service = entry.service.name
        // Told beforehand, as on the same Apple TV the other app covers this one
        message = entry.item.opensOnTv
            ? "Opening “\(title)” on \(television.name)…"
            : "Opening \(service) on \(television.name). Find “\(title)” there yourself."
        let started = ContinuousClock.now
        do {
            let opened = try await homeAssistant.play(entry, on: television)
            if !opened && entry.item.opensOnTv {
                message = "\(service) is open. Find “\(title)” there yourself."
            }
        } catch HomeAssistant.Failure.command(let reason) {
            message = reason
        } catch {
            // Expected when the other app covers this one, as the connection then ends
            if UIApplication.shared.applicationState == .active {
                message = "The connection was lost while opening “\(title)”."
            }
            // Home Assistant may still press select
            try? await Task.sleep(until: started + .seconds(20))
        }
    }

    /// False when Home Assistant didn't answer.
    @discardableResult
    private func findTelevisions(_ homeAssistant: HomeAssistant) async -> Bool {
        guard let found = try? await homeAssistant.televisions(),
              self.homeAssistant === homeAssistant else { return false }
        televisions = found
        return true
    }

    /// Moves the title at once. Home Assistant then sends the new lists by itself.
    func toggleSeen(_ entry: Entry) {
        guard entry.list != .watching,
              let index = services.firstIndex(where: { $0.id == entry.service.id })
        else { return }
        let target: ListKind = entry.list == .seen ? .watchlist : .seen
        move(entry, from: entry.list, to: target, at: index)
        message = target == .seen
            ? "“\(entry.item.title)” is marked as seen."
            : "“\(entry.item.title)” is back on the watchlist."
        guard server != nil, let homeAssistant else { return }
        Task {
            do {
                try await homeAssistant.setSeen(entry, target == .seen)
            } catch {
                if let index = services.firstIndex(where: { $0.id == entry.service.id }) {
                    move(entry, from: target, to: entry.list, at: index)
                }
                message = "Couldn't change “\(entry.item.title)”. Try again after the lists refresh."
            }
        }
    }

    private func move(_ entry: Entry, from: ListKind, to: ListKind, at index: Int) {
        services[index][keyPath: from.keyPath].removeAll { $0.id == entry.item.id }
        services[index][keyPath: to.keyPath].removeAll { $0.id == entry.item.id }
        services[index][keyPath: to.keyPath].insert(entry.item, at: 0)
        if seenCount == 0 { showSeen = false }
    }

    func refresh() async {
        guard !refreshing else { return }
        refreshing = true
        defer { refreshing = false }
        guard let homeAssistant else {
            // Only shows how it looks; the sample titles stay the same
            try? await Task.sleep(for: .seconds(1.5))
            return
        }
        do {
            try await homeAssistant.refresh()
        } catch {
            message = "Couldn't refresh the lists. \(error.localizedDescription)"
        }
    }
}

extension ListKind {
    var keyPath: WritableKeyPath<WatchService, [WatchItem]> {
        switch self {
        case .watching: \.continueWatching
        case .watchlist: \.watchlist
        case .seen: \.seen
        }
    }
}
