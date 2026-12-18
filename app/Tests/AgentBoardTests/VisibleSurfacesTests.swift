// SPDX-FileCopyrightText: 2026 AMP Works, LLC
// SPDX-License-Identifier: Apache-2.0

import Testing
@testable import AgentBoard

@Suite("VisibleSurfaces")
struct VisibleSurfacesTests {
    @Test func startsHidden() {
        #expect(!VisibleSurfaces().any)
    }

    @Test func aRepeatedDisappearDoesNotHideAnotherSurface() {
        var s = VisibleSurfaces()
        s.set(.popover, visible: true)
        s.set(.dashboard, visible: true)
        s.set(.dashboard, visible: false)
        s.set(.dashboard, visible: false)
        #expect(s.any)
        s.set(.popover, visible: false)
        #expect(!s.any)
    }

    @Test func aRepeatedAppearNeedsOneDisappear() {
        var s = VisibleSurfaces()
        s.set(.dashboard, visible: true)
        s.set(.dashboard, visible: true)
        s.set(.dashboard, visible: false)
        #expect(!s.any)
    }
}
