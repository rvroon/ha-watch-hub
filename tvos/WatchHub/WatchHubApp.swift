import SwiftUI

@main
struct WatchHubApp: App {
    @State private var store = WatchStore()

    var body: some Scene {
        WindowGroup {
            Group {
                if store.editingServer {
                    ServerView(store: store)
                } else if store.loaded {
                    HomeView(store: store)
                } else {
                    // The lists come first, so the focus can start at a title
                    ProgressView("Connecting to Home Assistant…")
                        .frame(maxWidth: .infinity, maxHeight: .infinity)
                        .background { Backdrop() }
                }
            }
            .confirmationDialog(
                "Which Apple TV should titles play on?", isPresented: $store.choosingTelevision, titleVisibility: .visible
            ) {
                ForEach(store.televisions) { television in
                    Button(television.name) { store.choose(television) }
                }
            }
            .preferredColorScheme(.dark)
            .task { store.start() }
        }
    }
}
