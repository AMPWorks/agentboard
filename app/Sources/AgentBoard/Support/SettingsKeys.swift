// SPDX-FileCopyrightText: 2026 AMP Works, LLC
// SPDX-License-Identifier: Apache-2.0

import Foundation

/// Every UserDefaults key the Settings window writes, in one list. Each
/// must be documented in the Settings help topic (a Swift test checks), and
/// every `@AppStorage`/`forKey:` in the sources must name one of these or
/// carry a `// not-a-setting: <reason>` comment (a Python test checks).
enum SettingsKeys {
    /// `Appearance` raw value: System (default), Dark or Light.
    static let appearance = "appearance"
    /// Post a notification when a session newly needs you (default off).
    static let notifyOnNeedsYou = "notifyOnNeedsYou"
    /// Post a notification when an attended session finishes its turn
    /// (default off).
    static let notifyOnTurnFinished = "notifyOnTurnFinished"
    /// The sound each `AttentionEvent` plays, as a `SoundChoice` string
    /// (`none`, `default`, `system:<name>`, `file:<path>`). Unset (or empty)
    /// means the event's `defaultChoice(notifyOn:)`.
    static let soundNeedsYou = "soundNeedsYou"
    static let soundTurnFinished = "soundTurnFinished"
    static let soundDenied = "soundDenied"
    static let soundReviewReady = "soundReviewReady"

    static let all: [String] = [
        SettingsKeys.appearance,
        SettingsKeys.notifyOnNeedsYou,
        SettingsKeys.notifyOnTurnFinished,
        SettingsKeys.soundNeedsYou,
        SettingsKeys.soundTurnFinished,
        SettingsKeys.soundDenied,
        SettingsKeys.soundReviewReady,
        MenuBarIconSettings.coloredKey,
        MenuBarIconSettings.flashKey,
        MenuBarIconSettings.flashStopKey,
        MenuBarIconSettings.remoteModeKey,
        AgentBoardCLI.pathDefaultsKey,
        AgentBoardCLI.useFixtureDefaultsKey,
        AgentBoardCLI.fixturePathDefaultsKey,
        CLIRunner.verboseLoggingKey,
        SettingsKeys.showPlanUsage,
        SettingsKeys.showClosedAndMergedPRs,
        PopoverUpdatesSettings.modeKey,
        PopoverUpdatesSettings.fontSizeKey,
        PopoverUpdatesSettings.compactLimitKey,
        PopoverSizing.heightKey,
        PopoverSizing.autoExpandKey,
        PopoverSizing.widthKey,
        PopoverSizing.autoWidthKey,
        SettingsKeys.showRemoteSessions,
        SettingsKeys.notifyRemoteSessions,
        SettingsKeys.groupPopoverByMachine,
        SettingsKeys.settingsLastTab,
    ]

    /// The Settings tab that was open last (a `SettingsTab` raw value), so
    /// Settings reopens on it. Missing or unknown means General.
    static let settingsLastTab = "settingsLastTab"

    /// Show the sessions of paired Macs (Settings → Machines; default on).
    /// Off also stops `peer-sync`.
    static let showRemoteSessions = "showRemoteSessions"
    /// Let sessions on paired Macs notify, play sounds and flash the menu
    /// bar icon (default on). Their rows still show either way.
    static let notifyRemoteSessions = "notifyRemoteSessions"
    /// Split each popover section into one group per machine, this Mac
    /// first, each under a sub-header (default on). Off keeps one
    /// time-ordered list with the Mac's name on remote rows.
    static let groupPopoverByMachine = "groupPopoverByMachine"

    /// Show the plan-usage lines (one per usage source) in the popover
    /// footer and the dashboard sidebar (default on).
    static let showPlanUsage = "showPlanUsage"
    /// Also give merged and closed PRs buttons on session rows (default
    /// off). Display only: the detail view lists every link either way.
    static let showClosedAndMergedPRs = "showClosedAndMergedPRs"
}
