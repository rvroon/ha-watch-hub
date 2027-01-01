import SwiftUI

struct HomeView: View {
    @Bindable var store: WatchStore
    @FocusState private var focus: Target?

    /// Everything the remote can land on.
    enum Target: Hashable {
        case service(String?)
        case type(WatchItem.Kind)
        case refresh, server, sort, seen
        case title(String)
    }

    private let columns = Array(repeating: GridItem(.flexible(), spacing: 40, alignment: .top), count: 6)

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 44) {
                filters
                watching
                saved
            }
            .padding(.bottom, 60)
        }
        .scrollClipDisabled()
        .background { Backdrop() }
        .overlay(alignment: .bottom) { toast }
        .defaultFocus($focus, store.watching.first.map { .title($0.id) })
        // Back first returns to the filters, and only from there leaves the app
        .onExitCommand(perform: isOnFilters ? nil : { focus = .service(store.serviceFilter) })
    }

    private var isOnFilters: Bool {
        switch focus {
        case .service, .type, .refresh, .server, nil: true
        default: false
        }
    }

    /// Going down leads straight to the posters. Going up from any poster leads to the
    /// buttons above them, also from the left side of a short list.
    private var skipsListButtons: Bool {
        guard !store.saved.isEmpty else { return false }
        switch focus {
        case .sort, .seen: return false
        case .title(let id): return !store.saved.contains { $0.id == id }
        default: return true
        }
    }

    // MARK: Filters

    private var filters: some View {
        VStack(alignment: .leading, spacing: 24) {
            Text("Watch Hub").font(.title2.weight(.semibold))
            HStack(spacing: 16) {
                // Scrolls, or many services would make the page wider than the screen
                ScrollView(.horizontal) {
                    HStack(spacing: 16) {
                        pill("All", selected: store.serviceFilter == nil, target: .service(nil)) {
                            store.serviceFilter = nil
                        }
                        ForEach(store.services) { servicePill($0) }
                    }
                }
                .scrollClipDisabled()
                .scrollIndicators(.hidden)
                iconPill("film", label: "Movies", kind: .movie)
                iconPill("tv", label: "TV shows", kind: .show)
                Button {
                    Task { await store.refresh() }
                } label: {
                    Image(systemName: "arrow.clockwise")
                        .symbolEffect(.rotate, isActive: store.refreshing)
                }
                .buttonStyle(PillStyle(selected: false))
                .focused($focus, equals: .refresh)
                .accessibilityLabel("Refresh")
                Button {
                    store.editingServer = true
                } label: {
                    Image(systemName: "gearshape")
                }
                .buttonStyle(PillStyle(selected: false))
                .focused($focus, equals: .server)
                .accessibilityLabel("Home Assistant")
            }
            if let notice = store.notice {
                Text(notice).font(.callout).foregroundStyle(.orange)
            }
        }
        .focusSection()
    }

    private func pill(
        _ label: String, selected: Bool, target: Target, action: @escaping () -> Void
    ) -> some View {
        Button(label, action: action)
            .buttonStyle(PillStyle(selected: selected))
            .focused($focus, equals: target)
            .accessibilityAddTraits(selected ? .isSelected : [])
    }

    private func servicePill(_ service: WatchService) -> some View {
        let selected = store.serviceFilter == service.id
        // Two accounts at one service have the same logo
        let shared = store.services.filter { $0.service == service.service }.count > 1
        return Button {
            store.serviceFilter = service.id
        } label: {
            HStack(spacing: 12) {
                ServiceLogo(service: service, height: 30, widest: 120)
                if shared { Text(service.name) }
            }
        }
        .buttonStyle(PillStyle(selected: selected))
        .focused($focus, equals: .service(service.id))
        .accessibilityLabel(service.name)
        .accessibilityAddTraits(selected ? .isSelected : [])
    }

    /// Pressing the active type again shows both types.
    private func iconPill(_ icon: String, label: String, kind: WatchItem.Kind) -> some View {
        let selected = store.typeFilter == kind
        return Button {
            store.typeFilter = selected ? nil : kind
        } label: {
            Image(systemName: icon)
        }
        .buttonStyle(PillStyle(selected: selected))
        .focused($focus, equals: .type(kind))
        .accessibilityLabel(label)
        .accessibilityAddTraits(selected ? .isSelected : [])
    }

    // MARK: Lists

    private var watching: some View {
        VStack(alignment: .leading, spacing: 24) {
            heading("Continue watching", count: store.watching.count)
            if store.watching.isEmpty {
                empty("Nothing in progress.")
            } else {
                ScrollView(.horizontal) {
                    LazyHStack(alignment: .top, spacing: 40) {
                        ForEach(store.watching) { entry in
                            tile(entry).frame(width: 560)
                        }
                    }
                }
                .scrollClipDisabled()
                .scrollIndicators(.hidden)
            }
        }
        .focusSection()
    }

    private var saved: some View {
        VStack(alignment: .leading, spacing: 24) {
            HStack(spacing: 16) {
                heading(store.showSeen ? "Seen" : "Watchlist", count: store.saved.count)
                Spacer()
                pill("Best rated first", selected: store.bestRatedFirst, target: .sort) {
                    store.bestRatedFirst.toggle()
                }
                if store.seenCount > 0 || store.showSeen {
                    pill("Seen (\(store.seenCount))", selected: store.showSeen, target: .seen) {
                        store.showSeen.toggle()
                    }
                }
            }
            .focusSection()
            .disabled(skipsListButtons)
            if store.saved.isEmpty {
                empty(store.showSeen ? "Nothing marked as seen here." : "Nothing saved to watch.")
            } else {
                LazyVGrid(columns: columns, alignment: .leading, spacing: 48) {
                    ForEach(store.saved) { tile($0) }
                }
                .focusSection()
            }
        }
    }

    private func heading(_ label: String, count: Int) -> some View {
        HStack(spacing: 14) {
            Text(label).font(.headline)
            Text("\(count)").font(.headline).foregroundStyle(.secondary)
        }
        .accessibilityElement(children: .combine)
        .accessibilityAddTraits(.isHeader)
    }

    private func empty(_ text: String) -> some View {
        Text(store.typeFilter == .movie ? "No movies here." : store.typeFilter == .show ? "No TV shows here." : text)
            .foregroundStyle(.secondary)
    }

    private func tile(_ entry: Entry) -> some View {
        TitleTile(
            entry: entry,
            store: store,
            focused: focus == .title(entry.id),
            play: { store.play(entry) },
            toggleSeen: { toggleSeen(entry) }
        )
        .focused($focus, equals: .title(entry.id))
    }

    /// Moves the focus to the neighbour before the title leaves the list. The other way
    /// around, tvOS picks a title itself, and that is the first one, all the way up.
    private func toggleSeen(_ entry: Entry) {
        let list = store.saved
        let index = list.firstIndex { $0.id == entry.id } ?? 0
        let neighbour = index + 1 < list.count ? list[index + 1] : index > 0 ? list[index - 1] : nil
        let current = Target.title(entry.id)
        let next = neighbour.map { Target.title($0.id) } ?? .sort
        Task {
            // The menu gives the focus back to the title when it has closed, which has no
            // event. So the neighbour has to keep the focus for a moment.
            try? await Task.sleep(for: .milliseconds(400))
            var kept = 0
            for _ in 0..<30 where kept < 3 {
                if focus == next {
                    kept += 1
                } else if focus == nil || focus == current {
                    kept = 0
                    focus = next
                } else {
                    // Someone moved on with the remote
                    break
                }
                try? await Task.sleep(for: .milliseconds(100))
            }
            store.toggleSeen(entry)
        }
    }

    // MARK: Message

    @ViewBuilder private var toast: some View {
        if let message = store.message {
            Text(message)
                .font(.callout)
                .padding(.horizontal, 36)
                .padding(.vertical, 20)
                .background(.regularMaterial, in: .capsule)
                .padding(.bottom, 20)
                .transition(.opacity)
                .task(id: message) {
                    try? await Task.sleep(for: .seconds(4))
                    if !Task.isCancelled { store.message = nil }
                }
        }
    }
}

struct Backdrop: View {
    var body: some View {
        LinearGradient(
            colors: [Color(red: 0.09, green: 0.12, blue: 0.18), Color(red: 0.03, green: 0.04, blue: 0.06)],
            startPoint: .top, endPoint: .bottom
        )
        .ignoresSafeArea()
    }
}

/// White when focused, blue when chosen, so the two are never confused.
struct PillStyle: ButtonStyle {
    let selected: Bool

    func makeBody(configuration: Configuration) -> some View {
        Pill(selected: selected, configuration: configuration)
    }

    private struct Pill: View {
        let selected: Bool
        let configuration: Configuration
        @Environment(\.isFocused) private var focused

        var body: some View {
            configuration.label
                .font(.system(size: 27, weight: .medium))
                .lineLimit(1)
                .fixedSize()
                .padding(.horizontal, 24)
                .frame(height: 60)
                .foregroundStyle(focused ? .black : .white)
                .background(
                    focused ? Color.white : selected ? Color.blue : Color.white.opacity(0.12),
                    in: .capsule
                )
                .overlay {
                    if focused && selected {
                        Capsule().strokeBorder(.blue, lineWidth: 5)
                    }
                }
                .scaleEffect(configuration.isPressed ? 1 : focused ? 1.08 : 1)
                .animation(.easeOut(duration: 0.15), value: focused)
        }
    }
}
