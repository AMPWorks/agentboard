// SPDX-FileCopyrightText: 2026 AMP Works, LLC
// SPDX-License-Identifier: Apache-2.0

import Foundation

/// What to post (and remove) about windows that still use a paired Mac's old
/// ssh key, decided from the snapshot's peers and the windows announced so
/// far; `NotificationManager` does the posting. One notification per Mac.
enum OldWindowsPlan {
    static let kind = "old_windows"

    struct Post: Equatable {
        var planned: SessionNotificationPlan.Planned
        /// The windows it announces, recorded once it is delivered.
        var ids: Set<String>
    }

    struct Step: Equatable {
        var posts: [Post] = []
        /// Delivered notifications of Macs with no old window left.
        var removals: [String] = []
        /// `announced` without the windows that are gone.
        var announced: Set<String> = []
    }

    static func identifier(_ peerId: String) -> String { "\(kind):\(peerId)" }

    /// The Mac, the process and its start time: stable across relaunches,
    /// and a reused pid is another window.
    static func windowId(_ peerId: String, _ window: OldWindow) -> String {
        "\(peerId)|\(window.pid)|\(window.started)"
    }

    /// `posting` are the windows of a post still on its way.
    static func step(_ snapshot: Snapshot, announced: Set<String>, posting: Set<String> = []) -> Step {
        var step = Step()
        var current: Set<String> = []
        for peer in snapshot.peers where !peer.oldWindows.isEmpty {
            let ids = Set(peer.oldWindows.map { windowId(peer.id, $0) })
            current.formUnion(ids)
            guard !ids.subtracting(announced).subtracting(posting).isEmpty else { continue }
            step.posts.append(Post(planned: planned(peer, sessions: snapshot.sessions), ids: ids))
        }
        step.announced = announced.intersection(current)
        let withWindows = Set(snapshot.peers.filter { !$0.oldWindows.isEmpty }.map(\.id))
        let gone = Set(announced.subtracting(current).compactMap { $0.split(separator: "|").first.map(String.init) })
        step.removals = gone.subtracting(withWindows).sorted().map(identifier)
        return step
    }

    static func planned(_ peer: Peer, sessions: [Session]) -> SessionNotificationPlan.Planned {
        let windows = peer.oldWindows
        let one = windows.count == 1
        return SessionNotificationPlan.Planned(
            identifier: identifier(peer.id),
            title: "\(peer.name) switched to new SSH keys",
            subtitle: nil,
            body: "\(windows.count) open \(one ? "window still uses" : "windows still use") the old key: "
                + "\(titles(peer, sessions: sessions)). "
                + "Close \(one ? "it, or close and open it" : "them, or close and open them") again."
                + resumeNote(windows),
            threadIdentifier: identifier(peer.id),
            // No sessionKey: a click opens Settings → Machines.
            userInfo: ["kind": kind]
        )
    }

    /// Each window's session title; a session not in the snapshot goes by its
    /// tool and the start of its id.
    static func titles(_ peer: Peer, sessions: [Session]) -> String {
        peer.oldWindows.map { window in
            let key = "\(window.tool):\(window.sessionId)@\(peer.id)"
            return sessions.first { $0.key == key }?.displayTitle
                ?? "\(window.tool) \(window.sessionId.prefix(8))"
        }.joined(separator: ", ")
    }

    static func resumeNote(_ windows: [OldWindow]) -> String {
        windows.contains { $0.verb == "resume" }
            ? " Closing a resumed session ends what is running in it, so let it finish first." : ""
    }
}
