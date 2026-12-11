import IceperchProtocol
import SwiftUI
import UIKit

enum Links {
    static let setup = URL(string: "https://iceperch.com/linux/")!
    static let support = URL(string: "https://iceperch.com/support/")!
    static let privacy = URL(string: "https://iceperch.com/privacy/")!
    static let source = URL(string: "https://github.com/Bg983HjPD992/iceperch")!
    static let license = URL(string: "https://github.com/Bg983HjPD992/iceperch/blob/main/LICENSE")!
}

/// The menu (⋯): a plain sheet with Help and About. It holds no switches that change behaviour (V2-PLAN.md
/// "The phone screen"): resolution, frame rate, dim delay and the like never go here. Paired laptops with
/// Forget (M4); Iceperch Pro joins it in M6.
struct MenuSheet: View {
    let model: AppModel
    @Environment(\.dismiss) private var dismiss
    @State private var forgetting: PairedLaptop?

    var body: some View {
        NavigationStack {
            List {
                Section {
                    if model.pairedLaptops.isEmpty {
                        Text("No computer yet. A computer asks to pair the first time you plug in.")
                            .foregroundStyle(.secondary)
                    }
                    ForEach(model.pairedLaptops, id: \.id) { laptop in
                        HStack {
                            Label(laptop.name, systemImage: "laptopcomputer")
                                .lineLimit(1)
                            Spacer()
                            Button("Forget", role: .destructive) { forgetting = laptop }
                                .buttonStyle(.borderless)
                        }
                    }
                } header: {
                    Text("Paired with")
                } footer: {
                    Text("Only paired computers get video from this phone. A forgotten computer has to pair again, with a code shown on both.")
                }
                .confirmationDialog("Forget “\(forgetting?.name ?? "")”?", isPresented: Binding(
                    get: { forgetting != nil }, set: { if !$0 { forgetting = nil } }
                ), titleVisibility: .visible) {
                    Button("Forget", role: .destructive) {
                        if let laptop = forgetting { model.forget(laptop) }
                        forgetting = nil
                    }
                } message: {
                    Text("It stops getting video from this phone until you pair it again.")
                }

                Section {
                    Link(destination: Links.setup) {
                        Label("Set up your computer", systemImage: "laptopcomputer")
                    }
                    Link(destination: Links.support) {
                        Label("Something not working?", systemImage: "questionmark.circle")
                    }
                } header: {
                    Text("Help")
                } footer: {
                    Text("On the computer, `iceperch doctor` checks each step and says what to fix. Problems and beta results go to GitHub issues (linked from the help page).")
                }

                Section("About") {
                    LabeledContent("Version", value: Self.version)
                    Text("Logo drawn by the developer's kid")
                    Link(destination: Links.privacy) {
                        Label("Privacy policy", systemImage: "hand.raised")
                    }
                    Link(destination: Links.license) {
                        Label("Open source: MIT licence", systemImage: "doc.text")
                    }
                    Link(destination: Links.source) {
                        Label("Source code on GitHub", systemImage: "chevron.left.forwardslash.chevron.right")
                    }
                }
            }
            .navigationTitle("Iceperch")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("Done") { dismiss() }
                }
            }
        }
        .preferredColorScheme(.dark)
    }

    /// e.g. "0.1.0 (2)": marketing version and build.
    static var version: String {
        let info = Bundle.main.infoDictionary ?? [:]
        let short = info["CFBundleShortVersionString"] as? String ?? "?"
        let build = info["CFBundleVersion"] as? String ?? "?"
        return "\(short) (\(build))"
    }
}

/// The first-run card: the setup page is needed on the computer, not the phone, so it shows the address
/// large enough to read off and type, plus ways to get it there. A tap outside closes it. No AirDrop (it
/// doesn't reach Linux) and no QR code (the laptop can't scan it).
struct SetupCard: View {
    static let address = "iceperch.com/linux"
    let close: () -> Void
    @Environment(\.openURL) private var openURL
    @State private var copied = false

    var body: some View {
        ZStack {
            Color.black.opacity(0.65)
                .ignoresSafeArea()
                .contentShape(Rectangle())
                .onTapGesture(perform: close)
                .accessibilityAddTraits(.isButton)
                .accessibilityLabel("Close")
            VStack(spacing: 16) {
                Text("On your computer, open")
                    .font(.subheadline)
                    .foregroundStyle(.secondary)
                Text(Self.address)
                    .font(.system(size: 34, weight: .bold, design: .rounded))
                    .lineLimit(1)
                    .minimumScaleFactor(0.6)
                    .textSelection(.enabled)
                VStack(spacing: 10) {
                    ShareLink(item: Links.setup,
                              subject: Text("Set up Iceperch"),
                              message: Text("Open this on the computer to set up Iceperch:")) {
                        Label("Share…", systemImage: "square.and.arrow.up")
                            .frame(maxWidth: .infinity)
                    }
                    Button {
                        UIPasteboard.general.url = Links.setup
                        copied = true
                    } label: {
                        Label(copied ? "Copied" : "Copy link", systemImage: copied ? "checkmark" : "doc.on.doc")
                            .frame(maxWidth: .infinity)
                    }
                    Button {
                        openURL(Links.setup)
                    } label: {
                        Label("Open on this phone", systemImage: "safari")
                            .frame(maxWidth: .infinity)
                    }
                }
                .buttonStyle(.bordered)
                .controlSize(.large)
                .tint(.white)
            }
            .foregroundStyle(.white)
            .padding(24)
            .frame(maxWidth: 360)
            .background(RoundedRectangle(cornerRadius: 28, style: .continuous).fill(Color(white: 0.13)))
            .padding(24)
        }
        .preferredColorScheme(.dark)
    }
}
