import AVFoundation
import SwiftUI

/// The app's one screen: camera preview, a status line, and a black overlay after 10 s. While an app on
/// the laptop is viewing, a thin red border shows, dimmed or not; connected but paused, a neutral line.
/// Tap: wake when dimmed, otherwise flip front/rear (the only control).
struct ContentView: View {
    let model: AppModel
    /// The 14 Pro's display corners (about 55 pt); on phones with tighter corners the border just looks
    /// a little more rounded. (The exact radius is only available through private API.)
    static let screenCornerRadius: CGFloat = 55

    var body: some View {
        ZStack {
            Color.black.ignoresSafeArea()
            PreviewView(layer: model.camera.previewLayer)
                .ignoresSafeArea()
                .opacity(0.6)  // a dimmed preview: enough to aim the phone
            VStack(spacing: 6) {
                Spacer()
                Text(model.status)
                    .font(.headline)
                    .foregroundStyle(.white)
                Text(model.detail.isEmpty ? "\(model.cameraName) camera · tap to flip" : "\(model.cameraName) camera · \(model.detail)")
                    .font(.caption.monospacedDigit())
                    .foregroundStyle(.gray)
            }
            .padding(.bottom, 24)
            .shadow(color: .black, radius: 4)
            if model.dimmed {
                Color.black.ignoresSafeArea()
                // The camera keeps running behind the dark screen: never look "off" while video is going out.
                VStack {
                    Spacer()
                    Text(model.dimmedLine)
                        .font(.caption)
                        .foregroundStyle(model.live ? .red : .gray)
                        .modifier(SlowPulse())
                }
                .padding(.bottom, 24)
            }
            if model.live {
                // V2-PLAN M2.2: a thin red border while an app on the laptop is viewing (between RESUME and
                // PAUSE), dimmed or not. Not a control: taps go through it.
                RoundedRectangle(cornerRadius: Self.screenCornerRadius, style: .continuous)
                    .strokeBorder(.red, lineWidth: 4)
                    .ignoresSafeArea()
                    .modifier(SlowPulse())
                    .allowsHitTesting(false)
                    .accessibilityLabel("Live: an app on the computer is showing this camera")
            }
        }
        .contentShape(Rectangle())
        .onTapGesture { model.tapped() }
        .persistentSystemOverlays(.hidden)
        .statusBarHidden()
    }
}

/// A slow fade between full and ~35% opacity, 4 s each way: barely noticeable, but it lowers the average
/// brightness of things that sit still on screen for a whole call (the live border, the dimmed line), so
/// the OLED pixels under them wear more slowly.
private struct SlowPulse: ViewModifier {
    static let low = 0.35
    static let halfPeriod: TimeInterval = 4
    @State private var faded = false

    func body(content: Content) -> some View {
        content
            .opacity(faded ? Self.low : 1)
            .onAppear {
                withAnimation(.easeInOut(duration: Self.halfPeriod).repeatForever(autoreverses: true)) {
                    faded = true
                }
            }
    }
}

/// Hosts the session's AVCaptureVideoPreviewLayer.
private struct PreviewView: UIViewRepresentable {
    let layer: AVCaptureVideoPreviewLayer

    func makeUIView(context: Context) -> LayerView {
        let view = LayerView()
        view.backgroundColor = .black
        view.previewLayer = layer
        return view
    }

    func updateUIView(_ uiView: LayerView, context: Context) {}

    final class LayerView: UIView {
        var previewLayer: AVCaptureVideoPreviewLayer? {
            didSet {
                oldValue?.removeFromSuperlayer()
                if let previewLayer { layer.addSublayer(previewLayer) }
            }
        }

        override func layoutSubviews() {
            super.layoutSubviews()
            previewLayer?.frame = bounds
        }
    }
}
