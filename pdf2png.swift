import Foundation
import PDFKit
import AppKit
import ImageIO
import UniformTypeIdentifiers

// Usage:
//   pdf2png <pdf> <outDir> [scale] [firstPage] [lastPage] [prefix]
//
// scale = rendering multiplier over PDF points (1.0 = 72 DPI, 4.0 ~= 288 DPI)
// Pages are 1-based and inclusive. Output files are <prefix>01.png, <prefix>02.png, ...

struct Options {
    var pdfPath: String = ""
    var outDir: String = ""
    var scale: Double = 4.0
    var first: Int = 1
    var last: Int = Int.max
    var prefix: String = "page"
}

func logErr(_ msg: String) {
    FileHandle.standardError.write((msg + "\n").data(using: .utf8)!)
}

func usage() -> Never {
    print("""
    Usage: pdf2png <pdf> <outDir> [scale] [firstPage] [lastPage] [prefix]

      pdf       path to the source PDF
      outDir    directory for the generated PNGs (created if missing)
      scale     pixel multiplier (default 4.0, i.e. ~288 DPI)
      firstPage 1-based first page to render (default 1)
      lastPage  1-based last page to render (default: last page)
      prefix    filename prefix (default "page")
    """)
    exit(1)
}

func parseOptions() -> Options {
    var o = Options()
    let args = CommandLine.arguments
    guard args.count >= 3 else { usage() }
    o.pdfPath = args[1]
    o.outDir = args[2]
    if args.count > 3, let v = Double(args[3]), v > 0 { o.scale = v }
    if args.count > 4, let v = Int(args[4]), v >= 1 { o.first = v }
    if args.count > 5, let v = Int(args[5]), v >= 1 { o.last = v }
    if args.count > 6, !args[6].isEmpty { o.prefix = args[6] }
    return o
}

/// Renders a PDF page into a full-resolution sRGB bitmap.
func render(page: PDFPage, scale: Double) -> CGImage? {
    let box = page.bounds(for: .cropBox)
    guard box.width > 0, box.height > 0 else { return nil }

    // PDF units are points; 72 points = 1 inch.
    let pixelWidth = (box.width * scale).rounded()
    let pixelHeight = (box.height * scale).rounded()
    let w = Int(pixelWidth), h = Int(pixelHeight)
    guard w > 0, h > 0 else { return nil }

    guard let ctx = CGContext(
        data: nil,
        width: w,
        height: h,
        bitsPerComponent: 8,
        bytesPerRow: 0,
        space: CGColorSpace(name: CGColorSpace.sRGB)!,
        bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue | CGBitmapInfo.byteOrder32Big.rawValue
    ) else { return nil }

    ctx.setFillColor(CGColor(red: 1, green: 1, blue: 1, alpha: 1))
    ctx.fill(CGRect(x: 0, y: 0, width: pixelWidth, height: pixelHeight))

    ctx.interpolationQuality = .high
    ctx.setAllowsAntialiasing(true)
    ctx.scaleBy(x: scale, y: scale)

    // The crop box may not start at the origin, so translate it into view space.
    ctx.translateBy(x: -box.origin.x, y: -box.origin.y)
    page.draw(with: .cropBox, to: ctx)

    return ctx.makeImage()
}

/// Writes a CGImage to disk as a PNG.
func writePNG(_ image: CGImage, to url: URL, dpi: Double) -> Bool {
    let dest = CGImageDestinationCreateWithURL(
        url as CFURL, UTType.png.identifier as CFString, 1, nil
    )
    guard let dest else {
        logErr("error: cannot create image destination for \(url.path)")
        return false
    }
    CGImageDestinationAddImage(dest, image, [
        // PDF points are 1/72", so the effective resolution is scale * 72 DPI.
        "DPIWidth": dpi,
        "DPIHeight": dpi
    ] as CFDictionary)
    let ok = CGImageDestinationFinalize(dest)
    if !ok {
        logErr("error: finalize failed for \(url.path)")
    }
    return ok
}

func human(_ bytes: Int) -> String {
    let f = ByteCountFormatter()
    f.countStyle = .file
    return f.string(fromByteCount: Int64(bytes))
}

let opts = parseOptions()
let pdfURL = URL(fileURLWithPath: opts.pdfPath)

guard FileManager.default.fileExists(atPath: pdfURL.path) else {
    logErr("error: no such file: \(pdfURL.path)")
    exit(2)
}

guard let doc = PDFDocument(url: pdfURL) else {
    logErr("error: cannot open PDF: \(pdfURL.path)")
    exit(2)
}

let outDirURL = URL(fileURLWithPath: opts.outDir, isDirectory: true)
do {
    try FileManager.default.createDirectory(at: outDirURL, withIntermediateDirectories: true)
} catch {
    logErr("error: cannot create output dir: \(error.localizedDescription)")
    exit(2)
}

let total = doc.pageCount
let first = max(1, opts.first)
let last = min(opts.last, total)

if first > total {
    logErr("error: firstPage \(first) exceeds page count \(total)")
    exit(2)
}

print("PDF: \(pdfURL.lastPathComponent)  pages: \(total)  scale: \(opts.scale)x")
print("Rendering pages \(first)...\(last) -> \(outDirURL.path)")
fflush(stdout)

var failures = 0
for pageIndex in (first - 1)..<last {
    guard let page = doc.page(at: pageIndex) else {
        logErr("error: no page at index \(pageIndex)")
        failures += 1
        continue
    }
    guard let image = render(page: page, scale: opts.scale) else {
        logErr("error: failed to render page \(pageIndex + 1)")
        failures += 1
        continue
    }

    let name = String(format: "%@%02d.png", opts.prefix, pageIndex + 1)
    let outURL = outDirURL.appendingPathComponent(name)
    guard writePNG(image, to: outURL, dpi: opts.scale * 72.0) else {
        logErr("error: failed to write \(outURL.path)")
        failures += 1
        continue
    }

    let attrs = try? FileManager.default.attributesOfItem(atPath: outURL.path)
    let bytes = (attrs?[.size] as? Int) ?? 0
    print(String(format: "  %@  %d x %d  %@", name, image.width, image.height, human(bytes)))
    fflush(stdout)
}

print(failures == 0
    ? "Done: \(last - first + 1) page(s) exported."
    : "Done with \(failures) failure(s).")
if failures > 0 { exit(1) }
