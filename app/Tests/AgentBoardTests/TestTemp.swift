// SPDX-FileCopyrightText: 2026 AMP Works, LLC
// SPDX-License-Identifier: Apache-2.0

import Foundation

/// Where tests make their temp files: `$TMPDIR`, which scripts/swift-test.sh
/// points at a folder it removes even when the run is interrupted.
/// `FileManager.temporaryDirectory` and `NSTemporaryDirectory()` ignore
/// `TMPDIR`, so tests never use them (core/tests/test_app_test_defaults.py
/// enforces it).
enum TestTemp {
    static let directory = URL(
        fileURLWithPath: ProcessInfo.processInfo.environment["TMPDIR"] ?? "/tmp", isDirectory: true)
}
