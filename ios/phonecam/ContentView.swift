import AVFoundation
import SwiftUI

/// The app's one screen: camera preview, a status line, and a black overlay after 10 s.
/// Tap: wake when dimmed, otherwise flip front/rear (the only control).
struct ContentView: View {
    let model: AppModel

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
            }
        }
        .contentShape(Rectangle())
        .onTapGesture { model.tapped() }
        .persistentSystemOverlays(.hidden)
        .statusBarHidden()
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
