import SwiftUI

@main
struct CheerAppMain: App {
    @StateObject private var vm = ShowViewModel()
    @Environment(\.scenePhase) private var scenePhase

    var body: some Scene {
        WindowGroup {
            RootView(vm: vm)
                // Join links: cheerapp://join?event=...&qr=... (also seat links, see JoinLink).
                .onOpenURL { url in
                    if let t = JoinLink.parse(url.absoluteString) { vm.join(t) }
                }
                // Universal web join links handed to the app (if associated domains are set up later).
                .onContinueUserActivity(NSUserActivityTypeBrowsingWeb) { activity in
                    if let url = activity.webpageURL, let t = JoinLink.parse(url.absoluteString) { vm.join(t) }
                }
                #if DEBUG
                // Dev/testing: `simctl launch <sim> com.guyshachar.cheerapp -joinLink '<link>'`
                // joins directly (openurl shows a confirmation prompt a script can't tap).
                .task {
                    let args = ProcessInfo.processInfo.arguments
                    if let i = args.firstIndex(of: "-joinLink"), i + 1 < args.count, let t = JoinLink.parse(args[i + 1]) {
                        vm.join(t)
                    }
                }
                #endif
        }
        .onChange(of: scenePhase) { _, phase in
            switch phase {
            case .background: vm.onBackgrounded()
            case .active: vm.onForegrounded()
            default: break
            }
        }
    }
}
