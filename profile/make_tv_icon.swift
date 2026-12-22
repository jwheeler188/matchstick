// Draws the Android TV (Matchstick) profile icons: a slim TV on a stand with a lit match on its
// screen (Sony), or with "box", a small streaming box with a lit match behind it (SHIELD).
// Writes an .iconset, which iconutil turns into the .icns Blueprint imports.
//   swift make_tv_icon.swift <out.iconset> [box]
import AppKit

let box = CommandLine.arguments.count > 2 && CommandLine.arguments[2] == "box"

func drawTV(_ s: CGFloat) {
    // Stand: a low foot under the middle
    NSColor(calibratedWhite: 0.18, alpha: 1).setFill()
    NSBezierPath(roundedRect: NSRect(x: 44 * s, y: 18 * s, width: 40 * s, height: 5 * s),
                 xRadius: 2.5 * s, yRadius: 2.5 * s).fill()
    NSBezierPath(rect: NSRect(x: 60 * s, y: 22 * s, width: 8 * s, height: 10 * s)).fill()

    // Panel and screen
    let panel = NSRect(x: 6 * s, y: 30 * s, width: 116 * s, height: 72 * s)
    NSColor(calibratedWhite: 0.08, alpha: 1).setFill()
    NSBezierPath(roundedRect: panel, xRadius: 4 * s, yRadius: 4 * s).fill()
    let screen = panel.insetBy(dx: 3 * s, dy: 3 * s)
    NSGradient(starting: NSColor(calibratedRed: 0.05, green: 0.16, blue: 0.36, alpha: 1),
               ending: NSColor(calibratedRed: 0.10, green: 0.45, blue: 0.62, alpha: 1))!
        .draw(in: NSBezierPath(rect: screen), angle: 60)
}

func drawBox(_ s: CGFloat) {
    // A low streaming box: feet, body with a light top edge, and a green status light
    NSColor(calibratedWhite: 0.05, alpha: 1).setFill()
    for x in [20.0, 96.0] {
        NSBezierPath(rect: NSRect(x: CGFloat(x) * s, y: 16 * s, width: 12 * s, height: 5 * s)).fill()
    }
    let body = NSRect(x: 8 * s, y: 20 * s, width: 112 * s, height: 30 * s)
    NSGradient(starting: NSColor(calibratedWhite: 0.10, alpha: 1),
               ending: NSColor(calibratedWhite: 0.30, alpha: 1))!
        .draw(in: NSBezierPath(roundedRect: body, xRadius: 5 * s, yRadius: 5 * s), angle: 90)
    NSColor(calibratedRed: 0.35, green: 0.85, blue: 0.35, alpha: 1).setFill()
    NSBezierPath(roundedRect: NSRect(x: 88 * s, y: 32 * s, width: 20 * s, height: 5 * s),
                 xRadius: 2.5 * s, yRadius: 2.5 * s).fill()
}

func draw(_ px: Int) -> NSBitmapImageRep {
    let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: px, pixelsHigh: px, bitsPerSample: 8,
                               samplesPerPixel: 4, hasAlpha: true, isPlanar: false,
                               colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0)!
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
    let s = CGFloat(px) / 128.0              // drawn on a 128 x 128 grid

    if box { drawBox(s) } else { drawTV(s) }

    // The match: a wooden stick with a red head and a flame
    let tilt = NSAffineTransform()
    tilt.translateX(by: 64 * s, yBy: (box ? 76 : 64) * s)
    tilt.rotate(byDegrees: -18)
    if box { tilt.scale(by: 1.25) }
    tilt.concat()
    NSColor(calibratedRed: 0.93, green: 0.80, blue: 0.55, alpha: 1).setFill()
    NSBezierPath(roundedRect: NSRect(x: -3 * s, y: -26 * s, width: 6 * s, height: 34 * s),
                 xRadius: 1.5 * s, yRadius: 1.5 * s).fill()
    NSColor(calibratedRed: 0.78, green: 0.12, blue: 0.10, alpha: 1).setFill()
    NSBezierPath(ovalIn: NSRect(x: -5 * s, y: 5 * s, width: 10 * s, height: 10 * s)).fill()
    let flame = NSBezierPath()
    flame.move(to: NSPoint(x: 0, y: 34 * s))
    flame.curve(to: NSPoint(x: 0, y: 12 * s), controlPoint1: NSPoint(x: 13 * s, y: 22 * s),
                controlPoint2: NSPoint(x: 9 * s, y: 12 * s))
    flame.curve(to: NSPoint(x: 0, y: 34 * s), controlPoint1: NSPoint(x: -9 * s, y: 12 * s),
                controlPoint2: NSPoint(x: -11 * s, y: 24 * s))
    NSColor(calibratedRed: 1.0, green: 0.62, blue: 0.10, alpha: 1).setFill()
    flame.fill()
    let core = NSBezierPath()
    core.move(to: NSPoint(x: 0, y: 26 * s))
    core.curve(to: NSPoint(x: 0, y: 14 * s), controlPoint1: NSPoint(x: 6 * s, y: 19 * s),
               controlPoint2: NSPoint(x: 4 * s, y: 14 * s))
    core.curve(to: NSPoint(x: 0, y: 26 * s), controlPoint1: NSPoint(x: -4 * s, y: 14 * s),
               controlPoint2: NSPoint(x: -5 * s, y: 20 * s))
    NSColor(calibratedRed: 1.0, green: 0.92, blue: 0.55, alpha: 1).setFill()
    core.fill()

    NSGraphicsContext.restoreGraphicsState()
    return rep
}

let out = CommandLine.arguments[1]
try? FileManager.default.createDirectory(atPath: out, withIntermediateDirectories: true)
for (name, px) in [("16x16", 16), ("16x16@2x", 32), ("32x32", 32), ("32x32@2x", 64),
                   ("128x128", 128), ("128x128@2x", 256), ("256x256", 256), ("256x256@2x", 512),
                   ("512x512", 512)] {
    let png = draw(px).representation(using: .png, properties: [:])!
    try! png.write(to: URL(fileURLWithPath: "\(out)/icon_\(name).png"))
}
