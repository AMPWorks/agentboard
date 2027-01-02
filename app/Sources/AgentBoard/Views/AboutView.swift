// SPDX-FileCopyrightText: 2026 AMP Works, LLC
// SPDX-License-Identifier: Apache-2.0

import SwiftUI

/// The About window: which build this is, who made it, its licence, and where
/// the project lives. Static: it must not observe the store.
struct AboutView: View {
    let info: AboutInfo
    @Environment(\.openURL) private var openURL
    @FocusState private var issueFocused: Bool

    var body: some View {
        VStack(spacing: 14) {
            icon.accessibilityHidden(true)
            VStack(spacing: 4) {
                Text("AgentBoard")
                    .font(.title.weight(.semibold))
                Text(info.versionText)
                    .foregroundStyle(.secondary)
            }
            VStack(spacing: 4) {
                Text(AboutInfo.authorLine)
                Text(AboutInfo.copyright)
                SwiftUI.Link(AboutInfo.licenseName, destination: AboutInfo.licenseURL)
                    .help("Read the licence at apache.org")
            }
            SwiftUI.Link(AboutInfo.repositoryName, destination: AboutInfo.repositoryURL)
                .help("Open AgentBoard's source code on GitHub")
            Button("Report an Issue") { openURL(AboutInfo.issuesURL) }
                .help("Open AgentBoard's issues on GitHub, to report a problem or see whether it is known")
                .focused($issueFocused)
        }
        // Else the window opens with a focus ring around the licence link.
        .onAppear { issueFocused = true }
        .textSelection(.enabled)
        .multilineTextAlignment(.center)
        .padding(.horizontal, 40)
        .padding(.vertical, 24)
        .frame(minWidth: 320)
        .fixedSize()
    }

    /// The app icon, or the menu bar glyph when there is none to load.
    @ViewBuilder private var icon: some View {
        if let image = info.iconFile.flatMap({ Bundle.main.image(forResource: $0) }) {
            Image(nsImage: image)
                .resizable()
                .frame(width: 96, height: 96)
        } else {
            Image(systemName: MenuBarIconRenderer.symbolName)
                .font(.system(size: 44))
                .foregroundStyle(.secondary)
        }
    }
}
