import Foundation

/// The message Watch Hub sends over Home Assistant's websocket.
struct WatchMessage: Decodable {
    var services: [WatchService]
}

/// One account at a streaming service.
struct WatchService: Decodable, Identifiable {
    let entryId: String
    let service: String
    let name: String
    let available: Bool
    var continueWatching: [WatchItem]
    var watchlist: [WatchItem]
    var seen: [WatchItem]

    var id: String { entryId }
}

/// One film or series, in the same shape for every service.
struct WatchItem: Decodable, Identifiable {
    enum Kind: String, Decodable, CaseIterable {
        case movie, show
    }

    let id: String
    let title: String
    let type: Kind
    let image: String?
    let poster: String?
    let episode: String?
    let progress: Int?
    let year: Int?
    let minutesLeft: Int?
    /// In seconds since 1970. Not there with an older Watch Hub.
    let lastWatched: Double?
    let imdbRating: Double?
    let opensOnTv: Bool
}

/// An Apple TV that Home Assistant can open titles on.
struct Television: Identifiable, Equatable {
    let id: String
    let name: String
}

enum ListKind: String {
    case watching, watchlist, seen
}

/// A title together with the service and the list it is on.
struct Entry: Identifiable {
    let item: WatchItem
    let service: WatchService
    let list: ListKind

    var id: String { "\(list.rawValue)/\(service.id)/\(item.id)" }

    /// What the picture doesn't tell. The logo on it already names the service.
    var details: String {
        let parts = list == .watching
            ? [item.episode, item.minutesLeft.map(Self.timeLeft)]
            : [item.type == .movie ? "Movie" : "TV show", item.year.map(String.init)]
        return parts.compactMap { $0 }.joined(separator: " · ")
    }

    private static func timeLeft(_ minutes: Int) -> String {
        let hours = minutes / 60
        return (hours > 0 ? "\(hours) h " : "") + "\(minutes % 60) min left"
    }
}
