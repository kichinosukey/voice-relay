#!/usr/bin/env python3
"""1つのキーで録音を始めて止め、文字起こしを Claude Code・Antigravity CLI（agy）の入力欄に貼る。

VoiceRelay.app（swift/voice-relay-key.swift）がキーを受けて `voice-relay.py toggle` で呼ぶ（Karabiner の規則から呼んでもよい）。

録音と文字起こしは自作の命令 vr-audio（swift/vr-audio.swift）を使う。マイクで録り、最初の音が来た時点で
開始の音を鳴らす。止めたら vr-audio transcribe（端末内の Apple の音声認識）で文字にする。

  押す1回目: 録音を始める（貼り先の tmux のペイン、herdr のペイン、Herdr.app のターミナル、または Terminal のタブを覚える）
  押す2回目: 録音を止め、文字起こしを待って、覚えた貼り先に貼る。Enter は押さない
  文字起こし待ちの間に押す: 「文字起こし中」と通知するだけ

貼り先の道は4つ:
  - tmux の道: 前面のタブが tmux の端末なら、そのペインに tmux の括弧付き貼り付けで入れる
  - herdr の道: 前面のタブで herdr が動いていれば、herdr で選ばれているペインに括弧付き貼り付けで入れる
  - Herdr.app の道: 前面が Herdr.app なら、選ばれているターミナルを覚え、クリップボードを経て
    herdr-app do terminal.paste（括弧付き貼り付け）で入れる。前面のアプリは変えない
  - Terminal の道: tmux の外の Terminal のタブなら、そのタブを前に出して Cmd+V で入れる

守ること:
  - 黙って終わらない。失敗はすべて通知・音・記録（jsonl）に届ける
  - この道具が始めていない録音（ほかの道具や手で始めた録音）は止めない
  - 貼るのは、条件に合う貼り先で Claude Code か agy が前面にいるときだけ。それ以外はクリップボード
  - 文字起こしの本文は記録に書かない

設定は ~/.config/voice-relay/config.json（無ければ既定値。環境変数 VOICE_RELAY_CONFIG で差し替え）。

  python3 voice-relay.py toggle
"""
from __future__ import annotations

import fcntl
import json
import math
import os
import signal
import subprocess
import sys
import time
from contextlib import contextmanager, suppress
from pathlib import Path

# ---- 設定（configure() が設定ファイルで上書きする） ----

DEFAULT_CONFIG = Path.home() / ".config" / "voice-relay" / "config.json"
DEFAULT_LOG = Path.home() / ".local" / "state" / "voice-relay" / "voice-relay.jsonl"

# キーから呼ぶと（VoiceRelay.app・Karabiner とも）PATH が最小なので、which に頼らずこの順に探す。
SEARCH_DIRS = [Path.home() / ".local" / "bin", Path("/opt/homebrew/bin"), Path("/usr/local/bin")]

TMUX = "tmux"                # configure() が絶対パスに置き換える
TMUX_SOCKET = ""             # configure() が uid から決める
HERDR = "herdr"              # configure() が絶対パスに置き換える
HERDR_APP = "herdr-app"      # Herdr.app の命令。configure() が絶対パスに置き換える
HERDR_CORE = "herdr-core"    # Herdr.app のターミナルを持つ命令。configure() が絶対パスに置き換える
HERDR_APP_NAME = "Herdr"     # Herdr.app が前面のときの、System Events のアプリの名前
OSASCRIPT = "/usr/bin/osascript"
PBCOPY = "/usr/bin/pbcopy"
PS = "/bin/ps"
AFPLAY = "/usr/bin/afplay"
REQUIRED = []                # tmux と afplay は入れない（無くても録音と貼り付けは止めない）
SCRIPTABLE_TERMINAL = "Terminal"  # 窓とタブの tty を AppleScript で聞けるアプリ

# 音の合図。画面を見なくても段が分かるように鳴らす。設定の sounds で名前を差し替えられる。
SOUND_DIR = "/System/Library/Sounds"
DEFAULT_SOUNDS = {
    "start": "Tink",        # 録音が始まった。話してよい
    "stop": "Pop",          # 録音が止まった。文字起こしを待つ
    "pasted": "Glass",      # 入力欄に貼れた
    "attention": "Basso",   # それ以外。通知を見る（クリップボード行き・失敗など）
    "quiet": "Basso",       # 録音中、最初の4秒に声が届いていない（マイクのミュート・つまみを見る）
}
SOUNDS = dict(DEFAULT_SOUNDS)

MIC = ""                      # 装置の名前。"" なら Mac の既定の入力
DEFAULT_MAX_SECONDS = 600
MAX_SECONDS = DEFAULT_MAX_SECONDS
MAX_SECONDS_RANGE = (10, 3600)
DEFAULT_VR_AUDIO = str(Path(__file__).resolve().parent / "build" / "vr-audio")
VR_AUDIO = DEFAULT_VR_AUDIO
WAV_KEEP = 24 * 3600          # 秒。残した wav（文字起こしに失敗したもの）を消すまで
ERR_LOG_MAX = 256 * 1024      # バイト。vr-audio.err がこれを超えたら末尾だけ残して切り詰める
ERR_LOG_KEEP = 64 * 1024
# 「ほぼ空」: この秒以上録って、文字がこの数以下。話したのに文字にならなかった回とみなし、
# 貼らずに wav を残す（音が小さいのか、文字起こしが落としたのかを後で分けるため）
NEARLY_EMPTY_SECONDS = 5
NEARLY_EMPTY_CHARS = 5
# 「薄い」: この秒以上録って、1秒あたりの字数がこれ未満。貼りはするが wav を残す
# （小声・騒音・Bluetooth のマイクで認識が崩れた録音を、後で聞き直して比べる材料にするため）
SPARSE_SECONDS = 10
SPARSE_CHARS_PER_SECOND = 3.0
STOP_WAIT = 3                 # 秒。止める合図のあと、録音の命令が終わるのを待つ
SNAPSHOT_TIMEOUT = 1.0        # 秒。押した瞬間の宛先を控える問い合わせを、これで打ち切る
GUARD_POLL = 1.0              # 秒。録音中の見守りで、録音の命令が終わったかを見る間隔
MARK_REFRESH = 20             # 秒。herdr の印を付け直す間隔
MARK_TTL_MS = 30000           # herdr の印の寿命。voice-relay が落ちても、これで消える
PREPARING_LABEL = "⏳ 準備中"         # 押してから、vr-audio が最初の音を受け取る（開始の音が鳴る）まで
RECORDING_LABEL = "🎙 録音中"
QUIET_LABEL = "🔇 音が届いていない"   # 直近 QUIET_SECONDS 秒、ずっと QUIET_DB を下回っている
METER_BARS = "▁▂▃▄▅▆▇█"               # バー1本の高さ。-60 dB（▁）から -10 dB 以上（█）まで
METER_SLICES = 5                      # 直近1秒を 0.2秒ずつに分け、それぞれをバー1本にして並べる（波形のように動く）
DONE_LABEL = "✅ 挿入しました"
DONE_TTL_MS = 5000                    # 挿入できたら、これだけの間「挿入しました」を出してから元に戻る
QUIET_DB = -40.0                      # vr-audio の「声が届いていない」の判定と同じ
QUIET_SECONDS = 4
TRANSCRIBING_LABEL = "📝 文字起こし中"
# 秒。開始のあと、最初の音か失敗を見張る。常駐の vr-audio で音が来ないと、3秒待ってから新しいプロセスで
# 録り直し、そちらもさらに3秒待つ（最初の音まで約4.5秒、失敗と決まるまで約6.5秒）。それより長くとる
WATCH_FOR = 8

# キーは VoiceRelay.app（swift/voice-relay-key.swift）が設定の hotkey を読んで受ける。
# ここでは形だけ確かめる（アプリの parseHotkey と同じ決まり）。
HOTKEY_MODIFIERS = ("control", "option", "command", "shift")
HOTKEY_KEYS = set("abcdefghijklmnopqrstuvwxyz0123456789") | {"space"}


def hotkey_valid(s) -> bool:
    """"command+shift+m" の形か。修飾キーは重ねず、shift だけは不可。"""
    if not isinstance(s, str):
        return False
    parts = s.lower().split("+")
    if len(parts) < 2 or parts[-1] not in HOTKEY_KEYS:
        return False
    mods = parts[:-1]
    if len(set(mods)) != len(mods) or any(m not in HOTKEY_MODIFIERS for m in mods):
        return False
    return any(m != "shift" for m in mods)

TERMINAL_APPS = ["Terminal"]  # 前面がこのどれかのときだけ tmux に貼る
SESSION_PREFIX = ""           # 貼ってよい tmux のセッション名の頭。"" ならすべて

# 貼り先にするエージェント。キーは ps の comm。貼る直前に確認の画面かを見るかを、道ごとに持つ:
#   herdr_status_check: herdr の道。herdr は agy を見分けられず unknown や古い claude の状態を返すので、agy では見ない
#   herdr_app_status_check: Herdr.app の道。agy も状態を伝え、確認・質問の画面では blocked になる（実測）
AGENTS = {
    "claude": {"label": "Claude Code", "herdr_status_check": True, "herdr_app_status_check": True},
    "agy": {"label": "Antigravity", "herdr_status_check": False, "herdr_app_status_check": True},
}
SUPPORTED_AGENTS_LABEL = "・".join(a["label"] for a in AGENTS.values())

STATE_DIR = Path.home() / ".cache" / "voice-relay"
STATE = STATE_DIR / "state.json"
# Herdr.app のサイドバーに出す印。Herdr.app の mod（herdr-app/vr-mark.js）がこのフォルダを見張って読む。
# 録音中に書き続ける wav と分けて、見張りが wav の書き込みで起きないようにする
HERDR_APP_MARK_DIR = STATE_DIR / "mark"
HERDR_APP_MARK = HERDR_APP_MARK_DIR / "herdr-app.json"
LOCK = STATE_DIR / "state.lock"
LOG = DEFAULT_LOG

LOCK_WAIT = 5                # 秒。取れなければ「ほかの操作の途中」
STALE_AFTER = 2 * 3600       # 秒。開始からこれを過ぎた状態は片付ける
TITLE = "音声転写"


class CommandError(Exception):
    """外の命令の失敗。どの命令で何が起きたかを持つ。"""


class Busy(Exception):
    """ロックが取れない（ほかの呼び出しが動いている）。"""


class PasteBlocked(Exception):
    """Terminal の道で貼れなかった（許可が無い・窓が閉じられた など）。本文はクリップボードに残る。"""


def find_command(name, configured=None) -> str:
    """命令の絶対パス。設定にあればそれ、無ければ SEARCH_DIRS の順に探す。
    見つからなければ名前だけを返す（toggle の手前で「命令が見つかりません」になる）。"""
    if configured:
        return os.path.expanduser(configured)
    for d in SEARCH_DIRS:
        p = Path(d) / name
        if p.is_file() and os.access(p, os.X_OK):
            return str(p)
    return name


def tmux_socket_path(env=None) -> str:
    """tmux の既定のソケット。キーから呼ぶと $TMUX が無いので自分で組む。"""
    env = os.environ if env is None else env
    base = env.get("TMUX_TMPDIR") or "/private/tmp"
    return f"{base.rstrip('/')}/tmux-{os.getuid()}/default"


def configure(path=None, report=True):
    """設定ファイルを読んで反映する。無ければ既定値。読めなければ既定値で動き、通知する。"""
    global TMUX, TMUX_SOCKET, HERDR, HERDR_APP, HERDR_CORE, REQUIRED, SOUNDS, TERMINAL_APPS, SESSION_PREFIX, LOG
    global MIC, MAX_SECONDS, VR_AUDIO
    p = Path(path or os.environ.get("VOICE_RELAY_CONFIG") or DEFAULT_CONFIG)
    cfg, err = {}, None
    if p.exists():
        try:
            cfg = json.loads(p.read_text(encoding="utf-8"))
            if not isinstance(cfg, dict):
                raise ValueError("JSON の object になっていない")
            for key, typ in (("session_prefix", str), ("terminal_apps", list), ("sounds", dict),
                             ("log", str), ("tmux", str), ("tmux_socket", str), ("herdr", str),
                             ("herdr_app", str), ("herdr_core", str),
                             ("mic", str), ("vr_audio", str), ("python", str), ("keep_mic_open", bool)):
                if key in cfg and not isinstance(cfg[key], typ):
                    raise ValueError(f"{key} の型が違う")
            if "hotkey" in cfg and not hotkey_valid(cfg["hotkey"]):
                raise ValueError("hotkey は control・option・command・shift と1文字を + でつなぐ（例 command+shift+m）")
            lo, hi = MAX_SECONDS_RANGE
            linger = cfg.get("mic_linger_seconds", 180)
            if isinstance(linger, bool) or not isinstance(linger, (int, float)) or not 0 <= linger <= 3600:
                raise ValueError("mic_linger_seconds は 0〜3600 の数にする")
            cap = cfg.get("max_seconds", DEFAULT_MAX_SECONDS)
            if isinstance(cap, bool) or not isinstance(cap, (int, float)) or not lo <= cap <= hi:
                raise ValueError(f"max_seconds は {lo}〜{hi} の数にする")
        except (OSError, ValueError) as e:
            cfg, err = {}, f"{p}: {e}"
    MIC = cfg.get("mic", "")
    MAX_SECONDS = cfg.get("max_seconds", DEFAULT_MAX_SECONDS)
    VR_AUDIO = os.path.expanduser(cfg["vr_audio"]) if cfg.get("vr_audio") else DEFAULT_VR_AUDIO
    SESSION_PREFIX = cfg.get("session_prefix", "")
    TERMINAL_APPS = list(cfg.get("terminal_apps") or ["Terminal"])
    SOUNDS = {**DEFAULT_SOUNDS, **(cfg.get("sounds") or {})}
    LOG = Path(os.path.expanduser(cfg["log"])) if cfg.get("log") else DEFAULT_LOG
    TMUX = find_command("tmux", cfg.get("tmux"))
    HERDR = find_command("herdr", cfg.get("herdr"))
    HERDR_APP = find_command("herdr-app", cfg.get("herdr_app"))
    HERDR_CORE = find_command("herdr-core", cfg.get("herdr_core"))
    TMUX_SOCKET = os.path.expanduser(cfg["tmux_socket"]) if cfg.get("tmux_socket") else tmux_socket_path()
    REQUIRED = [VR_AUDIO, OSASCRIPT, PBCOPY, PS]
    if err and report:
        notify(f"設定ファイルが読めないので既定値で動きます（{err}）")
        log("config_broken", error=err)


# ---- 外との境目（テストで差し替える） ----

def _cmd_label(argv) -> str:
    """失敗の文に出す命令の名前と短い引数。osascript の長い本体や複数行の引数は省く。"""
    name = os.path.basename(argv[0])
    if argv[1:2] == ["-e"]:
        return name
    return " ".join([name, *(a for a in argv[1:3] if "\n" not in a)])


def run(argv, input=None, timeout=30) -> str:
    name = os.path.basename(argv[0])
    label = _cmd_label(argv)
    try:
        proc = subprocess.run(argv, input=input, capture_output=True,
                              text=True, timeout=timeout)
    except subprocess.TimeoutExpired as e:
        # TimeoutExpired の文には引数がそのまま入る。herdr send-text は本文を引数で渡すので、文を使わない
        raise CommandError(f"{label}: {timeout}秒で時間切れ") from e
    except OSError as e:
        raise CommandError(f"{name}: {e.strerror or type(e).__name__}") from e
    if proc.returncode != 0:
        raise CommandError(f"{label}: "
                           f"{(proc.stderr or '').strip() or f'exit {proc.returncode}'}")
    return proc.stdout


def tmux(*args, input=None, timeout=30) -> str:
    return run([TMUX, "-S", TMUX_SOCKET, *args], input=input, timeout=timeout)


def play_sound(path) -> int:
    """音を切り離して鳴らす。終わりを待たない。"""
    if not os.path.exists(path):
        raise OSError(f"音のファイルが無い: {path}")
    proc = subprocess.Popen([AFPLAY, path], start_new_session=True, stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
    return proc.pid


def chime(kind) -> int | None:
    """合図の音。鳴らせなくても先へ進む（記録にだけ残す）。kind が None なら鳴らさない。"""
    name = SOUNDS.get(kind) if kind else None
    if not name:
        return None
    try:
        return play_sound(f"{SOUND_DIR}/{name}.aiff")
    except (OSError, CommandError) as e:
        log("sound_failed", sound=kind, error=str(e))
        return None


def notify(body, title=TITLE, sound="attention"):
    """Mac の通知。文字列は argv で渡す（AppleScript に埋め込まない）。
    音は通知より先に鳴らす（通知が失敗しても鳴る）。既定は「通知を見る」の音なので、
    失敗の通知を足しても鳴り忘れない。開始・停止・貼れたの3か所だけ音を明示する。"""
    chime(sound)
    try:
        run([OSASCRIPT, "-e", "on run argv",
             "-e", "display notification (item 2 of argv) with title (item 1 of argv)",
             "-e", "end run", title, body or " "], timeout=20)
    except CommandError as e:
        log("notify_failed", error=str(e))


def log(action, **fields):
    """記録に1行足す。本文は渡さない（呼ぶ側で文字数だけ渡す）。"""
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with LOG.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                                "action": action, **fields}, ensure_ascii=False) + "\n")
    except OSError:
        pass


# 前面のアプリと、前面が Terminal ならその窓の id と選ばれているタブの tty を1回で聞く。
# Terminal が前面でなければ Terminal に話しかけない（起動していない Terminal を立ち上げない）。
# Terminal の中では tab がタブ（部品）の意味になるので、区切りは文字コードで書く
FRONT_SCRIPT = """
tell application "System Events" to set a to name of first application process whose frontmost is true
if a is "Terminal" then
  try
    tell application "Terminal" to return a & (character id 9) & (id of front window as text) & (character id 9) & (tty of selected tab of front window)
  end try
end if
return a
"""


def front_app_and_tab(timeout=30) -> tuple[str | None, dict | None]:
    """(前面のアプリの名前, Terminal の窓の id とタブの tty)。聞けなければ (None, None)。"""
    try:
        out = run([OSASCRIPT, "-e", FRONT_SCRIPT], timeout=timeout).strip()
    except CommandError as e:
        log("frontmost_failed", error=str(e))
        return None, None
    parts = out.split("\t")
    app = parts[0] or None
    if len(parts) == 3 and parts[1].isdigit() and parts[2]:
        return app, {"window": int(parts[1]), "tty": parts[2]}
    if app == SCRIPTABLE_TERMINAL:
        log("terminal_tab_failed", error=f"読めない応答: {out[:80]}")
    return app, None


def tmux_clients(timeout=30) -> list[dict]:
    """tmux に繋がった端末。tmux が無い・サーバーが動いていなければ空。"""
    if not os.path.exists(TMUX):
        return []
    try:
        out = tmux("list-clients", "-F",
                   "#{client_activity}\t#{client_tty}\t#{session_name}\t#{pane_id}\t#{pane_pid}",
                   timeout=timeout)
    except CommandError as e:
        log("tmux_clients_failed", error=str(e))
        return []
    rows = []
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) == 5 and parts[0].isdigit() and parts[4].isdigit():
            rows.append({"activity": int(parts[0]), "tty": parts[1], "session": parts[2],
                         "pane": parts[3], "pane_pid": int(parts[4])})
    return rows


def process_table(timeout=30) -> list[dict]:
    out = run([PS, "-axo", "pid=,ppid=,stat=,tty=,comm="], timeout=timeout)
    rows = []
    for line in out.splitlines():
        parts = line.split(None, 4)
        if len(parts) == 5 and parts[0].isdigit():
            rows.append({"pid": int(parts[0]), "ppid": int(parts[1]), "stat": parts[2],
                         "tty": parts[3], "comm": os.path.basename(parts[4])})
    return rows


def pane_alive(pane) -> bool:
    try:
        return tmux("display-message", "-p", "-t", pane, "#{pane_id}").strip() == pane
    except CommandError:
        return False


def paste_to_pane(text, pane):
    # -p: 括弧付き貼り付け（Claude Code は受け付けるので改行が送信にならない）
    # -r: 改行を CR に置き換えない / -d: 貼ったらバッファを消す。Enter は送らない
    tmux("load-buffer", "-b", "voice-relay", "-", input=text)
    tmux("paste-buffer", "-p", "-r", "-d", "-b", "voice-relay", "-t", pane)


def herdr(session, *args, timeout=30) -> dict:
    """herdr の命令の result。session が "" なら既定のセッション。"""
    argv = [HERDR, *(["--session", session] if session else []), *args]
    out = run(argv, timeout=timeout)
    try:
        return json.loads(out)["result"]
    except (json.JSONDecodeError, KeyError, TypeError) as e:
        raise CommandError(f"herdr {' '.join(args[:2])}: JSON が読めない") from e


def herdr_session_of(command) -> str:
    """herdr のクライアントの命令の文字列から、繋いでいるセッションの名前。既定のセッションなら ""。"""
    parts = (command or "").split()
    for i, a in enumerate(parts):
        if a == "--session" and i + 1 < len(parts):
            return parts[i + 1]
        if a.startswith("--session="):
            return a.split("=", 1)[1]
    return ""


def herdr_focused_pane(session, timeout=30) -> str | None:
    """herdr で選ばれているペインの id。聞けなければ None。"""
    try:
        panes = herdr(session, "pane", "list", timeout=timeout).get("panes") or []
    except CommandError as e:
        log("herdr_panes_failed", error=str(e))
        return None
    return next((p.get("pane_id") for p in panes if p.get("focused")), None)


def herdr_foreground_pids(session, pane) -> list[int]:
    """herdr のペインで前面にいるプロセスの pid。聞けなければ空。"""
    try:
        info = herdr(session, "pane", "process-info", "--pane", pane).get("process_info") or {}
    except CommandError as e:
        log("herdr_process_info_failed", error=str(e))
        return []
    return [p["pid"] for p in info.get("foreground_processes") or [] if isinstance(p.get("pid"), int)]


def herdr_pane_alive(session, pane) -> bool:
    try:
        return (herdr(session, "pane", "get", pane).get("pane") or {}).get("pane_id") == pane
    except CommandError:
        return False


# 貼らない herdr のエージェントの状態。blocked は承認や質問の画面で、貼った文字は答えにならず消える。
# unknown は herdr が見分けられない状態
HERDR_HOLD_STATUSES = {"blocked": "確認の画面で止まっている", "unknown": "状態が分からない"}


def herdr_agent_status(session, pane) -> str | None:
    """herdr が見ているエージェントの状態（working・idle・done・blocked・unknown）。聞けなければ None。"""
    try:
        agent = herdr(session, "agent", "get", pane).get("agent") or {}
    except CommandError as e:
        log("herdr_agent_failed", error=str(e))
        return None
    status = agent.get("agent_status")
    return status if isinstance(status, str) else None


def herdr_app_mark_kind(label) -> str:
    """印の種類。mod は絵文字を読まずに、これで色を決める。"""
    return {PREPARING_LABEL: "preparing", QUIET_LABEL: "quiet", TRANSCRIBING_LABEL: "transcribing",
            DONE_LABEL: "done"}.get(label, "recording")


def write_herdr_app_mark(terminal, label=None, ttl_ms=None):
    """Herdr.app のサイドバーの印を書く（label が None なら消す）。
    書きかけを mod に読ませないよう、一時ファイルに書いてから置き換える。失敗しても録音・貼り付けは止めない。"""
    tmp = HERDR_APP_MARK_DIR / f".herdr-app.{os.getpid()}.tmp"
    try:
        if label is None:
            HERDR_APP_MARK.unlink(missing_ok=True)
            return
        updated = int(now() * 1000)
        body = {"version": 1, "terminal": terminal, "label": label, "kind": herdr_app_mark_kind(label),
                "updated_at": updated, "expires_at": updated + int(ttl_ms or MARK_TTL_MS)}
        HERDR_APP_MARK_DIR.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(body, ensure_ascii=False), encoding="utf-8")
        tmp.replace(HERDR_APP_MARK)
    except OSError as e:
        with suppress(OSError):
            tmp.unlink(missing_ok=True)
        log("herdr_app_mark_failed", error=e.strerror or type(e).__name__)


def herdr_mark(target, label=None, ttl_ms=None):
    """herdr のサイドバーで、宛先のペインのエージェントの表示名を label にする（None なら元に戻す）。
    結果を待たない（herdr が遅くてもキーの操作を待たせない）。--seq で、遅れて届いた古い書き込みは herdr が捨てる。
    Herdr.app の宛先では、サイドバーの mod が読む印のファイルを書く。"""
    if not target:
        return
    if target.get("route") == "herdr-app":
        if target.get("terminal"):
            write_herdr_app_mark(target["terminal"], label, ttl_ms)
        return
    if target.get("route") != "herdr":
        return
    argv = [HERDR, *(["--session", target["session"]] if target.get("session") else []),
            "pane", "report-metadata", target["pane"], "--source", "voice-relay",
            "--seq", str(time.time_ns() // 1000)]
    argv += ["--display-agent", label, "--ttl-ms", str(int(ttl_ms or MARK_TTL_MS))] if label \
        else ["--clear-display-agent"]
    try:
        subprocess.Popen(argv, start_new_session=True, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
    except OSError as e:
        log("herdr_mark_failed", error=e.strerror or type(e).__name__)


def paste_to_herdr(text, session, pane):
    # herdr に貼り付けの命令は無いが、send-text は文字をそのままペインに届ける。
    # 括弧付き貼り付けの印で包めば、Claude Code は改行を送信にしない。Enter は送らない
    # send-text は成功すると何も出さない（JSON を返さない）ので、終了コードだけで確かめる
    run([HERDR, *(["--session", session] if session else []),
         "pane", "send-text", pane, f"\x1b[200~{text}\x1b[201~"])


def herdr_app_json(*args, timeout=30) -> dict:
    """herdr-app の命令の出力（JSON）。"""
    out = run([HERDR_APP, *args], timeout=timeout)
    try:
        data = json.loads(out)
    except json.JSONDecodeError as e:
        raise CommandError(f"herdr-app {' '.join(args[:2])}: JSON が読めない") from e
    if not isinstance(data, dict):
        raise CommandError(f"herdr-app {' '.join(args[:2])}: JSON が読めない")
    return data


def herdr_app_focused(timeout=30) -> dict | None:
    """Herdr.app で選ばれているペインと、そのターミナル（t3 など）。聞けなければ None。
    ペインがターミナルでない（mod のペインなど）ときは terminal が None。"""
    try:
        status = herdr_app_json("status", timeout=timeout)
    except CommandError as e:
        log("herdr_app_status_failed", error=str(e))
        return None
    try:
        listing = herdr_app_json("ls", timeout=timeout)
    except CommandError as e:
        log("herdr_app_ls_failed", error=str(e))
        return None
    pane = status.get("focused_pane")
    terminal = None
    if pane:
        for space in listing.get("spaces") or []:
            for tab in (space or {}).get("tabs") or []:
                for t in (tab or {}).get("terminals") or []:
                    if (t or {}).get("pane") == pane and t.get("terminal"):
                        terminal = t["terminal"]
    return {"pane": pane, "terminal": terminal}


def herdr_core_get(terminal, timeout=30) -> dict | None:
    """herdr-core が持つターミナルの様子（state・foreground・status）。聞けなければ None。"""
    try:
        data = json.loads(run([HERDR_CORE, "get", terminal, "--json"], timeout=timeout))
    except (CommandError, json.JSONDecodeError) as e:
        log("herdr_core_get_failed", error=str(e))
        return None
    return data if isinstance(data, dict) else None


def paste_to_herdr_app(terminal):
    # herdr-core send は Enter まで送るので使わない。クリップボードの中身を、ターミナルを選んでから貼る。
    # terminal.paste は括弧付き貼り付けなので、改行が送信にならない。Enter は送らない
    run([HERDR_APP, "do", "pane.focus", "--terminal", terminal])
    run([HERDR_APP, "do", "terminal.paste"])


def to_clipboard(text):
    run([PBCOPY], input=text)


# 控えた窓を前に出し、控えた tty のタブを選び、Terminal が前面になったのを確かめてから Cmd+V。
# Terminal の Cmd+V は括弧付き貼り付けになるので、改行で送信されない。Enter は送らない。
PASTE_VIA_TERMINAL = """
on run argv
  set wid to (item 1 of argv) as integer
  set ttyPath to item 2 of argv
  tell application "Terminal"
    set w to window id wid
    set found to false
    repeat with t in tabs of w
      if tty of t is ttyPath then
        set selected tab of w to t
        set found to true
        exit repeat
      end if
    end repeat
    if not found then error "tab gone" number 9001
    set index of w to 1
    activate
  end tell
  set isFront to false
  repeat 40 times
    tell application "System Events" to set isFront to (frontmost of process "Terminal")
    if isFront then exit repeat
    delay 0.05
  end repeat
  if not isFront then error "not front" number 9002
  tell application "Terminal"
    if (id of front window) is not wid then error "not front" number 9002
  end tell
  tell application "System Events" to keystroke "v" using command down
end run
"""


def paste_via_terminal(window_id, tty):
    """クリップボードの中身を、控えた Terminal のタブに Cmd+V で貼る。
    貼れなければ PasteBlocked（本文は呼ぶ側がクリップボードに入れてある）。"""
    try:
        run([OSASCRIPT, "-e", PASTE_VIA_TERMINAL, str(window_id), tty])
    except CommandError as e:
        msg = str(e)
        # 番号は osascript の末尾の「(番号)」で見る。括弧なしだと窓の id（例 10023）に誤って当たる
        if "(1002)" in msg or "(-1719)" in msg or "not allowed" in msg or "許可" in msg:
            raise PasteBlocked("Cmd+V を送る許可が無い。システム設定 > プライバシーとセキュリティ > "
                               "アクセシビリティで、この道具を呼んでいるアプリを許可してください") from e
        if "(9001)" in msg or "(-1728)" in msg:
            raise PasteBlocked("Terminal の窓かタブが閉じられていた") from e
        if "(9002)" in msg:
            raise PasteBlocked("Terminal を前面にできなかった") from e
        raise


def spawn_deliver(rec_id):
    """待ちと貼り付けを切り離して動かす。キーからの呼び出しはすぐ返す。"""
    subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "deliver", rec_id],
                     start_new_session=True, stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)


def spawn_watch(rec_id):
    """開始のあと、最初の音か失敗を見張る（自作の録音の道）。キーからの呼び出しはすぐ返す。"""
    subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "watch", rec_id],
                     start_new_session=True, stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)


def spawn_record(wav, ready) -> int:
    """自作の命令で録音を始める（切り離す）。pid を返す。標準エラーはキャッシュに残す。"""
    argv = [VR_AUDIO, "record", str(wav), "--max", str(MAX_SECONDS), "--ready", str(ready)]
    if MIC:
        argv += ["--mic", MIC]
    name = SOUNDS.get("start")
    if name:
        argv += ["--sound", f"{SOUND_DIR}/{name}.aiff"]
    quiet = SOUNDS.get("quiet")
    if quiet:
        argv += ["--quiet-sound", f"{SOUND_DIR}/{quiet}.aiff"]
    with (STATE_DIR / "vr-audio.err").open("a") as err:
        proc = subprocess.Popen(argv, start_new_session=True, stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=err, close_fds=True)
    return proc.pid


def process_command(pid) -> str | None:
    """pid の命令の文字列。もう無ければ None。"""
    try:
        return run([PS, "-o", "command=", "-p", str(pid)]).strip() or None
    except CommandError:
        return None


def list_commands(timeout=30) -> list[tuple[int, str]]:
    """動いているプロセスの (pid, 命令の文字列)。"""
    rows = []
    for line in run([PS, "-axo", "pid=,command="], timeout=timeout).splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) == 2 and parts[0].isdigit():
            rows.append((int(parts[0]), parts[1]))
    return rows


def send_signal(pid, sig):
    os.kill(pid, sig)


now = time.time
sleep = time.sleep


# ---- 状態ファイルとロック ----

@contextmanager
def locked(wait=LOCK_WAIT):
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    with LOCK.open("a") as fh:          # ロックのファイルは消さない
        deadline = now() + wait
        while True:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if now() >= deadline:
                    raise Busy()
                sleep(0.1)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def read_state() -> dict | None:
    try:
        obj = json.loads(STATE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, json.JSONDecodeError):
        return {"phase": "broken"}
    return obj if isinstance(obj, dict) else {"phase": "broken"}


def write_state(st):
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
    tmp.replace(STATE)


def clear_state(expected_id=None):
    st = read_state()
    if st is None:
        return
    if expected_id is not None and st.get("id") != expected_id:
        return                      # 別の録音の状態は消さない
    try:
        STATE.unlink()
    except FileNotFoundError:
        pass
    if not st.get("mark_done"):
        herdr_mark(st.get("target"))   # どの終わり方でもここを通るので、印はここで外す（「挿入しました」は寿命で消す）


# ---- 中身 ----

def wait_limit(duration) -> float:
    """文字起こしを待つ上限（秒）。"""
    return min(600.0, 60.0 + float(duration or 0))


def fmt_duration(seconds) -> str:
    s = int(round(float(seconds or 0)))
    if s >= 3600:
        return f"{s // 3600}時間{s % 3600 // 60}分"
    if s >= 60:
        return f"{s // 60}分{s % 60}秒"
    return f"{s}秒"


def build_body(text, duration) -> tuple[str, int]:
    """(貼る文, 本文の文字数)。本文が空なら ("", 0)。"""
    cleaned = (text or "").strip()
    if not cleaned:
        return "", 0
    return f"{TITLE}（{fmt_duration(duration)}）\n{cleaned}", len(cleaned)


def agent_label(agent: str | None) -> str:
    """通知に出すエージェントの名前。"""
    return AGENTS.get(agent or "", {}).get("label") or (agent or "Claude Code")


def _is_foreground_agent(p, agent=None) -> bool:
    """前面にいて止まっていない（Ctrl+Z でない）エージェント。agent が None なら AGENTS のどれか。"""
    ok = p["comm"] in AGENTS if agent is None else p["comm"] == agent
    return ok and "+" in p["stat"] and "T" not in p["stat"]


def _children_by_ppid(table) -> dict[int, list[dict]]:
    children: dict[int, list[dict]] = {}
    for p in table:
        children.setdefault(p["ppid"], []).append(p)
    return children


def foreground_agent_at(pid, table) -> tuple[int, str] | None:
    """pid そのものが前面にいるエージェントなら (pid, エージェント)。"""
    for p in table:
        if p["pid"] == pid:
            return (pid, p["comm"]) if _is_foreground_agent(p) else None
    return None


def foreground_agent_under(pane_pid, table, children=None) -> tuple[int, str] | None:
    """ペインの子孫で、前面にいて止まっていないエージェントの (pid, エージェント)。
    script などで包むと pane_current_command は bash に見えるので、子孫をたどる。"""
    if children is None:
        children = _children_by_ppid(table)
    todo = [pane_pid]
    visited = {pane_pid}
    while todo:
        for c in children.get(todo.pop(), []):
            if _is_foreground_agent(c):
                return c["pid"], c["comm"]
            if c["pid"] not in visited:
                visited.add(c["pid"])
                todo.append(c["pid"])
    return None


def agent_still_foreground(pid, table, agent=None) -> bool:
    """開始時に控えた pid が、まだ前面にいて止まっていないか（agent を渡せば、同じエージェントのままか）。"""
    for p in table:
        if p["pid"] == pid:
            return _is_foreground_agent(p, agent)
    return False


def short_tty(tty) -> str:
    """/dev/ttys003 → ttys003（ps の tty の列と同じ形）。"""
    return (tty or "").removeprefix("/dev/")


def foreground_agent_on_tty(tty, table) -> tuple[int, str] | None:
    """Terminal のタブの tty にいるプロセスとその子孫で、前面にいて止まっていないエージェントの (pid, エージェント)。
    script などで包むとエージェントは別の tty で動くので、子孫をたどる。"""
    t = short_tty(tty)
    children = _children_by_ppid(table)
    for p in table:
        if p.get("tty") != t:
            continue
        if _is_foreground_agent(p):
            return p["pid"], p["comm"]
        found = foreground_agent_under(p["pid"], table, children=children)
        if found is not None:
            return found
    return None


def describe(target) -> str:
    """通知に出す貼り先の名前。"""
    if target.get("route") == "terminal":
        return f"Terminal {short_tty(target['tty'])}"
    if target.get("route") == "herdr":
        return " ".join(x for x in ("herdr", target["session"], target["pane"]) if x)
    if target.get("route") == "herdr-app":
        return f"Herdr {target['terminal']}"
    return f"{target['session']} {target['pane']}"


def capture_front() -> dict:
    """押した瞬間の画面を控える。前面のアプリとタブ・tmux の端末・プロセスの一覧・命令一覧を同時に聞き、
    前面のタブで herdr が動いていれば、セッションが分かった時点で選ばれているペインを聞く。
    どの問い合わせも SNAPSHOT_TIMEOUT で打ち切る（打ち切ったものは「無い」として扱う）。"""
    from concurrent.futures import ThreadPoolExecutor   # 読み込みに約0.01秒かかるので、録音を起こした後で読む
    t0 = now()

    def table_or_empty():
        try:
            return process_table(timeout=SNAPSHOT_TIMEOUT)
        except CommandError as e:
            log("process_table_failed", error=str(e))
            return []

    def commands_or_none():
        try:
            return list_commands(timeout=SNAPSHOT_TIMEOUT)
        except CommandError as e:
            log("orphan_scan_failed", error=str(e))
            return None

    with ThreadPoolExecutor(max_workers=4) as ex:
        f_front = ex.submit(front_app_and_tab, timeout=SNAPSHOT_TIMEOUT)
        f_clients = ex.submit(tmux_clients, timeout=SNAPSHOT_TIMEOUT)
        f_table = ex.submit(table_or_empty)
        f_cmds = ex.submit(commands_or_none)
        app, tab = f_front.result()
        clients, table, commands = f_clients.result(), f_table.result(), f_cmds.result()
    snap = {"app": app, "tab": tab, "clients": clients, "table": table, "commands": commands,
            "herdr": None, "herdr_app": None}
    if app == HERDR_APP_NAME and not SESSION_PREFIX:
        snap["herdr_app"] = herdr_app_focused(timeout=SNAPSHOT_TIMEOUT)
    if tab and not SESSION_PREFIX and not any(c["tty"] == tab["tty"] for c in clients):
        client_pid = herdr_client_on_tty(tab["tty"], table)
        if client_pid is not None:
            command = dict(commands).get(client_pid) if commands is not None else process_command(client_pid)
            session = herdr_session_of(command) if command is not None else None
            pane = herdr_focused_pane(session, timeout=SNAPSHOT_TIMEOUT) if command is not None else None
            snap["herdr"] = {"client_pid": client_pid, "command": command,
                             "session": session, "pane": pane}
    snap["snapshot_s"] = round(now() - t0, 3)
    return snap


def pick_target(snap) -> tuple[dict | None, str]:
    """控えた画面（capture_front）から (貼り先, 貼り先が無いときの理由)。前面やペインを聞き直さない。"""
    app, tab, clients, table = snap["app"], snap["tab"], snap["clients"], snap["table"]
    if app == HERDR_APP_NAME:
        if SESSION_PREFIX:
            return None, "Herdr は tmux の外（session_prefix を設定しているので貼らない）"
        return herdr_app_target(snap.get("herdr_app"))
    if app not in TERMINAL_APPS:
        return None, f"前面が {app or '不明'}"
    if app != SCRIPTABLE_TERMINAL:
        tab = None
    if tab:
        # 前面のタブが tmux の端末ならそのペイン。herdr が動いていれば herdr の道。どちらでもなければ Terminal の道
        client = next((c for c in clients if c["tty"] == tab["tty"]), None)
        if client is None:
            if SESSION_PREFIX and herdr_client_on_tty(tab["tty"], table) is not None:
                return None, "herdr は tmux の外（session_prefix を設定しているので貼らない）"
            if snap.get("herdr"):
                return herdr_target(snap["herdr"])
            return terminal_target(tab, table)
    else:
        # タブの tty が聞けないアプリでは、最後に操作された tmux の端末
        client = max(clients, key=lambda c: c["activity"]) if clients else None
        if client is None:
            return None, "tmux に繋がった端末が無い"
    if not client["session"].startswith(SESSION_PREFIX):
        return None, f"{client['session']} は「{SESSION_PREFIX}」で始まるセッションでない"
    found = foreground_agent_under(client["pane_pid"], table)
    if found is None:
        return None, f"{client['session']} {client['pane']} で {SUPPORTED_AGENTS_LABEL} が前面にいない"
    return {"route": "tmux", "pane": client["pane"], "session": client["session"],
            "agent": found[1], "agent_pid": found[0]}, ""


def terminal_target(tab, table) -> tuple[dict | None, str]:
    name = f"Terminal {short_tty(tab['tty'])}"
    if SESSION_PREFIX:
        # セッション名で選べないので、絞る設定があるときは tmux の外には貼らない
        return None, f"{name} は tmux の外（session_prefix を設定しているので貼らない）"
    found = foreground_agent_on_tty(tab["tty"], table)
    if found is None:
        return None, f"{name} で {SUPPORTED_AGENTS_LABEL} が前面にいない"
    return {"route": "terminal", "window": tab["window"], "tty": tab["tty"],
            "agent": found[1], "agent_pid": found[0]}, ""


def herdr_client_on_tty(tty, table) -> int | None:
    """Terminal のタブの tty で前面にいる herdr のクライアントの pid。
    herdr ではエージェントはクライアントの子孫でなくサーバーの子孫なので、tty をたどっても見つからない。"""
    t = short_tty(tty)
    for p in table:
        if p.get("tty") == t and p["comm"] == "herdr" and "+" in p["stat"] and "T" not in p["stat"]:
            return p["pid"]
    return None


def herdr_target(h) -> tuple[dict | None, str]:
    """控えた herdr のクライアント・セッション・選ばれているペイン（capture_front）から貼り先。"""
    if h["command"] is None:
        # 判定の途中でクライアントが終わった。既定のセッションとみなすと別のセッションに届きうる
        return None, "herdr のクライアントが見つからない"
    session, pane = h["session"], h["pane"]
    name = " ".join(x for x in ("herdr", session) if x)
    if pane is None:
        return None, f"{name} で選ばれているペインが分からない"
    pids = herdr_foreground_pids(session, pane)
    if pids:
        table = process_table()   # herdr に聞いている間に変わっていてもよいよう、聞いた後に取り直す
        children = _children_by_ppid(table)
        for pid in pids:
            found = foreground_agent_at(pid, table) or foreground_agent_under(pid, table, children=children)
            if found is not None:
                return {"route": "herdr", "session": session, "pane": pane,
                        "agent": found[1], "agent_pid": found[0]}, ""
    return None, f"{name} {pane} で {SUPPORTED_AGENTS_LABEL} が前面にいない"


def herdr_app_target(ha) -> tuple[dict | None, str]:
    """控えた Herdr.app の選ばれているターミナル（capture_front）から貼り先。"""
    if not ha or not ha.get("terminal"):
        return None, "Herdr で選ばれているターミナルが分からない"
    terminal = ha["terminal"]
    info = herdr_core_get(terminal)
    if not info or info.get("state") != "live":
        return None, f"Herdr {terminal} が見つからない"
    fg_pid = (info.get("foreground") or {}).get("pid")
    if isinstance(fg_pid, int) and not isinstance(fg_pid, bool):
        table = process_table()   # herdr-core に聞いている間に変わっていてもよいよう、聞いた後に取り直す
        found = foreground_agent_at(fg_pid, table) or foreground_agent_under(fg_pid, table)
        if found is not None:
            return {"route": "herdr-app", "terminal": terminal, "pane": ha.get("pane"),
                    "agent": found[1], "agent_pid": found[0]}, ""
    return None, f"Herdr {terminal} で {SUPPORTED_AGENTS_LABEL} が前面にいない"


# ---- 録音・片付け・文字起こし ----

def remove_quietly(*paths):
    for p in paths:
        try:
            Path(p).unlink()
        except (FileNotFoundError, TypeError):
            pass
        except OSError as e:
            log("remove_failed", path=str(p), error=str(e))


def cleanup_old_files():
    """残した wav と ready のファイルのうち、WAV_KEEP より古いものを消す。vr-audio.err の肥大も防ぐ。"""
    if not STATE_DIR.exists():
        return
    for p in list(STATE_DIR.glob("own-*.wav")) + list(STATE_DIR.glob("own-*.ready.json")):
        try:
            if now() - p.stat().st_mtime > WAV_KEEP:
                remove_quietly(p)
                log("old_file_removed", name=p.name)
        except OSError:
            pass
    err_log = STATE_DIR / "vr-audio.err"
    try:
        if err_log.exists() and err_log.stat().st_size > ERR_LOG_MAX:
            with err_log.open("rb") as f:
                f.seek(-ERR_LOG_KEEP, os.SEEK_END)
                tail = f.read()
            nl = tail.find(b"\n")
            if nl != -1:
                tail = tail[nl + 1:]
            err_log.write_bytes(tail)
    except OSError:
        pass


def stop_orphans(keep=None, rows=None):
    """この道具が起こした録音で、状態ファイルに控えていないもの（落ちた後の置き去り）を止めて消す。
    keep はいま起こした録音の pid（止めない）。rows が渡されれば一覧を取り直さない。"""
    marker = str(STATE_DIR)
    if rows is None:
        try:
            rows = list_commands()
        except CommandError as e:
            log("orphan_scan_failed", error=str(e))
            return
    for pid, cmd in rows:
        if pid == keep or " record " not in cmd or marker not in cmd:
            continue
        if os.path.basename(cmd.split(" record ", 1)[0]) != "vr-audio":
            continue
        try:
            send_signal(pid, signal.SIGKILL)
        except OSError:
            pass
        wav = cmd.split(" record ", 1)[1].split(" --", 1)[0].strip()
        remove_quietly(wav, Path(wav).with_suffix(".ready.json") if wav else None)
        log("orphan_stopped", pid=pid)


def read_ready(st) -> dict:
    try:
        return json.loads(Path(st["ready"]).read_text(encoding="utf-8"))
    except (OSError, KeyError, TypeError, json.JSONDecodeError):
        return {}


def wav_seconds(wav) -> float:
    """自作の命令の wav（16kHz・1ch・16bit、頭44バイト）の長さ。"""
    try:
        return max(0.0, (Path(wav).stat().st_size - 44) / 32000)
    except OSError:
        return 0.0


def wav_level(wav) -> dict:
    """自作の命令の wav の音の大きさ（dBFS）。peak は最大、rms は全体の平均。読めなければ {}。"""
    try:
        with open(wav, "rb") as f:
            f.seek(0, os.SEEK_END)
            payload = f.tell() - 44
            if payload <= 0:
                return {}
            # 奇数バイトは、録音の命令が音の塊を1バイトずらして書いた印（最大音量の雑音になり、文字にならない）
            odd = {"odd_bytes": True} if payload % 2 else {}
            remaining = payload // 2 * 2
            if not remaining:
                return odd
            f.seek(44)
            peak = 0
            sq_sum = 0
            picked_count = 0
            step = 4                                   # 平均は4つに1つで足りる（長い録音でも待たせない）
            chunk_bytes = 256 * 1024                   # 8バイト（4サンプル）の倍数に揃え、区切りで間引きがずれないようにする
            while remaining > 0:
                data = f.read(min(chunk_bytes, remaining))
                if not data:
                    break
                remaining -= len(data)
                samples = memoryview(data[:len(data) // 2 * 2]).cast("h")
                if not samples:
                    continue
                peak = max(peak, max(samples), -min(samples))
                picked = samples[::step]
                sq_sum += sum(x * x for x in picked)
                picked_count += len(picked)
    except OSError:
        return {}
    if not picked_count:
        return odd
    rms = math.sqrt(sq_sum / picked_count)

    def db(v):
        return round(20 * math.log10(v / 32768), 1) if v > 0 else -120.0

    return {"peak_db": db(peak), "rms_db": db(rms), **odd}


def _read_wav_tail(wav, seconds=1.0, min_samples=1) -> memoryview | None:
    """録音中の wav の末尾 seconds 秒のサンプル列（16kHz・16bit・モノラル）。足りなければ None。"""
    try:
        with open(wav, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            start = max(44, size - int(32000 * seconds))
            start -= (start - 44) % 2
            if size - start < 2 * min_samples:
                return None
            f.seek(start)
            data = f.read(size - start)
    except (OSError, TypeError):
        return None
    usable = data[:len(data) // 2 * 2]
    if len(usable) < 2 * min_samples:
        return None
    return memoryview(usable).cast("h")


def _slice_levels(samples, slices=1) -> list[float]:
    step = len(samples) // slices
    levels = []
    for i in range(slices):
        part = samples[i * step:(i + 1) * step:4]
        rms = math.sqrt(sum(x * x for x in part) / len(part)) if len(part) else 0
        levels.append(round(20 * math.log10(rms / 32768), 1) if rms > 0 else -120.0)
    return levels


def wav_tail_levels(wav, seconds=1.0, slices=1) -> list[float] | None:
    """録音中の wav の末尾 seconds 秒を slices 個に分けた、それぞれの音量（dBFS）。
    vr-audio は 16kHz・16bit・モノラルで書き足していく。まだ音が足りなければ None。"""
    samples = _read_wav_tail(wav, seconds, min_samples=slices)
    return _slice_levels(samples, slices) if samples is not None else None


def wav_tail_db(wav, seconds=1.0) -> float | None:
    """録音中の wav の末尾 seconds 秒の音量（dBFS）。まだ音が無ければ None。"""
    levels = wav_tail_levels(wav, seconds)
    return levels[0] if levels else None


def meter_label(levels) -> str:
    """直近の音量の並びを、波形のようなバーにする。音が無ければ平らな ▁ が並ぶ。"""
    top = len(METER_BARS) - 1

    def bar(db):
        return METER_BARS[max(0, min(top, int((db + 60) / 50 * top)))]
    return "🎙 " + "".join(bar(db) for db in (levels or [-120.0] * METER_SLICES))


def pressed_at() -> float | None:
    """VoiceRelay.app がキーを受けた時刻（環境変数で渡る）。キーから開始の音までを測るのに使う。"""
    try:
        return float(os.environ["VOICE_RELAY_PRESSED_AT"])
    except (KeyError, ValueError):
        return None


def start_recording():
    t_press = now()
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    rec_id = f"own-{int(t_press * 1000)}"
    wav, ready = STATE_DIR / f"{rec_id}.wav", STATE_DIR / f"{rec_id}.ready.json"
    try:
        pid = spawn_record(wav, ready)
    except OSError as e:
        notify(f"録音を始められませんでした（{e}）")
        log("start_failed", error=str(e))
        return
    t_spawn = now()
    # 録音を先に起こし（開始の音を待たせない）、その直後に押した瞬間の画面と命令一覧を同時に控える。
    # 置き去りの録音と古いファイルの片付けも、録音を起こした後にする
    snap = capture_front()
    cleanup_old_files()
    if snap.get("commands") is not None:
        stop_orphans(keep=pid, rows=snap["commands"])
    target, reason = pick_target(snap)
    key = pressed_at()
    st = {"phase": "recording", "id": rec_id, "pid": pid,
          "wav": str(wav), "ready": str(ready), "started_at": t_press, "pressed_at": key,
          "target": target, "no_target_reason": reason}
    write_state(st)
    # 常駐の vr-audio で既に最初の音が来ていれば「準備中」を一瞬だけ出さずに「録音中」にする
    herdr_mark(target, RECORDING_LABEL if "first_audio" in read_ready(st) else PREPARING_LABEL)
    spawn_watch(rec_id)
    where = f"挿入先 {describe(target)}" if target else f"挿入先なし: {reason}。クリップボードにコピーします"
    notify(f"録音を始めました（{where}）。開始の音のあとに話してください", sound=None)
    log("started", id=rec_id, route=(target or {}).get("route"), agent=(target or {}).get("agent"),
        pane=(target or {}).get("pane"), tty=(target or {}).get("tty"),
        terminal=(target or {}).get("terminal"), reason=reason or None,
        spawn_s=round(t_spawn - t_press, 3), snapshot_s=snap.get("snapshot_s"),
        target_s=round(now() - t_press, 3),
        key_to_spawn=round(t_spawn - key, 3) if key else None)


def watch(rec_id):
    """開始のあと、最初の音が来たか、録音が失敗で終わったかを見張る（最初の WATCH_FOR 秒）。
    録音が続いていれば、そのまま録音中の見守り（guard）に移る。"""
    st = read_state() or {}
    if st.get("id") != rec_id:
        return
    if watch_start(rec_id, st):
        guard(rec_id)


def watch_start(rec_id, st) -> bool:
    """最初の WATCH_FOR 秒。録音が続いていれば True、始められなかった・片付けたなら False。
    この間に録音の命令が終わったら、始められなかったとみなして wav を消す（上限の秒は10秒以上なので取り違えない）。"""
    deadline = now() + WATCH_FOR
    while now() < deadline:
        status = read_ready(st)
        if "first_audio" in status:
            key = st.get("pressed_at")
            log("first_audio", id=rec_id,
                press_to_sound=round(status["first_audio"] - st["started_at"], 3),
                key_to_sound=round(status["first_audio"] - key, 3) if key else None)
            herdr_mark(st.get("target"), RECORDING_LABEL)   # 開始の音が鳴った。ここからが録音中
            fb = status.get("mic_fallback")
            if isinstance(fb, dict):
                notify(f"{fb.get('wanted')} がつながっていないので、{fb.get('used')} で録っています")
                log("mic_fallback", id=rec_id, wanted=fb.get("wanted"), used=fb.get("used"))
            return True
        if status.get("exit") or process_command(st["pid"]) is None:
            code = status.get("exit")
            try:
                with locked():
                    cur = read_state() or {}
                    if cur.get("id") != rec_id or cur.get("phase") != "recording":
                        return False
                    clear_state(expected_id=rec_id)
            except Busy:
                # キーの操作が止めている途中かもしれない。wav を消さず、次の押下（stop_own）に任せる
                log("clear_busy", id=rec_id)
                return False
            remove_quietly(st.get("wav"), st.get("ready"))
            if code == 4:
                notify("マイクから音が来ませんでした。マイクの許可と、設定の mic の名前を確かめてください")
                log("no_audio", id=rec_id)
            else:
                notify(f"録音を始められませんでした（{status.get('error') or '録音の命令が終わった'}）")
                log("record_failed", id=rec_id, exit=code, error=status.get("error"))
            return False
        sleep(0.1)
    log("first_audio_late", id=rec_id)
    return True


def guard(rec_id):
    """録音中の見守り。herdr の印を付け直し、録音の命令が先に終わったら（上限の秒など）、
    キーで止めたときと同じく文字にして、録音を開始したセッションに届ける。
    ここでは状態ファイルと wav を自分では消さない（止める・片付けるのは stop_own に任せる）。"""
    last_mark = now()
    label = RECORDING_LABEL
    quiet_for = 0.0                                  # 直近の音量が QUIET_DB を下回り続けている秒数
    while True:
        cur = read_state() or {}
        if cur.get("id") != rec_id or cur.get("phase") != "recording":
            return                                   # キーで止めた・片付けた
        if now() - cur.get("started_at", 0) > MAX_SECONDS + 60:
            return                                   # 念のための打ち切り（録音の命令は上限で終わっている）
        if process_command(cur.get("pid")) is None:
            try:
                with locked():
                    cur = read_state() or {}
                    if cur.get("id") != rec_id or cur.get("phase") != "recording":
                        return
                    log("ended_while_recording", id=rec_id)
                    spawn_id = stop_recording(cur)   # 上限なら文字起こしへ、失敗なら片付けて通知
            except Busy:
                sleep(GUARD_POLL)                    # キーの操作が止めている途中。次の周で見直す
                continue
            if spawn_id:
                spawn_deliver(spawn_id)              # ロックを手放してから切り離す
            return
        target = cur.get("target")
        if target and target.get("route") in ("herdr", "herdr-app"):
            # 直近1秒の音量を1回だけ読み、無音の判定と波形のメーターを両方出す
            samples = _read_wav_tail(cur.get("wav"))
            db = _slice_levels(samples, 1)[0] if samples is not None else None
            quiet_for = quiet_for + GUARD_POLL if db is None or db < QUIET_DB else 0.0
            if quiet_for >= QUIET_SECONDS:
                new_label = QUIET_LABEL
            else:
                levels = _slice_levels(samples, METER_SLICES) \
                    if samples is not None and len(samples) >= METER_SLICES else None
                new_label = meter_label(levels)
            if new_label != label or now() - last_mark >= MARK_REFRESH:
                label = new_label
                herdr_mark(target, label)
                last_mark = now()
        sleep(GUARD_POLL)


def to_transcribing(st):
    duration = wav_seconds(st["wav"])
    st.update({"phase": "transcribing", "transcribing_at": now(), "duration": duration,
               "deadline": now() + wait_limit(duration)})
    write_state(st)


def stop_recording(st) -> str | None:
    """録音を止める。止めたら id を返す（文字起こしと貼り付けを切り離して動かす）。"""
    pid, wav = st.get("pid"), st.get("wav") or ""
    cmd = process_command(pid) if pid else None
    capped = False
    if cmd is None:
        status = read_ready(st)
        if status.get("exit") != 0:
            clear_state()
            remove_quietly(wav, st.get("ready"))
            notify(f"録音が途中で終わっていました（{status.get('error') or '理由は不明'}）。挿入していません")
            log("record_ended", id=st["id"], exit=status.get("exit"), error=status.get("error"))
            return None
        capped = True                       # 上限の秒で先に終わっていた
    elif wav not in cmd:
        clear_state()
        notify("この道具が始めた録音ではないので止めませんでした")
        log("stop_refused", id=st["id"])
        return None
    else:
        try:
            send_signal(pid, signal.SIGINT)
        except OSError:
            pass
        give_up = now() + STOP_WAIT
        while True:
            cur_cmd = process_command(pid)
            if cur_cmd is None or wav not in cur_cmd:
                break
            if now() >= give_up:
                try:
                    send_signal(pid, signal.SIGKILL)
                except OSError:
                    pass
                clear_state()
                notify(f"録音を止めきれませんでした。録音は {wav} に残しています")
                log("stop_failed", id=st["id"])
                return None
            sleep(0.1)
    to_transcribing(st)
    herdr_mark(st.get("target"), TRANSCRIBING_LABEL, (wait_limit(st["duration"]) + 60) * 1000)
    extra = "（上限の秒で止まっていました）" if capped else ""
    notify(f"録音を止めました{extra}。文字にしています", sound="stop")
    log("stopped", id=st["id"], capped=capped or None)
    quiet = read_ready(st).get("quiet")
    if isinstance(quiet, dict):
        # 録音中に「声が届いていない」の音を鳴らした回。あとで欠けた回と突き合わせる
        rms = quiet.get("rms_db")
        log("quiet_warned", id=st["id"], rms_db=round(rms, 1) if isinstance(rms, (int, float)) else None,
            after_s=round(quiet["at"] - st["started_at"], 3)
            if isinstance(quiet.get("at"), (int, float)) else None)
    return st["id"]


def transcribe_file(wav, duration) -> str:
    """wav を vr-audio で文字にして返す。"""
    out = run([VR_AUDIO, "transcribe", str(wav)], timeout=wait_limit(duration))
    try:
        text = json.loads(out)["text"]
    except (json.JSONDecodeError, KeyError, TypeError) as e:
        raise CommandError("vr-audio transcribe: JSON が読めない") from e
    if not isinstance(text, str):
        raise CommandError("vr-audio transcribe: JSON が読めない")
    return text


def toggle():
    missing = [p for p in REQUIRED if not os.path.exists(p)]
    if missing:
        notify(f"命令が見つかりません: {', '.join(missing)}")
        log("missing_command", missing=missing)
        return
    spawn_id = None
    try:
        with locked():
            spawn_id = decide()
    except Busy:
        notify("ほかの操作の途中です")
        log("busy")
        return
    if spawn_id:
        spawn_deliver(spawn_id)     # ロックを手放してから切り離す


def decide() -> str | None:
    """ロックの中で段を読み、動く。待ちを切り離すなら録音の id を返す。"""
    st = read_state()
    if st is None:
        start_recording()
        return None
    if st.get("phase") not in ("recording", "transcribing") or "id" not in st:
        clear_state()
        notify("前回の録音の状態が読めなかったので片付けました。もう一度押すと録音が始まります")
        log("cleared_broken")
        return None
    t = now()
    if t - st.get("started_at", 0) > STALE_AFTER:
        clear_state()
        notify("前回の録音の状態を片付けました。もう一度押すと録音が始まります")
        log("cleared_stale", id=st["id"])
        return None
    if st["phase"] == "transcribing":
        if t > st.get("deadline", 0) + 60:
            clear_state()
            notify("前回の録音の状態を片付けました。もう一度押すと録音が始まります")
            log("cleared_dead_waiter", id=st["id"])
            return None
        notify("文字起こし中です")
        log("pressed_while_transcribing", id=st["id"])
        return None
    return stop_recording(st)


def mark_done(target, rec_id):
    """サイドバーに「挿入しました」を出す。片付け（clear_state）で外さず、寿命で消す。"""
    herdr_mark(target, DONE_LABEL, DONE_TTL_MS)
    with suppress(Busy):
        with locked():
            cur = read_state() or {}
            if cur.get("id") == rec_id:
                cur["mark_done"] = True
                write_state(cur)


def deliver_text(st, rec_id, text, n, duration):
    """文字起こしを、控えた貼り先に確かめてから貼る。貼れなければクリップボード。"""
    target = st.get("target")
    reason = st.get("no_target_reason") or ""
    route = (target or {}).get("route", "tmux")   # route の無い古い状態は tmux の道
    # agent・agent_pid の無い古い状態（更新の直前に録音を始めたもの）は claude_pid の claude とみなす
    agent = (target or {}).get("agent") or "claude"
    agent_pid = (target or {}).get("agent_pid") if "agent_pid" in (target or {}) \
        else (target or {}).get("claude_pid")
    check_status = AGENTS.get(agent, {}).get(
        "herdr_app_status_check" if route == "herdr-app" else "herdr_status_check", False)
    if target:
        info = None
        if route == "tmux" and not pane_alive(target["pane"]):
            target, reason = None, f"{target['pane']} が消えていた"
        elif route == "herdr" and not herdr_pane_alive(target["session"], target["pane"]):
            target, reason = None, f"{describe(target)} が消えていた"
        elif route == "herdr-app" and not (
                (info := herdr_core_get(target["terminal"])) and info.get("state") == "live"):
            target, reason = None, f"{describe(target)} が消えていた"
        elif not agent_still_foreground(agent_pid, process_table(), agent=agent):
            target, reason = None, f"{describe(target)} で {agent_label(agent)} が前面にいない"
        elif route == "herdr" and check_status:
            status = herdr_agent_status(target["session"], target["pane"])
            if status in HERDR_HOLD_STATUSES:
                # 確認の画面に貼ると文字が消えるので、クリップボードに残す（聞けなかったときは今どおり貼る）
                target, reason = None, f"{describe(target)} の {agent_label(agent)} が{HERDR_HOLD_STATUSES[status]}"
        elif route == "herdr-app" and check_status \
                and ((info or {}).get("status") or {}).get("state") == "blocked":
            target, reason = None, f"{describe(target)} の {agent_label(agent)} が{HERDR_HOLD_STATUSES['blocked']}"
    if target and route == "terminal":
        to_clipboard(text)                  # Cmd+V で貼る。貼れなくてもクリップボードに残る
        try:
            paste_via_terminal(target["window"], target["tty"])
        except PasteBlocked as e:
            target, reason = None, str(e)
        else:
            notify(f"挿入しました（{describe(target)}）。Enter は押していません", sound="pasted")
            log("pasted", id=rec_id, route=route, tty=target["tty"], agent=agent, duration=duration, chars=n)
            return
        notify(f"クリップボードにコピーしました（{reason}）")
        log("clipboard", id=rec_id, reason=reason, duration=duration, chars=n)
        return
    if target and route == "herdr-app":
        to_clipboard(text)                  # terminal.paste で貼る。貼れなくてもクリップボードに残る
        try:
            paste_to_herdr_app(target["terminal"])
        except CommandError as e:
            reason = f"{describe(target)} に送れなかった: {e}"
        else:
            mark_done(target, rec_id)
            notify(f"挿入しました（{describe(target)}）。Enter は押していません", sound="pasted")
            log("pasted", id=rec_id, route=route, terminal=target["terminal"], agent=agent,
                duration=duration, chars=n)
            return
        notify(f"クリップボードにコピーしました（{reason}）")
        log("clipboard", id=rec_id, reason=reason, duration=duration, chars=n)
        return
    if target and route == "herdr":
        try:
            paste_to_herdr(text, target["session"], target["pane"])
        except CommandError as e:
            target, reason = None, f"{describe(target)} に送れなかった: {e}"
        else:
            mark_done(target, rec_id)
            notify(f"挿入しました（{describe(target)}）。Enter は押していません", sound="pasted")
            log("pasted", id=rec_id, route=route, pane=target["pane"], agent=agent, duration=duration, chars=n)
            return
    if target:
        try:
            paste_to_pane(text, target["pane"])
        except CommandError as e:
            target, reason = None, f"{describe(target)} に送れなかった: {e}"
        else:
            notify(f"挿入しました（{describe(target)}）。Enter は押していません", sound="pasted")
            log("pasted", id=rec_id, route=route, pane=target["pane"], agent=agent, duration=duration, chars=n)
            return
    to_clipboard(text)
    notify(f"クリップボードにコピーしました（{reason}）")
    log("clipboard", id=rec_id, reason=reason, duration=duration, chars=n)


def deliver(rec_id):
    """文字起こしをして貼る。どの終わり方でも状態ファイルを消す。"""
    st = {}
    try:
        st = read_state() or {}
        if st.get("id") != rec_id:
            log("deliver_orphan", id=rec_id)
            return
        wav = st["wav"]
        duration = st.get("duration") or wav_seconds(wav)
        try:
            raw_text = transcribe_file(wav, duration)
        except CommandError as e:
            remove_quietly(st.get("ready"))
            notify(f"文字にできませんでした（{e}）。録音は {wav} に残しています")
            log("transcribe_failed", id=rec_id, error=str(e))
            return
        text, n = build_body(raw_text, duration)
        level = wav_level(wav)
        long_enough = duration >= NEARLY_EMPTY_SECONDS
        if not text:
            if long_enough:
                remove_quietly(st.get("ready"))
                notify(f"文字起こしが空でした。挿入していません。録音は {wav} に残しています")
            else:
                remove_quietly(wav, st.get("ready"))
                notify("文字起こしが空でした（無音だった可能性があります）。挿入していません")
            log("empty", id=rec_id, duration=duration, kept=str(wav) if long_enough else None, **level)
            return
        stop_to_text = round(now() - (st.get("transcribing_at") or now()), 3)
        if long_enough and n <= NEARLY_EMPTY_CHARS:
            remove_quietly(st.get("ready"))
            notify(f"{fmt_duration(duration)}録って {n} 字しか文字になりませんでした。挿入していません。"
                   f"録音は {wav} に残しています")
            log("nearly_empty", id=rec_id, duration=duration, chars=n,
                stop_to_text=stop_to_text, kept=str(wav), **level)
            return
        sparse = duration >= SPARSE_SECONDS and n < duration * SPARSE_CHARS_PER_SECOND
        log("transcribed", id=rec_id, stop_to_text=stop_to_text,
            chars_per_s=round(n / duration, 2) if duration else None,
            kept=str(wav) if sparse else None, **level)
        deliver_text(st, rec_id, text, n, duration)
        if sparse:
            remove_quietly(st.get("ready"))
        else:
            remove_quietly(wav, st.get("ready"))
    except CommandError as e:
        notify(f"挿入できませんでした（{e}）。録音は {st.get('wav')} に残しています")
        log("deliver_failed", id=rec_id, error=str(e))
    finally:
        try:
            with locked():
                clear_state(expected_id=rec_id)
        except Busy:
            log("clear_busy", id=rec_id)


def main(argv):
    cmd = argv[1] if len(argv) > 1 else "toggle"
    try:
        configure(report=(cmd == "toggle"))   # 切り離した deliver では二度通知しない
        if cmd == "toggle":
            toggle()
        elif cmd == "deliver" and len(argv) > 2:
            deliver(argv[2])
        elif cmd == "watch" and len(argv) > 2:
            watch(argv[2])
        else:
            print(__doc__)
            return 2
    except CommandError as e:
        notify(f"失敗しました（{e}）")
        log("failed", cmd=cmd, error=str(e))
    except Exception as e:  # 黙って終わらない
        notify(f"想定外の失敗です（{type(e).__name__}: {e}）")
        log("crashed", cmd=cmd, error=f"{type(e).__name__}: {e}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
