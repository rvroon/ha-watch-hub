import SwiftUI

/// Asks for the address and access token of Home Assistant.
struct ServerView: View {
    @Bindable var store: WatchStore
    @State private var address = ""
    @State private var token = ""
    @State private var invalid = false

    var body: some View {
        VStack(alignment: .leading, spacing: 32) {
            Text("Connect to Home Assistant").font(.title2.weight(.semibold))
            Text("Create a long-lived access token in Home Assistant: select your name, then Security. "
                + "Use your iPhone as the keyboard to paste it here.")
                .foregroundStyle(.secondary)
            TextField("Address, like https://home.example.com", text: $address)
                .textContentType(.URL)
                .keyboardType(.URL)
                .autocorrectionDisabled()
                .textInputAutocapitalization(.never)
            SecureField("Access token", text: $token)
            HStack(spacing: 24) {
                Button("Connect") {
                    if let server = Server(address: address, token: token) {
                        invalid = false
                        store.connect(to: server)
                    } else {
                        invalid = true
                    }
                }
                Button("Use sample titles") { store.useSamples() }
                if store.connecting { ProgressView() }
            }
            if !store.televisions.isEmpty {
                HStack(spacing: 24) {
                    Text(store.television.map { "Titles play on \($0.name)" } ?? "No Apple TV chosen to play on")
                        .foregroundStyle(.secondary)
                    if store.televisions.count > 1 {
                        Button(store.television == nil ? "Choose" : "Change") { store.changeTelevision() }
                    }
                }
            }
            if invalid {
                Text("Enter the address and the access token.").foregroundStyle(.orange)
            } else if let problem = store.problem {
                Text(problem).foregroundStyle(.orange)
            }
        }
        .frame(maxWidth: 1200)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background { Backdrop() }
        .onAppear { address = store.server?.url.absoluteString ?? "" }
        .onExitCommand(perform: store.services.isEmpty ? nil : { store.editingServer = false })
    }
}
