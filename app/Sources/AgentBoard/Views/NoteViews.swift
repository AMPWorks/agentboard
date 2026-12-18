// SPDX-FileCopyrightText: 2026 AMP Works, LLC
// SPDX-License-Identifier: Apache-2.0

import SwiftUI
import AppKit

/// Glyph and color for a note's kind, shared by the popover feed, the row
/// badge and the session detail.
enum NoteStyle {
    static func symbol(for kind: Note.Kind) -> String {
        switch kind {
        case .needsYou: return "exclamationmark.bubble.fill"
        case .error: return "exclamationmark.triangle.fill"
        case .update: return "info.circle"
        case .unknown: return "circle"
        }
    }

    static func color(for kind: Note.Kind) -> Color {
        switch kind {
        case .needsYou: return SessionColor.needsYou
        case .error: return .red
        case .update, .unknown: return .secondary
        }
    }

    static func label(for kind: Note.Kind) -> String {
        switch kind {
        case .needsYou: return "Needs you"
        case .error: return "Error"
        case .update: return "Update"
        case .unknown: return "Note"
        }
    }

    static func glyph(_ kind: Note.Kind) -> some View {
        Image(systemName: symbol(for: kind))
            .foregroundStyle(color(for: kind))
            .help(label(for: kind))
            .accessibilityLabel(label(for: kind))
    }

    /// The note's full text, rendered as inline markdown like the detail
    /// view's last assistant message. `remote`: text from another Mac, whose
    /// non-http(s) links are dropped (`InlineMarkdown`).
    static func fullText(_ text: String, remote: Bool = false) -> some View {
        Group {
            if let attributed = InlineMarkdown.attributed(text, remote: remote) {
                Text(attributed)
            } else {
                Text(text)
            }
        }
        .textSelection(.enabled)
        .fixedSize(horizontal: false, vertical: true)
    }

    /// "seen 3 times" for a note that repeated, nil otherwise. In words,
    /// so it never reads like a group row's "×N notes".
    static func countLabel(_ note: Note) -> String? {
        note.count > 1 ? "seen \(note.count) times" : nil
    }
}

/// Inline markdown for note and assistant text.
enum InlineMarkdown {
    /// `text` parsed as inline markdown, nil when it doesn't parse. For text
    /// from another Mac (`remote`), a link whose scheme is not http or https
    /// (`file:`, `vnc:`, an app's URL scheme) loses its link attribute and
    /// stays as plain text, so a click can't hand it to the system's URL
    /// handler; `links[].url` is limited the same way on receipt.
    static func attributed(_ text: String, remote: Bool) -> AttributedString? {
        guard var attributed = try? AttributedString(
            markdown: text, options: .init(interpretedSyntax: .inlineOnlyPreservingWhitespace)
        ) else { return nil }
        if remote { attributed = webLinksOnly(attributed) }
        return attributed
    }

    static func webLinksOnly(_ value: AttributedString) -> AttributedString {
        var copy = value
        let unsafe = value.runs.compactMap { run -> Range<AttributedString.Index>? in
            guard let url = run.link else { return nil }
            let scheme = url.scheme?.lowercased()
            return scheme == "http" || scheme == "https" ? nil : run.range
        }
        for range in unsafe { copy[range].link = nil }
        return copy
    }
}

/// The popover's Updates panel: the filtered feed of open notes as rows
/// (`UpdatesFeed.rows`), compact by default so it never pushes the session
/// list out of view: every needs_you row, and at most `compactLimit`
/// others until "Show all N" expands it. With `onHide` (the panel was
/// opened from the Updates button) it sits on a tinted card with a Hide
/// button; without it (Settings → Menu bar → Popover → Always shown) it is a plain
/// section with a fixed-size header like the session sections', and the
/// popover splits it in two (`UpdatesFeed.partitionForAlwaysShown`), each
/// part its own `UpdatesSectionView` with its own `title`.
struct UpdatesSectionView: View {
    let rows: [UpdatesFeed.Row]
    /// The header's word ("Updates", or a split panel's part title).
    var title: String = "Updates"
    /// Listed notes the rows stand for (the header's "N of M").
    let listed: Int
    /// Open notes the query keeps, uncapped (`UpdatesFeed.total`).
    let total: Int
    let clearPlan: UpdatesFeed.ClearPlan
    @ObservedObject var store: SnapshotStore
    var fontSize: UpdatesFontSize = .standard
    var compactLimit: Int = UpdatesFeed.compactLimit
    /// Shown instead of rows when the query keeps none.
    var emptyText: String = "No open updates"
    var onHide: (() -> Void)? = nil
    /// The live session a row's context menu acts on (`PopoverHold.resolve`),
    /// so a held row never acts on a stale value; unset, the row's own.
    var resolveLive: ((Session) -> Session?)? = nil

    @State private var expanded = false

    var body: some View {
        let compact = UpdatesFeed.compact(rows, expanded: expanded, limit: compactLimit)
        // Always shown (no Hide): the header keeps the session section
        // headers' fixed size, so Large text never makes it loom over them.
        let headerFont: Font = onHide == nil ? .caption : fontSize.text
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 6) {
                Text(UpdatesFeed.header(listed: listed, total: total, title: title))
                    .font(headerFont.bold())
                    .foregroundStyle(.secondary)
                    .help("Open updates: what sessions said that is worth keeping, until you dismiss it")
                HelpButton(topic: .updates, tooltip: "Explain the Updates feed in AgentBoard Help",
                           closesHostWindow: true)
                    .font(headerFont)
                Spacer()
                if !rows.isEmpty {
                    Button(clearPlan.title) {
                        let plan = clearPlan
                        Task { await store.dismiss(plan.dismissals, action: plan.title.lowercased()) }
                    }
                    .help(clearPlan.help)
                }
                if let onHide {
                    Button("Hide") { onHide() }
                        .padding(.leading, 6)
                        .help("Hide the Updates panel; the Updates button next to the search field shows it again")
                }
            }
            .buttonStyle(.plain)
            .font(headerFont)
            .foregroundStyle(.secondary)
            .padding(.horizontal, 10)
            .padding(.top, onHide == nil ? 4 : 6)
            .padding(.bottom, rows.isEmpty ? 0 : 2)
            if rows.isEmpty {
                Text(emptyText)
                    .font(fontSize.text)
                    .foregroundStyle(.secondary)
                    .lineLimit(2)
                    .padding(.horizontal, 10)
                    .padding(.vertical, 6)
            }
            ForEach(compact.shown) { row in
                UpdateRowView(row: row, store: store, fontSize: fontSize, resolveLive: resolveLive)
                    .padding(.horizontal, 4)
            }
            if UpdatesFeed.needsToggle(rows, limit: compactLimit) {
                Button(expanded ? "Show fewer" : "Show all \(rows.count)") {
                    expanded.toggle()
                }
                .buttonStyle(.plain)
                .font(fontSize.text)
                .foregroundStyle(.secondary)
                .padding(.horizontal, 10)
                .padding(.vertical, 2)
                .help(expanded ? "Show at most \(compactLimit) updates besides the ones that need you" : "List every update here")
            }
        }
        .padding(.bottom, onHide == nil ? 0 : 4)
        .background {
            if onHide != nil {
                RoundedRectangle(cornerRadius: 8).fill(.quaternary.opacity(0.5))
            }
        }
        .padding(.horizontal, onHide == nil ? 0 : 6)
    }
}

/// One row of the popover feed: a single note, or a session's grouped
/// update/error notes. A click opens the dashboard on the owning session,
/// scrolled to the note's full text (a group: its newest note; a line of an
/// expanded group: that note); the chevron expands the full text in place
/// (a group: each of its notes); the x dismisses the row (a group: all of
/// the notes it stands for). The context menu still offers Focus.
struct UpdateRowView: View {
    let row: UpdatesFeed.Row
    @ObservedObject var store: SnapshotStore
    var fontSize: UpdatesFontSize = .standard
    var resolveLive: ((Session) -> Session?)? = nil

    @State private var expanded = false
    @State private var isHovering = false

    private var canExpand: Bool { row.isGroup || row.note.hasMore }

    var body: some View {
        HStack(alignment: .top, spacing: 6) {
            NoteStyle.glyph(row.glyphKind)
                .font(fontSize.text)
                .frame(width: fontSize.textSize + 4)
                .padding(.top, 2)
            VStack(alignment: .leading, spacing: 2) {
                HStack(spacing: 4) {
                    Text(row.toolBadge)
                        .font(.system(size: fontSize.minorSize, weight: .bold, design: .monospaced))
                        .frame(width: fontSize.minorSize + 4, height: fontSize.minorSize + 4)
                        .background(row.session.tool == "codex" ? Color.purple.opacity(0.25) : Color.blue.opacity(0.25))
                        .clipShape(Circle())
                        .help(SessionRowView.toolHelp(row.session))
                    if let machine = row.session.machine {
                        // The note comes from another Mac: that Mac's chip.
                        MachineChipView(label: store.snapshot.chipLabel(for: machine), offline: row.session.stale,
                                        size: fontSize.minorSize + 4)
                            .help(SessionActionHelp.machineHelp(row.session,
                                                                lastSeen: store.snapshot.peer(for: row.session)?.lastSeenAt))
                    }
                    Text(row.headerTitle)
                        .font(fontSize.text.bold())
                        .foregroundStyle(.secondary)
                        .lineLimit(1)
                        .layoutPriority(1)
                    // The session's title (else branch), so two notes of one
                    // project tell apart; it truncates first.
                    if let detail = row.headerDetail {
                        Text(detail)
                            .font(fontSize.text)
                            .foregroundStyle(.secondary)
                            .lineLimit(1)
                            .truncationMode(.tail)
                            .help(detail)
                    }
                    if let group = row.groupLabel {
                        Text(group)
                            .font(fontSize.minor.monospacedDigit())
                            .foregroundStyle(.secondary)
                            .fixedSize()
                            .help("\(row.total) open updates from this session")
                    } else if let count = NoteStyle.countLabel(row.note) {
                        Text(count)
                            .font(fontSize.minor.monospacedDigit())
                            .foregroundStyle(.secondary)
                            .fixedSize()
                            .help("The same update was posted \(row.note.count) times")
                    }
                    Spacer(minLength: 4)
                    Text(RelativeTime.string(from: row.note.lastTs))
                        .font(fontSize.minor)
                        .fixedSize()
                        .foregroundStyle(.secondary)
                }
                if expanded && row.isGroup {
                    ForEach(row.notes) { note in
                        GroupedNoteLine(note: note, session: row.session, store: store, fontSize: fontSize) {
                            openInDashboard(note)
                        }
                    }
                    if row.total > row.notes.count {
                        Text("\(row.total - row.notes.count) older not listed")
                            .font(fontSize.minor)
                            .foregroundStyle(.secondary)
                    }
                } else if expanded {
                    NoteStyle.fullText(row.note.text, remote: row.session.isRemote)
                        .font(fontSize.text)
                } else {
                    Text(row.note.headline)
                        .font(fontSize.text)
                        .lineLimit(2)
                }
            }
            VStack(spacing: 4) {
                // A remote session's updates are dismissed on its own Mac.
                if !row.session.isRemote {
                    Button {
                        dismiss()
                    } label: {
                        Image(systemName: "xmark.circle")
                    }
                    .help(row.isGroup ? "Dismiss all \(row.total) updates from this session" : "Dismiss")
                    .accessibilityLabel(row.isGroup ? "Dismiss this session's updates" : "Dismiss update")
                    // Visible at rest (the chevron under it is too), full on hover.
                    .opacity(isHovering ? 1 : 0.6)
                }
                if canExpand {
                    Button {
                        expanded.toggle()
                    } label: {
                        Image(systemName: expanded ? "chevron.up" : "chevron.down")
                    }
                    .help(expanded ? "Show less" : (row.isGroup ? "List this session's updates" : "Show the full text"))
                    .accessibilityLabel(expanded ? "Collapse update" : "Expand update")
                }
            }
            .buttonStyle(.plain)
            .foregroundStyle(.secondary)
            .font(fontSize.text)
        }
        .padding(.vertical, fontSize.rowPadding)
        .padding(.horizontal, 6)
        .contentShape(Rectangle())
        .onHover { isHovering = $0 }
        .onTapGesture { openInDashboard(row.note) }
        .help("Open in the dashboard")
        .contextMenu {
            let live: Session? = resolveLive.map { $0(row.session) } ?? row.session
            SessionContextMenu(session: live ?? row.session, store: store, noLongerOnBoard: live == nil)
        }
    }

    private func dismiss() {
        if row.isGroup {
            let dismissal = row.dismissal
            Task { await store.dismiss([dismissal], action: "dismiss grouped notes") }
        } else {
            Task { await store.dismissNote(row.note, of: row.session) }
        }
    }

    /// Opens the dashboard on the owning session, scrolled to `note` with
    /// its full text highlighted, then closes the popover.
    private func openInDashboard(_ note: Note) {
        let popoverWindow = NSApp.keyWindow
        store.requestSelection(row.session.key, note: note.id)
        DashboardWindowController.show()
        popoverWindow?.close()
    }
}

/// One note inside an expanded group row: its headline, time and its own
/// x; a click opens it in the dashboard.
private struct GroupedNoteLine: View {
    let note: Note
    let session: Session
    @ObservedObject var store: SnapshotStore
    var fontSize: UpdatesFontSize = .standard
    let open: () -> Void

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 4) {
            Text(note.headline)
                .font(fontSize.text)
                .lineLimit(2)
            Spacer(minLength: 4)
            Text(RelativeTime.string(from: note.lastTs))
                .font(fontSize.minor)
                .foregroundStyle(.secondary)
            if !session.isRemote {
                Button {
                    Task { await store.dismissNote(note, of: session) }
                } label: {
                    Image(systemName: "xmark")
                }
                .buttonStyle(.plain)
                .foregroundStyle(.secondary)
                .font(fontSize.minor)
                .help("Dismiss this update")
                .accessibilityLabel("Dismiss update")
            }
        }
        .padding(.top, 2)
        .contentShape(Rectangle())
        .onTapGesture { open() }
        .help("Open this update in the dashboard")
    }
}

/// A popover update row's request to show one note in the dashboard.
struct NoteFocus: Equatable, Sendable {
    /// Scroll id of the session detail's Updates header.
    static let sectionID = "updates-section"

    let sessionKey: String
    let noteId: Int

    static func scrollID(for noteId: Int) -> String { "note-\(noteId)" }

    /// Where `session`'s detail should scroll for this request: the note
    /// when it is listed, else the Updates header (the note is past the
    /// 20-note list or was dismissed meanwhile); nil when the request is for
    /// another session or the session has no listed notes.
    func scrollTarget(in session: Session) -> String? {
        guard sessionKey == session.key, !session.notes.isEmpty else { return nil }
        return session.notes.contains { $0.id == noteId } ? Self.scrollID(for: noteId) : Self.sectionID
    }
}

/// The session detail's Updates section: every open note with its full
/// text; `highlighted` marks the note a popover click opened.
struct SessionNotesSection: View {
    let session: Session
    @ObservedObject var store: SnapshotStore
    var highlighted: Int? = nil

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                Text(UpdatesFeed.header(listed: session.notes.count, total: session.notesCount))
                    .font(.headline)
                Spacer()
                if session.notes.count > 1, !session.isRemote {
                    Button("Dismiss All") { Task { await store.dismissNotes(for: session) } }
                        .controlSize(.small)
                        .help("Dismiss every open update of this session, including ones not listed")
                }
            }
            .id(NoteFocus.sectionID)
            ForEach(session.notes) { note in
                HStack(alignment: .top, spacing: 8) {
                    NoteStyle.glyph(note.kind)
                        .padding(.top, 2)
                    VStack(alignment: .leading, spacing: 4) {
                        NoteStyle.fullText(note.text, remote: session.isRemote)
                            .font(.callout)
                        HStack(spacing: 6) {
                            Text(RelativeTime.string(from: note.lastTs))
                            if let count = NoteStyle.countLabel(note) {
                                Text(count).help("Seen \(note.count) times, first \(RelativeTime.string(from: note.ts))")
                            }
                            Text(note.source)
                        }
                        .font(.caption)
                        .foregroundStyle(.secondary)
                    }
                    Spacer(minLength: 8)
                    if !session.isRemote {
                        Button("Dismiss") { Task { await store.dismissNote(note, of: session) } }
                            .controlSize(.small)
                            .help("Dismiss this update; a later repeat starts a new one")
                    }
                }
                .padding(8)
                .background(.quaternary.opacity(0.4), in: RoundedRectangle(cornerRadius: 6))
                .overlay {
                    if note.id == highlighted {
                        RoundedRectangle(cornerRadius: 6).strokeBorder(Color.accentColor, lineWidth: 2)
                    }
                }
                .id(NoteFocus.scrollID(for: note.id))
            }
        }
    }
}
