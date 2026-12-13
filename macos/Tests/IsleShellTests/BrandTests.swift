import AppKit
import XCTest
@testable import IsleShell

final class BrandTests: XCTestCase {
    func testAccentMatchesTheAtollIconAndTheWebTokens() {
        // Same values as --accent-c in web/native.css.
        XCTAssertEqual(Brand.accentHex(for: NSAppearance(named: .aqua)!), "#4F46E5")
        XCTAssertEqual(Brand.accentHex(for: NSAppearance(named: .darkAqua)!), "#38BDF8")
        XCTAssertEqual(Brand.accentHex(for: NSAppearance(named: .accessibilityHighContrastAqua)!), "#3730A3")
        XCTAssertEqual(Brand.accentHex(for: NSAppearance(named: .accessibilityHighContrastDarkAqua)!), "#7DD3FC")
    }

    func testDynamicAccentResolvesPerAppearance() {
        func resolved(_ name: NSAppearance.Name) -> NSColor {
            var out = NSColor.clear
            NSAppearance(named: name)!.performAsCurrentDrawingAppearance {
                out = Brand.accent.usingColorSpace(.sRGB)!
            }
            return out
        }
        func assertSame(_ a: NSColor, _ b: NSColor, file: StaticString = #filePath, line: UInt = #line) {
            let b = b.usingColorSpace(.sRGB)!
            XCTAssertEqual(a.redComponent, b.redComponent, accuracy: 0.002, file: file, line: line)
            XCTAssertEqual(a.greenComponent, b.greenComponent, accuracy: 0.002, file: file, line: line)
            XCTAssertEqual(a.blueComponent, b.blueComponent, accuracy: 0.002, file: file, line: line)
        }
        assertSame(resolved(.aqua), Brand.gradientBottom)  // indigo on light
        assertSame(resolved(.darkAqua), Brand.gradientTop)  // sky on dark
    }

    /// WCAG contrast of the accent against the window background it sits on: at least 3:1 for
    /// graphics like the context ring (WCAG 1.4.11), in every appearance.
    func testAccentHasEnoughContrastForGraphics() {
        func luminance(_ c: NSColor) -> Double {
            let c = c.usingColorSpace(.sRGB)!
            func lin(_ v: CGFloat) -> Double { let v = Double(v); return v <= 0.04045 ? v / 12.92 : pow((v + 0.055) / 1.055, 2.4) }
            return 0.2126 * lin(c.redComponent) + 0.7152 * lin(c.greenComponent) + 0.0722 * lin(c.blueComponent)
        }
        func ratio(_ a: NSColor, _ b: NSColor) -> Double {
            let (x, y) = (luminance(a), luminance(b))
            return (max(x, y) + 0.05) / (min(x, y) + 0.05)
        }
        let light = Brand.color(hex: "#ECECEC"), dark = Brand.color(hex: "#1E1E1E")
        XCTAssertGreaterThanOrEqual(ratio(Brand.color(hex: Brand.accentHex(for: NSAppearance(named: .aqua)!)), light), 3)
        XCTAssertGreaterThanOrEqual(ratio(Brand.color(hex: Brand.accentHex(for: NSAppearance(named: .darkAqua)!)), dark), 3)
    }
}
