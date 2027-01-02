// SPDX-FileCopyrightText: 2026 AMP Works, LLC
// SPDX-License-Identifier: Apache-2.0

import Foundation

/// What the About window says. The author, owner and licence are facts about
/// this project, not settings; `core/tests/test_about.py` keeps them in step
/// with NOTICE, the README and `agentboard --version`.
struct AboutInfo: Equatable, Sendable {
    static let authorLine = "Created by Adam Phelps"
    static let copyright = "Copyright 2026 AMP Works, LLC"
    static let licenseName = "Apache License, Version 2.0"
    static let licenseURL = URL(string: "https://www.apache.org/licenses/LICENSE-2.0")!
    static let repositoryURL = URL(string: "https://github.com/AMPWorks/agentboard")!
    static let issuesURL = URL(string: "https://github.com/AMPWorks/agentboard/issues")!
    /// The repository link's text: its URL without the scheme.
    static let repositoryName = "github.com/AMPWorks/agentboard"

    /// The Info.plist key `scripts/build-app.sh` writes the checkout's commit to.
    static let commitKey = "AgentBoardCommit"

    /// "Version 1.0.0 (abc1234)", "Version 1.0.0" when the build's commit is
    /// not known, or "Development build" for the bare binary, which has no
    /// Info.plist.
    let versionText: String

    /// The bundle's icon file, or nil for the bare binary, which has none.
    /// `NSApp.applicationIconImage` can't tell: it falls back to a generic icon.
    let iconFile: String?

    init(infoDictionary: [String: Any]?) {
        func value(_ key: String) -> String? {
            guard let text = infoDictionary?[key] as? String, !text.isEmpty else { return nil }
            return text
        }
        iconFile = value("CFBundleIconFile")
        guard let version = value("CFBundleShortVersionString") else {
            versionText = "Development build"
            return
        }
        versionText = "Version \(version)" + (value(Self.commitKey).map { " (\($0))" } ?? "")
    }
}
