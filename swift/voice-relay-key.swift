// VoiceRelay.app の中身: Mac 全体のキーを1つ受け、voice-relay.py toggle を呼ぶ。
//
// - メニューバーにも Dock にも出ない（Info.plist の LSUIElement）
// - キーは設定 ~/.config/voice-relay/config.json の hotkey（例 "command+shift+m"）。既定は control+option+v
// - 自動操作・Cmd+V の許可は、このアプリの名前で求められる（子の osascript もこのアプリの責任になる）
// - アクセシビリティの許可が無くてもキーは受けられる（Carbon の RegisterEventHotKey）
//
// 組み立てと入れ方は install.sh。

import AppKit
import Carbon

let defaultHotkey = "control+option+v"
let logURL = FileManager.default.homeDirectoryForCurrentUser
    .appendingPathComponent("Library/Logs/voice-relay-key.log")

func say(_ s: String) {
    let f = ISO8601DateFormatter()
    let line = "\(f.string(from: Date())) \(s)\n"
    if let h = try? FileHandle(forWritingTo: logURL) {
        h.seekToEndOfFile(); h.write(line.data(using: .utf8)!); try? h.close()
    } else {
        try? line.data(using: .utf8)!.write(to: logURL)
    }
}

func alertSound(_ cfg: [String: Any]) {
    let sounds = cfg["sounds"] as? [String: Any] ?? [:]
    let name = (sounds["attention"] as? String) ?? "Basso"
    guard !name.isEmpty else { return }
    let p = Process()
    p.executableURL = URL(fileURLWithPath: "/usr/bin/afplay")
    p.arguments = ["/System/Library/Sounds/\(name).aiff"]
    try? p.run()
}

func notify(_ body: String, cfg: [String: Any] = [:], wait: Bool = false) {
    alertSound(cfg)
    let p = Process()
    p.executableURL = URL(fileURLWithPath: "/usr/bin/osascript")
    p.arguments = ["-e", "on run argv", "-e", "display notification (item 1 of argv) with title \"音声転写\"",
                   "-e", "end run", body]
    do {
        try p.run()
        if wait { p.waitUntilExit() }
    } catch {}
}

// ---- 設定 ----

func readConfig() -> [String: Any] {
    let path = ProcessInfo.processInfo.environment["VOICE_RELAY_CONFIG"]
        ?? FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(".config/voice-relay/config.json").path
    guard let data = FileManager.default.contents(atPath: path),
          let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return [:] }
    return obj
}

let keyCodes: [String: Int] = [
    "a": kVK_ANSI_A, "b": kVK_ANSI_B, "c": kVK_ANSI_C, "d": kVK_ANSI_D, "e": kVK_ANSI_E, "f": kVK_ANSI_F,
    "g": kVK_ANSI_G, "h": kVK_ANSI_H, "i": kVK_ANSI_I, "j": kVK_ANSI_J, "k": kVK_ANSI_K, "l": kVK_ANSI_L,
    "m": kVK_ANSI_M, "n": kVK_ANSI_N, "o": kVK_ANSI_O, "p": kVK_ANSI_P, "q": kVK_ANSI_Q, "r": kVK_ANSI_R,
    "s": kVK_ANSI_S, "t": kVK_ANSI_T, "u": kVK_ANSI_U, "v": kVK_ANSI_V, "w": kVK_ANSI_W, "x": kVK_ANSI_X,
    "y": kVK_ANSI_Y, "z": kVK_ANSI_Z,
    "0": kVK_ANSI_0, "1": kVK_ANSI_1, "2": kVK_ANSI_2, "3": kVK_ANSI_3, "4": kVK_ANSI_4,
    "5": kVK_ANSI_5, "6": kVK_ANSI_6, "7": kVK_ANSI_7, "8": kVK_ANSI_8, "9": kVK_ANSI_9,
    "space": kVK_Space,
]
let modifierBits: [String: Int] = ["control": controlKey, "option": optionKey, "command": cmdKey, "shift": shiftKey]

/// "command+shift+m" → (キーの番号, 修飾キー)。形が違えば nil（voice-relay.py の hotkey_valid と同じ決まり）
func parseHotkey(_ s: String) -> (UInt32, UInt32)? {
    // 空の要素を残す（"control++v" を Python の str.split と同じく不可にする）
    let parts = s.lowercased().split(separator: "+", omittingEmptySubsequences: false).map(String.init)
    guard parts.count >= 2, let key = parts.last, let code = keyCodes[key] else { return nil }
    var mods = 0
    for m in parts.dropLast() {
        guard let bit = modifierBits[m], mods & bit == 0 else { return nil }
        mods |= bit
    }
    guard mods & (controlKey | optionKey | cmdKey) != 0 else { return nil }   // shift だけは不可
    return (UInt32(code), UInt32(mods))
}

func findPython(_ cfg: [String: Any]) -> String? {
    if let p = cfg["python"] as? String, !p.isEmpty { return (p as NSString).expandingTildeInPath }
    for p in ["/opt/homebrew/bin/python3", "/usr/local/bin/python3", "/usr/bin/python3"]
    where FileManager.default.isExecutableFile(atPath: p) {
        return p
    }
    return nil
}

// アプリはリポジトリの build/VoiceRelay.app に置く
let script = Bundle.main.bundleURL.deletingLastPathComponent().deletingLastPathComponent()
    .appendingPathComponent("voice-relay.py").path

// ---- キー ----

func onPress() {
    let pressedAt = Date().timeIntervalSince1970   // voice-relay.py がキーから開始の音までを測る
    let cfg = readConfig()
    guard let python = findPython(cfg) else {
        say("python が見つからない")
        notify("Python が見つかりません。設定の python に場所を書いてください", cfg: cfg)
        return
    }
    guard FileManager.default.fileExists(atPath: script) else {
        say("voice-relay.py が無い: \(script)")
        notify("voice-relay.py が見つかりません（\(script)）", cfg: cfg)
        return
    }
    let p = Process()
    p.executableURL = URL(fileURLWithPath: python)
    p.arguments = [script, "toggle"]
    var env = ["PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": NSHomeDirectory(),
               "LANG": "ja_JP.UTF-8", "VOICE_RELAY_PRESSED_AT": String(pressedAt)]
    for key in ["VOICE_RELAY_CONFIG", "TMUX_TMPDIR", "VR_AUDIO_SOCKET"] {
        if let v = ProcessInfo.processInfo.environment[key] { env[key] = v }
    }
    p.environment = env
    do { try p.run() } catch {
        say("toggle を起こせない: \(error)")
        notify("voice-relay を起こせません（\(error.localizedDescription)）", cfg: cfg)
    }
}

var spec = EventTypeSpec(eventClass: OSType(kEventClassKeyboard), eventKind: UInt32(kEventHotKeyPressed))
InstallEventHandler(GetApplicationEventTarget(), { _, _, _ in onPress(); return noErr }, 1, &spec, nil, nil)

NSApplication.shared.setActivationPolicy(.accessory)   // これが無いとキーの知らせが届かない（試作で確かめた）

let cfg = readConfig()
var wanted = defaultHotkey
var parsed: (UInt32, UInt32)?
if let raw = cfg["hotkey"] {
    if let s = raw as? String, let p = parseHotkey(s) {
        wanted = s
        parsed = p
    } else {
        notify("設定の hotkey「\(raw)」が読めないので \(defaultHotkey) で動きます", cfg: cfg)
        parsed = parseHotkey(defaultHotkey)
    }
} else {
    parsed = parseHotkey(defaultHotkey)
}
var ref: EventHotKeyRef?
let status = RegisterEventHotKey(parsed!.0, parsed!.1, EventHotKeyID(signature: OSType(0x76726b79), id: 1),
                                 GetApplicationEventTarget(), 0, &ref)
if status == noErr {
    say("キー \(wanted) を登録した（\(script)）")
} else {
    say("キー \(wanted) を登録できない: \(status)")
    notify("キー \(wanted) を登録できません（ほかのアプリが使っている可能性）", cfg: cfg, wait: true)
    exit(1)
}
NSApplication.shared.run()
