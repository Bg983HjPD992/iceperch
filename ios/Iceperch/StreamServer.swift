import Foundation
import Network
import IceperchProtocol

/// The phone side of PROTOCOL.md: a TCP server on port 7341 that serves one laptop at a time.
///
/// It listens on the loopback interface only. usbmuxd delivers the laptop's USB connection to the
/// phone's loopback, so that is all v1 needs, and it keeps the unencrypted stream (and the Local Network
/// prompt) off Wi-Fi until the pairing/encryption layer from SPEC.md exists.
///
/// Known limit (stated in PRIVACY.md): loopback is shared by every app on the phone, and connections are
/// not authenticated, so another app running in the background could connect here while Iceperch is open.
/// The pairing layer closes this; until then the listener only exists while the app is on screen.
///
/// All state lives on `queue`; the public methods may be called from any thread.
final class StreamServer: @unchecked Sendable {
    enum State: Equatable, Sendable {
        case stopped
        case waiting                 // listening, no laptop
        /// `viewing`: an app on the laptop has the camera open (between RESUME and PAUSE). Always true with
        /// a laptop that never pauses (older than rev 2): video is going out, so say so.
        case connected(rttMs: Double?, viewing: Bool)
        case failed(String)          // listener could not start; retrying
    }

    /// The HELLO/FORMAT contents, read on every new connection.
    var formatInfo: @Sendable () -> FormatInfo
    /// Also called when a laptop connects: its first frame must be a keyframe.
    var onKeyframeRequest: @Sendable () -> Void = {}
    /// CLIENT from the laptop (PROTOCOL.md). Also called with the defaults when a laptop connects, so a
    /// laptop that never sends CLIENT (an older one) gets BT.709.
    var onClient: @Sendable (ClientInfo) -> Void = { _ in }
    var onStateChange: @Sendable (State) -> Void = { _ in }

    private let queue = DispatchQueue(label: "iceperch.server", qos: .userInteractive)
    private var listener: NWListener?
    /// A cancelled listener that has not reached `.cancelled` yet. A new one is not created until it has,
    /// or the new bind to 7341 can fail and leave the listener stuck in `.waiting` (seen after a swipe-up).
    private var closingListener: NWListener?
    private var closingSince = Date.distantPast
    private var client: Client?
    private var running = false
    private let connectedLock = NSLock()
    private var _hasClient = false
    private var _paused = false

    /// Whether a laptop is connected; safe from any thread (the camera checks it per frame).
    var hasClient: Bool { connectedLock.withLock { _hasClient } }
    /// The laptop sent PAUSE: nobody is watching, encode nothing (the camera keeps running). Any thread.
    var isPaused: Bool { connectedLock.withLock { _paused } }
    /// Encode and send video: a laptop is connected and has not paused us.
    var wantsVideo: Bool { connectedLock.withLock { _hasClient && !_paused } }
    private func setHasClient(_ value: Bool) { connectedLock.withLock { _hasClient = value; _paused = false } }
    private func setPaused(_ value: Bool) { connectedLock.withLock { _paused = value } }
    private var viewing = true
    private var rttMs: Double?
    private var state: State = .stopped {
        didSet { if state != oldValue { let s = state; onStateChange(s) } }
    }

    init(formatInfo: @escaping @Sendable () -> FormatInfo) {
        self.formatInfo = formatInfo
    }

    func start() { queue.async { self.running = true; self.startListener() } }

    func stop() {
        queue.async {
            self.running = false
            self.closeListener()
            self.client?.close("server stopped")
            self.client = nil
            self.setHasClient(false)
            self.state = .stopped
        }
    }

    /// Queue a control message (HELLO, FORMAT, ...) for the connected laptop, if any. Never dropped.
    func send(_ data: Data) { queue.async { self.client?.send(data) } }

    /// Queue a FRAME. Dropped while the link is backed up (PROTOCOL.md "Liveness": send queue above
    /// ~0.5 s of video -> drop until it drains, then an IDR).
    func sendFrame(_ data: Data, keyframe: Bool) { queue.async { self.client?.sendFrame(data, keyframe: keyframe) } }

    // MARK: listener

    private func startListener() {
        guard running, listener == nil else { return }
        if let closing = closingListener {
            // Normally `.cancelled` arrives within milliseconds; don't wait forever if it never does.
            guard Date().timeIntervalSince(closingSince) > 2 else { return }
            log("previous listener never reported cancelled; starting anyway")
            closing.stateUpdateHandler = nil
            closingListener = nil
        }
        let tcp = NWProtocolTCP.Options()
        tcp.noDelay = true
        let params = NWParameters(tls: nil, tcp: tcp)
        params.requiredInterfaceType = .loopback
        params.allowLocalEndpointReuse = true
        do {
            let listener = try NWListener(using: params, on: NWEndpoint.Port(rawValue: Wire.port)!)
            listener.stateUpdateHandler = { [weak self, weak listener] state in
                guard let self, let listener else { return }
                self.listenerState(state, listener)
            }
            listener.newConnectionHandler = { [weak self] in self?.accept($0) }
            listener.start(queue: queue)
            self.listener = listener
        } catch {
            retryListener("listener: \(error)")
        }
    }

    private func listenerState(_ newState: NWListener.State, _ which: NWListener) {
        if which === closingListener {
            if case .cancelled = newState {
                which.stateUpdateHandler = nil
                closingListener = nil
                startListener()  // if start() came while it was closing
            }
            return
        }
        guard which === listener else { return }
        switch newState {
        case .ready:
            log("listening on loopback port \(Wire.port)")
            if client == nil { state = .waiting }
        case .waiting(let error):
            // Not listening (e.g. the port is still held): restart rather than wait for a change that
            // may never come.
            closeListener()
            retryListener("listener waiting: \(error)")
        case .failed(let error):
            closeListener()
            retryListener("listener failed: \(error)")
        default:
            break
        }
    }

    private func closeListener() {
        guard let listener else { return }
        listener.newConnectionHandler = nil
        closingListener = listener
        closingSince = Date()
        self.listener = nil
        listener.cancel()
    }

    private func retryListener(_ why: String) {
        log(why)
        state = .failed(why)
        queue.asyncAfter(deadline: .now() + 0.5) { self.startListener() }
    }

    private func accept(_ connection: NWConnection) {
        if client != nil {
            log("second laptop \(connection.endpoint) refused (one client at a time)")
            connection.start(queue: queue)
            connection.cancel()
            return
        }
        log("laptop \(connection.endpoint) connected")
        let client = Client(connection: connection, queue: queue, server: self)
        self.client = client
        viewing = true
        rttMs = nil
        state = .connected(rttMs: nil, viewing: true)
        onClient(ClientInfo(matrix: .bt709))
        client.start(hello: Encode.json(.hello, formatInfo()))
        setHasClient(true)
        onKeyframeRequest()
    }

    // MARK: called by Client, on queue

    fileprivate func clientClosed(_ which: Client, _ why: String) {
        guard which === client else { return }
        log("laptop disconnected (\(why))")
        client = nil
        setHasClient(false)
        state = listener == nil ? .stopped : .waiting
    }

    fileprivate func clientRTT(_ which: Client, _ rttMs: Double) {
        guard which === client else { return }
        self.rttMs = rttMs
        state = .connected(rttMs: rttMs, viewing: viewing)
    }

    /// PROTOCOL.md PAUSE/RESUME. RESUME starts again with a keyframe; the encoder session stays up while
    /// paused, so the first frame goes out within a frame or two.
    fileprivate func clientPause(_ which: Client, _ pause: Bool) {
        guard which === client else { return }
        let wasPaused = isPaused
        setPaused(pause)
        viewing = !pause
        if pause != wasPaused { log(pause ? "PAUSE: nobody is watching; video stopped" : "RESUME: video on") }
        if !pause { onKeyframeRequest() }
        state = .connected(rttMs: rttMs, viewing: viewing)
    }

    fileprivate func clientWantsKeyframe() { onKeyframeRequest() }

    fileprivate func clientInfo(_ which: Client, _ info: ClientInfo) {
        guard which === client else { return }
        log("CLIENT: matrix \(info.matrix?.rawValue ?? "unknown (kept)")")
        onClient(info)
    }

    fileprivate func log(_ message: String) { NSLog("Iceperch: %@", message) }
}

/// One connected laptop: HELLO first, PING every 1 s, PONG replies, KEYFRAME_REQ hook.
/// Confined to the server queue, like StreamServer.
private final class Client: @unchecked Sendable {
    /// The laptop PINGs every 1 s; this long without any message means it is gone (e.g. the cable was
    /// pulled without a clean close), and the slot is freed so the next connection is not refused.
    static let silenceTimeout: TimeInterval = 4
    /// Frames handed to the connection but not yet taken by TCP. Above this (0.5 s at 30 fps) the link is
    /// backed up: drop frames until it is down to `resumeBelow`, then restart from a fresh keyframe.
    static let backedUpFrames = 15
    static let resumeBelow = 3

    private let connection: NWConnection
    private let queue: DispatchQueue
    private weak var server: StreamServer?
    private var reader = MessageReader()
    private var pingTimer: DispatchSourceTimer?
    private var lastHeard = Date()
    private var closed = false
    private var framesInFlight = 0
    private var dropping = false         // backed up: frames are being dropped
    private var awaitingKeyframe = false // drained, keyframe requested: drop until it arrives
    private var droppedFrames = 0

    init(connection: NWConnection, queue: DispatchQueue, server: StreamServer) {
        self.connection = connection
        self.queue = queue
        self.server = server
    }

    func start(hello: Data) {
        connection.stateUpdateHandler = { [weak self] state in
            switch state {
            case .failed(let error): self?.close("failed: \(error)")
            case .cancelled: self?.close("cancelled")
            default: break
            }
        }
        connection.start(queue: queue)
        send(hello)  // always the first message (PROTOCOL.md)
        receive()

        let timer = DispatchSource.makeTimerSource(queue: queue)
        timer.schedule(deadline: .now() + 1, repeating: 1)  // first PING after 1 s, like fakephone
        timer.setEventHandler { [weak self] in self?.tick() }
        timer.resume()
        pingTimer = timer
    }

    func send(_ data: Data) {
        guard !closed else { return }
        connection.send(content: data, completion: .contentProcessed { [weak self] error in
            if let error { self?.close("send failed: \(error)") }
        })
    }

    func sendFrame(_ data: Data, keyframe: Bool) {
        guard !closed else { return }
        // Only the phone's own queue is visible here; kernel and usbmux buffers downstream add more. At the
        // fixed USB bitrate a 4 Mbit/s reader still sees ~1.5 s of lag (one IDR alone is 0.3-0.6 s of
        // it), instead of lag that grows without end. Real slow links need a lower bitrate: Wi-Fi, after v1.
        // (Using the PING round trip as a second signal was tried and made no difference.)
        if !dropping && !awaitingKeyframe && framesInFlight > Self.backedUpFrames {
            dropping = true
            server?.log("link backed up (\(framesInFlight) frames queued): dropping frames until it drains")
        }
        if dropping {
            if framesInFlight >= Self.resumeBelow {
                droppedFrames += 1
                return
            }
            // Drained: ask for an IDR and send nothing until it comes, so the laptop resumes cleanly.
            dropping = false
            awaitingKeyframe = true
            server?.clientWantsKeyframe()
        }
        if awaitingKeyframe {
            guard keyframe else { droppedFrames += 1; return }
            awaitingKeyframe = false
            server?.log("link drained: resuming with a keyframe (\(droppedFrames) frames dropped so far)")
        }
        framesInFlight += 1
        connection.send(content: data, completion: .contentProcessed { [weak self] error in
            guard let self else { return }
            self.framesInFlight -= 1
            if let error { self.close("send failed: \(error)") }
        })
    }

    func close(_ why: String) {
        guard !closed else { return }
        closed = true
        pingTimer?.cancel()
        pingTimer = nil
        connection.cancel()
        server?.clientClosed(self, why)
    }

    private func tick() {
        if Date().timeIntervalSince(lastHeard) > Self.silenceTimeout {
            close("no message from the laptop for \(Int(Self.silenceTimeout)) s")
            return
        }
        send(Encode.ping(Clock.nowUs()))
    }

    private func receive() {
        connection.receive(minimumIncompleteLength: 1, maximumLength: 64 * 1024) { [weak self] data, _, isComplete, error in
            guard let self, !self.closed else { return }
            if let data, !data.isEmpty {
                self.lastHeard = Date()
                self.reader.feed(data)
                do {
                    while let message = try self.reader.next() { self.handle(message) }
                } catch {
                    self.close("protocol error: \(error)")
                    return
                }
            }
            if let error { self.close("receive failed: \(error)"); return }
            if isComplete { self.close("laptop closed the connection"); return }
            self.receive()
        }
    }

    private func handle(_ message: Message) {
        switch message.knownType {
        case .keyframeRequest:
            server?.clientWantsKeyframe()
        case .pause:
            server?.clientPause(self, true)
        case .resume:
            server?.clientPause(self, false)
        case .client:
            do {
                server?.clientInfo(self, try ClientInfo(json: message.payload))
            } catch {
                server?.log("CLIENT ignored: \(error)")
            }
        case .ping:
            send(Encode.pong(echo: message.payload))
        case .pong:
            if let sent = try? Decode.u64(message.payload) {
                let now = Clock.nowUs()
                if now >= sent { server?.clientRTT(self, Double(now - sent) / 1000) }
            }
        default:
            break  // HELLO/FRAME/FORMAT are phone → laptop; unknown types are skipped
        }
    }
}

enum Clock {
    /// Microseconds on the phone's monotonic clock: the same clock (mach host time) that stamps
    /// camera sample buffers, so PING times and FRAME pts_us are comparable.
    static func nowUs() -> UInt64 { clock_gettime_nsec_np(CLOCK_UPTIME_RAW) / 1000 }
}
