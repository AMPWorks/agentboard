// SPDX-FileCopyrightText: 2026 AMP Works, LLC
// SPDX-License-Identifier: Apache-2.0

import Combine
import Foundation
import Testing
@testable import AgentBoard

/// `MachinesModel`: an open Settings → Machines re-renders on each publish,
/// so a poll that changes nothing on screen must publish nothing.
@MainActor
@Suite("MachinesModel")
struct MachinesModelTests {
    private final class Counter {
        var count = 0
        var cancellable: AnyCancellable?
    }

    private func count(_ model: MachinesModel) -> Counter {
        let counter = Counter()
        counter.cancellable = model.objectWillChange.sink { counter.count += 1 }
        return counter
    }

    private let now = Date(timeIntervalSince1970: 1_800_000_000)

    private func iso(_ date: Date) -> String { ISO8601DateFormatter().string(from: date) }

    private func peer(_ id: String = "a", status: String = "online", seenAgo: TimeInterval = 2,
                      sessions: Int = 1, skew: Double? = 0.3, host: String = "a.local") -> Peer {
        var peer = Peer(id: id, name: "Mac \(id)", host: host, status: status,
                        lastSeenAt: iso(now.addingTimeInterval(-seenAgo)), sessionCount: sessions, allowOpen: true)
        peer.clockSkewSecs = skew
        return peer
    }

    private func info(_ peers: Peer...) -> PeersInfo {
        var info = PeersInfo.fixture
        info.peers = peers
        return info
    }

    /// Publishes caused by going from `before` to `after`, `later` seconds on.
    private func publishes(_ before: PeersInfo, _ after: PeersInfo, later: TimeInterval = 5) -> Int {
        let model = MachinesModel()
        model.update(info: before, now: now)
        let counter = count(model)
        model.update(info: after, now: now.addingTimeInterval(later))
        return counter.count
    }

    @Test func anEqualListTwicePublishesOnce() {
        let model = MachinesModel()
        let counter = count(model)
        model.update(info: info(peer()), now: now)
        model.update(info: info(peer()), now: now.addingTimeInterval(5))
        #expect(counter.count == 1)
        #expect(model.info == info(peer()))
    }

    @Test func anOnlineMacsHeartbeatPublishesNothing() {
        #expect(publishes(info(peer()), info(peer(seenAgo: -3, sessions: 4, skew: 59))) == 0)
    }

    @Test func aWrongClocksJitterPublishesNothing() {
        #expect(publishes(info(peer(skew: 75.2)), info(peer(skew: 75.4))) == 0)
        #expect(publishes(info(peer(skew: 75.9)), info(peer(skew: 76.1))) == 0)
        #expect(MachinesDisplay.statusText(peer(skew: -76.1), now: now) == "Online (its clock is about 80s behind)")
    }

    @Test func anOldWindowsNewTitlePublishesOnce() {
        var mini = peer()
        mini.oldWindows = [OldWindow(verb: "attach", tool: "claude", sessionId: "abcdef1234567", pid: 10, started: "t")]
        func board(_ title: String) -> [Session] {
            [Fixtures.decoded("claude:abcdef1234567@a", extra: ["title": title])]
        }
        let model = MachinesModel()
        // Listed before the board holds the session: a stand-in name.
        model.update(info: info(mini), now: now)
        #expect(model.oldWindows(of: "a")?.contains("claude abcdef12") == true)
        let counter = count(model)
        for (title, publishes) in [("Fix the parser", 1), ("Fix the parser", 1), ("Fix the lexer", 2)] {
            model.update(info: info(mini), sessions: board(title), now: now)
            #expect(counter.count == publishes)
            #expect(model.oldWindows(of: "a")?.contains(title) == true)
        }
        model.update(info: info(peer()), sessions: board("Fix the lexer"), now: now)
        #expect(model.oldWindows(of: "a") == nil)
    }

    @Test func whatThePaneShowsPublishesOnce() {
        let online = info(peer())
        #expect(publishes(online, info(peer(status: "offline"))) == 1)
        #expect(publishes(online, info(peer(), peer("b"))) == 1)
        #expect(publishes(online, info(peer(host: "a.example"))) == 1)
        #expect(publishes(online, info(peer(skew: 75))) == 1)
        #expect(publishes(online, info()) == 1)
        #expect(publishes(info(peer(skew: 84)), info(peer(skew: 86))) == 1)
        var renamed = online
        renamed.share = "titles"
        #expect(publishes(online, renamed) == 1)
    }

    @Test func anOfflineMacsLastSeenTextKeepsMoving() {
        var failing = peer(status: "offline", seenAgo: 125)
        failing.error = "not reachable at this address"
        let offline = info(failing)
        let model = MachinesModel()
        model.update(info: offline, now: now)
        let first = model.status(of: "a")
        #expect(first == MachinesDisplay.statusText(offline.peers[0], now: now))
        let counter = count(model)
        // The same value polled every 5 s for a minute: the text rolls over once.
        for step in 1...12 { model.update(info: offline, now: now.addingTimeInterval(Double(step) * 5)) }
        #expect(counter.count == 1)
        #expect(model.status(of: "a") != first)
    }

    @Test func theStatusTextIsPerMacAndEmptyForAnUnknownOne() {
        let model = MachinesModel()
        #expect(model.status(of: "a") == "")
        model.update(info: info(peer(), peer("b", status: "never")), now: now)
        #expect(model.status(of: "a") == "Online")
        #expect(model.status(of: "b") == "Not connected yet")
        #expect(model.status(of: "c") == "")
    }

    @Test func theSameErrorPublishesOnce() {
        let model = MachinesModel()
        let counter = count(model)
        model.setError(nil)
        #expect(counter.count == 0)
        model.setError("no CLI")
        model.setError("no CLI")
        #expect(counter.count == 1)
        model.setError(nil)
        #expect(counter.count == 2)
        #expect(model.error == nil)
    }

    @Test func aStoresSecondRefreshPublishesNothing() async {
        let store = SnapshotStore(cli: AgentBoardCLI(fixtureOverride: URL(fileURLWithPath: "/nonexistent/snapshot.json")))
        let counter = count(store.machines)
        await store.refreshPeers()
        #expect(counter.count == 1)
        #expect(store.machines.info == .fixture)
        await store.refreshPeers()
        #expect(counter.count == 1)
    }
}

/// The files Settings → Advanced → Diagnostics reads when it appears.
@MainActor
@Suite("DiagnosticsFiles")
struct DiagnosticsFilesTests {
    @Test func theLogsAreReadFromTheGivenDirectory() throws {
        let dir = FileManager.default.temporaryDirectory
            .appendingPathComponent("agentboard-diagnostics-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }
        #expect(!SnapshotStore.logFileExists(in: nil))
        #expect(!SnapshotStore.logFileExists(in: dir.path))
        #expect(SnapshotStore.hookErrorsInfo(in: nil) == nil)
        try Data("x".utf8).write(to: dir.appendingPathComponent("agentboard.log"))
        try Data().write(to: dir.appendingPathComponent("hook-errors.log"))
        #expect(SnapshotStore.logFileExists(in: dir.path))
        // An empty file has nothing to show.
        #expect(SnapshotStore.hookErrorsInfo(in: dir.path) == nil)
        try Data("boom".utf8).write(to: dir.appendingPathComponent("hook-errors.log"))
        #expect(SnapshotStore.hookErrorsInfo(in: dir.path)?.size == 4)
    }
}
