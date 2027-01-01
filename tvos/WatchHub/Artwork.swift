import SwiftUI

extension Entry {
    /// The picture of the title. When a service has only the other shape, that is used.
    var picture: String? {
        list == .watching ? item.image ?? item.poster : item.poster ?? item.image
    }

    /// Whether a poster shows a wide picture whole. Prime Video has no posters, and
    /// cropping its pictures would cut through the title on them.
    var fitsWidePicture: Bool {
        list != .watching && item.poster == nil && service.service == "prime_video"
    }
}

struct Artwork: View {
    let entry: Entry
    let store: WatchStore
    @State private var url: URL?

    private var landscape: Bool { entry.list == .watching }

    var body: some View {
        Color.clear
            .aspectRatio(landscape ? 16 / 9 : 2 / 3, contentMode: .fit)
            .overlay {
                AsyncImage(url: url, transaction: Transaction(animation: .easeOut(duration: 0.2))) { phase in
                    if let image = phase.image {
                        picture(image)
                    } else {
                        Placeholder(title: entry.item.title)
                    }
                }
            }
            .clipped()
            .task(id: entry.picture) {
                url = nil
                if let picture = entry.picture { url = await store.pictureURL(picture) }
            }
    }

    @ViewBuilder
    private func picture(_ image: Image) -> some View {
        if entry.fitsWidePicture {
            image.resizable().scaledToFit()
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                .background {
                    image.resizable().scaledToFill().blur(radius: 30, opaque: true).overlay(.black.opacity(0.35))
                }
        } else {
            image.resizable().scaledToFill()
        }
    }
}

/// While there is no picture: a colour of its own for every title.
private struct Placeholder: View {
    let title: String

    var body: some View {
        // Not hashValue, which differs each time the app starts
        let hash = title.unicodeScalars.reduce(UInt32(7)) { $0 &* 31 &+ $1.value }
        let hue = Double(hash % 360) / 360
        LinearGradient(
            colors: [
                Color(hue: hue, saturation: 0.55, brightness: 0.62),
                Color(hue: (hue + 0.12).truncatingRemainder(dividingBy: 1), saturation: 0.75, brightness: 0.22),
            ],
            startPoint: .topLeading, endPoint: .bottomTrailing
        )
    }
}
