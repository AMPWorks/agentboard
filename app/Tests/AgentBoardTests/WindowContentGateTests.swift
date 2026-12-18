// SPDX-FileCopyrightText: 2026 AMP Works, LLC
// SPDX-License-Identifier: Apache-2.0

import AppKit
import Testing
@testable import AgentBoard

@Suite("WindowContentGate")
struct WindowContentGateTests {
    @Test func startsShownSoTheFirstOpenRendersAtOnce() {
        #expect(WindowContentGate().shown)
    }

    @Test func followsSwiftUIAppearAndDisappear() {
        var gate = WindowContentGate()
        gate.disappeared()
        #expect(!gate.shown)
        gate.appeared()
        #expect(gate.shown)
    }

    @Test func hidesOnAnOrderOutSwiftUIDidNotReport() {
        var gate = WindowContentGate()
        let c1 = gate.windowVisibility(false)
        #expect(c1)
        #expect(!gate.shown)
        let c2 = gate.windowVisibility(true)
        #expect(c2)
        #expect(gate.shown)
    }

    @Test func unchangedVisibilityIsNoChange() {
        var gate = WindowContentGate()
        let c3 = gate.windowVisibility(true)
        #expect(!c3)
        gate.disappeared()
        let c4 = gate.windowVisibility(false)
        #expect(!c4)
    }
}

@Suite("WindowContentGate.isShown")
struct WindowContentGateIsShownTests {
    @Test func closingWhileStillVisibleIsHidden() {
        #expect(!WindowContentGate.isShown(closing: true, visible: true, miniaturized: false))
    }

    @Test func miniaturizedIsHidden() {
        #expect(!WindowContentGate.isShown(closing: false, visible: true, miniaturized: true))
    }

    @Test func orderedOutIsHidden() {
        #expect(!WindowContentGate.isShown(closing: false, visible: false, miniaturized: false))
    }

    @Test func visibleAndNotMiniaturizedIsShown() {
        #expect(WindowContentGate.isShown(closing: false, visible: true, miniaturized: false))
    }

    @Test func onAttachOnlyAMinimizedWindowCountsAsHidden() {
        #expect(WindowContentGate.shownOnAttach(visible: false, miniaturized: true) == false)
        #expect(WindowContentGate.shownOnAttach(visible: true, miniaturized: true) == false)
        #expect(WindowContentGate.shownOnAttach(visible: true, miniaturized: false) == true)
        // Not yet ordered front: report nothing, so a first open never flashes.
        #expect(WindowContentGate.shownOnAttach(visible: false, miniaturized: false) == nil)
    }
}

/// The AppKit wiring of `WindowVisibilityReader`, on a window never put on
/// screen.
@MainActor
@Suite("WindowVisibilityReader")
struct WindowVisibilityReaderTests {
    private final class Seen { var values: [Bool] = [] }

    /// Reports itself minimized without going on screen, like a window that
    /// macOS restores into the Dock at launch.
    private final class MinimizedWindow: NSWindow {
        override var isMiniaturized: Bool { true }
    }

    private func attach(minimized: Bool = false) -> (NSWindow, Seen) {
        let rect = NSRect(x: 0, y: 0, width: 100, height: 100)
        let window = minimized
            ? MinimizedWindow(contentRect: rect, styleMask: [.titled, .closable, .miniaturizable],
                              backing: .buffered, defer: true)
            : NSWindow(contentRect: rect, styleMask: [.titled, .closable],
                       backing: .buffered, defer: true)
        window.isReleasedWhenClosed = false
        let seen = Seen()
        let reader = WindowVisibilityReader.ReaderView()
        reader.onChange = { seen.values.append($0) }
        window.contentView?.addSubview(reader)
        return (window, seen)
    }

    /// Waits for the reader's deferred attach read: a block enqueued on the
    /// main queue after it runs after it.
    private func mainQueueHop() async {
        await withCheckedContinuation { c in DispatchQueue.main.async { c.resume() } }
    }

    @Test func doesNotHideAWindowNotYetOrderedFrontOnAttach() async {
        let (window, seen) = attach()
        await mainQueueHop()
        #expect(seen.values.isEmpty)
        _ = window
    }

    @Test func reportsAWindowMinimizedOnAttachAsHidden() async {
        let (window, seen) = attach(minimized: true)
        await mainQueueHop()
        #expect(seen.values == [false])
        _ = window
    }

    @Test func reportsHiddenOnClose() async {
        let (window, seen) = attach()
        await mainQueueHop()
        #expect(seen.values.isEmpty)
        window.close()
        #expect(seen.values == [false])
    }
}
