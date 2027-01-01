import SwiftUI

struct TitleTile: View {
    let entry: Entry
    let store: WatchStore
    let focused: Bool
    let play: () -> Void
    let toggleSeen: () -> Void

    private var item: WatchItem { entry.item }
    private var landscape: Bool { entry.list == .watching }

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            Button(action: play) { artwork }
                .buttonStyle(.card)
                .contextMenu {
                    Button(playLabel, systemImage: item.opensOnTv ? "play.fill" : "tv", action: play)
                    if entry.list != .watching {
                        Button(
                            entry.list == .seen ? "Put back on the watchlist" : "Mark as seen",
                            systemImage: entry.list == .seen ? "arrow.uturn.backward" : "checkmark",
                            action: toggleSeen
                        )
                    }
                }
                .accessibilityLabel("\(item.title), \(entry.service.name), \(entry.details)")
            VStack(alignment: .leading, spacing: 2) {
                Text(item.title)
                    .font(.system(size: landscape ? 31 : 26, weight: .medium))
                    .foregroundStyle(focused ? .primary : .secondary)
                    // Posters are narrow, and many titles don't fit on one line there
                    .lineLimit(landscape ? 1 : 2)
                Text(entry.details)
                    .font(.system(size: landscape ? 25 : 23))
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
            }
            // Out of the way of the artwork, which grows when focused
            .offset(y: focused ? 20 : 8)
            .animation(.easeOut(duration: 0.15), value: focused)
            .accessibilityHidden(true)
        }
    }

    private var playLabel: String {
        item.opensOnTv ? "Play" : "Open \(entry.service.name)"
    }

    private var logo: some View {
        ServiceLogo(service: entry.service, height: landscape ? 40 : 30, widest: landscape ? 150 : 112)
            .font(.system(size: 21, weight: .semibold))
            .foregroundStyle(.white)
            .padding(.horizontal, 12)
            .padding(.vertical, 8)
            .background(.black.opacity(0.75), in: .rect(cornerRadius: 10))
    }

    private var artwork: some View {
        Artwork(entry: entry, store: store)
            .overlay(alignment: .topLeading) { logo.padding(12) }
            .overlay(alignment: .topTrailing) {
                if let rating = item.imdbRating {
                    HStack(spacing: 6) {
                        Image(systemName: "star.fill").font(.system(size: 19)).foregroundStyle(.yellow)
                        Text(rating, format: .number.precision(.fractionLength(1)))
                    }
                        .font(.system(size: 23, weight: .semibold))
                        .padding(.horizontal, 12)
                        .padding(.vertical, 5)
                        .background(.black.opacity(0.75), in: .rect(cornerRadius: 10))
                        .padding(12)
                }
            }
            .overlay(alignment: .bottomLeading) {
                if landscape, let progress = item.progress {
                    GeometryReader { area in
                        Color.blue.frame(width: area.size.width * Double(progress) / 100)
                    }
                    .frame(height: 8)
                    .background(.black.opacity(0.55))
                }
            }
    }
}
