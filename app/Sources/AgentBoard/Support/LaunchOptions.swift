// SPDX-FileCopyrightText: 2026 AMP Works, LLC
// SPDX-License-Identifier: Apache-2.0

import Foundation

/// Development switches read once from the environment at launch, for
/// `scripts/measure-window-leak.sh`: nothing else opens a window without a
/// click, and a second copy must not claim the running app's hotkey.
struct LaunchOptions: Equatable, Sendable {
    enum Window: Equatable, Sendable {
        /// Settings on a tab, or on the tab that was open last.
        case settings(SettingsTab?)
        case dashboard
    }

    static let openAtLaunchVariable = "AGENTBOARD_OPEN_AT_LAUNCH"
    static let noHotKeyVariable = "AGENTBOARD_NO_HOTKEY"

    static let current = LaunchOptions(environment: ProcessInfo.processInfo.environment)

    /// The window to open once the menu bar label is up; nil for none.
    var openAtLaunch: Window?
    var registersHotKey: Bool

    init(environment: [String: String]) {
        openAtLaunch = environment[Self.openAtLaunchVariable].flatMap(Self.window)
        registersHotKey = environment[Self.noHotKeyVariable] != "1"
    }

    /// `settings`, `settings:<SettingsTab rawValue>` or `dashboard`;
    /// anything else is nil.
    static func window(_ value: String) -> Window? {
        switch value {
        case "dashboard": return .dashboard
        case "settings": return .settings(nil)
        default:
            let prefix = "settings:"
            guard value.hasPrefix(prefix),
                  let tab = SettingsTab(rawValue: String(value.dropFirst(prefix.count))) else { return nil }
            return .settings(tab)
        }
    }
}
