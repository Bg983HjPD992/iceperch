import SwiftUI

/// The app's one screen. Preview, tap-to-flip and the dim overlay arrive in later steps (ios/PLAN.md).
struct ContentView: View {
    let model: AppModel

    var body: some View {
        ZStack {
            Color.black.ignoresSafeArea()
            VStack(spacing: 8) {
                Text(model.status)
                    .font(.headline)
                    .foregroundStyle(.white)
                if !model.detail.isEmpty {
                    Text(model.detail)
                        .font(.caption.monospacedDigit())
                        .foregroundStyle(.gray)
                }
            }
        }
        .persistentSystemOverlays(.hidden)
    }
}
