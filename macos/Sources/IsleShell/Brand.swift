import AppKit

/// Isle's brand colours, taken from the Atoll app icon (assets/logo/source/make_icons.py).
/// They match the page's tokens in web/native.css, so the native toolbar and the web content
/// share one accent: indigo on light, sky on dark, each a step stronger with Increase Contrast.
enum Brand {
    /// The icon's gradient, top to bottom.
    static let gradientTop = NSColor(srgbRed: 0x38 / 255, green: 0xBD / 255, blue: 0xF8 / 255, alpha: 1)
    static let gradientBottom = NSColor(srgbRed: 0x4F / 255, green: 0x46 / 255, blue: 0xE5 / 255, alpha: 1)

    /// The accent for this appearance, as a hex string (also what `accent` resolves to).
    static func accentHex(for appearance: NSAppearance) -> String {
        switch appearance.bestMatch(from: [
            .aqua, .darkAqua, .accessibilityHighContrastAqua, .accessibilityHighContrastDarkAqua,
        ]) {
        case .darkAqua: "#38BDF8"
        case .accessibilityHighContrastDarkAqua: "#7DD3FC"
        case .accessibilityHighContrastAqua: "#3730A3"
        default: "#4F46E5"
        }
    }

    /// A dynamic colour: it resolves when drawn, so it follows light, dark and Increase Contrast.
    static let accent = NSColor(name: "IsleAccent") { appearance in
        color(hex: accentHex(for: appearance))
    }

    static func color(hex: String) -> NSColor {
        let v = UInt32(hex.dropFirst(), radix: 16) ?? 0
        return NSColor(
            srgbRed: CGFloat((v >> 16) & 0xFF) / 255,
            green: CGFloat((v >> 8) & 0xFF) / 255,
            blue: CGFloat(v & 0xFF) / 255,
            alpha: 1
        )
    }
}
