// SPDX-FileCopyrightText: 2026 AMP Works, LLC
// SPDX-License-Identifier: Apache-2.0

import Testing
@testable import AgentBoard

@Suite("LaunchOptions")
struct LaunchOptionsTests {
    private func window(_ value: String) -> LaunchOptions.Window? {
        LaunchOptions(environment: ["AGENTBOARD_OPEN_AT_LAUNCH": value]).openAtLaunch
    }

    @Test func anEmptyEnvironmentOpensNothingAndKeepsTheHotKey() {
        let options = LaunchOptions(environment: [:])
        #expect(options.openAtLaunch == nil)
        #expect(options.registersHotKey)
    }

    @Test func theWindowsByName() {
        #expect(window("settings") == .settings(nil))
        #expect(window("dashboard") == .dashboard(nil))
        #expect(window("about") == .about)
    }

    @Test(arguments: SettingsTab.allCases)
    func settingsOnATab(_ tab: SettingsTab) {
        #expect(window("settings:\(tab.rawValue)") == .settings(tab))
    }

    /// Everything after the first colon is the key.
    @Test(arguments: ["x", "claude:sess-review-2", "codex:sess-1@5f1c2a7e-3b4d-4c8e-9a61-2d7b8e0c4f19"])
    func theDashboardOnASession(_ key: String) {
        #expect(window("dashboard:\(key)") == .dashboard(key))
    }

    @Test(arguments: ["", "settings:", "settings:nope", "settings:Machines", "Settings", "dashboard:",
                      "dashboards", "help", "about:", "about:x"])
    func anythingElseOpensNothing(_ value: String) {
        #expect(window(value) == nil)
    }

    @Test func onlyOneTurnsTheHotKeyOff() {
        #expect(!LaunchOptions(environment: ["AGENTBOARD_NO_HOTKEY": "1"]).registersHotKey)
        #expect(LaunchOptions(environment: ["AGENTBOARD_NO_HOTKEY": "0"]).registersHotKey)
        #expect(LaunchOptions(environment: ["AGENTBOARD_NO_HOTKEY": ""]).registersHotKey)
    }
}
