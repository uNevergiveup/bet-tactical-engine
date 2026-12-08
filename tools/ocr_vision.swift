// OCR local con Vision de macOS (sin red, sin coste). Uso: swift tools/ocr_vision.swift <imagen> [...]
// Imprime una línea JSON por texto reconocido: {"file", "text", "x", "y", "w", "h", "conf"}.
// Coordenadas normalizadas 0-1 con origen arriba a la izquierda. Lo usa tools/xi_manual.py.
import Foundation
import Vision
import AppKit

for path in CommandLine.arguments.dropFirst() {
    guard let image = NSImage(contentsOfFile: path),
          let cg = image.cgImage(forProposedRect: nil, context: nil, hints: nil) else {
        FileHandle.standardError.write("NO_SE_PUEDE_LEER:\(path)\n".data(using: .utf8)!)
        continue
    }
    let request = VNRecognizeTextRequest()
    request.recognitionLevel = .accurate
    request.usesLanguageCorrection = false
    request.recognitionLanguages = ["es-ES", "pt-BR", "en-US", "fr-FR", "de-DE", "it-IT"]
    let handler = VNImageRequestHandler(cgImage: cg, options: [:])
    do { try handler.perform([request]) } catch {
        FileHandle.standardError.write("OCR_ERROR:\(path):\(error)\n".data(using: .utf8)!)
        continue
    }
    for obs in request.results ?? [] {
        guard let top = obs.topCandidates(1).first else { continue }
        let b = obs.boundingBox
        let row: [String: Any] = ["file": path, "text": top.string, "x": b.minX, "y": 1.0 - b.maxY,
                                  "w": b.width, "h": b.height, "conf": top.confidence]
        if let data = try? JSONSerialization.data(withJSONObject: row),
           let line = String(data: data, encoding: .utf8) { print(line) }
    }
}
