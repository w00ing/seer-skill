// One bounded ScreenCaptureKit stream, one window, no display or audio fallback.
// Only the main queue touches the stream history. Never retain an IOSurface.
import AppKit
import ScreenCaptureKit
import ImageIO
import UniformTypeIdentifiers

private struct LiveError: Error {
    let code: String
    let message: String
    init(_ code: String, _ message: String) {
        self.code = code
        self.message = message
    }
}

private func finish(_ fields: [String: Any], error: LiveError? = nil) -> Never {
    var result = fields
    result["schema_version"] = 1
    result["source"] = "ScreenCaptureKit"
    result["status"] = error == nil ? "pass" : "error"
    if let error {
        result["error"] = ["code": error.code, "message": error.message]
    }
    do {
        let data = try JSONSerialization.data(withJSONObject: result, options: [.sortedKeys])
        FileHandle.standardOutput.write(data)
        FileHandle.standardOutput.write(Data([10]))
    } catch {
        fputs("error: could not encode live observations\n", stderr)
        exit(2)
    }
    exit(error == nil ? 0 : 2)
}

private struct Options: Decodable {
    let windowID: UInt32
    let durationMS: Int
    let threshold: Double
    let regions: [[Double]]
    let saveFrames: Bool
    let events: Bool
    let axEvents: Bool
}

// Optional, window-scoped hints only. A receipt time is never a frame time.
// Do not request AX access or read any title, text or control value in callbacks.
private final class LiveHints {
    private var observer: AXObserver?
    private var target: AXUIElement?
    private var registered: [String] = []
    private var signals: [(UInt64, String)] = []
    private var truncated = false

    init(windowID: UInt32, pid: pid_t) {
        guard AXIsProcessTrusted(), let element = liveAXTarget(windowID: windowID, pid: pid) else { return }
        target = element
        let callback: AXObserverCallback = { _, element, name, context in
            guard let context else { return }
            let hints = Unmanaged<LiveHints>.fromOpaque(context).takeUnretainedValue()
            guard let target = hints.target, CFEqual(element, target) else { return }
            if hints.signals.count < 128 {
                hints.signals.append((mach_absolute_time(), name as String))
            } else {
                hints.truncated = true
            }
        }
        guard AXObserverCreate(pid, callback, &observer) == .success, let observer else { return }
        for name in [kAXTitleChangedNotification, kAXLayoutChangedNotification,
                     kAXValueChangedNotification, kAXMovedNotification, kAXResizedNotification] {
            let status = AXObserverAddNotification(observer, element, name as CFString,
                                                   Unmanaged.passUnretained(self).toOpaque())
            if status == .success { registered.append(name) }
        }
        CFRunLoopAddSource(CFRunLoopGetMain(), AXObserverGetRunLoopSource(observer), .defaultMode)
    }

    func stop() {
        if let observer {
            CFRunLoopRemoveSource(CFRunLoopGetMain(), AXObserverGetRunLoopSource(observer), .defaultMode)
        }
    }

    func summary(start: UInt64, timebase: Double) -> [String: Any] {
        let events: [[String: Any]] = signals.compactMap { stamp, name in
            guard stamp >= start else { return nil }
            return ["notification": name, "received_ms": Double(stamp - start) * timebase / 1000]
        }
        return ["registered": registered, "events": events, "truncated": truncated]
    }
}

private struct Region {
    let x, y, width, height: Int
    var pixels: Int { width * height }
    var rect: [Int] { [x, y, width, height] }

    init(_ points: [Double], scale: Double, width: Int, height: Int) throws {
        guard points.count == 4, points.allSatisfy({ $0.isFinite && $0 >= 0 }),
              points[2] > 0, points[3] > 0,
              (points[0] + points[2]) * scale <= Double(width),
              (points[1] + points[3]) * scale <= Double(height) else {
            throw LiveError("invalid_arguments", "live regions must fit inside the window")
        }
        x = Int(floor(points[0] * scale))
        y = Int(floor(points[1] * scale))
        self.width = Int(ceil((points[0] + points[2]) * scale)) - x
        self.height = Int(ceil((points[1] + points[3]) * scale)) - y
        guard self.width > 0, self.height > 0 else {
            throw LiveError("invalid_arguments", "empty live region")
        }
    }

    // Copy just the selected pixels, excluding any row padding.
    func read(_ base: UnsafePointer<UInt32>, stride: Int) -> [UInt32] {
        var pixels = [UInt32](repeating: 0, count: self.pixels)
        pixels.withUnsafeMutableBufferPointer { dst in
            for row in 0..<height {
                (dst.baseAddress! + row * width).update(from: base + (y + row) * stride + x, count: width)
            }
        }
        return pixels
    }

    func save(_ pixels: [UInt32], path: String) throws {
        let data = pixels.withUnsafeBytes { Data($0) }
        let bitmap = CGBitmapInfo.byteOrder32Little.rawValue | CGImageAlphaInfo.premultipliedFirst.rawValue
        let url = URL(fileURLWithPath: path)
        guard let provider = CGDataProvider(data: data as CFData),
              let image = CGImage(width: width, height: height, bitsPerComponent: 8, bitsPerPixel: 32,
                                  bytesPerRow: width * 4, space: CGColorSpaceCreateDeviceRGB(),
                                  bitmapInfo: CGBitmapInfo(rawValue: bitmap), provider: provider, decode: nil,
                                  shouldInterpolate: false, intent: .defaultIntent),
              let target = CGImageDestinationCreateWithURL(url as CFURL, UTType.png.identifier as CFString, 1, nil)
        else { throw LiveError("filesystem_error", "could not prepare live evidence") }
        CGImageDestinationAddImage(target, image, nil)
        guard CGImageDestinationFinalize(target) else {
            throw LiveError("filesystem_error", "could not write live evidence")
        }
    }
}

private func differences(_ left: [UInt32], _ right: [UInt32]) -> Int {
    var count = 0
    for i in left.indices where left[i] != right[i] { count += 1 }
    return count
}

@available(macOS 14.0, *)
private final class Observer: NSObject, SCStreamOutput, SCStreamDelegate {
    let options: Options
    let pid: pid_t
    let width, height: Int
    let scale: Double
    let regions: [Region]
    let timebase: Double
    private var stream: SCStream?
    private var hints: LiveHints?
    private var timer: Timer?
    private var start: UInt64?
    private var stopped = false
    private var samples: [[Int]] = []
    private var initial: [[UInt32]] = []
    private var previous: [[UInt32]] = []
    private var focus: [[UInt32]]?
    private var focusIndex: Int?
    private var previousState = 0

    init(_ options: Options, window: SCWindow, filter: SCContentFilter) throws {
        guard let owner = window.owningApplication else {
            throw LiveError("window_unavailable", "live window has no owner")
        }
        self.options = options
        pid = owner.processID
        var tb = mach_timebase_info_data_t()
        mach_timebase_info(&tb)
        timebase = Double(tb.numer) / Double(tb.denom) / 1_000
        let scale = Double(filter.pointPixelScale)
        let size = filter.contentRect.size
        guard scale.isFinite, scale >= 1, scale <= 4, size.width > 0, size.height > 0,
              size.width * scale <= 16384, size.height * scale <= 16384 else {
            throw LiveError("window_unavailable", "unsupported live window dimensions")
        }
        self.scale = scale
        let w = Int((size.width * scale).rounded()), h = Int((size.height * scale).rounded())
        guard w > 0, h > 0, w * h <= 12_000_000 else {
            throw LiveError("invalid_arguments", "live capture supports windows up to 12 million pixels")
        }
        width = w
        height = h
        let selection = options.regions.isEmpty ? [[0, 0, size.width, size.height]] : options.regions
        regions = try selection.map { try Region($0, scale: scale, width: w, height: h) }
        if regions.count == 2 {
            let a = regions[0], b = regions[1]
            guard a.x + a.width <= b.x || b.x + b.width <= a.x ||
                    a.y + a.height <= b.y || b.y + b.height <= a.y else {
                throw LiveError("invalid_arguments", "live transition regions must not overlap")
            }
        }
    }

    private func visible() -> Bool {
        guard let windows = CGWindowListCopyWindowInfo(.optionIncludingWindow, options.windowID) as? [[String: Any]],
              let info = windows.first,
              info[kCGWindowNumber as String] as? UInt32 == options.windowID,
              info[kCGWindowOwnerPID as String] as? pid_t == pid,
              info[kCGWindowIsOnscreen as String] as? Bool == true,
              info[kCGWindowLayer as String] as? Int == 0,
              (info[kCGWindowAlpha as String] as? Double ?? 0) > 0,
              let bounds = info[kCGWindowBounds as String] as? [String: Double],
              let w = bounds["Width"], let h = bounds["Height"] else { return false }
        return abs(w * scale - Double(width)) < 0.5 && abs(h * scale - Double(height)) < 0.5
    }

    func run(_ filter: SCContentFilter) throws {
        guard visible() else { throw LiveError("window_unavailable", "live window is unavailable") }
        if options.axEvents {
            hints = LiveHints(windowID: options.windowID, pid: pid)
        }
        let config = SCStreamConfiguration()
        config.width = width
        config.height = height
        config.minimumFrameInterval = CMTime(value: 1, timescale: 60)
        config.pixelFormat = kCVPixelFormatType_32BGRA
        config.queueDepth = 4
        config.showsCursor = false
        config.ignoreShadowsSingleWindow = true
        config.capturesAudio = false
        let capture = SCStream(filter: filter, configuration: config, delegate: self)
        stream = capture
        try capture.addStreamOutput(self, type: .screen, sampleHandlerQueue: .main)
        let requested = mach_absolute_time()
        timer = Timer.scheduledTimer(withTimeInterval: 0.05, repeats: true) { [self] _ in
            guard visible() else { stop("window_unavailable"); return }
            let elapsed = Double(mach_absolute_time() - (start ?? requested)) * timebase
            if start == nil {
                if elapsed > 5_000_000 { stop("no_frames") }
            } else if elapsed > Double(options.durationMS + 500) * 1000 {
                stop("incomplete_stream")
            }
        }
        capture.startCapture { error in
            if error != nil {
                DispatchQueue.main.async { self.stop("stream_start_failed") }
            }
        }
    }

    func stream(_ stream: SCStream, didStopWithError error: Error) {
        DispatchQueue.main.async { self.stop(self.visible() ? "stream_stopped" : "window_unavailable") }
    }

    func stream(_ stream: SCStream, didOutputSampleBuffer buffer: CMSampleBuffer, of type: SCStreamOutputType) {
        guard !stopped, type == .screen else { return }
        guard buffer.isValid,
              let metadata = CMSampleBufferGetSampleAttachmentsArray(buffer, createIfNecessary: false)
                as? [[SCStreamFrameInfo: Any]],
              let info = metadata.first,
              let raw = info[.status] as? Int, let status = SCFrameStatus(rawValue: raw)
        else { stop("invalid_frame"); return }
        if start == nil && (status == .idle || status == .started) { return }
        guard status == .complete || status == .idle,
              let stamp = info[.displayTime] as? UInt64, stamp > 0, stamp >= (start ?? 0),
              stamp <= mach_absolute_time() else { stop(visible() ? "incomplete_frame" : "window_unavailable"); return }
        if start == nil { start = stamp }
        let micros = Int((Double(stamp - start!) * timebase).rounded())
        guard samples.count < 4096 else { stop("sample_limit"); return }
        if status == .idle {
            // An explicit idle signal confirms no redraw. Silence is never idle.
            samples.append([micros])
        } else {
            // A closing window can deliver a final blank IOSurface marked complete.
            guard visible() else { stop("window_unavailable"); return }
            guard let image = buffer.imageBuffer,
                  CVPixelBufferGetWidth(image) == width, CVPixelBufferGetHeight(image) == height,
                  CVPixelBufferGetPixelFormatType(image) == kCVPixelFormatType_32BGRA,
                  let frameScale = info[.scaleFactor] as? Double, frameScale == scale,
                  let contentScale = info[.contentScale] as? Double, contentScale == 1,
                  let content = info[.contentRect] as? [String: Double],
                  content["X"] == 0, content["Y"] == 0,
                  content["Width"] == Double(width) / scale, content["Height"] == Double(height) / scale,
                  CVPixelBufferLockBaseAddress(image, .readOnly) == kCVReturnSuccess
            else { stop("frame_geometry_changed"); return }
            defer { CVPixelBufferUnlockBaseAddress(image, .readOnly) }
            guard let base = CVPixelBufferGetBaseAddress(image)?.assumingMemoryBound(to: UInt32.self) else {
                stop("invalid_frame"); return
            }
            let stride = CVPixelBufferGetBytesPerRow(image) / 4
            let frame = regions.map { $0.read(base, stride: stride) }
            if initial.isEmpty {
                initial = frame
                previous = frame
                fputs("seer live: observing window \(options.windowID)\n", stderr)
            }
            var row = [micros]
            var state = 0
            var significant = false
            for i in regions.indices {
                let changed = differences(frame[i], initial[i])
                let delta = differences(frame[i], previous[i])
                let limit = options.threshold * Double(regions[i].pixels)
                if Double(changed) * 100 > limit { state |= 1 << i }
                if Double(delta) * 100 > limit { significant = true }
                row += [changed, delta]
            }
            if state == 1 && focusIndex == nil {
                focusIndex = samples.count
                if options.saveFrames { focus = frame }
            }
            if options.events && (significant || state != previousState) {
                let counts = regions.indices.map { row[1 + 2 * $0] }
                fputs("seer live: \(micros) us, pixels from start \(counts)\n", stderr)
            }
            samples.append(row)
            previous = frame
            previousState = state
        }
        if micros >= options.durationMS * 1000 { stop(visible() ? nil : "window_unavailable") }
    }

    private func stop(_ issue: String?) {
        guard !stopped else { return }
        stopped = true
        hints?.stop()
        timer?.invalidate()
        timer = nil
        stream?.stopCapture { _ in
            DispatchQueue.main.async { self.publish(issue) }
        }
    }

    private func publish(_ issue: String?) {
        fputs("seer live: stopped window \(options.windowID)\n", stderr)
        if initial.isEmpty {
            let code = issue == "window_unavailable" ? "window_unavailable" : "insufficient_evidence"
            finish([:], error: LiveError(code, "no usable live frame (\(issue ?? "empty"))"))
        }
        var result: [String: Any] = [
            "window_id": options.windowID, "width": width, "height": height,
            "scale": scale, "regions": regions.map(\.rect), "samples": samples,
        ]
        if let hints, let start { result["accessibility"] = hints.summary(start: start, timebase: timebase) }
        if let issue { result["issue"] = issue }
        if let index = focusIndex { result["focus_index"] = index }
        if options.saveFrames {
            do {
                for (name, frame) in [("first", initial), ("event", focus ?? []), ("last", previous)] {
                    for i in frame.indices { try regions[i].save(frame[i], path: "\(name)-\(i).png") }
                }
            } catch { finish([:], error: LiveError("filesystem_error", "could not save live evidence")) }
        }
        finish(result)
    }
}

func runLive(_ arguments: [String]) {
    guard #available(macOS 14.0, *) else {
        finish([:], error: LiveError("platform_unsupported", "live capture requires macOS 14 or later"))
    }
    guard arguments.count == 1,
          let options = try? JSONDecoder().decode(Options.self, from: Data(arguments[0].utf8)),
          options.windowID > 0, (250...30000).contains(options.durationMS),
          (0..<100).contains(options.threshold), options.regions.count <= 2 else {
        finish([:], error: LiveError("invalid_arguments", "invalid live worker options"))
    }
    guard CGPreflightScreenCaptureAccess() else {
        finish([:], error: LiveError("screen_recording_required", "live capture requires Screen Recording access"))
    }
    _ = NSApplication.shared
    NSApplication.shared.setActivationPolicy(.prohibited)
    SCShareableContent.getExcludingDesktopWindows(true, onScreenWindowsOnly: true) { content, error in
        DispatchQueue.main.async {
            guard let window = content?.windows.first(where: {
                $0.windowID == options.windowID && $0.isOnScreen && $0.windowLayer == 0
            }) else {
                finish([:], error: LiveError("window_unavailable", "live requires the exact visible window ID"))
            }
            do {
                let filter = SCContentFilter(desktopIndependentWindow: window)
                let observer = try Observer(options, window: window, filter: filter)
                try observer.run(filter)
            } catch let error as LiveError {
                finish([:], error: error)
            } catch {
                finish([:], error: LiveError("subprocess_failed", "could not start live capture"))
            }
        }
    }
    RunLoop.main.run()
}
