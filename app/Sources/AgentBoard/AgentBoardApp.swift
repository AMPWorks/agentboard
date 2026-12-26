// SPDX-FileCopyrightText: 2026 AMP Works, LLC
// SPDX-License-Identifier: Apache-2.0

import SwiftUI

@main
struct AgentBoardApp: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) private var appDelegate
    // @State, not a StateObject: it keeps one instance alive without
    // observing it. Observing here would re-evaluate `body`, and so rebuild
    // every window's content, on each store publish and flash phase; the
    // views that need to follow these objects observe them themselves.
    @State private var store = SnapshotStore()
    @State private var attention = AttentionController()

    var body: some Scene {
        MenuBarExtra {
            ShownWindowContent { MenuBarView(store: store, attention: attention) }
        } label: {
            MenuBarLabel(store: store, attention: attention)
        }
        .menuBarExtraStyle(.window)

        Window("AgentBoard Dashboard", id: DashboardWindowController.windowID) {
            ShownWindowContent {
                DashboardView(store: store)
                    .onAppear { store.setVisible(true, .dashboard) }
                    .onDisappear { store.setVisible(false, .dashboard) }
            }
        }
        .windowResizability(.contentSize)
        .defaultSize(width: 900, height: 560)

        Window("AgentBoard Help", id: HelpWindowController.windowID) {
            HelpView(navigator: .shared)
        }
        .defaultSize(width: 880, height: 620)

        Window("About AgentBoard", id: AboutWindowController.windowID) {
            AboutView(info: AboutInfo(infoDictionary: Bundle.main.infoDictionary))
        }
        .windowResizability(.contentSize)

        Settings {
            ShownWindowContent { SettingsView(store: store) }
        }
    }
}

/// Owns process-level setup that SwiftUI's App has no hook for: the
/// notification delegate, the global hotkey and the appearance applied
/// before any window is shown.
final class AppDelegate: NSObject, NSApplicationDelegate {
    /// The notification delegate must be in place before launch finishes,
    /// so a notification click that launches the app reaches it.
    @MainActor
    func applicationWillFinishLaunching(_ notification: Notification) {
        NotificationManager.shared.configure()
    }

    @MainActor
    func applicationDidFinishLaunching(_ notification: Notification) {
        // Without this, macOS treats a backgrounded LSUIElement app as idle
        // and can automatically terminate it even though its menu bar item
        // is still present. Disabled for the app's entire lifetime (never
        // re-enabled) since AgentBoard should keep polling/watching while
        // backgrounded.
        ProcessInfo.processInfo.disableAutomaticTermination("AgentBoard menu bar")

        let stored = UserDefaults.standard.string(forKey: SettingsKeys.appearance) ?? Appearance.system.rawValue
        (Appearance(rawValue: stored) ?? .system).apply()

        HotKeyManager.shared.onHotKey = { DashboardWindowController.toggle() }
        if LaunchOptions.current.registersHotKey { HotKeyManager.shared.register() }
    }

    @MainActor
    func applicationWillTerminate(_ notification: Notification) {
        HotKeyManager.shared.unregister()
    }
}
