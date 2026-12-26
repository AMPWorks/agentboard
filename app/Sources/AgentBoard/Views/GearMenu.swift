// SPDX-FileCopyrightText: 2026 AMP Works, LLC
// SPDX-License-Identifier: Apache-2.0

import AppKit
import SwiftUI

/// The gear (settings) menu shared by the popover footer and the dashboard
/// toolbar: Settings…, AgentBoard Help, About, Open Log and Quit. The accessory app
/// has no menu bar of its own, so this is where those live.
struct GearMenu: View {
    @ObservedObject var store: SnapshotStore
    /// True in the popover: Settings…, AgentBoard Help and About close it,
    /// like a row click does. False in the dashboard, which stays open behind them.
    let closesHostWindow: Bool
    @Environment(\.openSettings) private var openSettings

    var body: some View {
        Menu {
            Button("Settings…") { showSettings() }
                .help("Open AgentBoard's settings, on the tab you last used: General, Menu bar, Notifications, Machines and Advanced, with a search field")
            Button("AgentBoard Help") { showHelp() }
                .help("Open the guide to sessions, states, updates, search, settings and the CLI")
            Button("About AgentBoard") { showAbout() }
                .help("Show AgentBoard's version, author, copyright and licence, with links to the project on GitHub")
            Button("Open Log") { store.revealLog() }
                .disabled(!store.logFileExists)
                .help("Reveal agentboard.log, the diagnostic log, in Finder")
            Divider()
            Button("Quit AgentBoard") { NSApplication.shared.terminate(nil) }
                .help("Quit the menu bar app; hooks keep recording sessions while it is closed")
        } label: {
            Image(systemName: "gearshape")
                .accessibilityLabel("Settings and help")
        }
        .menuStyle(.borderlessButton)
        .menuIndicator(.hidden)
        .fixedSize()
        .help("Settings, help, about AgentBoard, the diagnostic log and Quit")
    }

    /// From the popover, close it first so Settings is the window left in
    /// front.
    private func showSettings() {
        let host = closesHostWindow ? NSApp.keyWindow : nil
        host?.close()
        SettingsWindowController.show(using: openSettings)
    }

    private func showHelp() {
        let host = closesHostWindow ? NSApp.keyWindow : nil
        HelpWindowController.show(topic: .gettingStarted)
        host?.close()
    }

    private func showAbout() {
        let host = closesHostWindow ? NSApp.keyWindow : nil
        AboutWindowController.show()
        host?.close()
    }
}
