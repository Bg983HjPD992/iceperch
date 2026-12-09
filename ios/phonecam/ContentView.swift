import SwiftUI

/// The app's one screen. Preview, tap-to-flip and the dim overlay arrive in later steps (ios/PLAN.md).
struct ContentView: View {
    var body: some View {
        ZStack {
            Color.black.ignoresSafeArea()
            Text("Waiting for laptop")
                .font(.headline)
                .foregroundStyle(.white)
        }
        .persistentSystemOverlays(.hidden)
    }
}

#Preview {
    ContentView()
}
