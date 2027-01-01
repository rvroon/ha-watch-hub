import SwiftUI

/// The logo of a service, or its name when there is none. The logos differ in shape, so
/// they share a height unless that makes them too wide.
struct ServiceLogo: View {
    let service: WatchService
    let height: CGFloat
    let widest: CGFloat

    var body: some View {
        Group {
            if let image = UIImage(named: service.service) {
                let width = min(widest, height * image.size.width / image.size.height)
                // By name, as a UIImage would be scaled up from its small size
                Image(service.service).resizable().scaledToFit().frame(width: width)
            } else {
                Text(service.name)
            }
        }
        .frame(height: height)
    }
}
