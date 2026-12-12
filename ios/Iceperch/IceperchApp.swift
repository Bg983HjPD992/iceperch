import SwiftUI
import UIKit

@main
struct IceperchApp: App {
    @State private var model = AppModel()
    @Environment(\.scenePhase) private var scenePhase

    init() {
        // The camera only runs in the foreground, so the screen must never auto-lock (SPEC.md "Staying alive").
        UIApplication.shared.isIdleTimerDisabled = true
    }

    var body: some Scene {
        WindowGroup {
            ContentView(model: model)
        }
        .onChange(of: scenePhase, initial: true) { _, phase in
            // Only a real trip to the background stops streaming. `.inactive` (Control Center, the
            // notification shade, the start of a swipe up) must not drop the laptop.
            switch phase {
            case .active: model.setActive(true)
            case .background: model.setActive(false)
            // The brightness must be put back here, at the start of the swipe: by `.background` iOS ignores
            // it, and the home screen stayed at the dimmed level.
            case .inactive: model.resigning()
            default: break
            }
        }
    }
}
