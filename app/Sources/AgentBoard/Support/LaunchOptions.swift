// SPDX-FileCopyrightText: 2026 AMP Works, LLC
// SPDX-License-Identifier: Apache-2.0

import Foundation

/// Development switches read once from the environment at launch, for
/// `scripts/measure-window-leak.sh` and `scripts/capture-dashboard.sh`: nothing else opens a window without a
/// click, and a second copy must not claim the running app's hotkey.
struct LaunchOptions: Equatable, Sendable {
    enum Window: Equatable, Sendable {
        /// Settings on a tab, or on the tab that was open last.
        case settings(SettingsTab?)
        /// The dashboard, with a session (by its snapshot key) selected or not.
        case dashboard(String?)
        case about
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

    /// `settings`, `settings:<SettingsTab rawValue>`, `dashboard`,
    /// `dashboard:<session key>` or `about`; anything else is nil. Only the first colon
    /// separates: session keys contain colons themselves.
    static func window(_ value: String) -> Window? {
        let parts = value.split(separator: ":", maxSplits: 1, omittingEmptySubsequences: false)
        let argument = parts.count == 2 ? String(parts[1]) : nil
        switch parts[0] {
        case "dashboard":
            return argument == "" ? nil : .dashboard(argument)
        case "settings":
            guard let argument else { return .settings(nil) }
            return SettingsTab(rawValue: argument).map { .settings($0) }
        case "about":
            return argument == nil ? .about : nil
        default:
            return nil
        }
    }
}
