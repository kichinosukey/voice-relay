// vr-audio: voice-relay の録音と文字起こしの命令（macOS 26 以降）
//
// 口:
//   vr-audio record <wav> [--mic <名前>] [--max <秒>] [--ready <file>] [--sound <aiff>] [--quiet-sound <aiff>]
//     マイクで録り、16kHz・1ch・16bit の wav に書く。最初の0でない値が来た時点で --sound を鳴らし、
//     --ready に {"first_audio": 時刻} を書く（マイクが開く前の値0の区間では鳴らさない）。
//     SIGINT か --max 秒で wav を閉じて終わる。3秒たっても値0しか来なければ終了コード4。
//     --mic の名前のマイクが無ければ既定の入力で録り、--ready に mic_fallback {wanted, used} も書く。
//     最初の音から4秒の平均が −40 dBFS に届かなければ、録音は続けたまま --quiet-sound を1回鳴らし、
//     --ready に quiet {at, rms_db} を書き足す（マイクのミュート・つまみに気づけるように）。
//   vr-audio transcribe <wav> [--locale ja-JP]
//     音声ファイルを端末内の Apple の音声認識（SpeechTranscriber）で文字にし、
//     標準出力に JSON 1行 {"text", "seconds", "locale"} を書く。声は外に送らない。
//     言語データが入っていなければ Apple から取りに行く（取るのは言語データだけ）。
//     vr-audio serve が動いていれば、録音はそちらに頼む（開始の音がすぐ鳴る）。動いていなければ自分で録る。
//     頼んだ録音で3秒たっても音が来なければ、常駐のプロセスは終わって launchd に起こし直してもらい、
//     record は常駐のプロセスに頼まずに自分で録り直す（--ready には録り直した結果だけを書く）。
//   vr-audio serve
//     常駐して、record の求めを ~/.cache/voice-relay/vr-audio.sock で受ける。有線・内蔵のマイクは開いたままにする
//     （設定の keep_mic_open が false なら開いたままにしない）。Bluetooth などのマイクは、録音の後も
//     設定の mic_linger_seconds（既定180秒）だけ開いておく。LaunchAgent から起こす（install.sh）。
//     開いたままのマイクを開き直しても音の塊が一度も届かないことが3回続いたら、終わって起こし直してもらう
//     （10分に1回まで。~/.cache/voice-relay/vr-audio.restarted に時刻を残す）。
//   vr-audio devices
//     入力の装置の名前を1行ずつ出す。
//
// 終了コード: 0 成功 / 1 失敗 / 2 音声認識が使えない / 3 言語が無い / 4 音が来ない / 64 使い方の誤り
//
// 組み立て: install.sh（Info.plist の埋め込みと署名が要る）

import AVFoundation
import Foundation
import Speech

/// record のときだけ置く。失敗で終わるときも、終わり方を呼んだ側に知らせる
var failStatusPath: String?

func fail(_ message: String, code: Int32 = 1) -> Never {
    FileHandle.standardError.write(("vr-audio: " + message + "\n").data(using: .utf8)!)
    if let failStatusPath,
       let data = try? JSONSerialization.data(withJSONObject: ["exit": Int(code), "error": message]) {
        try? data.write(to: URL(fileURLWithPath: failStatusPath), options: .atomic)
    }
    exit(code)
}

let noteTime: DateFormatter = {
    let f = DateFormatter()
    f.locale = Locale(identifier: "en_US_POSIX")
    f.dateFormat = "yyyy-MM-dd'T'HH:mm:ss.SSSZ"
    return f
}()

/// ログに1行書く。いつ起きたかを後から突き合わせられるよう、時刻を付ける
func note(_ message: String) {
    FileHandle.standardError.write((noteTime.string(from: Date()) + " vr-audio: " + message + "\n").data(using: .utf8)!)
}

func usage() -> Never {
    fail("使い方: vr-audio record <wav> [--mic <名前>] [--max <秒>] [--ready <file>] [--sound <aiff>] [--quiet-sound <aiff>]"
         + " | serve | transcribe <wav> [--locale ja-JP] | devices", code: 64)
}

// ---- 装置 ----

func audioDevices() -> [AVCaptureDevice] {
    AVCaptureDevice.DiscoverySession(deviceTypes: [.microphone, .external],
                                     mediaType: .audio, position: .unspecified).devices
}

func devices() {
    for d in audioDevices() { print(d.localizedName) }
}

// ---- 録音 ----

/// wav を自分で書く。頭は大きさを仮に置き、閉じるときに直す（途中で落ちても頭以外は残る）。
final class WavWriter {
    let handle: FileHandle
    private(set) var dataBytes: UInt32 = 0
    static let rate: UInt32 = 16000

    init(path: String) throws {
        FileManager.default.createFile(atPath: path, contents: nil)
        guard let h = FileHandle(forWritingAtPath: path) else {
            throw NSError(domain: "vr-audio", code: 1, userInfo: [NSLocalizedDescriptionKey: "wav を作れない: \(path)"])
        }
        handle = h
        handle.write(WavWriter.header(dataBytes: 0))
    }

    static func header(dataBytes: UInt32) -> Data {
        var d = Data()
        func u32(_ v: UInt32) { withUnsafeBytes(of: v.littleEndian) { d.append(contentsOf: $0) } }
        func u16(_ v: UInt16) { withUnsafeBytes(of: v.littleEndian) { d.append(contentsOf: $0) } }
        d.append(contentsOf: Array("RIFF".utf8)); u32(36 + dataBytes)
        d.append(contentsOf: Array("WAVE".utf8))
        d.append(contentsOf: Array("fmt ".utf8)); u32(16); u16(1); u16(1)
        u32(rate); u32(rate * 2); u16(2); u16(16)
        d.append(contentsOf: Array("data".utf8)); u32(dataBytes)
        return d
    }

    func append(_ data: Data) {
        handle.write(data)
        dataBytes &+= UInt32(data.count)
    }

    func close() {
        handle.seek(toFileOffset: 0)
        handle.write(WavWriter.header(dataBytes: dataBytes))
        try? handle.close()
    }
}

func errorOf(_ message: String) -> NSError {
    NSError(domain: "vr-audio", code: 1, userInfo: [NSLocalizedDescriptionKey: message])
}

/// 音を鳴らす。読み込んだ音は取っておき、2回目からはすぐ鳴らす（afplay を起こすより速い）。
/// 初めの1回は音の出口の用意に約0.35秒かかる（実測）ので、常駐のプロセスは preload で前もって済ませる
var players: [String: AVAudioPlayer] = [:]

@discardableResult
func preload(_ path: String) -> AVAudioPlayer? {
    if let p = players[path] { return p }
    guard let p = try? AVAudioPlayer(contentsOf: URL(fileURLWithPath: path)) else {
        note("音を読めない: \(path)")
        return nil
    }
    p.prepareToPlay()
    p.volume = 0          // 音を出さずに1回鳴らし、出口の用意を済ませる
    p.play()
    p.stop()
    p.volume = 1
    p.currentTime = 0
    p.prepareToPlay()
    players[path] = p
    return p
}

func play(_ path: String) {
    guard let p = preload(path) else { return }
    p.currentTime = 0
    p.play()
}

/// ready のファイルに書き足す（呼んだ側は子として待てないので、ここで知らせる）
func writeStatus(_ readyPath: String?, _ extra: [String: Any]) {
    guard let readyPath else { return }
    var obj: [String: Any] = [:]
    if let data = try? Data(contentsOf: URL(fileURLWithPath: readyPath)),
       let old = try? JSONSerialization.jsonObject(with: data) as? [String: Any] {
        obj = old
    }
    obj.merge(extra) { _, new in new }
    if let data = try? JSONSerialization.data(withJSONObject: obj) {
        try? data.write(to: URL(fileURLWithPath: readyPath), options: .atomic)
    }
}

/// マイクの音を 16kHz・1ch・16bit で受け取り、sink に渡す（queue の上で呼ぶ）
final class Capture: NSObject, AVCaptureAudioDataOutputSampleBufferDelegate {
    let device: AVCaptureDevice
    let queue: DispatchQueue
    let session = AVCaptureSession()
    var sink: ((Data) -> Void)?
    /// 最後に0でない値が来た時刻。マイクが開く前と、閉じた蓋の内蔵マイクは値0を送ってくる
    var lastNonZero: Double = 0
    /// 最後に音の塊が届いた時刻（値0でも）。装置が抜けた・固まったあとも session.isRunning は true の
    /// ままのことがあり（実機の AG06 で再現）、届いているかはこちらで見る
    var lastBuffer: Double = 0
    /// 録音の仕組みがエラーを知らせてきた。開いていても使わない（queue の上で読み書きする）
    var broken = false
    private var startedAt: Double = 0
    private var noteBlockMismatch = false
    private var observers: [NSObjectProtocol] = []

    init(device: AVCaptureDevice, queue: DispatchQueue) throws {
        self.device = device
        self.queue = queue
        super.init()
        let input = try AVCaptureDeviceInput(device: device)
        guard session.canAddInput(input) else { throw errorOf("マイクをつなげない: \(device.localizedName)") }
        session.addInput(input)
        let output = AVCaptureAudioDataOutput()
        output.audioSettings = [
            AVFormatIDKey: kAudioFormatLinearPCM,
            AVSampleRateKey: Double(WavWriter.rate),
            AVNumberOfChannelsKey: 1,
            AVLinearPCMBitDepthKey: 16,
            AVLinearPCMIsFloatKey: false,
            AVLinearPCMIsBigEndianKey: false,
            AVLinearPCMIsNonInterleaved: false,
        ]
        output.setSampleBufferDelegate(self, queue: queue)
        guard session.canAddOutput(output) else { throw errorOf("録音の出口をつなげない") }
        session.addOutput(output)
        let name = device.localizedName
        observers.append(NotificationCenter.default.addObserver(
            forName: AVCaptureSession.runtimeErrorNotification, object: session, queue: nil) { [weak self] n in
            let err = n.userInfo?[AVCaptureSessionErrorKey] as? NSError
            note("マイクの録音でエラーが起きた: \(name): \(err?.localizedDescription ?? "不明")"
                 + "（\(err?.domain ?? "") \(err?.code ?? 0)）")
            queue.async { self?.broken = true }
        })
    }

    deinit { observers.forEach { NotificationCenter.default.removeObserver($0) } }

    func start() {
        session.startRunning()
        startedAt = Date().timeIntervalSince1970
    }
    func stop() { session.stopRunning() }

    /// 開いているのに、音の塊が seconds 秒以上届いていない（開いた直後は数えない）
    func stalled(_ seconds: Double = 1.5) -> Bool {
        let now = Date().timeIntervalSince1970
        return now - max(lastBuffer, startedAt) > seconds
    }

    /// 開いていて、音の塊も届いている
    var alive: Bool { session.isRunning && !stalled() && !broken }

    func captureOutput(_ output: AVCaptureOutput, didOutput sampleBuffer: CMSampleBuffer,
                       from connection: AVCaptureConnection) {
        lastBuffer = Date().timeIntervalSince1970
        guard let block = CMSampleBufferGetDataBuffer(sampleBuffer) else { return }
        // 長さはサンプル数から決める（16bit・1ch で1サンプル2バイト）。入れ物の長さ（CMBlockBufferGetDataLength）
        // には音でないバイトが付くことがあり、奇数だと後ろが全部1バイトずれて最大音量の雑音になる（実機で再現）
        let blockLength = CMBlockBufferGetDataLength(block)
        let length = min(CMSampleBufferGetNumSamples(sampleBuffer) * 2, blockLength / 2 * 2)
        if blockLength != length && !noteBlockMismatch {
            noteBlockMismatch = true
            note("音の塊の入れ物が \(blockLength) バイト、音は \(length) バイト（音の分だけ書く）")
        }
        guard length > 0 else { return }
        var data = Data(count: length)
        let status = data.withUnsafeMutableBytes { raw in
            CMBlockBufferCopyDataBytes(block, atOffset: 0, dataLength: length, destination: raw.baseAddress!)
        }
        guard status == kCMBlockBufferNoErr else { return }
        let nonZero = data.withUnsafeBytes { raw in raw.bindMemory(to: Int16.self).contains { $0 != 0 } }
        if nonZero { lastNonZero = Date().timeIntervalSince1970 }
        sink?(data)
    }
}

/// 1回の録音。wav に書き、最初の音で開始の音を鳴らし、声が届いているかを見る。どれも queue の上で呼ぶ
final class Take {
    let writer: WavWriter
    let readyPath: String?
    let soundPath: String?
    let queue: DispatchQueue
    /// 声が届いていないと見たときに鳴らす音
    var quietSoundPath: String?
    /// 設定のマイクが無く、既定の入力に切り替えたとき {"wanted": 名前, "used": 名前}
    var micFallback: [String: String]?
    var onFinish: ((Int32) -> Void)?
    /// 最初の音からの二乗和とサンプル数。quietWindow 秒ぶん溜まったら1回だけ判定する
    var quietSum: Double = 0
    var quietCount = 0
    var quietChecked = false
    static let quietWindow = 4.0
    static let quietThresholdDB = -40.0
    var heardSound = false
    var finished = false
    var timers: [DispatchSourceTimer] = []
    /// 届いた音の塊の数。音が来なかったとき、塊が来なかったのか、値0の塊しか来なかったのかをログに残す
    var chunks = 0
    /// 音が来ずに終わったとき（終了コード4）、ready に書く。常駐のプロセスは書かない
    /// （頼んだ側が新しいプロセスで録り直すので、voice-relay にはまだ失敗を知らせない）
    var reportNoAudio = true

    init(writer: WavWriter, readyPath: String?, soundPath: String?, queue: DispatchQueue) {
        self.writer = writer
        self.readyPath = readyPath
        self.soundPath = soundPath
        self.queue = queue
    }

    /// heardNow: マイクがもう音を届けている（開いたままのマイク）。待たずに開始の音を鳴らす
    func begin(maxSeconds: Double, heardNow: Bool) {
        after(maxSeconds) { [weak self] in self?.finish(code: 0) }
        after(3) { [weak self] in
            guard let self, !self.heardSound else { return }
            note("3秒たっても音が来ない（"
                 + (self.chunks == 0 ? "音の塊が1つも届かない" : "届いた音の塊 \(self.chunks) 個がすべて値0")
                 + "。マイクの許可・装置を確かめる）")
            self.finish(code: 4)
        }
        if heardNow { markHeard() }
    }

    private func after(_ seconds: Double, _ body: @escaping () -> Void) {
        let t = DispatchSource.makeTimerSource(queue: queue)
        t.schedule(deadline: .now() + seconds)
        t.setEventHandler(handler: body)
        t.resume()
        timers.append(t)
    }

    func feed(_ data: Data) {
        guard !finished else { return }
        chunks += 1
        writer.append(data)
        if heardSound && !quietChecked { checkQuiet(data) }
        if !heardSound {
            let nonZero = data.withUnsafeBytes { raw in raw.bindMemory(to: Int16.self).contains { $0 != 0 } }
            if nonZero { markHeard() }
        }
    }

    func finish(code: Int32) {
        guard !finished else { return }
        finished = true
        timers.forEach { $0.cancel() }
        writer.close()
        if code != 4 || reportNoAudio { writeStatus(readyPath, ["exit": Int(code)]) }
        onFinish?(code)
    }

    /// 最初の音から quietWindow 秒の平均の大きさを見て、声が届いていなければ知らせる（録音は止めない）
    private func checkQuiet(_ data: Data) {
        data.withUnsafeBytes { raw in
            for v in raw.bindMemory(to: Int16.self) { quietSum += Double(v) * Double(v) }
        }
        quietCount += data.count / 2
        guard Double(quietCount) >= Take.quietWindow * Double(WavWriter.rate) else { return }
        quietChecked = true
        let rms = (quietSum / Double(quietCount)).squareRoot()
        let db = rms > 0 ? 20 * log10(rms / 32768) : -120
        guard db < Take.quietThresholdDB else { return }
        note("最初の\(Int(Take.quietWindow))秒の平均が \(String(format: "%.1f", db)) dBFS（声が届いていない）")
        if let quietSoundPath { play(quietSoundPath) }
        writeStatus(readyPath, ["quiet": ["at": Date().timeIntervalSince1970, "rms_db": (db * 10).rounded() / 10]])
    }

    private func markHeard() {
        heardSound = true
        let t = Date().timeIntervalSince1970
        if let soundPath { play(soundPath) }
        var extra: [String: Any] = ["first_audio": t]
        if let micFallback { extra["mic_fallback"] = micFallback }
        writeStatus(readyPath, extra)
    }
}

/// 録音の装置。設定の名前のマイクが無ければ既定の入力（fallback に {wanted, used}）。どちらも無ければ nil
func resolveDevice(_ mic: String?) -> (AVCaptureDevice, [String: String]?)? {
    if let mic, !mic.isEmpty {
        if let d = audioDevices().first(where: { $0.localizedName == mic }) { return (d, nil) }
        guard let d = AVCaptureDevice.default(for: .audio) else { return nil }
        return (d, ["wanted": mic, "used": d.localizedName])
    }
    return AVCaptureDevice.default(for: .audio).map { ($0, nil) }
}

func ensureMicAccess() async {
    switch AVCaptureDevice.authorizationStatus(for: .audio) {
    case .authorized:
        break
    case .notDetermined:
        guard await AVCaptureDevice.requestAccess(for: .audio) else { fail("マイクの許可が無い") }
    default:
        fail("マイクの許可が無い（システム設定 > プライバシーとセキュリティ > マイク）")
    }
}

/// 常駐の録音（vr-audio serve）が無いときに、このプロセスでマイクを開いて録る
func record(path: String, mic: String?, maxSeconds: Double, readyPath: String?, soundPath: String?,
            quietSoundPath: String?) async {
    failStatusPath = readyPath
    await ensureMicAccess()
    // 許可した直後は一覧がまだ空のことがある（初回に実機で再現）。決めたマイクを1秒まで探し直す
    var resolved = resolveDevice(mic)
    for _ in 0..<10 where resolved?.1 != nil {
        try? await Task.sleep(for: .milliseconds(100))
        resolved = resolveDevice(mic)
    }
    guard let (device, fallback) = resolved else {
        fail(mic.map { "マイクが見つからない: \($0)。既定のマイクも無い（vr-audio devices で名前を確かめる）" }
             ?? "既定のマイクが無い")
    }
    if let fallback { note("\(fallback["wanted"]!) が無いので \(fallback["used"]!) で録る") }
    let writer: WavWriter
    do { writer = try WavWriter(path: path) } catch { fail(error.localizedDescription) }
    let queue = DispatchQueue(label: "vr-audio.record")
    let capture: Capture
    do { capture = try Capture(device: device, queue: queue) } catch {
        fail("マイクを開けない: \(error.localizedDescription)")
    }
    let take = Take(writer: writer, readyPath: readyPath, soundPath: soundPath, queue: queue)
    take.micFallback = fallback
    take.quietSoundPath = quietSoundPath
    take.onFinish = { code in
        capture.stop()
        exit(code)
    }
    capture.sink = { take.feed($0) }
    signal(SIGINT, SIG_IGN)
    let src = DispatchSource.makeSignalSource(signal: SIGINT, queue: queue)
    src.setEventHandler { take.finish(code: 0) }
    src.resume()
    queue.sync { take.begin(maxSeconds: maxSeconds, heardNow: false) }
    failStatusPath = nil   // ここからは finish() が終わり方を書く
    capture.start()
    while true { try? await Task.sleep(for: .seconds(3600)) }   // finish() が exit する
}

// ---- 常駐の録音（vr-audio serve） ----
//
// 押すたびに新しいプロセスでマイクを開くと、オーディオの仕組みへの接続とマイクの検索に 0.3〜0.8秒、
// マイクを開くのに 0.1秒かかる（実測）。常駐して接続を済ませておき、有線・内蔵のマイクは開いたままにして、
// 録音の求めが来たらすぐ開始の音を鳴らす。Bluetooth のマイクは開いたままにしない（ヘッドホンが通話用の
// 方式に切り替わったままになり、音楽の音質が落ちる）。ただし録音の後しばらくは開いておき、続けて録るときはすぐ鳴らす。開いたままの間も、音は録音の求めが来るまでどこにも書かない。
//
// vr-audio record は、まずこの常駐のプロセスにソケットで録音を頼む（頼めなければ自分で録る）。
// record のプロセスは録音の間ずっと生きていて、SIGINT で止め、終了コードで終わり方を返す（今までと同じ口）。

func socketPath() -> String {
    ProcessInfo.processInfo.environment["VR_AUDIO_SOCKET"]
        ?? FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(".cache/voice-relay/vr-audio.sock").path
}

func unixAddress(_ path: String) -> sockaddr_un? {
    var addr = sockaddr_un()
    addr.sun_family = sa_family_t(AF_UNIX)
    let bytes = Array(path.utf8)
    guard bytes.count < MemoryLayout.size(ofValue: addr.sun_path) else { return nil }
    withUnsafeMutableBytes(of: &addr.sun_path) { raw in
        raw.copyBytes(from: bytes)
        raw[bytes.count] = 0
    }
    return addr
}

func connectSocket(_ path: String) -> Int32? {
    guard var addr = unixAddress(path) else { return nil }
    let fd = socket(AF_UNIX, SOCK_STREAM, 0)
    guard fd >= 0 else { return nil }
    _ = fcntl(fd, F_SETFD, FD_CLOEXEC)
    let rc = withUnsafePointer(to: &addr) {
        $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { connect(fd, $0, socklen_t(MemoryLayout<sockaddr_un>.size)) }
    }
    if rc != 0 { close(fd); return nil }
    return fd
}

func sendLine(_ fd: Int32, _ obj: [String: Any]) {
    guard fd >= 0, var data = try? JSONSerialization.data(withJSONObject: obj) else { return }
    data.append(0x0A)
    data.withUnsafeBytes { raw in _ = write(fd, raw.baseAddress, raw.count) }
}

/// fd から行を読む。読めた行ごとに onLine、切れたら onClose（どちらも queue の上で呼ぶ）。fd は cancel 時に閉じる
final class LineReader {
    let source: DispatchSourceRead
    var buffer = Data()

    init(fd: Int32, queue: DispatchQueue, onLine: @escaping ([String: Any]) -> Void, onClose: @escaping () -> Void) {
        source = DispatchSource.makeReadSource(fileDescriptor: fd, queue: queue)
        source.setCancelHandler { close(fd) }
        source.setEventHandler { [weak self] in
            guard let self else { return }
            var chunk = [UInt8](repeating: 0, count: 4096)
            let n = read(fd, &chunk, chunk.count)
            if n < 0 && (errno == EINTR || errno == EAGAIN) { return }
            if n <= 0 {
                self.source.cancel()
                onClose()
                return
            }
            self.buffer.append(contentsOf: chunk[0..<n])
            while let i = self.buffer.firstIndex(of: 0x0A) {
                let line = self.buffer[self.buffer.startIndex..<i]
                self.buffer.removeSubrange(self.buffer.startIndex...i)
                if let obj = try? JSONSerialization.jsonObject(with: line) as? [String: Any] { onLine(obj) }
            }
        }
        source.resume()
    }
}

/// 常駐のプロセスに録音を頼む。常駐のプロセスが無ければ false を返す（呼んだ側が自分で録る）。
/// 頼めたら、録音が終わるまで戻らず、常駐のプロセスが返した終了コードで終わる
func recordViaServer(path: String, mic: String?, maxSeconds: Double, readyPath: String?, soundPath: String?,
                     quietSoundPath: String?) -> Bool {
    guard let fd = connectSocket(socketPath()) else { return false }
    var req: [String: Any] = ["cmd": "record", "wav": path, "max": maxSeconds]
    if let mic { req["mic"] = mic }
    if let readyPath { req["ready"] = readyPath }
    if let soundPath { req["sound"] = soundPath }
    if let quietSoundPath { req["quiet_sound"] = quietSoundPath }
    signal(SIGPIPE, SIG_IGN)
    sendLine(fd, req)
    let queue = DispatchQueue(label: "vr-audio.client")
    signal(SIGINT, SIG_IGN)
    let src = DispatchSource.makeSignalSource(signal: SIGINT, queue: queue)
    src.setEventHandler { sendLine(fd, ["cmd": "stop"]) }
    src.resume()
    let reader = LineReader(fd: fd, queue: queue, onLine: { obj in
        guard let code = obj["exit"] as? Int else { return }
        if code == 4, obj["handoff"] as? Bool == true {
            // 常駐のプロセスでは音が来なかった（そのプロセスは自分で終わり、launchd が起こし直す）。
            // 常駐のプロセスの中では開き直しても音が戻らず、新しいプロセスなら録れた（実機の AG06 で再現）。
            // この押下を失敗にせず、常駐のプロセスに頼まない形で自分を起こし直して録る
            note("常駐の録音で音が来なかったので、新しいプロセスで録り直す")
            setenv("VR_AUDIO_NO_SERVER", "1", 1)
            execDisclaimed(force: true)
            failStatusPath = readyPath
            fail("音が来ない（新しいプロセスで録り直せなかった）", code: 4)
        }
        exit(Int32(code))
    }, onClose: {
        failStatusPath = readyPath
        fail("常駐の録音が途中で終わった")
    })
    withExtendedLifetime((src, reader)) {
        while true { sleep(3600) }
    }
    return true
}

let wiredTransports: Set<UInt32> = [
    kAudioDeviceTransportTypeBuiltIn, kAudioDeviceTransportTypeUSB, kAudioDeviceTransportTypeThunderbolt,
    kAudioDeviceTransportTypePCI, kAudioDeviceTransportTypeFireWire, kAudioDeviceTransportTypeHDMI,
    kAudioDeviceTransportTypeDisplayPort, kAudioDeviceTransportTypeVirtual, kAudioDeviceTransportTypeAggregate,
]

/// 開いたままにしてよいマイクか。Bluetooth・iPhone（連係）・AirPlay などは開いたままにしない
func keepOpenAllowed(_ d: AVCaptureDevice) -> Bool {
    wiredTransports.contains(UInt32(bitPattern: d.transportType))
}

func readConfig() -> [String: Any] {
    let path = ProcessInfo.processInfo.environment["VOICE_RELAY_CONFIG"]
        ?? FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(".config/voice-relay/config.json").path
    guard let data = FileManager.default.contents(atPath: path),
          let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return [:] }
    return obj
}

/// 録音の後にマイクを開いておく秒数（設定の mic_linger_seconds、既定180秒）
func lingerSeconds(_ cfg: [String: Any]) -> Double {
    // JSON の 0・1 は Bool にも読めるので、true/false かどうかは CFBoolean で見分ける
    guard let n = cfg["mic_linger_seconds"] as? NSNumber, CFGetTypeID(n) != CFBooleanGetTypeID() else { return 180 }
    return min(max(n.doubleValue, 0), 3600)
}

final class Server {
    let queue = DispatchQueue(label: "vr-audio.serve")
    /// 開いたままのマイク。録音の求めが来たら、これを使えばすぐ鳴らせる
    var warm: Capture?
    /// 録音のために開いた Bluetooth などのマイク。録音の後も lingerUntil まで開いておき、続けて録るときはすぐ鳴らす
    var linger: Capture?
    var lingerUntil: Double = 0
    /// 録音中の装置（warm か、この録音のために開いたもの）と録音
    var active: Capture?
    var take: Take?
    var client: Int32 = -1
    var reader: LineReader?
    var listenSource: DispatchSourceRead?
    var refreshTimer: DispatchSourceTimer?
    /// 開いたままにしたマイクから、開き直しても音の塊が一度も届かなかった回数（続けて）
    var deadReopens = 0
    /// 自分を起こし直した時刻を残すファイル。間を空けずに起こし直し続けないために見る
    static let restartMark = FileManager.default.homeDirectoryForCurrentUser
        .appendingPathComponent(".cache/voice-relay/vr-audio.restarted").path

    /// 前に自分を起こし直してから10分たったか
    func mayRestartSelf() -> Bool {
        guard let attrs = try? FileManager.default.attributesOfItem(atPath: Server.restartMark),
              let t = attrs[.modificationDate] as? Date else { return true }
        return Date().timeIntervalSince(t) >= 600
    }

    /// このプロセスを終え、launchd（KeepAlive）に起こし直してもらう。マイクの仕組みとの接続を作り直すため
    func restartSelf(_ reason: String) -> Never {
        note("\(reason)。このプロセスを終えて、起こし直してもらう")
        FileManager.default.createFile(atPath: Server.restartMark, contents: nil)
        take?.finish(code: 0)
        warm?.stop()
        linger?.stop()
        exit(75)
    }

    func run(listenFD: Int32) {
        let src = DispatchSource.makeReadSource(fileDescriptor: listenFD, queue: queue)
        src.setEventHandler { [weak self] in
            let fd = accept(listenFD, nil, nil)
            if fd >= 0 { self?.accepted(fd) }
        }
        src.resume()
        listenSource = src
        // 装置のつなぎ替え・既定の入力の変更・設定の変更に、2秒で追いつく
        let t = DispatchSource.makeTimerSource(queue: queue)
        t.schedule(deadline: .now(), repeating: 2.0)
        t.setEventHandler { [weak self] in self?.refreshWarm() }
        t.resume()
        refreshTimer = t
    }

    private func accepted(_ fd: Int32) {
        // voice-relay は録音を1つずつしか始めない（状態ファイルとロックで守る）。前の録音が残っていれば、
        // 置き去りの録音（頼んだ側が落ちた）なので閉じて、新しい求めを受ける
        if let take {
            note("前の録音が残っていたので閉じた")
            take.finish(code: 0)
        }
        closeClient()
        client = fd
        reader = LineReader(fd: fd, queue: queue, onLine: { [weak self] obj in
            self?.handle(obj)
        }, onClose: { [weak self] in
            self?.clientClosed()
        })
    }

    private func handle(_ obj: [String: Any]) {
        switch obj["cmd"] as? String {
        case "record" where take == nil:
            startTake(obj)
        case "stop":
            take?.finish(code: 0)
        default:
            break
        }
    }

    /// 頼んだ側が先に終わった（止め損ねた録音を voice-relay が SIGKILL で片付けた、など）。録音も閉じる
    private func clientClosed() {
        client = -1
        if let take {
            take.finish(code: 0)
        } else {
            closeClient()
        }
    }

    private func closeClient() {
        reader?.source.cancel()
        reader = nil
        client = -1
    }

    private func reject(_ ready: String?, _ code: Int32, _ message: String) {
        note(message)
        writeStatus(ready, ["exit": Int(code), "error": message])
        sendLine(client, ["exit": Int(code)])
        closeClient()
    }

    private func startTake(_ obj: [String: Any]) {
        let ready = obj["ready"] as? String
        guard let wav = obj["wav"] as? String else { return reject(ready, 64, "wav の場所が無い") }
        let mic = obj["mic"] as? String
        guard AVCaptureDevice.authorizationStatus(for: .audio) == .authorized else {
            return reject(ready, 1, "マイクの許可が無い（システム設定 > プライバシーとセキュリティ > マイク）")
        }
        guard let (device, fallback) = resolveDevice(mic) else {
            return reject(ready, 1, mic.map { "マイクが見つからない: \($0)。既定のマイクも無い" } ?? "既定のマイクが無い")
        }
        if let fallback { note("\(fallback["wanted"]!) が無いので \(fallback["used"]!) で録る") }
        let writer: WavWriter
        do { writer = try WavWriter(path: wav) } catch { return reject(ready, 1, error.localizedDescription) }
        let capture: Capture
        var heardNow = false
        var reused = false
        if let w = warm, w.device.uniqueID == device.uniqueID, w.alive {
            capture = w
            reused = true
            heardNow = Date().timeIntervalSince1970 - w.lastNonZero < 0.5
        } else if let l = linger, l.device.uniqueID == device.uniqueID, l.alive {
            capture = l
            linger = nil
            reused = true
            heardNow = Date().timeIntervalSince1970 - l.lastNonZero < 0.5
        } else {
            if let w = warm, w.device.uniqueID == device.uniqueID { note("開いたままのマイクから音が来ていないので開き直す: \(w.device.localizedName)") }
            warm?.stop()
            warm = nil
            linger?.stop()
            linger = nil
            do { capture = try Capture(device: device, queue: queue) } catch {
                return reject(ready, 1, "マイクを開けない: \(error.localizedDescription)")
            }
        }
        let sound = obj["sound"] as? String
        if let sound { preload(sound) }
        if let q = obj["quiet_sound"] as? String { preload(q) }
        let t = Take(writer: writer, readyPath: ready, soundPath: sound, queue: queue)
        t.micFallback = fallback
        t.quietSoundPath = obj["quiet_sound"] as? String
        t.reportNoAudio = false
        t.onFinish = { [weak self] code in self?.takeEnded(code) }
        take = t
        active = capture
        capture.sink = { [weak t] data in t?.feed(data) }
        t.begin(maxSeconds: (obj["max"] as? Double) ?? 600, heardNow: heardNow)
        if !reused { capture.start() }
    }

    private func takeEnded(_ code: Int32) {
        if code == 4 {
            // 音が来なかった。このプロセスの中では、マイクを開き直しても音が戻らないことがある
            // （実機の AG06。別のプロセスからは同じマイクで録れ、このプロセスを起こし直すと直った）。
            // 録音は頼んだ側に新しいプロセスで録り直してもらい、このプロセスは終わって launchd に起こし直してもらう
            sendLine(client, ["exit": 4, "handoff": true])
            closeClient()
            restartSelf("録音で音が来なかった")
        }
        sendLine(client, ["exit": Int(code)])
        closeClient()
        if let a = active {
            a.sink = nil
            if a !== warm {
                let cfg = readConfig()
                let keepOpen = cfg["keep_mic_open"] as? Bool ?? true
                if keepOpenAllowed(a.device) {
                    if keepOpen && a.session.isRunning && !a.broken {
                        warm?.stop()
                        warm = a
                    } else {
                        a.stop()
                    }
                } else {
                    let secs = lingerSeconds(cfg)
                    if secs > 0 && a.session.isRunning && !a.broken {
                        linger?.stop()
                        linger = a
                        lingerUntil = Date().timeIntervalSince1970 + secs
                    } else {
                        a.stop()
                    }
                }
            }
        }
        active = nil
        take = nil
        refreshWarm()
    }

    /// 開いたままにするマイクを、設定と今つながっている装置に合わせる（録音中は触らない）
    func refreshWarm() {
        guard take == nil else { return }
        let cfg = readConfig()
        let currentDevice = resolveDevice(cfg["mic"] as? String)?.0
        if let l = linger, Date().timeIntervalSince1970 >= lingerUntil || !l.alive
            || lingerSeconds(cfg) == 0 || currentDevice?.uniqueID != l.device.uniqueID {
            l.stop()
            linger = nil
            note("録音の後に開いておいたマイクを閉じた: \(l.device.localizedName)")
        }
        let wanted = (cfg["keep_mic_open"] as? Bool ?? true)
            && AVCaptureDevice.authorizationStatus(for: .audio) == .authorized
        guard wanted, let device = currentDevice, keepOpenAllowed(device) else {
            if let w = warm {
                w.stop()
                warm = nil
                deadReopens = 0
                note("マイクを閉じた: \(w.device.localizedName)")
            }
            return
        }
        if let w = warm, w.device.uniqueID == device.uniqueID, w.session.isRunning {
            if w.lastBuffer > 0 { deadReopens = 0 }
            guard w.stalled(5) || w.broken else { return }
            // 開き直したのに一度も音の塊が届かないまま、が続く。このプロセスの中では直らないとみて起こし直してもらう
            // （続けて起こし直しても直らない装置で回り続けないよう、間を空ける）
            if w.lastBuffer == 0 { deadReopens += 1 }
            if deadReopens >= 3 && mayRestartSelf() {
                restartSelf("開き直しても \(w.device.localizedName) から音の塊が一度も届かないことが \(deadReopens) 回続いた")
            }
            note("開いたままのマイクから音が来ていないので開き直す: \(w.device.localizedName)"
                 + (w.broken ? "（エラーが起きた）" : "（最後に音の塊が届いてから \(w.lastBuffer > 0 ? String(format: "%.0f秒", Date().timeIntervalSince1970 - w.lastBuffer) : "一度も届いていない")）"))
        } else if warm != nil {
            deadReopens = 0
        }
        warm?.stop()
        warm = nil
        do {
            let c = try Capture(device: device, queue: queue)
            c.start()
            warm = c
            note("マイクを開いたままにする: \(device.localizedName)")
        } catch {
            note("マイクを開いたままにできない: \(error.localizedDescription)")
        }
    }
}

func serve() async {
    let path = socketPath()
    if let fd = connectSocket(path) {
        close(fd)
        note("もう動いている（\(path)）")
        exit(0)
    }
    await ensureMicAccess()
    signal(SIGPIPE, SIG_IGN)
    try? FileManager.default.createDirectory(atPath: (path as NSString).deletingLastPathComponent,
                                             withIntermediateDirectories: true)
    unlink(path)
    guard var addr = unixAddress(path) else { fail("ソケットの場所が長すぎる: \(path)") }
    let fd = socket(AF_UNIX, SOCK_STREAM, 0)
    guard fd >= 0 else { fail("ソケットを作れない") }
    _ = fcntl(fd, F_SETFD, FD_CLOEXEC)
    let rc = withUnsafePointer(to: &addr) {
        $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { bind(fd, $0, socklen_t(MemoryLayout<sockaddr_un>.size)) }
    }
    guard rc == 0, chmod(path, 0o600) == 0, listen(fd, 4) == 0 else {
        fail("ソケットを開けない: \(String(cString: strerror(errno)))")
    }
    let server = Server()
    server.queue.async {
        // 開始の音と注意の音を前もって読み込み、音の出口を用意しておく（設定の sounds があればそれを使う）
        let sounds = readConfig()["sounds"] as? [String: Any] ?? [:]
        for (key, fallback) in [("start", "Tink"), ("quiet", "Basso")] {
            let name = (sounds[key] as? String) ?? fallback
            if !name.isEmpty { preload("/System/Library/Sounds/\(name).aiff") }
        }
    }
    server.run(listenFD: fd)
    note("常駐の録音を始めた（\(path)）")
    // 音が来なくなったときに原因を突き合わせられるよう、装置のつなぎ替えをログに残す
    for (name, label) in [(AVCaptureDevice.wasConnectedNotification, "つながった"),
                          (AVCaptureDevice.wasDisconnectedNotification, "外れた")] {
        NotificationCenter.default.addObserver(forName: name, object: nil, queue: nil) { n in
            guard let d = n.object as? AVCaptureDevice, d.hasMediaType(.audio) else { return }
            note("装置が\(label): \(d.localizedName)")
        }
    }
    // 装置のつなぎ替えの知らせは main の RunLoop に届く。async の main では、main スレッドの RunLoop は
    // Swift の実行器（CFMainExecutor）が回しているので、ここでは待つだけにする。
    // ここは main スレッドではないので、RunLoop.main.run() を呼ぶとすぐ戻り、CPU を1つ使い切る（実機で再現）
    runningServer = server
    while true { try? await Task.sleep(for: .seconds(3600)) }
}

/// 常駐のプロセスの Server。プロセスが終わるまで持っておく
var runningServer: Server?

func printJSON(_ object: [String: Any]) {
    guard let data = try? JSONSerialization.data(withJSONObject: object, options: [.sortedKeys]),
          let line = String(data: data, encoding: .utf8) else {
        fail("JSON にできない")
    }
    print(line)
}

func transcribe(path: String, localeID: String) async {
    guard FileManager.default.fileExists(atPath: path) else { fail("ファイルが無い: \(path)") }
    guard SpeechTranscriber.isAvailable else { fail("この Mac では SpeechTranscriber が使えない", code: 2) }
    guard let locale = await SpeechTranscriber.supportedLocale(equivalentTo: Locale(identifier: localeID)) else {
        fail("音声認識に \(localeID) が無い", code: 3)
    }

    let transcriber = SpeechTranscriber(locale: locale, preset: .transcription)

    do {
        if let request = try await AssetInventory.assetInstallationRequest(supporting: [transcriber]) {
            note("\(locale.identifier) の言語データを取りに行く")
            try await request.downloadAndInstall()
            note("言語データを入れた")
        }
    } catch {
        fail("言語データを入れられない: \(error.localizedDescription)")
    }

    let started = Date()
    let file: AVAudioFile
    do {
        file = try AVAudioFile(forReading: URL(fileURLWithPath: path))
    } catch {
        fail("音声ファイルを開けない: \(error.localizedDescription)")
    }

    // 結果は別の流れで受け取りながら、解析を最後まで進める
    let collector = Task { () throws -> String in
        var text = ""
        for try await result in transcriber.results where result.isFinal {
            text += String(result.text.characters)
        }
        return text
    }

    do {
        _ = try await SpeechAnalyzer(inputAudioFile: file, modules: [transcriber], finishAfterFile: true)
        let text = try await collector.value
        printJSON([
            "text": text,
            "seconds": (Date().timeIntervalSince(started) * 100).rounded() / 100,
            "locale": locale.identifier,
        ])
    } catch {
        collector.cancel()
        fail("文字にできない: \(error.localizedDescription)")
    }
}

// ---- マイクの許可を自分の名前で受ける ----
//
// macOS はマイクの許可を「呼び出し元のアプリ」で確かめる。Karabiner のキーから起こすと Karabiner の名前で
// 確かめられ、許可を求める画面も出ずに断られる。録音の前に、呼び出し元を引き継がない形で自分を起こし直す
// （pid はそのまま）。許可は swift/Info.plist を埋め込んだこの命令の名前で求められる。

@_silgen_name("responsibility_spawnattrs_setdisclaim")
func responsibility_spawnattrs_setdisclaim(_ attrs: UnsafeMutablePointer<posix_spawnattr_t?>, _ disclaim: Int32) -> Int32

func execDisclaimed(force: Bool = false) {
    let marker = "VR_AUDIO_DISCLAIMED"
    guard force || ProcessInfo.processInfo.environment[marker] == nil else { return }
    setenv(marker, "1", 1)
    var attr: posix_spawnattr_t?
    posix_spawnattr_init(&attr)
    posix_spawnattr_setflags(&attr, Int16(POSIX_SPAWN_SETEXEC))
    _ = responsibility_spawnattrs_setdisclaim(&attr, 1)
    let path = Bundle.main.executablePath ?? CommandLine.arguments[0]
    let argv: [UnsafeMutablePointer<CChar>?] = CommandLine.arguments.map { strdup($0) } + [nil]
    var pid: pid_t = 0
    let rc = posix_spawn(&pid, path, nil, &attr, argv, environ)
    posix_spawnattr_destroy(&attr)
    argv.forEach { if let p = $0 { free(p) } }
    // ここに戻るのは起こし直しに失敗したときだけ。そのまま続ける（許可は呼び出し元の名前で確かめられる）
    note("呼び出し元を外して起こし直せなかった（\(rc)）")
}

@main
struct VRAudio {
    static func main() async {
        var args = Array(CommandLine.arguments.dropFirst())
        guard let command = args.first else { usage() }
        args.removeFirst()
        switch command {
        case "transcribe":
            var localeID = "ja-JP"
            var path: String?
            var i = 0
            while i < args.count {
                if args[i] == "--locale" {
                    guard i + 1 < args.count else { usage() }
                    localeID = args[i + 1]
                    i += 2
                } else if path == nil {
                    path = args[i]
                    i += 1
                } else {
                    usage()
                }
            }
            guard let path else { usage() }
            await transcribe(path: path, localeID: localeID)
        case "record":
            var opts: [String: String] = [:]
            var path: String?
            var i = 0
            while i < args.count {
                if ["--mic", "--max", "--ready", "--sound", "--quiet-sound"].contains(args[i]) {
                    guard i + 1 < args.count else { usage() }
                    opts[args[i]] = args[i + 1]
                    i += 2
                } else if path == nil {
                    path = args[i]
                    i += 1
                } else {
                    usage()
                }
            }
            guard let path else { usage() }
            guard let maxSeconds = Double(opts["--max"] ?? "600"), maxSeconds > 0 else { usage() }
            // 常駐の録音に頼めればそれで録る（すぐ鳴る）。頼めなければ、呼び出し元を外して起こし直してから自分で録る
            // VR_AUDIO_NO_SERVER: 常駐のプロセスで音が来ず、録り直すために起こし直した（recordViaServer）
            if ProcessInfo.processInfo.environment["VR_AUDIO_NO_SERVER"] == nil,
               recordViaServer(path: path, mic: opts["--mic"], maxSeconds: maxSeconds, readyPath: opts["--ready"],
                               soundPath: opts["--sound"], quietSoundPath: opts["--quiet-sound"]) { exit(0) }
            execDisclaimed()
            await record(path: path, mic: opts["--mic"], maxSeconds: maxSeconds,
                         readyPath: opts["--ready"], soundPath: opts["--sound"],
                         quietSoundPath: opts["--quiet-sound"])
        case "serve":
            guard args.isEmpty else { usage() }
            execDisclaimed()
            await serve()
        case "devices":
            guard args.isEmpty else { usage() }
            devices()
        default:
            usage()
        }
    }
}
