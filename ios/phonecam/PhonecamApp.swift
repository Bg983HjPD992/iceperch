import SwiftUI
import UIKit

@main
struct PhonecamApp: App {
    init() {
        // The camera only runs in the foreground, so the screen must never auto-lock (SPEC.md "Staying alive").
        UIApplication.shared.isIdleTimerDisabled = true
    }

    var body: some Scene {
        WindowGroup {
            ContentView()
        }
    }
}
