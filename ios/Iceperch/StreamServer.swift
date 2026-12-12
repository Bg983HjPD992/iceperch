import Foundation
import Network
import IceperchProtocol

/// The phone side of PROTOCOL.md: a TCP server on port 7341 that serves one laptop at a time. Until one has
/// passed AUTH, up to `maxPending` connections may be in the handshake at once, so a peer that keeps
/// reconnecting cannot keep the real laptop out (review 2026-12-11); the first to pass AUTH takes the slot
/// and the others are closed.
///
/// It listens on the loopback interface only. usbmuxd delivers the laptop's USB connection to the
/// phone's loopback, so that is all USB needs, and it keeps the stream (and the Local Network prompt) off
/// Wi-Fi until the encryption layer for Wi-Fi exists.
///
/// Loopback is shared by every app on the phone, so a connection here proves nothing by itself. Proto 2:
/// every connection starts with HELLO {proto, app, id, nonce} and nothing else until the laptop proves it
/// holds the key from pairing (AUTH). A laptop without one may only ask to pair, which needs a tap on the
/// phone after comparing a 6-digit code with the laptop's. The handshake logic is `PhoneHandshake`
/// (IceperchKit); this class does its I/O, timers and prompt.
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
        /// The laptop's Iceperch speaks proto 1 (it closes on our HELLO): it needs an update.
        case laptopTooOld
        /// The laptop speaks a newer proto than this app: the app needs an update.
        case phoneTooOld
        /// A laptop keeps connecting and leaving without AUTH or PAIR_REQ: it has no key for this phone and
        /// waits for its user to allow pairing there (the notification's Pair button, or `iceperch pair`).
        case confirmOnComputer
    }

    /// The pairing prompt: shown while a laptop waits for the user's tap (`answerPrompt`). `id` ties a tap
    /// to the prompt it was made on: a tap that arrives after this prompt was replaced does nothing.
    struct PairPrompt: Equatable, Sendable {
        var id = UUID()
        var name: String
        var code: String
        /// This laptop id is already paired here: pairing again replaces it.
        var replaces: Bool
    }

    /// An unauthenticated laptop must pass AUTH, or get as far as the pairing prompt, within this, or the
    /// one client slot is freed. A real laptop does either in milliseconds; this also stops a peer from
    /// sitting between PAIR_KEY and the reveal.
    static let authDeadline: TimeInterval = 3
    /// An unanswered prompt gives up after this (the laptop waits 185 s). Long enough for someone who
    /// isn't at the desk: every new attempt means a new code on both screens.
    static let promptTimeout: TimeInterval = 180
    /// Connections still in the handshake at once; one more closes the oldest that is not prompting.
    static let maxPending = 4
    /// "Update Iceperch on the computer/app" comes from unauthenticated signals, which anyone can send:
    /// it stays only while they keep coming, and goes this long after the last one.
    static let mismatchHold: TimeInterval = 15
    private static let limiterKey = "pairLimiter"

    /// The HELLO/FORMAT contents, read on every new connection.
    var formatInfo: @Sendable () -> FormatInfo
    /// Also called when a laptop connects: its first frame must be a keyframe.
    var onKeyframeRequest: @Sendable () -> Void = {}
    /// CLIENT from the laptop (PROTOCOL.md). Also called with the defaults when a laptop connects, so a
    /// laptop that never sends CLIENT (an older one) gets BT.709.
    var onClient: @Sendable (ClientInfo) -> Void = { _ in }
    var onStateChange: @Sendable (State) -> Void = { _ in }
    /// The pairing prompt to show, or nil to hide it.
    var onPrompt: @Sendable (PairPrompt?) -> Void = { _ in }
    /// A laptop passed AUTH (for the menu's "Paired with" list and the first-run state).
    var onAuthenticated: @Sendable (String) -> Void = { _ in }

    let store: PairingStore
    private let queue = DispatchQueue(label: "iceperch.server", qos: .userInteractive)
    private var listener: NWListener?
    /// A cancelled listener that has not reached `.cancelled` yet. A new one is not created until it has,
    /// or the new bind to 7341 can fail and leave the listener stuck in `.waiting` (seen after a swipe-up).
    private var closingListener: NWListener?
    private var closingSince = Date.distantPast
    /// The laptop that passed AUTH.
    private var client: Client?
    /// Connections still in the handshake, oldest first.
    private var pending: [Client] = []
    /// The pending connection whose pairing prompt is up.
    private var prompting: Client?
    private var prompt: PairPrompt?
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
    private var promptOpen: Bool { prompt != nil }
    /// When the next PAIR_REQ may be taken: 3 s after a prompt, and growing after every attempt that got
    /// our PAIR_KEY and went away before the prompt (PAIRING.md "Rate limits"). Saved, so relaunching the
    /// app (or crashing it) does not reset it.
    private var pairLimiter: PairingLimiter {
        didSet {
            if let data = try? JSONEncoder().encode(pairLimiter) {
                UserDefaults.standard.set(data, forKey: Self.limiterKey)
            }
        }
    }
    private var promptTimer: DispatchWorkItem?
    /// Connections a laptop closed before sending anything: a proto 1 laptop refusing our HELLO.
    private var silentCloses: [Date] = []
    /// Connections a laptop answered and closed without AUTH success or PAIR_REQ: it waits for its user.
    private var unpairedCloses: [Date] = []
    private var mismatch: State?
    private var mismatchSeen = Date.distantPast
    private var state: State = .stopped {
        didSet { if state != oldValue { let s = state; onStateChange(s) } }
    }

    init(store: PairingStore, formatInfo: @escaping @Sendable () -> FormatInfo) {
        self.store = store
        self.formatInfo = formatInfo
        self.pairLimiter = UserDefaults.standard.data(forKey: Self.limiterKey)
            .flatMap { try? JSONDecoder().decode(PairingLimiter.self, from: $0) } ?? PairingLimiter()
    }

    func start() { queue.async { self.running = true; self.startListener() } }

    func stop() {
        queue.async {
            self.running = false
            self.closeListener()
            self.client?.close("server stopped")
            self.client = nil
            for pending in self.pending { pending.close("server stopped") }
            self.pending = []
            self.setHasClient(false)
            self.closePrompt()
            self.silentCloses = []
            self.unpairedCloses = []
            self.mismatch = nil
            self.state = .stopped
        }
    }

    /// Queue a control message (FORMAT, ...) for the connected laptop, if it has passed AUTH. Never dropped.
    func send(_ data: Data) {
        queue.async {
            guard let client = self.client, client.authenticated else { return }
            client.send(data)
        }
    }

    /// The user's answer to the pairing prompt with this id (ignored if that prompt is gone).
    func answerPrompt(_ id: UUID, accept: Bool) {
        queue.async {
            guard self.prompt?.id == id else { return }
            self.answer(accept: accept, timedOut: false)
        }
    }

    /// Forget a laptop: it must pair again. Drops it if it is the one connected.
    func forget(_ laptopID: String) {
        queue.async {
            self.store.forget(laptopID)
            if let client = self.client, client.handshake.authenticatedLaptop == laptopID {
                client.close("forgotten on the phone")
            }
        }
    }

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
            if client == nil { state = idleState }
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
        log("laptop \(connection.endpoint) connected; waiting for AUTH")
        let store = self.store
        let handshake = PhoneHandshake(phoneID: store.phoneID, keyFor: { store.key(for: $0) })
        let client = Client(connection: connection, queue: queue, server: self, handshake: handshake)
        pending.append(client)
        if pending.count > Self.maxPending, let oldest = pending.first(where: { $0 !== prompting }) {
            oldest.close("too many connections in the handshake; closing the oldest")
        }
        client.start(hello: handshake.hello(app: formatInfo().app))
        armDeadline(client, "not authenticated or prompting")
    }

    /// The connection must pass AUTH, or be showing the prompt, within `authDeadline`. Armed on connect
    /// and again after the user taps Pair (then AUTH must follow at once).
    private func armDeadline(_ which: Client, _ what: String) {
        queue.asyncAfter(deadline: .now() + Self.authDeadline) { [weak self, weak which] in
            guard let self, let which, self.pending.contains(where: { $0 === which }),
                  !which.handshake.isPrompting else { return }
            which.close("\(what) within \(Int(Self.authDeadline)) s")
        }
    }

    // MARK: handshake (on queue)

    fileprivate func clientHandshake(_ which: Client, _ message: Message) {
        guard pending.contains(where: { $0 === which }) else { return }
        do {
            let actions = try which.handshake.handle(message, pairWait: { [unowned self] in
                // One pairing at a time: not while a prompt is up or another connection is mid-exchange.
                let busy = self.promptOpen || self.pending.contains { $0 !== which && $0.handshake.isPairing }
                return busy ? PairingLimiter.gap : self.pairLimiter.wait()
            })
            perform(actions, which)
        } catch {
            which.close("handshake: \(error)")
        }
    }

    private func perform(_ actions: [PhoneHandshake.Action], _ which: Client) {
        for action in actions {
            switch action {
            case .send(let data):
                which.send(data)
            case .refuse(let data):
                if which.handshake.lastRefusal == .proto { sawMismatch(.phoneTooOld) }
                log("refused the laptop: \(which.handshake.lastRefusal?.rawValue ?? "?")")
                which.sendAndClose(data)
            case .prompt(let name, let code, let replaces):
                log("pairing prompt for \(name)\(replaces ? " (replaces its pairing)" : "")")
                let shown = PairPrompt(name: name, code: code, replaces: replaces)
                prompt = shown
                prompting = which
                let timer = DispatchWorkItem { [weak self] in self?.answer(accept: false, timedOut: true) }
                promptTimer = timer
                queue.asyncAfter(deadline: .now() + Self.promptTimeout, execute: timer)
                onPrompt(shown)
            case .authenticated(let laptopID, let keys):
                // AUTH_OK (the .send before this) went out in the clear; everything after it is sealed.
                which.encrypt(keys)
                authenticated(which, laptopID)
            }
        }
    }

    private func answer(accept: Bool, timedOut: Bool) {
        guard promptOpen, let which = prompting else { return }
        closePrompt()
        guard let (laptop, action) = which.handshake.answer(accept: accept, timedOut: timedOut) else { return }
        if let laptop {
            store.add(laptop)
            log("paired with \(laptop.name)")
            armDeadline(which, "no AUTH after pairing")
        }
        perform([action], which)
    }

    private func closePrompt() {
        promptTimer?.cancel()
        promptTimer = nil
        prompting = nil
        if prompt != nil {
            prompt = nil
            pairLimiter.promptEnded()
            onPrompt(nil)
        }
    }

    /// An unauthenticated sign that the laptop or this app is out of date. Shown for `mismatchHold` after
    /// the last one, since anyone can send it.
    private func sawMismatch(_ which: State) {
        mismatch = which
        mismatchSeen = Date()
        if client == nil { state = which }
        queue.asyncAfter(deadline: .now() + Self.mismatchHold + 0.1) { [weak self] in
            guard let self, self.mismatch != nil,
                  Date().timeIntervalSince(self.mismatchSeen) >= Self.mismatchHold else { return }
            self.mismatch = nil
            if self.client == nil { self.state = self.idleState }
        }
    }

    private var idleState: State { listener == nil ? .stopped : (mismatch ?? .waiting) }

    private func authenticated(_ which: Client, _ laptopID: String) {
        log("laptop \(laptopID.prefix(8)) authenticated")
        pending.removeAll { $0 === which }
        client = which
        which.authenticated = true
        for other in pending { other.close("another laptop authenticated") }
        silentCloses = []
        unpairedCloses = []
        mismatch = nil
        // PROTOCOL.md proto 2: FORMAT right after AUTH_OK carries what HELLO did in proto 1.
        which.send(Encode.json(.format, formatInfo()))
        viewing = true
        rttMs = nil
        state = .connected(rttMs: nil, viewing: true)
        onClient(ClientInfo(matrix: .bt709))
        setHasClient(true)
        onKeyframeRequest()
        onAuthenticated(laptopID)
    }

    // MARK: called by Client, on queue

    fileprivate func clientClosed(_ which: Client, _ why: String) {
        log("laptop disconnected (\(why))")
        if which === client {
            client = nil
            setHasClient(false)
            state = idleState
            return
        }
        guard pending.contains(where: { $0 === which }) else { return }
        pending.removeAll { $0 === which }
        if which === prompting { closePrompt() }
        if which.handshake.abortedBeforePrompt {
            pairLimiter.aborted()
            log("pairing attempt ended before the prompt; next one in \(Int(pairLimiter.wait())) s")
        }
        if !which.receivedAny {
            // A proto 1 laptop reads our HELLO, refuses "proto 2" and closes without a word. (A proto 2
            // laptop always answers HELLO at once.) Twice within 10 s: tell the user to update it.
            let now = Date()
            silentCloses = silentCloses.filter { now.timeIntervalSince($0) < 10 } + [now]
            if silentCloses.count >= 2 { sawMismatch(.laptopTooOld) }
        } else if !which.handshake.isPairing {
            let now = Date()
            unpairedCloses = unpairedCloses.filter { now.timeIntervalSince($0) < 10 } + [now]
            if unpairedCloses.count >= 2 { sawMismatch(.confirmOnComputer) }
        }
        if client == nil { state = idleState }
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
    let handshake: PhoneHandshake
    /// Passed AUTH: only now does it get FORMAT, video and the rest, and may send large messages.
    var authenticated = false {
        didSet {
            reader.maxPayload = authenticated ? Wire.maxPayload + Wire.sealOverhead : Wire.maxPayloadBeforeAuth
        }
    }
    /// PROTOCOL.md "Encryption": set at AUTH, after AUTH_OK is queued. Every message sent after that is
    /// sealed, and every message received after AUTH is opened; any failure closes the connection.
    private var sealer: TrafficSealer?
    private var opener: TrafficOpener?
    /// The laptop has sent at least one byte (see `clientClosed`).
    private(set) var receivedAny = false
    private var reader: MessageReader = {
        var reader = MessageReader()
        reader.maxPayload = Wire.maxPayloadBeforeAuth
        return reader
    }()
    private var pingTimer: DispatchSourceTimer?
    private var lastHeard = Date()
    private var closed = false
    private var framesInFlight = 0
    private var dropping = false         // backed up: frames are being dropped
    private var awaitingKeyframe = false // drained, keyframe requested: drop until it arrives
    private var droppedFrames = 0

    init(connection: NWConnection, queue: DispatchQueue, server: StreamServer, handshake: PhoneHandshake) {
        self.connection = connection
        self.queue = queue
        self.server = server
        self.handshake = handshake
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

    func encrypt(_ keys: TrafficKeys) {
        sealer = TrafficSealer(key: keys.toLaptop)
        opener = TrafficOpener(key: keys.fromLaptop)
    }

    /// Sealed once encryption is on. Called in send order on the queue, so the counters match the wire.
    private func sealed(_ data: Data) -> Data? {
        guard sealer != nil else { return data }
        do {
            return try sealer!.seal(data)
        } catch {
            close("could not seal a message: \(error)")
            return nil
        }
    }

    func send(_ data: Data) {
        guard !closed, let data = sealed(data) else { return }
        connection.send(content: data, completion: .contentProcessed { [weak self] error in
            if let error { self?.close("send failed: \(error)") }
        })
    }

    /// REFUSED: send it, then close once it is out.
    func sendAndClose(_ data: Data) {
        guard !closed, let data = sealed(data) else { return }
        connection.send(content: data, completion: .contentProcessed { [weak self] _ in
            self?.close("refused")
        })
    }

    func sendFrame(_ data: Data, keyframe: Bool) {
        guard !closed, authenticated else { return }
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
        guard let data = sealed(data) else { return }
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
                self.receivedAny = true
                self.reader.feed(data)
                do {
                    // handle(AUTH) turns the opener on before the next message is read.
                    while var message = try self.reader.next() {
                        if self.opener != nil { message = try self.opener!.open(message) }
                        self.handle(message)
                        if self.closed { return }
                    }
                } catch TrafficError.integrity {
                    self.close("a message from the laptop failed its integrity check")
                    return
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
        if message.knownType == .ping {
            send(Encode.pong(echo: message.payload))
            return
        }
        guard authenticated else {
            // Before AUTH only the handshake counts (PROTOCOL.md); anything else is skipped.
            server?.clientHandshake(self, message)
            return
        }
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
