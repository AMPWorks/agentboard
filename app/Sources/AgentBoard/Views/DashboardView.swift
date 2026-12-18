// SPDX-FileCopyrightText: 2026 AMP Works, LLC
// SPDX-License-Identifier: Apache-2.0

import SwiftUI

/// The dashboard's middle column (the session list and the Denials list).
/// A dashboard row spends about 167pt on its padding, dot, icon column and
/// the reserved hover slot (`SessionRowLayout.hoverSlotWidth(compact: false)`,
/// 106pt), so the text gets the rest: about 113pt at the minimum, 273pt at
/// the ideal and 553pt at the maximum. The old ideal of 340 left 173pt, a
/// few characters of title, branch and repo.
enum DashboardLayout {
    static let listColumnMin: CGFloat = 280
    static let listColumnIdeal: CGFloat = 440
    static let listColumnMax: CGFloat = 720
}

struct DashboardView: View {
    @ObservedObject var store: SnapshotStore
    @State private var sidebarSelection: SidebarFilter? = .all
    @State private var toolFilter: String = "all"
    @State private var projectFilter: String = "all"
    @State private var searchText: String = ""
    @State private var selectedSessionKey: String?
    /// The Denials list's selected row (`DenialFeed.Row.id`); selecting one
    /// selects its session for the detail column.
    @State private var selectedDenialRowID: String?

    private static let sidebarStates: [SessionState] = [
        .needsYou, .interrupted, .review, .running, .unconcluded, .snoozed, .done
    ]

    private var projects: [String] {
        let names = Set(store.snapshot.sessions.map(\.project))
        return names.sorted()
    }

    /// Sessions that pass the tool and project pickers and the search
    /// query, in any state. The sidebar badges count these, and the list
    /// narrows them to the selected state, so both follow one rule.
    private var matchedSessions: [Session] {
        SessionSearch(searchText).filter(store.snapshot.sessions, tool: toolFilter, project: projectFilter)
    }

    private var selectedState: SessionState? { SidebarFilter.state(for: sidebarSelection) }

    private func listedSessions(from matched: [Session]) -> [Session] {
        matched
            .filter { selectedState == nil || $0.state == selectedState }
            .sorted { lhs, rhs in
                if lhs.state.sortRank != rhs.state.sortRank { return lhs.state.sortRank < rhs.state.sortRank }
                return lhs.updatedAt > rhs.updatedAt
            }
    }

    private var selectedSession: Session? {
        guard let key = selectedSessionKey else { return nil }
        return store.snapshot.sessions.first { $0.key == key }
    }

    /// A row tapped in the popover (or a row's update badge or "+N" button)
    /// asks the dashboard to select a session. Clear the filters only when
    /// they hide it (a listed session keeps the search and sidebar state),
    /// then select it and consume the request.
    private func consumePendingSelection() {
        guard let key = store.pendingSelection else { return }
        let listedKeys = listedSessions(from: matchedSessions).map(\.key)
        if PendingSelection.clearsFilters(for: key, listedKeys: listedKeys,
                                          knownKeys: store.snapshot.sessions.map(\.key),
                                          sidebar: sidebarSelection) {
            clearFilters()
        }
        selectedSessionKey = key
        store.pendingSelection = nil
    }

    var body: some View {
        let matched = matchedSessions
        let counts = FilteredCounts(matched, query: SessionSearch(searchText))
        let all = FilteredCounts(store.snapshot.sessions)
        // Denials start from the picker-filtered sessions, not `matched`: a
        // query that only hits a denial's reason keeps that denial although
        // its session does not match on its own.
        let query = SessionSearch(searchText)
        let pickerSessions = DenialFeed.pickerFiltered(store.snapshot.sessions, tool: toolFilter,
                                                       project: projectFilter)
        let denialTotal = DenialFeed.total(from: pickerSessions, query: query)
        NavigationSplitView {
            sidebar(
                counts: counts,
                denialTotal: denialTotal,
                hiddenNeedingAttention: counts.hiddenNeedingAttention(from: all),
                hiddenNeedsYouNotes: counts.hiddenNeedsYouNotes(from: all)
            )
        } content: {
            if sidebarSelection == .denials {
                denialList(total: denialTotal, query: query)
            } else {
                list(listedSessions(from: matched))
            }
        } detail: {
            if let session = selectedSession {
                SessionDetailView(session: session, store: store)
            } else {
                ContentUnavailableView("Select a session", systemImage: "square.stack.3d.up")
            }
        }
        .searchable(text: $searchText, prompt: "Search title, prompts, repo, branch, PR…")
        .onAppear {
            consumePendingSelection()
            store.dashboardSelection = selectedSessionKey
        }
        .onDisappear { store.dashboardSelection = nil }
        .onChange(of: store.pendingSelection) { _, _ in consumePendingSelection() }
        .onChange(of: selectedSessionKey) { _, newValue in
            store.dashboardSelection = newValue
            // A session picked elsewhere (All, the popover) drops a Denials
            // row of another session, so its highlight is never stale and a
            // click on it changes the selection again.
            let kept = DenialFeed.rowSelection(selectedDenialRowID, afterSessionKeyChangedTo: newValue)
            if kept != selectedDenialRowID { selectedDenialRowID = kept }
        }
        .onChange(of: selectedDenialRowID) { _, newValue in
            guard let newValue, let key = DenialFeed.sessionKey(ofRowID: newValue) else { return }
            selectedSessionKey = key
        }
        .toolbar {
            ToolbarItemGroup {
                Picker("Tool", selection: $toolFilter) {
                    Text("All Tools").tag("all")
                    Text("Claude").tag("claude")
                    Text("Codex").tag("codex")
                }
                .help("Show sessions from Claude Code, Codex or both")
                Picker("Project", selection: $projectFilter) {
                    Text("All Projects").tag("all")
                    ForEach(projects, id: \.self) { Text($0).tag($0) }
                }
                .help("Show only one project's sessions")
                Toggle("Show hidden", isOn: Binding(
                    get: { store.showAll },
                    set: { store.setShowAll($0) }
                ))
                .help("Also show non-interactive runs (claude -p, codex exec) and sessions done over 7 days ago")
                Button {
                    Task { await store.refresh() }
                } label: {
                    Image(systemName: "arrow.clockwise")
                }
                .help("Reload every session's state now")
            }
            ToolbarItem {
                GearMenu(store: store, closesHostWindow: false)
            }
        }
        .navigationTitle("AgentBoard")
    }

    /// Clearing always lands on All, so nothing a filter hid stays hidden
    /// behind a selected sidebar state.
    private func clearFilters() {
        sidebarSelection = .all
        toolFilter = "all"
        projectFilter = "all"
        searchText = ""
    }

    private func sidebar(counts: FilteredCounts, denialTotal: Int, hiddenNeedingAttention: Int,
                         hiddenNeedsYouNotes: Int) -> some View {
        VStack(spacing: 0) {
            List(selection: $sidebarSelection) {
                Label("All", systemImage: "tray.full")
                    .badge(counts.total)
                    .tag(SidebarFilter.all)
                    .help("List sessions in every state")
                ForEach(Self.sidebarStates, id: \.self) { state in
                    Label(state.displayName, systemImage: symbol(for: state))
                        .badge(counts.count(for: state))
                        .tag(SidebarFilter.state(state))
                        .help("List only \(state.displayName) sessions")
                }
                // Its own section, so its badge does not read as a session count.
                Section {
                    Label("Denials", systemImage: "hand.raised")
                        .badge(denialTotal)
                        .tag(SidebarFilter.denials)
                        .help("List tool calls auto mode blocked, newest first; they are kept for 7 days")
                }
            }
            // Open notes the filters keep, counted note by note like the
            // popover's Updates header (`UpdatesFeed.total`).
            HStack(spacing: 6) {
                Label("Updates", systemImage: "text.bubble")
                    .foregroundStyle(.secondary)
                Spacer(minLength: 0)
                Text("\(counts.counts.notes)")
                    .monospacedDigit()
                    .foregroundStyle(.secondary)
            }
            .font(.callout)
            .padding(.horizontal, 16)
            .padding(.vertical, 6)
            .help("Open updates (retained notes) the filters keep; dismiss them in the menu bar popover or a session's detail")
            // The badges follow the filters, so a leftover query or picker
            // could show "Needs you 0" while a session waits, or hide a
            // session in Review/Snoozed/Done that holds an open needs_you
            // note. Say so.
            if let notice = FilteredCounts.hiddenAttentionNotice(hiddenNeedingAttention,
                                                                  notes: hiddenNeedsYouNotes) {
                Divider()
                HStack(spacing: 6) {
                    Text(notice)
                        .font(.caption.bold())
                        .foregroundStyle(SessionColor.needsYou)
                        .lineLimit(2)
                    Spacer(minLength: 0)
                    // clearFilters also selects All, so the sessions the warning
                    // was about are on screen, not hidden by a sidebar state.
                    Button("Clear") { clearFilters() }
                        .controlSize(.small)
                        .help("Clear the search and the tool and project pickers, and show all sessions")
                }
                .padding(8)
            }
            Divider()
            SessionColorLegendView(showsRemote: store.snapshot.sessions.contains(where: \.isRemote))
                .padding(8)
            // Plan usage under the color key (nothing when no source has numbers).
            UsageLineView(usage: store.snapshot.usage, lineLimit: 3,
                          insets: EdgeInsets(top: 0, leading: 8, bottom: 8, trailing: 8))
        }
        .popoverBackdrop()
        .navigationSplitViewColumnWidth(min: 160, ideal: 180)
    }

    private func list(_ sessions: [Session]) -> some View {
        VStack(spacing: 0) {
            // CLI or database failures, at the top of the session list.
            StatusBannerView(store: store, insets: EdgeInsets(top: 8, leading: 8, bottom: 4, trailing: 8))
            sessionList(sessions)
        }
        .navigationSplitViewColumnWidth(min: DashboardLayout.listColumnMin, ideal: DashboardLayout.listColumnIdeal,
                                        max: DashboardLayout.listColumnMax)
    }

    private func denialList(total: Int, query: SessionSearch) -> some View {
        let sessions = store.snapshot.sessions
        return VStack(spacing: 0) {
            StatusBannerView(store: store, insets: EdgeInsets(top: 8, leading: 8, bottom: 4, trailing: 8))
            DenialListView(
                rows: DenialFeed.rows(from: sessions, tool: toolFilter, project: projectFilter, query: query),
                total: total,
                clearPlan: DenialFeed.clearPlan(from: sessions, tool: toolFilter, project: projectFilter,
                                                query: query),
                hasAnyDenials: sessions.contains { $0.denialsCount > 0 || !$0.denials.isEmpty },
                searchText: searchText,
                selection: $selectedDenialRowID,
                store: store
            )
        }
        .navigationSplitViewColumnWidth(min: DashboardLayout.listColumnMin, ideal: DashboardLayout.listColumnIdeal,
                                        max: DashboardLayout.listColumnMax)
    }

    private func sessionList(_ sessions: [Session]) -> some View {
        List(sessions, selection: $selectedSessionKey) { session in
            SessionRowView(session: session, store: store, compact: false)
                .tag(session.key)
        }
        .contextMenu(forSelectionType: String.self) { keys in
            if let session = singleSelectedSession(in: keys) {
                SessionContextMenu(session: session, store: store)
            }
        } primaryAction: { keys in
            guard let session = singleSelectedSession(in: keys), session.isFocusable else { return }
            Task { await store.focusOrShowDashboard(session) }
        }
    }

    private func singleSelectedSession(in keys: Set<String>) -> Session? {
        guard keys.count == 1, let key = keys.first else { return nil }
        return store.snapshot.sessions.first { $0.key == key }
    }

    private func symbol(for state: SessionState) -> String {
        switch state {
        case .needsYou: return "exclamationmark.bubble"
        case .interrupted: return "exclamationmark.triangle"
        case .running: return "play.circle"
        case .review: return "eye"
        case .unconcluded: return "clock"
        case .snoozed: return "moon.zzz"
        case .done: return "checkmark.circle"
        case .unknown: return "questionmark.circle"
        }
    }
}
