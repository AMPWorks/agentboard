// SPDX-FileCopyrightText: 2026 AMP Works, LLC
// SPDX-License-Identifier: Apache-2.0

import AppKit
import SwiftUI

/// Whether a window's content is in the view tree. SwiftUI keeps a closed
/// `Window`, `Settings` or `MenuBarExtra` window and its views alive, and
/// they keep re-rendering on every store change. A re-render can add an
/// observation registration inside SwiftUI
/// (`RevealInteractionBridge.observeTapState`, about 1 KB each with its key
/// paths) that is released only when the content leaves the tree: over two
/// weeks that grew the app past 3.5 GB. So the content leaves the tree while
/// its window is hidden and comes back when it shows. A window on screen, in
/// front or covered, gathers them too, so one that can stay open must not
/// re-render while idle (`MachinesModel`; `scripts/measure-window-leak.sh`
/// counts them).
struct WindowContentGate: Equatable {
    private(set) var shown = true

    /// SwiftUI's appear: the window opened (before its first frame).
    mutating func appeared() { shown = true }

    /// SwiftUI's disappear: the window closed or ordered out.
    mutating func disappeared() { shown = false }

    /// AppKit's view of the window, for the paths SwiftUI does not report
    /// as disappear (an `orderOut`, a minimize). Returns whether it changed.
    mutating func windowVisibility(_ visible: Bool) -> Bool {
        guard shown != visible else { return false }
        shown = visible
        return true
    }

    /// Whether AppKit has the window on screen. `willClose` comes while the
    /// window is still visible, so a closing window counts as hidden. A
    /// window that is visible but covered or on another Space counts as
    /// shown.
    static func isShown(closing: Bool, visible: Bool, miniaturized: Bool) -> Bool {
        !closing && visible && !miniaturized
    }

    /// The one read just after the content moves into its window, or nil to
    /// report nothing. That read can land before the window is ordered
    /// front, so a hidden window counts only when it is minimized (the case
    /// the read exists for: a window restored minimized at launch posts no
    /// notification); otherwise a first open could flash the placeholder.
    static func shownOnAttach(visible: Bool, miniaturized: Bool) -> Bool? {
        if miniaturized { return false }
        return visible ? true : nil
    }
}

/// Puts `content` in the tree only while its window is shown (see
/// `WindowContentGate`). While hidden a clear placeholder at the content's
/// last size stands in, so a `.contentSize` window or the popover panel
/// keeps its frame for the next open.
struct ShownWindowContent<Content: View>: View {
    @ViewBuilder var content: () -> Content
    @State private var gate = WindowContentGate()
    @State private var lastSize: CGSize?

    var body: some View {
        // A ZStack, not a Group: the appear/disappear below must belong to
        // the one container that stays in the tree, not to whichever child
        // is showing (swapping children would re-fire them).
        ZStack {
            if gate.shown {
                content()
                    .onGeometryChange(for: CGSize.self) { $0.size } action: { lastSize = $0 }
            } else {
                Color.clear.frame(width: lastSize?.width, height: lastSize?.height)
            }
        }
        .onAppear { gate.appeared() }
        .onDisappear { gate.disappeared() }
        .background(WindowVisibilityReader { visible in
            var next = gate
            if next.windowVisibility(visible) { gate = next }
        })
    }
}

/// Reports whether its window is shown whenever AppKit changes that
/// (ordered out or front, minimized, closed), and once just after the view
/// moves into a window, for a window that comes up minimized with no
/// notification after (one restored minimized at launch; see
/// `WindowContentGate.shownOnAttach`).
struct WindowVisibilityReader: NSViewRepresentable {
    let onChange: @MainActor (Bool) -> Void

    func makeNSView(context: Context) -> ReaderView {
        let view = ReaderView()
        view.onChange = onChange
        return view
    }

    func updateNSView(_ view: ReaderView, context: Context) {
        view.onChange = onChange
    }

    final class ReaderView: NSView {
        var onChange: (@MainActor (Bool) -> Void)?
        /// Removed in `deinit`, which is nonisolated; removeObserver is
        /// thread-safe and nothing else touches this then.
        nonisolated(unsafe) private var observers: [NSObjectProtocol] = []

        override func viewDidMoveToWindow() {
            super.viewDidMoveToWindow()
            observers.forEach(NotificationCenter.default.removeObserver)
            observers = []
            guard let window else { return }
            // Deferred: the view moves into the window before it is ordered
            // front, so reading now would start the first open hidden.
            DispatchQueue.main.async { [weak self] in
                MainActor.assumeIsolated { self?.reportOnAttach() }
            }
            let names: [Notification.Name] = [
                NSWindow.didChangeOcclusionStateNotification,
                NSWindow.didMiniaturizeNotification,
                NSWindow.didDeminiaturizeNotification,
                NSWindow.willCloseNotification,
            ]
            for name in names {
                observers.append(NotificationCenter.default.addObserver(
                    forName: name, object: window, queue: .main
                ) { [weak self] note in
                    let closing = note.name == NSWindow.willCloseNotification
                    MainActor.assumeIsolated { self?.report(closing: closing) }
                })
            }
        }

        private func report(closing: Bool) {
            guard let window else { return }
            onChange?(WindowContentGate.isShown(
                closing: closing, visible: window.isVisible,
                miniaturized: window.isMiniaturized))
        }

        private func reportOnAttach() {
            guard let window, let shown = WindowContentGate.shownOnAttach(
                visible: window.isVisible, miniaturized: window.isMiniaturized)
            else { return }
            onChange?(shown)
        }

        override func hitTest(_ point: NSPoint) -> NSView? { nil }

        deinit {
            observers.forEach(NotificationCenter.default.removeObserver)
        }
    }
}
