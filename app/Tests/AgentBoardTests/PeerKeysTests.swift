// SPDX-FileCopyrightText: 2026 AMP Works, LLC
// SPDX-License-Identifier: Apache-2.0

import Foundation
import Testing
@testable import AgentBoard

private let miniId = "11111111-2222-4333-8444-555555555555"

private func window(_ session: String = "abcdef1234567", pid: Int = 10, verb: String = "attach",
                    tool: String = "claude") -> OldWindow {
    OldWindow(verb: verb, tool: tool, sessionId: session, pid: pid, started: "2026-12-16T01:0\(pid % 10):00Z")
}

private func mini(auth: String? = nil, keys: PeerKeys? = nil, windows: [OldWindow] = []) -> Peer {
    Peer(id: miniId, name: "Mini", host: "mini.local", oldWindows: windows, auth: auth, keys: keys)
}

private func snapshot(_ windows: [OldWindow], sessions: [[String: Any]] = []) -> Snapshot {
    var snapshot = Fixtures.snapshot(sessions)
    snapshot.peers = [mini(windows: windows)]
    return snapshot
}

@Suite("Post-quantum key text")
struct PeerKeysTests {
    private let capable = OwnKeys(capable: true, key: true, hostKey: "ok")
    private let active = PeerKeyHalf(state: "active", source: "sync", at: "2026-12-16T12:00:00Z")

    private func text(_ auth: String?, _ keys: PeerKeys?, own: OwnKeys? = nil) -> String? {
        PeerKeysDisplay.rowText(mini(auth: auth, keys: keys), own: own ?? capable)
    }

    @Test func theNewFieldsDecodeAndMayBeMissing() throws {
        let new = """
        {"machine": {"id": "\(miniId)", "name": "Laptop"}, "code": "c", "fingerprint": "f", "share": "full",
         "pq": {"capable": true, "key": true, "host_key": "missing", "key_fingerprint": "SHA256:a",
                "host_key_fingerprint": null},
         "peers": [{"id": "\(miniId)", "name": "Mini", "host": "mini.local", "auth": "mixed", "pair_again": true,
                    "pq": {"key": {"state": "pending", "source": "sync", "at": null, "fingerprint": "SHA256:k"},
                           "host_key": {"state": "pending", "trial_error": "host_key"},
                           "offered": {"key": true, "host_key": false}, "conflict": ["key"], "refused": []},
                    "old_windows": [{"verb": "attach", "tool": "claude", "session_id": "s", "pid": 4,
                                     "started": "t"}, {"verb": 3}, "x"]}]}
        """
        let info = try JSONDecoder().decode(PeersInfo.self, from: Data(new.utf8))
        #expect(info.keys == OwnKeys(capable: true, key: true, hostKey: "missing", keyFingerprint: "SHA256:a"))
        let peer = try #require(info.peers.first)
        #expect(peer.auth == "mixed")
        #expect(peer.pairAgain == true)
        #expect(peer.keys?.key.fingerprint == "SHA256:k")
        #expect(peer.keys?.hostKey.trialError == "host_key")
        #expect(peer.keys?.conflict == ["key"])
        #expect(peer.oldWindows == [OldWindow(verb: "attach", tool: "claude", sessionId: "s", pid: 4, started: "t")])

        let old = """
        {"machine": {"id": "\(miniId)", "name": "Laptop"}, "code": "c", "fingerprint": "f", "share": "full",
         "peers": [{"id": "\(miniId)", "name": "Mini", "host": "mini.local", "old_windows": "x", "pq": 4}]}
        """
        let before = try JSONDecoder().decode(PeersInfo.self, from: Data(old.utf8))
        #expect(before.keys == nil)
        let plain = try #require(before.peers.first)
        #expect(plain.oldWindows.isEmpty && plain.keys == nil && plain.auth == nil)
        #expect(PeerKeysDisplay.rowText(plain, own: nil) == nil)
        #expect(PeerKeysDisplay.ownText(nil) == nil)
    }

    @Test func switchedAndPairedNameTheLaterDate() {
        let later = PeerKeyHalf(state: "active", source: "sync", at: "2026-12-18T12:00:00Z")
        let date = PeerKeysDisplay.dateText(ISO8601DateParsing.date(from: "2026-12-18T12:00:00Z")!)
        #expect(text("pq", PeerKeys(key: active, hostKey: later))
                == "Post-quantum keys. Switched automatically on \(date).")
        let code = PeerKeyHalf(state: "active", source: "code", at: "2026-12-18T12:00:00Z")
        #expect(text("pq", PeerKeys(key: code, hostKey: code)) == "Post-quantum keys. Paired with a code on \(date).")
    }

    @Test func aPendingSwitchSaysWhatItWaitsFor() {
        let pending = PeerKeyHalf(state: "pending", source: "sync")
        #expect(text("mixed", PeerKeys(key: pending, hostKey: pending))
                == "Switching to post-quantum keys: waiting for Mini to connect with its new key.")
        #expect(text("mixed", PeerKeys(key: active, hostKey: pending))
                == "Switching to post-quantum keys: checking Mini's new host key.")
        let failed = PeerKeyHalf(state: "pending", trialError: "host_key")
        #expect(text("mixed", PeerKeys(key: active, hostKey: failed))
                == "Switching to post-quantum keys: checking Mini's new host key. "
                + "The last try failed: its ssh offered another host key.")
    }

    @Test func conflictAndRefusedSayHowToGoOn() {
        #expect(text("ed25519", PeerKeys(conflict: ["key"]))
                == "Mini sent a different post-quantum key than the one stored here. If you replaced its keys, "
                + "copy its pairing code there and add it here again.")
        #expect(text("ed25519", PeerKeys(refused: ["key"]))?
            .hasPrefix("Mini sent a post-quantum key that is already in use by another Mac or in this Mac's authorized_keys file, so it was not stored.") == true)
    }

    @Test func keysThisMacCannotUse() {
        let unusable = PeerKeyHalf(state: "unusable", source: "code")
        let incapable = OwnKeys(capable: false)
        let update = "Mini has post-quantum keys, but this Mac's OpenSSH can't use them yet; update macOS here."
        #expect(text("ed25519", PeerKeys(key: unusable, hostKey: unusable), own: incapable) == update)
        #expect(text("ed25519", PeerKeys(offered: ["key": true]), own: incapable) == update)
        #expect(text("mixed", PeerKeys(key: unusable, hostKey: active))
                == "Mini has post-quantum keys, but this Mac's ssh server settings don't accept them "
                + "(PubkeyAcceptedAlgorithms).")
    }

    @Test func cleanupHalfSwitchedAndPlain() {
        #expect(text("mixed", PeerKeys(key: PeerKeyHalf(state: "cleanup"), hostKey: active))
                == "Mini's new key works, but its old Ed25519 key is still accepted here.")
        #expect(text("mixed", PeerKeys(key: active))?.contains("its host key is still Ed25519") == true)
        #expect(text("mixed", PeerKeys(hostKey: active))?.contains("still logs in here with an Ed25519 key") == true)
        #expect(text("ed25519", PeerKeys()) == "Ed25519 keys (not post-quantum)")
        let unknown = PeerKeyHalf(state: "unknown", source: "sync")
        #expect(text("ed25519", PeerKeys(key: unknown), own: OwnKeys(capable: nil))
                == "Ed25519 keys (not post-quantum)")
    }

    @Test func thisMacsOwnLine() {
        #expect(PeerKeysDisplay.ownText(capable) == nil)
        #expect(PeerKeysDisplay.ownText(OwnKeys(capable: false))
                == "This Mac's OpenSSH can't use post-quantum keys yet; update macOS.")
        let texts = ["missing", "experimental", "invalid", "not_served", "unknown"].map {
            PeerKeysDisplay.ownText(OwnKeys(capable: true, key: true, hostKey: $0))
        }
        #expect(!texts.contains(nil))
        #expect(Set(texts).count == texts.count)
        #expect(PeerKeysDisplay.fingerprints(key: "SHA256:a", hostKey: nil) == ["Post-quantum login key SHA256:a"])
    }

    @Test func theOldWindowsRow() {
        #expect(PeerKeysDisplay.oldWindowsText(mini(), sessions: []) == nil)
        #expect(PeerKeysDisplay.oldWindowsText(mini(windows: [window()]), sessions: [])
                == "1 window open on Mini still uses the old key: claude abcdef12. "
                + "Close it, or close and open it again from the board.")
        let two = [window(), window("99999999x", pid: 11, verb: "resume", tool: "codex")]
        #expect(PeerKeysDisplay.oldWindowsText(mini(windows: two), sessions: [])
                == "2 windows open on Mini still use the old key: claude abcdef12, codex 99999999. "
                + "Close them, or close and open them again from the board. "
                + "Closing a resumed session ends what is running in it, so let it finish first.")
    }
}

@Suite("Old windows notification")
@MainActor
struct OldWindowsNotificationTests {
    /// What the manager asked macOS to do, with the answers to give.
    private final class Center {
        var granted: Bool? = true
        var accepts = true
        var calls: [String] = []
        var posted: [SessionNotificationPlan.Planned] = []
    }

    private func manager(_ center: Center, _ defaults: UserDefaults) -> NotificationManager {
        NotificationManager(defaults: defaults, poster: .init(
            authorize: { center.calls.append("authorize"); return center.granted },
            add: { center.calls.append("add"); center.posted.append($0); return center.accepts },
            remove: { center.calls.append("remove \($0.joined(separator: ","))") }))
    }

    @Test func thePlanNamesEachMacOnce() {
        let remote = Fixtures.remote("abcdef1234567", "running", extra: ["title": "Fix the parser"])
        let shot = snapshot([window(), window("99999999x", pid: 11, verb: "resume")], sessions: [remote])
        let step = OldWindowsPlan.step(shot, announced: [])
        #expect(step.posts.count == 1)
        let planned = step.posts[0].planned
        #expect(planned.identifier == "old_windows:\(miniId)")
        #expect(planned.title == "Mini switched to new SSH keys")
        #expect(planned.body == "2 open windows still use the old key: Fix the parser, claude 99999999. "
                + "Close them, or close and open them again. "
                + "Closing a resumed session ends what is running in it, so let it finish first.")
        #expect(planned.userInfo == ["kind": "old_windows"])
        #expect(OldWindowsPlan.step(shot, announced: step.posts[0].ids).posts.isEmpty)
        #expect(OldWindowsPlan.step(shot, announced: [], posting: step.posts[0].ids).posts.isEmpty)
    }

    @Test func itAsksThenPostsOnceAlsoAfterARelaunch() async {
        let center = Center(), defaults = TestDefaults().defaults
        let first = manager(center, defaults)
        let posting = first.noteOldWindows(in: snapshot([window()]))
        #expect(first.noteOldWindows(in: snapshot([window()])) == nil) // still on its way
        await posting?.value
        #expect(center.calls == ["authorize", "add"])
        #expect(first.noteOldWindows(in: snapshot([window()])) == nil)
        let relaunched = manager(center, defaults)
        #expect(relaunched.noteOldWindows(in: snapshot([window()])) == nil)
        await relaunched.noteOldWindows(in: snapshot([window(), window("later", pid: 12)]))?.value
        #expect(center.posted.count == 2)
    }

    @Test func aFailedPostIsTriedAgainAndADeniedOneIsNot() async {
        let center = Center(), defaults = TestDefaults().defaults
        let manager = manager(center, defaults)
        center.accepts = false
        await manager.noteOldWindows(in: snapshot([window()]))?.value
        center.granted = nil // no app bundle: nothing was decided
        await manager.noteOldWindows(in: snapshot([window()]))?.value
        center.granted = false
        await manager.noteOldWindows(in: snapshot([window()]))?.value
        #expect(center.calls == ["authorize", "add", "authorize", "authorize"])
        #expect(manager.noteOldWindows(in: snapshot([window()])) == nil)
    }

    @Test func anEmptiedListTakesTheNotificationBack() async {
        let center = Center(), defaults = TestDefaults().defaults
        let manager = manager(center, defaults)
        await manager.noteOldWindows(in: snapshot([window(), window("b", pid: 11)]))?.value
        center.calls = []
        manager.noteOldWindows(in: snapshot([window()]))
        #expect(center.calls.isEmpty)
        manager.noteOldWindows(in: snapshot([]))
        #expect(center.calls == ["remove old_windows:\(miniId)"])
        #expect(defaults.stringArray(forKey: NotificationManager.announcedWindowsKey) == [])
        manager.noteOldWindows(in: snapshot([]))
        #expect(center.calls.count == 1)
    }

    @Test func aClickOpensTheMachinesSettings() {
        let manager = NotificationManager(defaults: TestDefaults().defaults)
        var opened = 0
        manager.onOpenSession = { _ in Issue.record("opened a session"); return true }
        manager.clicked(kind: "old_windows", sessionKey: nil)
        #expect(manager.pendingOpenMachines)
        manager.onOpenMachines = { opened += 1 }
        #expect(opened == 1 && !manager.pendingOpenMachines)
        manager.clicked(kind: "old_windows", sessionKey: nil)
        #expect(opened == 2)
    }
}
