// SPDX-FileCopyrightText: 2026 AMP Works, LLC
// SPDX-License-Identifier: Apache-2.0

// Draws AgentBoard's app icon and writes it as an .icns file:
//
//   swift scripts/make-app-icon.swift [OUT.icns]     (default app/Resources/AppIcon.icns)
//
// Run it only to change the look, then commit the .icns: builds just copy that
// file. Every shape is drawn here; SF Symbols may not be used in app icons.
import AppKit

// The geometry, on a 1024 canvas with its origin at the bottom left. The dark
// square is where macOS's icon grid has it.
let plate = CGRect(x: 100, y: 100, width: 824, height: 824)
let plateRadius: CGFloat = 185
let dotX: CGFloat = 220, dotSize: CGFloat = 110
let barX: CGFloat = 390, barHeight: CGFloat = 80

func color(_ red: CGFloat, _ green: CGFloat, _ blue: CGFloat, _ alpha: CGFloat = 1) -> CGColor {
    CGColor(srgbRed: red, green: green, blue: blue, alpha: alpha)
}

// Fixed values near the app's needs-you red, review teal and running green, not
// the system colors, which change with the Mac's appearance.
let rows: [(center: CGFloat, dot: CGColor, barWidth: CGFloat)] = [
    (702, color(1.00, 0.27, 0.23), 410),
    (512, color(0.25, 0.78, 0.85), 300),
    (322, color(0.20, 0.82, 0.35), 360),
]
let barColor = color(1, 1, 1, 0.92)
let plateTop = color(0.22, 0.26, 0.36)
let plateBottom = color(0.09, 0.11, 0.17)
let sRGB = CGColorSpace(name: CGColorSpace.sRGB)!

func fail(_ message: String) -> Never {
    FileHandle.standardError.write(Data("error: \(message)\n".utf8))
    exit(1)
}

func png(pixels: Int) -> Data {
    guard let context = CGContext(data: nil, width: pixels, height: pixels, bitsPerComponent: 8,
                                  bytesPerRow: 0, space: sRGB,
                                  bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)
    else { fail("could not make a \(pixels) px canvas") }
    context.scaleBy(x: CGFloat(pixels) / 1024, y: CGFloat(pixels) / 1024)

    context.saveGState()
    context.addPath(CGPath(roundedRect: plate, cornerWidth: plateRadius, cornerHeight: plateRadius,
                           transform: nil))
    context.clip()
    let gradient = CGGradient(colorsSpace: sRGB, colors: [plateTop, plateBottom] as CFArray,
                              locations: [0, 1])!
    context.drawLinearGradient(gradient, start: CGPoint(x: 0, y: plate.maxY),
                               end: CGPoint(x: 0, y: plate.minY), options: [])
    context.restoreGState()

    for row in rows {
        context.setFillColor(row.dot)
        context.fillEllipse(in: CGRect(x: dotX, y: row.center - dotSize / 2,
                                       width: dotSize, height: dotSize))
        let bar = CGRect(x: barX, y: row.center - barHeight / 2,
                         width: row.barWidth, height: barHeight)
        context.setFillColor(barColor)
        context.addPath(CGPath(roundedRect: bar, cornerWidth: bar.height / 2,
                               cornerHeight: bar.height / 2, transform: nil))
        context.fillPath()
    }

    guard let image = context.makeImage(),
          let data = NSBitmapImageRep(cgImage: image).representation(using: .png, properties: [:])
    else { fail("could not encode the \(pixels) px image") }
    return data
}

let arguments = CommandLine.arguments.dropFirst()
guard arguments.count <= 1, arguments.first?.hasPrefix("-") != true else {
    fail("usage: swift scripts/make-app-icon.swift [OUT.icns]")
}
let output = arguments.first.map { URL(fileURLWithPath: $0) }
    ?? URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
        .appendingPathComponent("app/Resources/AppIcon.icns")

let files = FileManager.default
let work = files.temporaryDirectory.appendingPathComponent("agentboard-icon-\(UUID().uuidString)")
let iconset = work.appendingPathComponent("AppIcon.iconset")
do {
    defer { try? files.removeItem(at: work) }
    try files.createDirectory(at: iconset, withIntermediateDirectories: true)
    for points in [16, 32, 128, 256, 512] {
        // No 1x images at 16 and 32 pt: with them, macOS 27 shows a shrunken icon on a
        // gray plate at those sizes on a non-Retina display (a Retina one looks fine).
        // Without them it scales a larger image down cleanly.
        if points >= 128 {
            try png(pixels: points).write(to: iconset.appendingPathComponent("icon_\(points)x\(points).png"))
        }
        try png(pixels: points * 2).write(to: iconset.appendingPathComponent("icon_\(points)x\(points)@2x.png"))
    }
    try files.createDirectory(at: output.deletingLastPathComponent(), withIntermediateDirectories: true)
    let iconutil = Process()
    iconutil.executableURL = URL(fileURLWithPath: "/usr/bin/iconutil")
    iconutil.arguments = ["-c", "icns", "-o", output.path, iconset.path]
    try iconutil.run()
    iconutil.waitUntilExit()
    guard iconutil.terminationStatus == 0 else {
        try? files.removeItem(at: work)
        fail("iconutil exited \(iconutil.terminationStatus)")
    }
} catch {
    fail(error.localizedDescription)
}
print("wrote \(output.path)")
