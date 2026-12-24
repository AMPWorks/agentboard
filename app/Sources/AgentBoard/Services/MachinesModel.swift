// SPDX-FileCopyrightText: 2026 AMP Works, LLC
// SPDX-License-Identifier: Apache-2.0

import Foundation

/// What Settings → Machines shows, apart from `SnapshotStore` so that pane
/// re-renders only when its own content changes. `refreshPeers()` runs every
/// 5 s while the pane is open, and every publish re-renders it, which adds
/// observation registrations SwiftUI keeps until the window closes. So
/// nothing is published unless it changes what is on screen.
@MainActor
final class MachinesModel: ObservableObject {
    /// Paired Macs, this Mac's pairing code and Remote Login status. As of
    /// the last change on screen: a paired Mac's last-seen time, session
    /// count and clock skew here can be older than the last poll's.
    @Published private(set) var info: PeersInfo?
    @Published private(set) var error: String?
    /// The key computed when `info` was last published.
    private var shownKey: MachinesDisplay.ScreenKey?

    /// Publishes `info` when it changes the pane at `now`; `sessions` are the
    /// board's, for the titles of old windows. The comparison is
    /// with the key as it was shown, never one recomputed at `now`: an
    /// offline Mac's last-seen time stands still, so both would always match
    /// and "last seen 3 min ago" would freeze.
    func update(info: PeersInfo, sessions: [Session] = [], now: Date = Date()) {
        let key = MachinesDisplay.screenKey(info, sessions: sessions, now: now)
        guard key != shownKey else { return }
        shownKey = key
        self.info = info
    }

    func setError(_ message: String?) {
        if message != error { error = message }
    }

    /// The status line of one paired Mac, as of the last publish.
    func status(of peerID: String) -> String {
        shownKey?.status[peerID] ?? ""
    }

    /// The line naming its windows that use an old key, as of the last
    /// publish; nil when it has none.
    func oldWindows(of peerID: String) -> String? {
        shownKey?.oldWindows[peerID]
    }
}
