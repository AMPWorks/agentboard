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
        #expect(window("dashboard") == .dashboard)
    }

    @Test(arguments: SettingsTab.allCases)
    func settingsOnATab(_ tab: SettingsTab) {
        #expect(window("settings:\(tab.rawValue)") == .settings(tab))
    }

    @Test(arguments: ["", "settings:", "settings:nope", "settings:Machines", "Settings", "dashboard:x", "help"])
    func anythingElseOpensNothing(_ value: String) {
        #expect(window(value) == nil)
    }

    @Test func onlyOneTurnsTheHotKeyOff() {
        #expect(!LaunchOptions(environment: ["AGENTBOARD_NO_HOTKEY": "1"]).registersHotKey)
        #expect(LaunchOptions(environment: ["AGENTBOARD_NO_HOTKEY": "0"]).registersHotKey)
        #expect(LaunchOptions(environment: ["AGENTBOARD_NO_HOTKEY": ""]).registersHotKey)
    }
}
