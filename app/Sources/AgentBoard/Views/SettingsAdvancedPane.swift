// SPDX-FileCopyrightText: 2026 AMP Works, LLC
// SPDX-License-Identifier: Apache-2.0

import SwiftUI

/// Settings → Advanced: CLI & Data, and Diagnostics.
struct SettingsAdvancedPane: View {
    /// Not observed (see `SettingsView.store`).
    let store: SnapshotStore
    /// The Diagnostics rows, as of when the pane appeared or a window
    /// of the app last became key.
    @State private var logExists = false
    @State private var hookErrors: HookErrorsInfo?
    @AppStorage(AgentBoardCLI.pathDefaultsKey) private var cliPath: String = ""
    @AppStorage(AgentBoardCLI.useFixtureDefaultsKey) private var useFixture: Bool = false
    @AppStorage(AgentBoardCLI.fixturePathDefaultsKey) private var fixturePath: String = ""
    @AppStorage(CLIRunner.verboseLoggingKey) private var verboseLogging: Bool = false

    var body: some View {
        SettingsPane(tab: .advanced) {
            Section {
                TextField(SettingsCatalog.cliPath.label, text: $cliPath)
                    .help(SettingsCatalog.cliPath.help)
                    .settingsAnchor(SettingsCatalog.cliPath)
                Text("AgentBoard looks for the CLI in its own bundle, then $PATH, then this override.")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                Toggle(SettingsCatalog.useFixture.label, isOn: $useFixture)
                    .help(SettingsCatalog.useFixture.help)
                    .settingsAnchor(SettingsCatalog.useFixture, standingIn: !useFixture)
                if useFixture {
                    TextField(SettingsCatalog.fixturePath.label, text: $fixturePath)
                        .help(SettingsCatalog.fixturePath.help)
                        .settingsAnchor(SettingsCatalog.fixturePath)
                }
            } header: {
                SettingsSectionHeader("CLI & Data")
            }

            Section {
                Toggle(SettingsCatalog.verboseLogging.label, isOn: $verboseLogging)
                    .help(SettingsCatalog.verboseLogging.help)
                    .settingsAnchor(SettingsCatalog.verboseLogging)
                Text("Also logs every background snapshot and the CLI's debug detail (hook events, each focus step). Read it back with `agentboard logs`.")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                Button(SettingsCatalog.openLog.label) { store.revealLog() }
                    .disabled(!logExists)
                    .help(SettingsCatalog.openLog.help)
                    .settingsAnchor(SettingsCatalog.openLog, standingIn: hookErrors == nil)
                // Only when the hook has logged a failure.
                if let info = hookErrors {
                    HStack {
                        Text("hook-errors.log: \(Self.byteCount(info.size)), last written \(Self.relative(info.modified))")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                        Spacer()
                        Button(SettingsCatalog.revealHookErrorsLog.label) { store.revealHookErrorsLog() }
                            .help(SettingsCatalog.revealHookErrorsLog.help)
                    }
                    .settingsAnchor(SettingsCatalog.revealHookErrorsLog)
                }
            } header: {
                SettingsSectionHeader("Diagnostics", topic: .diagnostics)
            }
        }
        // Emits on appear and when the directory resolves, before the
        // property is set, so read the files from the emitted value. Each
        // render subscribes again: assign only a change, or it would loop.
        .onReceive(store.$dataDirectory.removeDuplicates()) { readFiles(in: $0) }
        // A log written while the pane shows appears on coming back to it.
        .onReceive(NotificationCenter.default.publisher(for: NSWindow.didBecomeKeyNotification)) { _ in
            readFiles(in: store.dataDirectory)
        }
    }

    private func readFiles(in directory: String?) {
        let exists = SnapshotStore.logFileExists(in: directory)
        if exists != logExists { logExists = exists }
        let errors = SnapshotStore.hookErrorsInfo(in: directory)
        if errors != hookErrors { hookErrors = errors }
    }

    private static func byteCount(_ bytes: Int64) -> String {
        ByteCountFormatter.string(fromByteCount: bytes, countStyle: .file)
    }

    private static func relative(_ date: Date) -> String {
        let formatter = RelativeDateTimeFormatter()
        formatter.unitsStyle = .abbreviated
        return formatter.localizedString(for: date, relativeTo: Date())
    }
}
