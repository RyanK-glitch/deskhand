// Draws the app icon: a yellow legal-pad sheet, signed off, on a green desk blotter.
import Cocoa
let size = CGFloat(1024), image = NSImage(size: NSSize(width: size, height: size))
func color(_ hex: Int) -> NSColor { NSColor(red: CGFloat(hex >> 16 & 255) / 255, green: CGFloat(hex >> 8 & 255) / 255, blue: CGFloat(hex & 255) / 255, alpha: 1) }
image.lockFocus()
color(0x1E4A3C).setFill()
NSBezierPath(roundedRect: NSRect(x: 100, y: 100, width: 824, height: 824), xRadius: 185, yRadius: 185).fill()
let turn = NSAffineTransform()
turn.translateX(by: 512, yBy: 512); turn.rotate(byDegrees: -5); turn.translateX(by: -512, yBy: -512); turn.concat()
color(0xFFE98A).setFill()
NSBezierPath(roundedRect: NSRect(x: 300, y: 235, width: 424, height: 554), xRadius: 14, yRadius: 14).fill()
color(0xE6CB57).setFill()
for i in 0..<8 { NSRect(x: 300, y: 290 + i * 62, width: 424, height: 6).fill() }
color(0xD2564B).setFill()
NSRect(x: 372, y: 235, width: 6, height: 554).fill()
let tick = NSBezierPath()
tick.move(to: NSPoint(x: 440, y: 500)); tick.line(to: NSPoint(x: 528, y: 405)); tick.line(to: NSPoint(x: 668, y: 632))
tick.lineWidth = 52; tick.lineCapStyle = .round; tick.lineJoinStyle = .round
color(0x1E4A3C).setStroke(); tick.stroke()
image.unlockFocus()
let png = NSBitmapImageRep(data: image.tiffRepresentation!)!.representation(using: .png, properties: [:])!
try! png.write(to: URL(fileURLWithPath: CommandLine.arguments[1]))
