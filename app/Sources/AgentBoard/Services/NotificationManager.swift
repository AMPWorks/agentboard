// SPDX-FileCopyrightText: 2026 AMP Works, LLC
// SPDX-License-Identifier: Apache-2.0

import Foundation
import UserNotifications
import OSLog

/// Posts AgentBoard's local notifications and handles clicks on them.
///
/// Two kinds, each behind its own Settings toggle (both off by default):
/// a session newly needing you, and a session finishing its turn. What to
/// post or remove is decided by `SessionNotificationPlan`; this class only
/// turns that into `UNNotificationRequest`s. Clicking either kind focuses
/// the session's terminal, or opens the dashboard with it selected.
/// A third, with no toggle, names windows that still use a paired Mac's old
/// ssh key after a key switch (`OldWindowsPlan`); clicking it opens
/// Settings → Machines.
/// Notifications are silent; Settings → Notifications → Sounds plays the sound.
///
/// `UNUserNotificationCenter.current()` raises in a process without a
/// bundle (the bare `.build/release/AgentBoard` used in fixture mode), so
/// every call into it is skipped there, with one notice in the log.
@MainActor
final class NotificationManager: NSObject, UNUserNotificationCenterDelegate {
    static let shared = NotificationManager()

    private var authorized = false
    private var loggedUnavailable = false
    private let log = Logger(subsystem: "io.github.agentboard", category: "notifications")

    /// Opens a session for a clicked notification; returns false when the
    /// app is not ready yet (no snapshot loaded), so the click waits in
    /// `pendingOpenKey`. Set by `MenuBarLabel` once its windows exist.
    var onOpenSession: ((String) -> Bool)?
    /// A clicked session not opened yet: the click arrived (or launched the
    /// app) before `onOpenSession` was set or the first snapshot loaded.
    private(set) var pendingOpenKey: String?

    /// Opens Settings → Machines. A click that came before this was set
    /// waits for it.
    var onOpenMachines: (() -> Void)? {
        didSet {
            guard pendingOpenMachines, let onOpenMachines else { return }
            pendingOpenMachines = false
            onOpenMachines()
        }
    }
    private(set) var pendingOpenMachines = false

    /// The calls the old-windows notice needs, replaceable in tests.
    struct Poster {
        /// Asks macOS (once; later calls return the answer). Nil when
        /// notifications can't be posted at all (no app bundle).
        var authorize: @MainActor () async -> Bool?
        /// Whether macOS took the notification.
        var add: @MainActor (SessionNotificationPlan.Planned) async -> Bool
        var remove: @MainActor ([String]) -> Void
    }

    private let defaults: UserDefaults
    private var poster: Poster?
    /// Windows of a notification being posted, so the next snapshots don't
    /// post it again while macOS asks for permission.
    private var postingWindows: Set<String> = []
    static let announcedWindowsKey = "announcedOldWindows"

    init(defaults: UserDefaults = .standard, poster: Poster? = nil) {
        self.defaults = defaults
        self.poster = poster
        super.init()
    }

    /// The notification center, or nil (logged once) without a bundle.
    private func center() -> UNUserNotificationCenter? {
        guard Bundle.main.bundleIdentifier != nil else {
            if !loggedUnavailable {
                loggedUnavailable = true
                log.notice("notifications unavailable: not running from an app bundle")
            }
            return nil
        }
        return UNUserNotificationCenter.current()
    }

    /// Becomes the center's delegate and registers the "session" category.
    /// Runs from `applicationWillFinishLaunching`, so a click that launches
    /// the app already reaches `didReceive`.
    func configure() {
        guard let center = center() else { return }
        center.delegate = self
        let category = UNNotificationCategory(
            identifier: SessionNotificationPlan.categoryIdentifier,
            actions: [], intentIdentifiers: [], options: []
        )
        center.setNotificationCategories([category])
    }

    func requestAuthorizationIfNeeded() {
        center()?.requestAuthorization(options: [.alert, .sound]) { [weak self] granted, _ in
            Task { @MainActor in self?.authorized = granted }
        }
    }

    /// Posts one notification per session that newly entered needs_you.
    /// The diff itself lives in `AttentionController.note(snapshot:)`, which
    /// also drives the menu bar flash, so the two never disagree.
    func notify(newlyNeedingYou: Set<String>, in snapshot: Snapshot, enabled: Bool) {
        guard enabled, !newlyNeedingYou.isEmpty else { return }
        for session in snapshot.sessions where newlyNeedingYou.contains(session.key) {
            post(SessionNotificationPlan.needsYou(session))
        }
    }

    /// Removes the delivered notifications of answered turns, then posts
    /// one per finished turn the plan keeps (removals first, so a key that
    /// is both never loses its new notification). `enabled` gates only the
    /// posts (`SessionNotificationPlan.turnActions`): a notification
    /// delivered before the toggle was turned off still goes away when the
    /// user answers that session.
    func notify(turns changes: TurnFinishDetector.Changes, enabled: Bool,
                context: SessionNotificationPlan.Context) {
        let actions = SessionNotificationPlan.turnActions(changes, enabled: enabled, context: context)
        if !actions.removals.isEmpty {
            center()?.removeDeliveredNotifications(withIdentifiers: actions.removals)
        }
        for planned in actions.posts {
            post(planned)
        }
    }

    private var announcedWindows: Set<String> {
        get {
            Set(defaults.stringArray(forKey: Self.announcedWindowsKey) ?? []) // not-a-setting: which windows were announced, so a relaunch doesn't repeat it
        }
        set {
            defaults.set(newValue.sorted(), forKey: Self.announcedWindowsKey) // not-a-setting: which windows were announced, so a relaunch doesn't repeat it
        }
    }

    /// Posts one notification per paired Mac with newly found windows on its
    /// old key, and takes it back when the last one closes. A window counts
    /// as announced only once the notification was delivered or macOS said
    /// no, so a failed one is tried again on the next snapshot.
    @discardableResult
    func noteOldWindows(in snapshot: Snapshot) -> Task<Void, Never>? {
        let announced = announcedWindows
        let step = OldWindowsPlan.step(snapshot, announced: announced, posting: postingWindows)
        if step.announced != announced { announcedWindows = step.announced }
        let poster = self.poster ?? systemPoster
        if !step.removals.isEmpty { poster.remove(step.removals) }
        guard !step.posts.isEmpty else { return nil }
        let ids = step.posts.reduce(into: Set<String>()) { $0.formUnion($1.ids) }
        postingWindows.formUnion(ids)
        return Task {
            defer { postingWindows.subtract(ids) }
            guard let granted = await poster.authorize() else { return }
            for post in step.posts {
                let done = granted ? await poster.add(post.planned) : true
                if done { announcedWindows.formUnion(post.ids) }
            }
        }
    }

    private var systemPoster: Poster {
        Poster(
            authorize: { [weak self] in
                guard let center = self?.center() else { return nil }
                return await withCheckedContinuation { done in
                    center.requestAuthorization(options: [.alert, .sound]) { granted, _ in done.resume(returning: granted) }
                }
            },
            add: { [weak self] planned in
                guard let self else { return false }
                return await withCheckedContinuation { done in
                    self.post(planned) { done.resume(returning: $0) }
                }
            },
            remove: { [weak self] in self?.center()?.removeDeliveredNotifications(withIdentifiers: $0) }
        )
    }

    /// How a banner shows while AgentBoard is the active app: no sound,
    /// like the request itself.
    nonisolated static let presentationOptions: UNNotificationPresentationOptions = [.banner]

    /// The request content for one planned notification. Silent: the
    /// event's sound comes from Settings → Notifications → Sounds (`SoundPlayer`), which
    /// plays with notifications off too, so one event never sounds twice.
    static func content(for planned: SessionNotificationPlan.Planned) -> UNMutableNotificationContent {
        let content = UNMutableNotificationContent()
        content.title = planned.title
        if let subtitle = planned.subtitle { content.subtitle = subtitle }
        content.body = planned.body
        content.sound = nil
        content.threadIdentifier = planned.threadIdentifier
        content.categoryIdentifier = SessionNotificationPlan.categoryIdentifier
        content.userInfo = planned.userInfo
        return content
    }

    private func post(_ planned: SessionNotificationPlan.Planned,
                      completion: (@Sendable (Bool) -> Void)? = nil) {
        guard let center = center() else { completion?(false); return }
        let content = Self.content(for: planned)
        let identifier = planned.identifier
        let request = UNNotificationRequest(identifier: identifier, content: content, trigger: nil)
        center.add(request) { [weak self] error in
            completion?(error == nil)
            guard let error else { return }
            let message = error.localizedDescription
            Task { @MainActor in
                self?.log.error("notification \(identifier, privacy: .public) failed: \(message, privacy: .public)")
            }
        }
    }

    /// A notification for `key` was clicked.
    func open(sessionKey key: String) {
        log.notice("notification clicked key=\(key, privacy: .public)")
        if let onOpenSession, onOpenSession(key) {
            pendingOpenKey = nil
            return
        }
        pendingOpenKey = key
    }

    /// The old-windows notification was clicked.
    func openMachines() {
        log.notice("old windows notification clicked")
        guard let onOpenMachines else { pendingOpenMachines = true; return }
        onOpenMachines()
    }

    /// Routes a click by the notification's `userInfo`.
    func clicked(kind: String?, sessionKey: String?) {
        if kind == OldWindowsPlan.kind {
            openMachines()
        } else if let sessionKey {
            open(sessionKey: sessionKey)
        }
    }

    /// The pending click, cleared.
    func takePendingOpenKey() -> String? {
        defer { pendingOpenKey = nil }
        return pendingOpenKey
    }

    // MARK: - UNUserNotificationCenterDelegate

    nonisolated func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        didReceive response: UNNotificationResponse,
        withCompletionHandler completionHandler: @escaping () -> Void
    ) {
        // Only the two strings cross to the main actor; the response and the
        // handler are not Sendable.
        let info = response.notification.request.content.userInfo
        let key = info["sessionKey"] as? String
        let kind = info["kind"] as? String
        completionHandler()
        Task { @MainActor in NotificationManager.shared.clicked(kind: kind, sessionKey: key) }
    }

    /// Show banners even while AgentBoard is the active app (the dashboard
    /// is key with another session selected); the selected session was
    /// already left out before posting. No sound: `SoundPlayer` plays it.
    nonisolated func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        willPresent notification: UNNotification,
        withCompletionHandler completionHandler: @escaping (UNNotificationPresentationOptions) -> Void
    ) {
        completionHandler(Self.presentationOptions)
    }
}
