// SPDX-FileCopyrightText: 2026 AMP Works, LLC
// SPDX-License-Identifier: Apache-2.0

import Foundation
import Testing
@testable import AgentBoard

@Suite("AboutInfo")
struct AboutInfoTests {
    private func text(_ info: [String: Any]?) -> String {
        AboutInfo(infoDictionary: info).versionText
    }

    @Test func versionAndCommit() {
        #expect(text(["CFBundleShortVersionString": "1.0.0", "AgentBoardCommit": "abc1234"])
                == "Version 1.0.0 (abc1234)")
        #expect(text(["CFBundleShortVersionString": "1.0.0", "AgentBoardCommit": "abc1234-dirty"])
                == "Version 1.0.0 (abc1234-dirty)")
    }

    @Test func withoutACommitOnlyTheVersion() {
        #expect(text(["CFBundleShortVersionString": "1.0.0"]) == "Version 1.0.0")
        #expect(text(["CFBundleShortVersionString": "1.0.0", "AgentBoardCommit": ""]) == "Version 1.0.0")
    }

    @Test func theBareBinaryIsADevelopmentBuild() {
        #expect(text(nil) == "Development build")
        #expect(text([:]) == "Development build")
        #expect(text(["CFBundleShortVersionString": "", "AgentBoardCommit": "abc1234"]) == "Development build")
    }

    @Test func theIconFile() {
        #expect(AboutInfo(infoDictionary: ["CFBundleIconFile": "AppIcon"]).iconFile == "AppIcon")
        #expect(AboutInfo(infoDictionary: ["CFBundleIconFile": ""]).iconFile == nil)
        #expect(AboutInfo(infoDictionary: ["CFBundleShortVersionString": "1.0.0"]).iconFile == nil)
        #expect(AboutInfo(infoDictionary: nil).iconFile == nil)
    }

    @Test func theLinks() {
        #expect(AboutInfo.repositoryURL.absoluteString == "https://\(AboutInfo.repositoryName)")
        #expect(AboutInfo.issuesURL == AboutInfo.repositoryURL.appendingPathComponent("issues"))
        #expect(AboutInfo.licenseURL.absoluteString == "https://www.apache.org/licenses/LICENSE-2.0")
    }
}
