import AVFoundation
import SwiftUI
import IceperchProtocol

/// The app's one screen (V2-PLAN.md "The phone screen"): the camera preview, and a bar along the bottom in
/// portrait / a column down the right-hand side in landscape, holding the status line and the menu button
/// (the mic button joins it in M5). A tap anywhere else flips front/rear; a tap in the bar outside a button
/// does nothing, so a slightly-off tap never flips. After 10 s a black overlay hides it all; the first tap
/// then only wakes the screen. While an app on the laptop is viewing, a thin red border shows, dimmed or not.
struct ContentView: View {
    let model: AppModel
    /// The 14 Pro's display corners (about 55 pt); on phones with tighter corners the border just looks
    /// a little more rounded. (The exact radius is only available through private API.)
    static let screenCornerRadius: CGFloat = 55
    /// The bar's height above the safe area (portrait) / the column's width (landscape).
    static let barSize: CGFloat = 70
    /// Touch area of a bar button; the visible button inside it is `buttonSize`.
    static let slotSize: CGFloat = 60
    static let buttonSize: CGFloat = 46

    @Environment(\.verticalSizeClass) private var verticalSizeClass
    @State private var showMenu = false
    @State private var showSetupCard = false

    var body: some View {
        ZStack {
            Color.black.ignoresSafeArea()
            PreviewView(layer: model.camera.previewLayer)
                .ignoresSafeArea()
                .opacity(0.6)  // a dimmed preview: enough to aim the phone
            if verticalSizeClass == .compact { landscape } else { portrait }
            if let prompt = model.pairPrompt, verticalSizeClass == .compact {
                // Landscape: the column is too narrow and the Dynamic Island may sit on either short edge,
                // so the prompt is a centred card over the picture.
                ZStack {
                    Color.black.opacity(0.5).ignoresSafeArea()
                        .contentShape(Rectangle())
                        .onTapGesture { model.touched() }  // never flips, never answers
                    PairPromptView(prompt: prompt) { model.answerPrompt(prompt, accept: $0) }
                        .padding(22)
                        .frame(maxWidth: 420)
                        .background(RoundedRectangle(cornerRadius: 28, style: .continuous).fill(Color(white: 0.13)))
                }
                .transition(.opacity)
            }
            if showSetupCard {
                SetupCard { showSetupCard = false }
                    .transition(.opacity)
            }
            if model.dimmed { dimmedOverlay }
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
        .animation(.easeOut(duration: 0.15), value: showSetupCard)
        .animation(.easeOut(duration: 0.15), value: model.pairPrompt)
        .sheet(isPresented: $showMenu) { MenuSheet(model: model) }
        .onChange(of: model.pairPrompt) { _, prompt in
            // The prompt must be seen: close the card and the menu over it.
            if prompt != nil { showSetupCard = false; showMenu = false }
        }
        // No dimming while the menu or the card is open: the user is reading it.
        .onChange(of: showMenu || showSetupCard) { _, open in model.setOverlayOpen(open) }
        .persistentSystemOverlays(.hidden)
        .statusBarHidden()
    }

    // MARK: layouts

    private var portrait: some View {
        VStack(spacing: 0) {
            flipArea
            HStack(spacing: 0) {
                micSlot
                Group {
                    // The centre slot turns into the pairing prompt while a laptop waits for an answer;
                    // the bar grows to fit it.
                    if let prompt = model.pairPrompt {
                        PairPromptView(prompt: prompt) { model.answerPrompt(prompt, accept: $0) }
                            .padding(.vertical, 12)
                    } else {
                        statusLine
                    }
                }
                .frame(maxWidth: .infinity)
                menuButton
            }
            .padding(.horizontal, 10)
            .frame(minHeight: Self.barSize)
            .background(barBackground.ignoresSafeArea(edges: .bottom))
            .contentShape(Rectangle())
            .onTapGesture { model.touched() }  // never flips
        }
    }

    /// The column takes no text, so the status line sits at the bottom of the picture. It is a plain label
    /// (a tap on it flips, like the rest of the picture) except for the first-run hint, which is a button.
    private var landscape: some View {
        HStack(spacing: 0) {
            flipArea
                .overlay(alignment: .bottom) {
                    statusLine
                        .padding(.horizontal, 24)
                        .padding(.bottom, 14)
                }
            VStack(spacing: 0) {
                micSlot
                Spacer(minLength: 0)
                menuButton
            }
            .padding(.vertical, 12)
            .frame(width: Self.barSize)
            .frame(maxHeight: .infinity)
            .background(barBackground.ignoresSafeArea(edges: [.vertical, .trailing]))
            .contentShape(Rectangle())
            .onTapGesture { model.touched() }  // never flips
        }
    }

    // MARK: pieces

    /// Everything outside the bar: a tap flips the camera. It reaches under the safe areas next to it.
    private var flipArea: some View {
        Color.clear
            .contentShape(Rectangle())
            .ignoresSafeArea()
            .onTapGesture { model.tapped() }
            .accessibilityElement()
            .accessibilityLabel("Camera picture")
            .accessibilityHint("Switches between the front and back cameras")
            .accessibilityAddTraits(.isButton)
            .accessibilityAction { model.tapped() }
    }

    private var barBackground: some View { Color.black.opacity(0.45) }

    /// Kept free for the microphone button (M5), so the status line stays centred.
    private var micSlot: some View {
        Color.clear.frame(width: Self.slotSize, height: Self.slotSize)
    }

    private var menuButton: some View {
        Button {
            model.touched()
            showMenu = true
        } label: {
            Image(systemName: "ellipsis")
                .font(.system(size: 20, weight: .semibold))
                .foregroundStyle(.white)
                .frame(width: Self.buttonSize, height: Self.buttonSize)
                .background(Circle().fill(.white.opacity(0.18)))
                .frame(width: Self.slotSize, height: Self.slotSize)
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityLabel("Menu")
        .accessibilityHint("Help and About")
    }

    @ViewBuilder private var statusLine: some View {
        if let hint = model.setupHint {
            Button {
                model.touched()
                showSetupCard = true
            } label: {
                Text(Self.underliningAddress(hint))
                    .font(.subheadline.weight(.semibold))
                    .foregroundStyle(.white)
                    .multilineTextAlignment(.center)
                    .lineLimit(3)
                    .minimumScaleFactor(0.8)
                    .padding(.vertical, 6)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .shadow(color: .black, radius: 4)
            .accessibilityHint("Shows the address to open on your computer")
        } else {
            VStack(spacing: 3) {
                Text(model.status)
                    .font(.headline)
                    .foregroundStyle(.white)
                Text(model.detail.isEmpty ? "\(model.cameraName) camera · tap the picture to flip"
                                          : "\(model.cameraName) camera · \(model.detail)")
                    .font(.caption.monospacedDigit())
                    .foregroundStyle(.gray)
            }
            .lineLimit(1)
            .minimumScaleFactor(0.8)
            .shadow(color: .black, radius: 4)
        }
    }

    private var dimmedOverlay: some View {
        ZStack {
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
        .contentShape(Rectangle())
        .onTapGesture { model.touched() }  // the first tap only wakes
        .accessibilityAddTraits(.isButton)
        .accessibilityLabel(model.dimmedLine)
    }

    /// The hint with its web address underlined, so the line reads as something to tap.
    static func underliningAddress(_ text: String) -> AttributedString {
        var attributed = AttributedString(text)
        if let range = attributed.range(of: SetupCard.address) {
            attributed[range].underlineStyle = .single
        }
        return attributed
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

/// "Pair with <name>? Code 482 193", Cancel / Pair (V2-PLAN.md M4). The code is what makes the tap safe: the
/// phone cannot tell a laptop's request from one sent by another app on the phone, but only the real laptop
/// shows the same code (in a notification and in `iceperch status`).
struct PairPromptView: View {
    let prompt: StreamServer.PairPrompt
    let answer: (Bool) -> Void

    var body: some View {
        VStack(spacing: 8) {
            Text(prompt.replaces ? "Pair with “\(prompt.name)” again?" : "Pair with “\(prompt.name)”?")
                .font(.headline)
                .lineLimit(2)
                .multilineTextAlignment(.center)
            Text("Code \(PairingCrypto.spaced(prompt.code))")
                .font(.system(size: 30, weight: .bold, design: .rounded).monospacedDigit())
                .lineLimit(1)
                .minimumScaleFactor(0.7)
                .accessibilityLabel("Code \(prompt.code.map(String.init).joined(separator: " "))")
            Text(prompt.replaces
                 ? "It replaces the pairing you have now. Tap Pair only if the computer shows the same code."
                 : "Tap Pair only if the computer shows the same code.")
                .font(.caption)
                .foregroundStyle(.gray)
                .multilineTextAlignment(.center)
            HStack(spacing: 12) {
                Button("Cancel", role: .cancel) { answer(false) }
                    .buttonStyle(.bordered)
                    .tint(.white)
                Button("Pair") { answer(true) }
                    .buttonStyle(.borderedProminent)
            }
            .controlSize(.large)
            .padding(.top, 4)
        }
        .foregroundStyle(.white)
        .shadow(color: .black, radius: 4)
    }
}
