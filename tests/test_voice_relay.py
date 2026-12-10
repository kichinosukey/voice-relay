#!/usr/bin/env python3
"""voice-relay.py のテスト。

キー（VoiceRelay.app）から画面なしで呼ばれるので、壊れても誰も画面で気づけない。守りたい不変条件:

  - 開始 → 停止 → 貼り付けが通り、貼るときは括弧付き貼り付けで Enter を送らない
  - 録音の命令を起こした直後に押した瞬間の画面を控え（問い合わせは1秒で打ち切る）、控えから貼り先を決める（聞き直さない）
  - この道具が始めていないプロセスは止めない。止まらなければ強制で止めて wav を残す
  - 貼るのは条件に合うセッションで Claude Code か agy が前面にいるペインだけ。ほかはクリップボード
    （確認の画面を避けるのは、herdr では Claude Code だけ、Herdr.app では Claude Code と agy。herdr は agy の状態を見分けられない）
  - 貼り付けに失敗したら（Terminal・herdr・Herdr.app・tmux とも）クリップボードに逃がす
  - 設定ファイルが無い・壊れていても既定値で動く
  - 2度押し・文字起こし待ちの押下で二重に止めない・貼らない
  - 失敗は黙らず通知と記録に届く。本文は記録に書かない
  - どの終わり方でも状態ファイルが残らない
  - 置き去りの録音と古い wav・肥大した vr-audio.err を片付ける
  - 文字にできなければ wav を残す。5秒以上録って空・ほぼ空（5字以下）なら貼らずに wav を残す

tmux・herdr・herdr-app・herdr-core・osascript・ps・vr-audio（起動・プロセスの確かめ・シグナル・文字起こし）は
差し替える。テストの中で本物の録音を起こさない。

  python3 tests/test_voice_relay.py
"""
import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "voice-relay.py"


def load():
    spec = importlib.util.spec_from_file_location("voice_relay", SRC)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Fake:
    """tmux・herdr・vr-audio と Mac の振る舞いの代役。"""

    def __init__(self, m):
        self.m = m
        self.notes = []
        self.pasted = []
        self.tmux_fail = None
        self.clip = []
        self.spawned = []
        self.t = 1_000_000.0
        self.front = "Terminal"
        # 前面の Terminal のタブ。既定では tmux の端末（ttys005）なので tmux の道になる
        self.tab = {"window": 31761, "tty": "/dev/ttys005"}
        self.client = {"activity": 1, "tty": "/dev/ttys005", "session": "proj01",
                       "pane": "%0", "pane_pid": 100}
        self.clients = None   # 複数の端末を試すときだけ使う
        # pane_pid 100 → script 101 → claude 102（前面）
        # Terminal のタブ ttys056 の herdr は下の表のとおり（table[-1] は ttys003 の claude 203 のまま）
        # Terminal のタブ ttys003（tmux の外）: login 200 → zsh 201 → script 202 → claude 203（別の tty）
        self.table = [
            {"pid": 100, "ppid": 1, "stat": "Ss", "tty": "ttys020", "comm": "bash"},
            {"pid": 101, "ppid": 100, "stat": "S+", "tty": "ttys020", "comm": "script"},
            {"pid": 102, "ppid": 101, "stat": "Ss+", "tty": "ttys021", "comm": "claude"},
            # Terminal のタブ ttys056 で herdr のクライアント 300。claude はサーバー 301 の子孫:
            # herdr 301 → zsh 302 → script 303（ペインの前面）→ claude 304（別の tty）
            {"pid": 300, "ppid": 299, "stat": "S+", "tty": "ttys056", "comm": "herdr"},
            {"pid": 301, "ppid": 1, "stat": "Ss", "tty": "??", "comm": "herdr"},
            {"pid": 302, "ppid": 301, "stat": "Ss", "tty": "ttys065", "comm": "-zsh"},
            {"pid": 303, "ppid": 302, "stat": "S+", "tty": "ttys065", "comm": "script"},
            {"pid": 304, "ppid": 303, "stat": "Ss+", "tty": "ttys018", "comm": "claude"},
            {"pid": 200, "ppid": 1, "stat": "Ss", "tty": "ttys003", "comm": "login"},
            {"pid": 201, "ppid": 200, "stat": "S", "tty": "ttys003", "comm": "-zsh"},
            {"pid": 202, "ppid": 201, "stat": "S+", "tty": "ttys003", "comm": "script"},
            {"pid": 203, "ppid": 202, "stat": "Ss+", "tty": "ttys013", "comm": "claude"},
        ]
        self.herdr_pane = "w4:p1"      # herdr で選ばれているペイン
        self.herdr_fg = [303]          # そのペインの前面のプロセス
        self.herdr_alive = True
        self.herdr_pasted = []         # (セッション, ペイン, 文)
        self.herdr_fail = None         # send-text の失敗
        self.herdr_status = "idle"     # herdr が見ているエージェントの状態
        self.term_pasted = []          # Terminal の道で貼った (窓の id, tty)
        # Herdr.app: 選ばれているペインとターミナル、herdr-core get の応答（ターミナル → dict）
        # t3 の前面は loglm の bash 400 → claude 401（loglm の script を挟む場合もある）
        self.herdr_app = {"pane": "p0c88", "terminal": "t3"}
        self.herdr_app_calls = []      # herdr_app_focused に渡った timeout
        self.core = {"t3": {"state": "live", "foreground": {"pid": 400},
                            "status": {"app": "claude-code", "state": "idle"}}}
        self.core_calls = []           # herdr_core_get に渡ったターミナル
        self.herdr_app_pasted = []     # Herdr.app の道で貼ったターミナル（貼ったときのクリップボードの中身も）
        self.herdr_app_fail = None     # pane.focus・terminal.paste の失敗
        self.term_block = None         # Terminal の道で貼れない理由（PasteBlocked にする）
        self.alive = True
        self.fail = set()
        self.on_poll = None
        self.sounds = []               # 鳴らした音の名前（Pop・Glass・Basso）
        self.sleeps = []               # sleep に渡った秒数
        self.procs = {}                # 動いているプロセス pid → 命令の文字列
        self.records = []              # spawn_record に渡った (wav, ready)
        self.watched = []
        self.signals = []              # (pid, シグナル)
        self.ignore_sigint = False
        self.own_text = "自作で文字にした文"
        self.runs = []
        self.list_cmd_calls = 0
        self.proc_cmd_calls = []

    def sleep(self, s):
        self.sleeps.append(s)
        self.t += max(s, 1)
        if self.on_poll:
            self.on_poll()

    def install(self):
        m = self.m

        def notify(body, title=m.TITLE, sound="attention"):
            self.notes.append(body)
            m.chime(sound)          # 音の振り分けは本物を通す
        m.notify = notify

        def play_sound(path):
            self.sounds.append(Path(path).stem)
            return 900 + len(self.sounds)
        m.play_sound = play_sound

        self.front_calls = []       # 前面を聞いた回数（timeout 付き）

        def front_app_and_tab(timeout=30):
            self.front_calls.append(timeout)
            return self.front, (self.tab if self.front == "Terminal" else None)
        m.front_app_and_tab = front_app_and_tab
        m.tmux_clients = lambda timeout=30: (self.clients if self.clients is not None
                                             else [self.client] if self.client else [])
        m.process_table = lambda timeout=30: self.table

        def paste_via_terminal(window_id, tty):
            if self.term_block:
                raise m.PasteBlocked(self.term_block)
            self.term_pasted.append((window_id, tty))
        m.paste_via_terminal = paste_via_terminal
        m.pane_alive = lambda pane: self.alive
        self.herdr_pane_calls = []

        def herdr_focused_pane(session, timeout=30):
            self.herdr_pane_calls.append((session, timeout))
            return self.herdr_pane
        m.herdr_focused_pane = herdr_focused_pane
        m.herdr_foreground_pids = lambda session, pane: list(self.herdr_fg)
        m.herdr_pane_alive = lambda session, pane: self.herdr_alive
        m.herdr_agent_status = lambda session, pane: self.herdr_status
        self.marks = []                # herdr の印: (ペイン, 表示名 or None, ttl_ms)。本物の herdr には触れない
        m.herdr_mark = lambda target, label=None, ttl_ms=None: (
            self.marks.append(((target or {}).get("pane"), label, ttl_ms))
            if target and target.get("route") == "herdr" else None)

        def paste_to_herdr(text, session, pane):
            if self.herdr_fail:
                raise m.CommandError(self.herdr_fail)
            self.herdr_pasted.append((session, pane, text))
        m.paste_to_herdr = paste_to_herdr

        def herdr_app_focused(timeout=30):
            self.herdr_app_calls.append(timeout)
            return self.herdr_app
        m.herdr_app_focused = herdr_app_focused

        def herdr_core_get(terminal, timeout=30):
            self.core_calls.append(terminal)
            return self.core.get(terminal)
        m.herdr_core_get = herdr_core_get

        def paste_to_herdr_app(terminal):
            if self.herdr_app_fail:
                raise m.CommandError(self.herdr_app_fail)
            self.herdr_app_pasted.append((terminal, self.clip[-1] if self.clip else None))
        m.paste_to_herdr_app = paste_to_herdr_app

        def paste_to_pane(text, pane):
            if self.tmux_fail:
                raise m.CommandError(self.tmux_fail)
            self.pasted.append((pane, text))
        m.paste_to_pane = paste_to_pane

        m.to_clipboard = lambda text: self.clip.append(text)
        m.spawn_deliver = lambda rec_id: self.spawned.append(rec_id)
        m.now = lambda: self.t
        m.sleep = self.sleep
        m.spawn_record = self.spawn_record
        m.spawn_watch = lambda rec_id: self.watched.append(rec_id)

        def process_command(pid):
            self.proc_cmd_calls.append(pid)
            return self.procs.get(pid)
        m.process_command = process_command

        def list_commands(timeout=30):
            self.list_cmd_calls += 1
            return list(self.procs.items())
        m.list_commands = list_commands

        m.send_signal = self.send_signal
        m.run = self.run
        return self

    def spawn_record(self, wav, ready):
        if "spawn" in self.fail:
            raise OSError("vr-audio: exec failed")
        pid = 7000 + len(self.records)
        self.records.append((str(wav), str(ready)))
        self.procs[pid] = f"{self.m.VR_AUDIO} record {wav} --max 600 --ready {ready}"
        Path(wav).write_bytes(b"\0" * 44 + b"\1\0" * 16000 * 5)   # 5秒ぶん（16kHz・16bit）
        return pid

    def send_signal(self, pid, sig):
        self.signals.append((pid, sig))
        if sig == self.m.signal.SIGINT and self.ignore_sigint:
            return
        self.procs.pop(pid, None)

    def run(self, argv, input=None, timeout=30):
        self.runs.append((list(argv), timeout))
        if argv[1:2] == ["transcribe"]:
            if "transcribe" in self.fail:
                raise self.m.CommandError("transcribe: boom")
            return json.dumps({"text": self.own_text, "seconds": 0.3, "locale": "ja_JP"})
        raise AssertionError(argv)


class RelayCase(unittest.TestCase):
    """代役を入れた voice-relay と、テストの道具。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        self.m = load()
        self.m.STATE_DIR = d / "state"
        self.m.STATE = self.m.STATE_DIR / "state.json"
        self.m.LOCK = self.m.STATE_DIR / "state.lock"
        self.m.HERDR_APP_MARK_DIR = self.m.STATE_DIR / "mark"   # 本物の ~/.cache に印を書かない
        self.m.HERDR_APP_MARK = self.m.HERDR_APP_MARK_DIR / "herdr-app.json"
        self.m.LOG = d / "voice-relay.jsonl"
        self.m.DEFAULT_LOG = self.m.LOG          # configure() が既定値に戻しても本物に書かない
        self.m.DEFAULT_CONFIG = d / "config.json"  # 本物の設定ファイルを読まない
        self.m.REQUIRED = []
        self.real_herdr_mark = self.m.herdr_mark   # 代役に差し替える前の本物（Herdr.app の印のテストで使う）
        self.f = Fake(self.m).install()

    def tearDown(self):
        self.tmp.cleanup()

    # ---- 道具 ----
    def state(self):
        return self.m.read_state()

    def logs(self):
        if not self.m.LOG.exists():
            return []
        return [json.loads(l) for l in self.m.LOG.read_text().splitlines()]

    def actions(self):
        return [l["action"] for l in self.logs()]

    def run_spawned(self):
        """切り離した待ちを、その場で動かす。"""
        for rec_id in self.f.spawned:
            self.m.deliver(rec_id)
        self.f.spawned.clear()

    def start(self):
        self.m.toggle()
        return self.state()

    def press_start_stop(self):
        self.m.toggle()
        self.f.t += 5
        self.m.toggle()

    def write_config(self, obj_or_text):
        p = self.m.DEFAULT_CONFIG
        p.write_text(obj_or_text if isinstance(obj_or_text, str) else json.dumps(obj_or_text),
                     encoding="utf-8")
        return p

    def row(self, pid):
        return next(r for r in self.f.table if r["pid"] == pid)

    def use_plain_terminal_tab(self):
        """前面のタブを tmux の外（ttys003）にする。"""
        self.f.tab = {"window": 63, "tty": "/dev/ttys003"}

    def use_herdr_tab(self):
        """前面のタブを herdr のクライアントの端末（ttys056）にする。"""
        self.f.tab = {"window": 56, "tty": "/dev/ttys056"}
        self.f.procs[300] = "herdr"             # クライアント 300 の命令（既定のセッション）

    def start_herdr(self):
        self.use_herdr_tab()
        return self.start()

    def use_agy(self, *pids):
        """表の claude を agy に置き換える（ps の comm が agy になる）。"""
        for pid in pids:
            self.row(pid)["comm"] = "agy"

    def use_herdr_app(self, agent="claude", wrapped=False):
        """前面を Herdr.app にし、選ばれているターミナル t3 の前面を bash 400 →（script 402 →）エージェント 401 にする。"""
        self.f.front = "Herdr"
        parent = 400
        rows = [{"pid": 400, "ppid": 399, "stat": "Ss+", "tty": "ttys070", "comm": "bash"}]
        if wrapped:
            rows.append({"pid": 402, "ppid": 400, "stat": "S+", "tty": "ttys070", "comm": "script"})
            parent = 402
        rows.append({"pid": 401, "ppid": parent, "stat": "Ss+", "tty": "ttys071", "comm": agent})
        self.f.table = self.f.table + rows

    def stop_and_deliver(self):
        self.f.t += 10
        self.m.toggle()
        self.run_spawned()

    def write_wav_level(self, st, amplitude, seconds=2):
        """録音中の wav に、一定の大きさの音を書き足す（16kHz・16bit・モノラル）。"""
        sample = int(amplitude).to_bytes(2, "little", signed=True)
        with open(st["wav"], "ab") as f:
            f.write(sample * 16000 * seconds)


class VoiceRelayTest(RelayCase):
    # ---- 通常の流れ ----
    def test_start_stop_paste_tmux(self):
        st = self.start()
        self.assertEqual(st["phase"], "recording")
        self.assertEqual(st["target"]["pane"], "%0")
        self.assertEqual((st["target"]["agent"], st["target"]["agent_pid"]), ("claude", 102))
        self.assertEqual(len(self.f.records), 1)
        self.assertEqual(self.f.watched, [st["id"]])
        self.assertIn("録音を始めました", self.f.notes[-1])
        self.assertNotIn("Tink", self.f.sounds)        # 開始の音は録音の命令が鳴らす
        self.f.t += 5
        self.m.toggle()
        self.assertEqual(self.f.signals, [(st["pid"], self.m.signal.SIGINT)])
        self.assertEqual(self.state()["phase"], "transcribing")
        self.assertEqual(self.f.sounds[-1], "Pop")
        self.run_spawned()
        self.assertEqual(self.f.pasted, [("%0", "音声転写（5秒）\n自作で文字にした文")])
        self.assertIn("Enter は押していません", self.f.notes[-1])
        self.assertEqual(self.f.sounds, ["Pop", "Glass"])
        self.assertIsNone(self.state())
        self.assertFalse(Path(st["wav"]).exists())     # 貼れたら wav を消す
        pasted = [l for l in self.logs() if l["action"] == "pasted"][0]
        self.assertEqual(pasted["chars"], len("自作で文字にした文"))
        self.assertNotIn("自作で文字にした文", self.m.LOG.read_text())   # 本文は記録に書かない

    def test_paste_uses_bracketed_paste_without_enter(self):
        sent = []
        m = load()
        m.tmux = lambda *a, input=None: sent.append((a, input)) or ""
        m.paste_to_pane("一行目\n二行目", "%0")
        self.assertEqual(sent[0][0], ("load-buffer", "-b", "voice-relay", "-"))
        self.assertEqual(sent[0][1], "一行目\n二行目")
        self.assertEqual(sent[1][0], ("paste-buffer", "-p", "-r", "-d", "-b", "voice-relay", "-t", "%0"))
        self.assertFalse(any("send-keys" in a for a, _ in sent))

    def test_record_spawned_before_capture_then_target(self):
        # 録音を先に起こし（開始の音を待たせない）、直後に画面を控え、控えから貼り先を決める
        order = []
        real_capture, real_pick = self.m.capture_front, self.m.pick_target
        self.m.capture_front = lambda: order.append("capture") or real_capture()
        self.m.pick_target = lambda snap: order.append("pick") or real_pick(snap)
        real_spawn = self.m.spawn_record
        self.m.spawn_record = lambda w, r: order.append("spawn") or real_spawn(w, r)
        self.start()
        self.assertEqual(order, ["spawn", "capture", "pick"])
        self.assertEqual(self.f.front_calls, [self.m.SNAPSHOT_TIMEOUT])   # 前面は1回だけ、打ち切り付きで聞く
        started = [l for l in self.logs() if l["action"] == "started"][0]
        self.assertIn("snapshot_s", started)

    def test_front_query_timed_out_still_records_to_clipboard(self):
        self.f.front = None
        st = self.start()
        self.assertEqual(len(self.f.records), 1)
        self.assertIsNone(st["target"])
        self.assertIn("前面が 不明", st["no_target_reason"])

    def test_record_command_gets_mic_max_and_sound(self):
        seen = []

        class P:
            pid = 5555

        def popen(argv, **kw):
            seen.append(argv)
            return P()
        m = load()                                   # 差し替えていない本物の spawn_record
        m.STATE_DIR = self.m.STATE_DIR
        m.STATE_DIR.mkdir(parents=True, exist_ok=True)
        m.MIC, m.MAX_SECONDS = "外付けのマイク", 120
        original = m.subprocess.Popen                # subprocess はプロセス全体で共有なので必ず戻す
        m.subprocess.Popen = popen
        try:
            self.assertEqual(m.spawn_record("/x/a.wav", "/x/a.ready.json"), 5555)
        finally:
            m.subprocess.Popen = original
        argv = seen[0]
        self.assertEqual(argv[:3], [m.VR_AUDIO, "record", "/x/a.wav"])
        self.assertEqual(argv[argv.index("--max") + 1], "120")
        self.assertEqual(argv[argv.index("--mic") + 1], "外付けのマイク")
        self.assertTrue(argv[argv.index("--sound") + 1].endswith("Tink.aiff"))
        self.assertTrue(argv[argv.index("--quiet-sound") + 1].endswith("Basso.aiff"))

    # ---- 2度押し・ロック ----
    def test_double_press_while_recording_stops_once(self):
        self.start()
        self.m.toggle()
        self.m.toggle()
        self.assertEqual(len([s for s in self.f.signals if s[1] == self.m.signal.SIGINT]), 1)
        self.assertEqual(self.f.notes[-1], "文字起こし中です")
        self.assertEqual(self.f.sounds, ["Pop", "Basso"])
        self.run_spawned()
        self.assertEqual(len(self.f.pasted), 1)

    def test_busy_lock_notifies(self):
        import fcntl
        self.m.STATE_DIR.mkdir(parents=True)
        with self.m.LOCK.open("a") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            self.m.toggle()
        self.assertEqual(self.f.notes[-1], "ほかの操作の途中です")
        self.assertEqual(self.f.sounds, ["Basso"])
        self.assertEqual(self.f.records, [])

    # ---- 止め方 ----
    def test_stop_refuses_other_process(self):
        st = self.start()
        self.f.procs[st["pid"]] = "/usr/bin/something else"
        self.m.toggle()
        self.assertEqual(self.f.signals, [])
        self.assertIsNone(self.state())
        self.assertIn("止めませんでした", self.f.notes[-1])

    def test_stop_kills_when_sigint_ignored(self):
        self.f.ignore_sigint = True
        st = self.start()
        self.m.toggle()
        self.assertEqual([s for _, s in self.f.signals],
                         [self.m.signal.SIGINT, self.m.signal.SIGKILL])
        self.assertIn("stop_failed", self.actions())
        self.assertTrue(Path(st["wav"]).exists())       # 失敗したら wav は残す
        self.assertEqual(self.f.spawned, [])
        self.assertIsNone(self.state())

    def test_stop_does_not_sigkill_reused_pid(self):
        st = self.start()

        def reuse_after_sigint(pid, sig):
            self.f.signals.append((pid, sig))
            self.f.procs[pid] = "/usr/bin/unrelated"    # 終了直後に同じ pid が別の命令に使い回された
        self.m.send_signal = reuse_after_sigint
        self.m.toggle()
        self.assertEqual(self.f.signals, [(st["pid"], self.m.signal.SIGINT)])
        self.assertEqual(self.state()["phase"], "transcribing")

    def test_stopped_by_cap_still_transcribes(self):
        st = self.start()
        del self.f.procs[st["pid"]]                       # 上限で先に終わった
        Path(st["ready"]).write_text(json.dumps({"first_audio": 1, "exit": 0}))
        self.m.toggle()
        self.assertIn("上限の秒で止まっていました", self.f.notes[-1])
        self.run_spawned()
        self.assertEqual(len(self.f.pasted), 1)

    def test_record_ended_with_error_is_cleared(self):
        st = self.start()
        del self.f.procs[st["pid"]]
        Path(st["ready"]).write_text(json.dumps({"exit": 1, "error": "マイクが見つからない"}))
        self.m.toggle()
        self.assertIn("マイクが見つからない", self.f.notes[-1])
        self.assertIsNone(self.state())
        self.assertEqual(self.f.spawned, [])

    def test_stop_logs_quiet_warning(self):
        st = self.start()
        Path(st["ready"]).write_text(json.dumps({"first_audio": st["started_at"] + 1.7,
            "quiet": {"at": st["started_at"] + 5.7, "rms_db": -48.2}}))
        self.f.t += 10
        self.m.toggle()
        row = [l for l in self.logs() if l["action"] == "quiet_warned"][0]
        self.assertEqual(row["rms_db"], -48.2)
        self.assertEqual(row["after_s"], 5.7)
        self.assertEqual(self.state()["phase"], "transcribing")   # 知らせても文字起こしは続ける

    def test_stop_without_quiet_warning_logs_nothing_extra(self):
        st = self.start()
        Path(st["ready"]).write_text(json.dumps({"first_audio": st["started_at"] + 1.7}))
        self.m.toggle()
        self.assertNotIn("quiet_warned", self.actions())

    # ---- 古い・壊れた状態ファイル ----
    def test_stale_two_hours_clears_without_paste(self):
        self.start()
        self.f.t += 2 * 3600 + 1
        self.m.toggle()
        self.assertIsNone(self.state())
        self.assertEqual(self.f.spawned, [])
        self.assertIn("片付けました", self.f.notes[-1])

    def test_dead_waiter_clears(self):
        self.press_start_stop()
        self.f.spawned.clear()          # 待ちのプロセスが落ちた
        st = self.state()
        self.f.t = st["deadline"] + 61
        self.m.toggle()
        self.assertIsNone(self.state())
        self.m.toggle()                 # その次で録音が始まる
        self.assertEqual(self.state()["phase"], "recording")

    def test_broken_state_clears(self):
        self.m.STATE_DIR.mkdir(parents=True)
        for bad in ("{壊れた", "[1, 2]", "123", "null"):
            self.f.notes.clear()
            self.m.STATE.write_text(bad)
            self.m.toggle()
            self.assertIsNone(self.state(), bad)
            self.assertIn("読めなかった", self.f.notes[-1], bad)

    # ---- 貼り先（tmux・Terminal・クリップボード） ----
    def test_shell_pane_goes_to_clipboard(self):
        self.f.table = [{"pid": 100, "ppid": 1, "stat": "Ss+", "comm": "bash"}]
        self.press_start_stop()
        self.run_spawned()
        self.assertEqual(self.f.pasted, [])
        self.assertEqual(len(self.f.clip), 1)
        self.assertIn("Claude Code・Antigravity が前面にいない", self.f.notes[-1])

    def test_stopped_and_background_claude_go_to_clipboard(self):
        for stat in ("T", "S"):
            self.f.clip.clear()
            self.f.table[2]["stat"] = stat
            self.press_start_stop()
            self.run_spawned()
            self.assertEqual(self.f.pasted, [])
            self.assertEqual(len(self.f.clip), 1)

    def test_claude_suspended_after_start_goes_to_clipboard(self):
        self.start()
        self.f.table[2]["stat"] = "T"   # 録音中に Ctrl-Z
        self.f.t += 10
        self.m.toggle()
        self.run_spawned()
        self.assertEqual(self.f.pasted, [])
        self.assertEqual(len(self.f.clip), 1)

    def test_session_prefix_excludes_other_sessions(self):
        self.m.SESSION_PREFIX = "proj"
        self.f.client = dict(self.f.client, session="private01")
        self.press_start_stop()
        self.run_spawned()
        self.assertEqual(self.f.pasted, [])
        self.assertIn("private01 は「proj」で始まるセッションでない", self.f.notes[-1])

    def test_default_prefix_pastes_any_session(self):
        self.f.client = dict(self.f.client, session="main")
        self.press_start_stop()
        self.run_spawned()
        self.assertEqual(len(self.f.pasted), 1)

    def test_terminal_apps_from_config(self):
        self.m.TERMINAL_APPS = ["iTerm2"]
        self.f.front = "iTerm2"
        self.press_start_stop()
        self.run_spawned()
        self.assertEqual(len(self.f.pasted), 1)

    def test_not_terminal_goes_to_clipboard_with_attention_sound(self):
        self.f.front = "Google Chrome"
        self.press_start_stop()
        self.run_spawned()
        self.assertEqual(self.f.pasted, [])
        self.assertEqual(self.f.clip, ["音声転写（5秒）\n自作で文字にした文"])
        self.assertIn("前面が Google Chrome", self.f.notes[-1])
        self.assertEqual(self.f.sounds[-1], "Basso")
        self.assertNotIn("Glass", self.f.sounds)

    def test_pane_gone_goes_to_clipboard(self):
        self.start()
        self.f.alive = False
        self.f.t += 10
        self.m.toggle()
        self.run_spawned()
        self.assertEqual(self.f.pasted, [])
        self.assertIn("消えていた", self.f.notes[-1])

    def test_tmux_paste_failure_falls_back_to_clipboard(self):
        self.f.tmux_fail = "tmux paste-buffer: can't find pane"
        self.press_start_stop()
        self.run_spawned()
        self.assertEqual(self.f.pasted, [])
        self.assertEqual(len(self.f.clip), 1)
        self.assertIn("クリップボードにコピーしました（proj01 %0 に送れなかった", self.f.notes[-1])
        self.assertEqual(self.f.sounds[-1], "Basso")
        self.assertTrue(any(l["action"] == "clipboard" for l in self.logs()))
        self.assertIsNone(self.state())

    def test_focus_moved_still_pastes_to_start_pane(self):
        self.start()
        self.f.front = "Google Chrome"
        self.f.client = dict(self.f.client, pane="%9", session="private01")
        self.f.t += 10
        self.m.toggle()
        self.run_spawned()
        self.assertEqual(self.f.pasted[0][0], "%0")

    def test_tab_tty_picks_its_tmux_client_over_latest(self):
        self.f.clients = [
            {"activity": 9, "tty": "/dev/ttys009", "session": "proj09", "pane": "%9", "pane_pid": 100},
            {"activity": 1, "tty": "/dev/ttys005", "session": "proj01", "pane": "%0", "pane_pid": 100},
        ]
        self.start()
        self.assertEqual(self.state()["target"]["pane"], "%0")   # 最後に操作された %9 ではない
        self.assertEqual(self.state()["target"]["route"], "tmux")

    def test_non_terminal_app_uses_latest_tmux_client(self):
        self.m.TERMINAL_APPS = ["iTerm2"]
        self.f.front = "iTerm2"
        self.f.tab = None                       # tty が聞けないアプリ
        self.f.clients = [
            {"activity": 9, "tty": "/dev/ttys009", "session": "proj09", "pane": "%9", "pane_pid": 100},
            {"activity": 1, "tty": "/dev/ttys005", "session": "proj01", "pane": "%0", "pane_pid": 100},
        ]
        self.start()
        self.assertEqual(self.state()["target"]["pane"], "%9")

    def test_terminal_route_pastes_to_tab(self):
        self.use_plain_terminal_tab()
        st = self.start()
        self.assertEqual(st["target"], {"route": "terminal", "window": 63,
                                        "tty": "/dev/ttys003", "agent": "claude", "agent_pid": 203})
        self.assertIn("挿入先 Terminal ttys003", self.f.notes[-1])
        self.f.t += 10
        self.m.toggle()
        self.run_spawned()
        self.assertEqual(self.f.term_pasted, [(63, "/dev/ttys003")])
        self.assertEqual(self.f.pasted, [])                    # tmux には貼らない
        self.assertEqual(self.f.clip[0].splitlines()[0], "音声転写（5秒）")  # Cmd+V の中身
        self.assertIn("挿入しました（Terminal ttys003）", self.f.notes[-1])
        self.assertEqual(self.f.sounds, ["Pop", "Glass"])
        self.assertIsNone(self.state())

    def test_terminal_route_without_tmux_installed(self):
        self.use_plain_terminal_tab()
        self.f.client = None                    # tmux が無い・動いていない
        self.press_start_stop()
        self.run_spawned()
        self.assertEqual(self.f.term_pasted, [(63, "/dev/ttys003")])

    def test_terminal_focus_moved_still_pastes_to_start_tab(self):
        self.use_plain_terminal_tab()
        self.start()
        self.f.front = "Google Chrome"
        self.f.tab = {"window": 99, "tty": "/dev/ttys099"}
        self.f.t += 10
        self.m.toggle()
        self.run_spawned()
        self.assertEqual(self.f.term_pasted, [(63, "/dev/ttys003")])

    def test_terminal_route_respects_session_prefix(self):
        self.m.SESSION_PREFIX = "proj"
        self.use_plain_terminal_tab()
        self.press_start_stop()
        self.run_spawned()
        self.assertEqual(self.f.term_pasted, [])
        self.assertEqual(len(self.f.clip), 1)
        self.assertIn("tmux の外", self.f.notes[-1])

    def test_terminal_route_shell_goes_to_clipboard(self):
        self.use_plain_terminal_tab()
        for stat in ("T", "S"):                  # 止めた claude・裏で動く claude
            self.f.table[-1]["stat"] = stat
            self.f.clip.clear()
            self.press_start_stop()
            self.run_spawned()
            self.assertEqual(self.f.term_pasted, [])
            self.assertEqual(len(self.f.clip), 1)
            self.assertIn("Terminal ttys003 で Claude Code・Antigravity が前面にいない", self.f.notes[-1])
        self.f.table = [r for r in self.f.table if r["pid"] != 203]   # claude なし（シェルだけ）
        self.press_start_stop()
        self.run_spawned()
        self.assertEqual(self.f.term_pasted, [])

    def test_terminal_claude_suspended_after_start_goes_to_clipboard(self):
        self.use_plain_terminal_tab()
        self.start()
        self.f.table[-1]["stat"] = "T"
        self.f.t += 10
        self.m.toggle()
        self.run_spawned()
        self.assertEqual(self.f.term_pasted, [])
        self.assertEqual(len(self.f.clip), 1)

    def test_terminal_paste_blocked_keeps_clipboard(self):
        self.use_plain_terminal_tab()
        self.f.term_block = "Cmd+V を送る許可が無い。アクセシビリティで許可してください"
        self.press_start_stop()
        self.run_spawned()
        self.assertEqual(len(self.f.clip), 1)
        self.assertIn("クリップボードにコピーしました（Cmd+V を送る許可が無い", self.f.notes[-1])
        self.assertEqual(self.f.sounds[-1], "Basso")
        self.assertTrue(any(l["action"] == "clipboard" for l in self.logs()))
        self.assertIsNone(self.state())

    def test_old_state_without_route_is_tmux(self):
        st = self.start()
        del st["target"]["route"]               # 道を控える前の状態ファイル
        self.m.write_state(st)
        self.f.t += 10
        self.m.toggle()
        self.run_spawned()
        self.assertEqual(len(self.f.pasted), 1)

    # ---- herdr の道 ----
    def test_herdr_route_pastes_to_focused_pane(self):
        self.use_herdr_tab()
        self.start()
        self.assertEqual(self.state()["target"], {"route": "herdr", "session": "", "pane": "w4:p1",
                                                  "agent": "claude", "agent_pid": 304})
        self.assertIn("挿入先 herdr w4:p1", self.f.notes[-1])
        # list_commands を1回だけ使い、herdr のクライアント確認で余計な process_command を呼ばない
        self.assertEqual(self.f.list_cmd_calls, 1)
        self.assertEqual(self.f.proc_cmd_calls, [])
        self.f.t += 10
        self.m.toggle()
        self.run_spawned()
        self.assertEqual(len(self.f.herdr_pasted), 1)
        session, pane, text = self.f.herdr_pasted[0]
        self.assertEqual((session, pane), ("", "w4:p1"))
        self.assertEqual(text.splitlines()[0], "音声転写（5秒）")
        self.assertEqual((self.f.pasted, self.f.term_pasted, self.f.clip), ([], [], []))
        self.assertIn("挿入しました（herdr w4:p1）", self.f.notes[-1])
        self.assertEqual(self.f.sounds, ["Pop", "Glass"])
        self.assertIsNone(self.state())

    def test_herdr_named_session(self):
        self.use_herdr_tab()
        self.f.procs[300] = "herdr --session proj"
        self.press_start_stop()
        self.run_spawned()
        self.assertEqual(self.f.herdr_pasted[0][:2], ("proj", "w4:p1"))
        self.assertIn("挿入しました（herdr proj w4:p1）", self.f.notes[-1])

    def test_herdr_pane_read_once_while_capturing(self):
        # herdr の選ばれているペインは、控えるときに1回だけ（打ち切り付きで）聞き、後で聞き直さない。
        self.use_herdr_tab()
        self.f.procs[300] = "herdr --session proj"
        st = self.start()
        self.assertEqual(st["target"]["pane"], "w4:p1")
        self.assertEqual(self.f.herdr_pane_calls, [("proj", self.m.SNAPSHOT_TIMEOUT)])
        self.f.herdr_pane = "w4:p2"                     # 控えた後に別のペインへ
        self.f.front = "Keynote"                        # 別のアプリへ
        self.f.t += 5
        self.m.toggle()
        self.run_spawned()
        self.assertEqual([p[:2] for p in self.f.herdr_pasted], [("proj", "w4:p1")])
        self.assertEqual(len(self.f.herdr_pane_calls), 1)

    def test_herdr_claude_directly_in_pane(self):
        self.use_herdr_tab()
        self.f.herdr_fg = [304]                 # script で包まず claude を直に起こしたペイン
        self.start()
        self.assertEqual(self.state()["target"]["agent_pid"], 304)

    def test_herdr_focused_shell_goes_to_clipboard(self):
        self.use_herdr_tab()
        self.f.herdr_fg = [302]                 # 選ばれているペインはシェルだけ
        self.f.table = [r for r in self.f.table if r["pid"] not in (303, 304)]
        self.press_start_stop()
        self.run_spawned()
        self.assertEqual(self.f.herdr_pasted, [])
        self.assertEqual(len(self.f.clip), 1)
        self.assertIn("herdr w4:p1 で Claude Code・Antigravity が前面にいない", self.f.notes[-1])

    def test_herdr_client_command_unreadable_goes_to_clipboard(self):
        # クライアントが判定の途中で終わり命令が読めないときは、既定のセッションとみなさない
        self.use_herdr_tab()
        del self.f.procs[300]
        self.press_start_stop()
        self.run_spawned()
        self.assertEqual(self.f.herdr_pasted, [])
        self.assertEqual(len(self.f.clip), 1)
        self.assertIn("herdr のクライアントが見つからない", self.f.notes[-1])

    def test_herdr_agent_on_confirm_screen_goes_to_clipboard(self):
        for status, pasted, reason in (("blocked", False, "確認の画面で止まっている"),
                                       ("unknown", False, "状態が分からない"),
                                       ("working", True, None), ("idle", True, None), (None, True, None)):
            self.f.herdr_pasted.clear()
            self.f.clip.clear()
            self.use_herdr_tab()
            self.f.herdr_status = status
            self.press_start_stop()
            self.run_spawned()
            self.assertEqual(len(self.f.herdr_pasted), 1 if pasted else 0, status)
            self.assertEqual(len(self.f.clip), 0 if pasted else 1, status)
            if reason:
                self.assertIn(f"herdr w4:p1 の Claude Code が{reason}", self.f.notes[-1])

    def test_herdr_agent_status_parses(self):
        m = load()
        m.LOG = self.m.LOG
        m.herdr = lambda session, *a, timeout=30: {"agent": {"agent": "claude", "agent_status": "blocked"}}
        self.assertEqual(m.herdr_agent_status("", "w4:p1"), "blocked")
        m.herdr = lambda session, *a, timeout=30: {"agent": {}}
        self.assertIsNone(m.herdr_agent_status("", "w4:p1"))

        def boom(session, *a, timeout=30):
            raise m.CommandError("herdr agent get: agent_not_found")
        m.herdr = boom
        self.assertIsNone(m.herdr_agent_status("", "w4:p1"))

    def test_herdr_unknown_focused_pane_goes_to_clipboard(self):
        self.use_herdr_tab()
        self.f.herdr_pane = None
        self.press_start_stop()
        self.run_spawned()
        self.assertEqual(len(self.f.clip), 1)
        self.assertIn("選ばれているペインが分からない", self.f.notes[-1])

    def test_herdr_pane_gone_or_claude_stopped_goes_to_clipboard(self):
        self.use_herdr_tab()
        for breaks in ("gone", "suspended"):
            self.f.clip.clear()
            self.start()
            if breaks == "gone":
                self.f.herdr_alive = False
            else:
                self.f.herdr_alive = True
                self.row(304)["stat"] = "T"
            self.f.t += 10
            self.m.toggle()
            self.run_spawned()
            self.assertEqual(self.f.herdr_pasted, [])
            self.assertEqual(len(self.f.clip), 1)
        self.assertIn("herdr w4:p1 で Claude Code が前面にいない", self.f.notes[-1])

    def test_herdr_send_failure_keeps_clipboard(self):
        self.use_herdr_tab()
        self.f.herdr_fail = "herdr pane send-text: server not running"
        self.press_start_stop()
        self.run_spawned()
        self.assertEqual(len(self.f.clip), 1)
        self.assertIn("herdr w4:p1 に送れなかった", self.f.notes[-1])
        self.assertTrue(any(l["action"] == "clipboard" for l in self.logs()))
        self.assertIsNone(self.state())

    def test_herdr_client_suspended_is_not_herdr_route(self):
        self.use_herdr_tab()
        self.row(300)["stat"] = "T"             # 止めた herdr のクライアント
        self.start()
        self.assertIsNone(self.state()["target"])
        self.assertIn("Terminal ttys056 で Claude Code・Antigravity が前面にいない", self.f.notes[-1])

    def test_herdr_respects_session_prefix(self):
        self.m.SESSION_PREFIX = "proj"
        self.use_herdr_tab()
        self.start()
        self.assertIsNone(self.state()["target"])
        self.assertIn("herdr は tmux の外", self.f.notes[-1])

    def test_herdr_target_queries_fg_pids_before_process_table(self):
        order = []
        self.m.herdr_foreground_pids = lambda s, p: order.append("fg") or []
        self.m.process_table = lambda timeout=30: order.append("ps") or []
        target, _ = self.m.herdr_target({"command": "herdr", "session": "", "pane": "w4:p1"})
        self.assertIsNone(target)
        self.assertEqual(order, ["fg"])                  # 前面プロセスが空なら ps を呼ばない

    def test_herdr_boundaries_parse(self):
        m = load()
        m.LOG = self.m.LOG
        m.HERDR = "/opt/homebrew/bin/herdr"
        sent = []
        replies = {
            "list": {"result": {"panes": [{"pane_id": "w1:p1", "focused": False},
                                          {"pane_id": "w4:p1", "focused": True}]}},
            "process-info": {"result": {"process_info": {"foreground_processes": [
                {"pid": 26031, "name": "script"}, {"pid": 25954, "name": "bash"}]}}},
            "get": {"result": {"pane": {"pane_id": "w4:p1"}}},
        }

        def run(argv, input=None, timeout=30):
            sent.append(argv)
            sub = argv[argv.index("pane") + 1]
            if sub == "send-text":
                return ""                       # 本物の send-text は成功すると何も出さない
            return json.dumps(replies[sub])
        m.run = run
        self.assertEqual(m.herdr_focused_pane(""), "w4:p1")
        self.assertEqual(sent[-1], [m.HERDR, "pane", "list"])
        self.assertEqual(m.herdr_foreground_pids("proj", "w4:p1"), [26031, 25954])
        self.assertEqual(sent[-1], [m.HERDR, "--session", "proj", "pane", "process-info", "--pane", "w4:p1"])
        self.assertTrue(m.herdr_pane_alive("", "w4:p1"))
        self.assertFalse(m.herdr_pane_alive("", "w9:p9"))
        m.paste_to_herdr("音声転写（2秒）\nテストです", "", "w4:p1")
        # 括弧付き貼り付けの印で包み、改行はそのまま。Enter は送らない
        self.assertEqual(sent[-1], [m.HERDR, "pane", "send-text", "w4:p1",
                                    "\x1b[200~音声転写（2秒）\nテストです\x1b[201~"])

        def boom(argv, input=None, timeout=30):
            raise m.CommandError("herdr: no server")
        m.run = boom
        self.assertIsNone(m.herdr_focused_pane(""))
        self.assertEqual(m.herdr_foreground_pids("", "w4:p1"), [])
        self.assertFalse(m.herdr_pane_alive("", "w4:p1"))
        with self.assertRaises(m.CommandError):
            m.paste_to_herdr("x", "", "w4:p1")
        m.run = lambda argv, input=None, timeout=30: "not json"
        self.assertIsNone(m.herdr_focused_pane(""))

    def test_herdr_session_of(self):
        f = self.m.herdr_session_of
        self.assertEqual(f("herdr"), "")
        self.assertEqual(f(None), "")
        self.assertEqual(f("/opt/homebrew/bin/herdr --session proj"), "proj")
        self.assertEqual(f("herdr --session=proj2"), "proj2")

    # ---- 見張り・herdr の印・録音中の見守り ----
    def test_watch_logs_first_audio(self):
        st = self.start()
        Path(st["ready"]).write_text(json.dumps({"first_audio": st["started_at"] + 0.8}))
        self.m.watch(st["id"])
        row = [l for l in self.logs() if l["action"] == "first_audio"][0]
        self.assertEqual(row["press_to_sound"], 0.8)
        self.assertIsNone(row["key_to_sound"])
        self.assertEqual(self.state()["phase"], "recording")

    def test_watch_logs_key_to_sound(self):
        os.environ["VOICE_RELAY_PRESSED_AT"] = str(self.f.t - 0.05)
        try:
            st = self.start()
        finally:
            del os.environ["VOICE_RELAY_PRESSED_AT"]
        self.assertAlmostEqual(st["pressed_at"], self.f.t - 0.05)
        Path(st["ready"]).write_text(json.dumps({"first_audio": st["started_at"] + 0.01}))
        self.m.watch(st["id"])
        row = [l for l in self.logs() if l["action"] == "first_audio"][0]
        self.assertEqual(row["key_to_sound"], 0.06)

    def test_watch_notifies_mic_fallback(self):
        st = self.start()
        self.f.notes.clear()
        Path(st["ready"]).write_text(json.dumps({"first_audio": st["started_at"] + 1.9,
            "mic_fallback": {"wanted": "外付けのマイク", "used": "内蔵のマイク"}}))
        self.m.watch(st["id"])
        self.assertEqual(self.f.notes, ["外付けのマイク がつながっていないので、内蔵のマイク で録っています"])
        self.assertEqual(self.f.sounds[-1], "Basso")
        row = [l for l in self.logs() if l["action"] == "mic_fallback"][0]
        self.assertEqual(row["used"], "内蔵のマイク")
        self.assertEqual(self.state()["phase"], "recording")      # 録音は続く

    def test_watch_without_fallback_is_quiet(self):
        st = self.start()
        self.f.notes.clear()
        Path(st["ready"]).write_text(json.dumps({"first_audio": st["started_at"] + 0.9}))
        self.m.watch(st["id"])
        self.assertEqual(self.f.notes, [])
        self.assertNotIn("mic_fallback", self.actions())

    def test_watch_no_audio(self):
        st = self.start()
        del self.f.procs[st["pid"]]
        Path(st["ready"]).write_text(json.dumps({"exit": 4}))
        self.m.watch(st["id"])
        self.assertIn("マイクから音が来ませんでした", self.f.notes[-1])
        self.assertIn("no_audio", self.actions())
        self.assertIsNone(self.state())
        self.assertFalse(Path(st["wav"]).exists())

    def test_watch_busy_keeps_wav_for_next_press(self):
        st = self.start()
        del self.f.procs[st["pid"]]
        self.f.notes.clear()
        self.m.locked = lambda wait=0: (_ for _ in ()).throw(self.m.Busy())
        self.m.watch(st["id"])
        self.assertTrue(Path(st["wav"]).exists())
        self.assertEqual(self.f.notes, [])
        self.assertIn("clear_busy", self.actions())

    def test_watch_ignores_other_recording(self):
        self.start()
        self.m.watch("own-0")
        self.assertEqual(self.state()["phase"], "recording")

    def test_herdr_mark_follows_recording(self):
        # 押した直後は「準備中」、最初の音で「録音中」、止めると「文字起こし中」（寿命は待ちの上限＋60秒）、届けたら「挿入しました」
        st = self.start_herdr()
        self.assertEqual(self.f.marks, [("w4:p1", self.m.PREPARING_LABEL, None)])
        Path(st["ready"]).write_text(json.dumps({"first_audio": st["started_at"] + 1.5}))
        self.m.watch_start(st["id"], st)
        self.assertEqual(self.f.marks[-1], ("w4:p1", self.m.RECORDING_LABEL, None))
        self.f.t += 5
        self.m.toggle()
        ttl = (self.m.wait_limit(self.state()["duration"]) + 60) * 1000
        self.assertEqual(self.f.marks[-1], ("w4:p1", self.m.TRANSCRIBING_LABEL, ttl))
        self.run_spawned()
        self.assertEqual(self.f.marks[-1], ("w4:p1", self.m.DONE_LABEL, self.m.DONE_TTL_MS))
        self.assertEqual(len(self.f.herdr_pasted), 1)
        self.assertIsNone(self.state())

    def test_start_skips_preparing_mark_when_first_audio_ready(self):
        # 常駐の vr-audio で既に最初の音が来ていれば「準備中」を出さずに「録音中」にする
        self.use_herdr_tab()
        real_spawn = self.f.spawn_record

        def fast_spawn(wav, ready):
            pid = real_spawn(wav, ready)
            Path(ready).write_text(json.dumps({"first_audio": self.f.t + 0.05}))
            return pid
        self.m.spawn_record = fast_spawn
        self.start()
        self.assertEqual(self.f.marks, [("w4:p1", self.m.RECORDING_LABEL, None)])

    def test_no_mark_outside_herdr(self):
        self.start()                                  # 既定は tmux の宛先
        self.f.t += 5
        self.m.toggle()
        self.run_spawned()
        self.assertEqual(self.f.marks, [])

    def test_mark_cleared_when_recording_fails_to_start(self):
        st = self.start_herdr()
        del self.f.procs[st["pid"]]
        Path(st["ready"]).write_text(json.dumps({"exit": 4}))
        self.m.watch(st["id"])
        self.assertIsNone(self.state())
        self.assertEqual(self.f.marks[-1], ("w4:p1", None, None))

    def test_guard_refreshes_mark_while_recording(self):
        st = self.start_herdr()
        self.write_wav_level(st, 8000)                # 約 -12 dB
        stop_at = self.f.t + 45

        def on_poll():                                # 45秒後にキーで止めたことにする
            if self.f.t >= stop_at and self.state()["phase"] == "recording":
                cur = self.state()
                cur["phase"] = "transcribing"
                self.m.write_state(cur)
        self.f.on_poll = on_poll
        self.m.guard(st["id"])
        meter = self.m.meter_label([-12] * 5)
        labels = [m[1] for m in self.f.marks[1:]]
        self.assertEqual(labels, [meter, meter, meter])   # 最初の表示、20秒、40秒の付け直し
        self.assertEqual(self.f.spawned, [])
        self.assertTrue(Path(st["wav"]).exists())

    def test_guard_shows_quiet_then_recovers(self):
        st = self.start_herdr()                       # 代役の wav は、ほぼ無音（振幅1）で始まる
        start = self.f.t

        def on_poll():
            if self.f.t - start == 8:
                self.write_wav_level(st, 8000)        # 8秒後にマイクをオンにした
            if self.f.t - start >= 12 and self.state()["phase"] == "recording":
                cur = self.state()
                cur["phase"] = "transcribing"
                self.m.write_state(cur)
        self.f.on_poll = on_poll
        self.m.guard(st["id"])
        labels = [m[1] for m in self.f.marks[1:]]
        self.assertIn(self.m.QUIET_LABEL, labels)
        self.assertEqual(labels[-1], self.m.meter_label([-12] * 5))
        self.assertLess(labels.index(self.m.QUIET_LABEL), len(labels) - 1)

    def test_wav_tail_db_and_meter(self):
        st = self.start()
        self.assertLess(self.m.wav_tail_db(st["wav"]), self.m.QUIET_DB)
        self.write_wav_level(st, 8000)
        self.assertAlmostEqual(self.m.wav_tail_db(st["wav"]), -12.2, delta=0.5)
        self.assertIsNone(self.m.wav_tail_db("/nonexistent.wav"))
        with open(st["wav"], "ab") as f:
            for amp in (300, 8000, 1000, 4000, 30):
                f.write(int(amp).to_bytes(2, "little", signed=True) * 3200)   # 0.2秒ずつ
        levels = self.m.wav_tail_levels(st["wav"], slices=5)
        self.assertEqual(len(levels), 5)
        self.assertEqual(self.m.meter_label(levels), "🎙 ▃▇▅▆▁")
        self.assertEqual(self.m.meter_label(None), "🎙 ▁▁▁▁▁")
        self.assertEqual(self.m.meter_label([0] * 5), "🎙 █████")

    def test_clipboard_delivery_clears_mark_without_done(self):
        self.start_herdr()
        self.f.herdr_status = "blocked"
        self.f.t += 5
        self.m.toggle()
        self.run_spawned()
        self.assertEqual(self.f.herdr_pasted, [])
        self.assertEqual(self.f.marks[-1], ("w4:p1", None, None))

    def test_guard_delivers_when_recording_hits_the_limit(self):
        st = self.start_herdr()
        end_at = self.f.t + 30

        def on_poll():
            if self.f.t >= end_at:
                self.f.procs.pop(st["pid"], None)
                Path(st["ready"]).write_text(json.dumps({"first_audio": st["started_at"] + 1, "exit": 0}))
        self.f.on_poll = on_poll
        self.m.guard(st["id"])
        self.assertEqual(self.state()["phase"], "transcribing")
        self.assertTrue(Path(st["wav"]).exists())
        self.assertIn("上限の秒で止まっていました", " ".join(self.f.notes))
        self.assertIn("ended_while_recording", self.actions())
        self.run_spawned()
        self.assertEqual([p[:2] for p in self.f.herdr_pasted], [("", "w4:p1")])
        self.assertIsNone(self.state())
        self.assertEqual(self.f.marks[-1], ("w4:p1", self.m.DONE_LABEL, self.m.DONE_TTL_MS))
        self.m.toggle()
        self.assertEqual(self.state()["phase"], "recording")

    def test_guard_cleans_up_when_recording_fails_midway(self):
        st = self.start_herdr()
        self.f.procs.pop(st["pid"], None)
        Path(st["ready"]).write_text(json.dumps({"exit": 1, "error": "device lost"}))
        self.m.guard(st["id"])
        self.assertIsNone(self.state())
        self.assertEqual(self.f.spawned, [])
        self.assertIn("録音が途中で終わっていました", self.f.notes[-1])
        self.assertEqual(self.f.marks[-1], ("w4:p1", None, None))

    def test_guard_waits_while_key_holds_the_lock(self):
        st = self.start_herdr()
        self.f.procs.pop(st["pid"], None)
        Path(st["ready"]).write_text(json.dumps({"exit": 0}))
        real_locked, calls = self.m.locked, []

        def locked(wait=0):
            calls.append(wait)
            if len(calls) == 1:
                raise self.m.Busy()
            return real_locked(wait)
        self.m.locked = locked
        self.m.guard(st["id"])
        self.assertEqual(len(calls), 2)
        self.assertEqual(self.state()["phase"], "transcribing")

    # ---- 置き去り・掃除 ----
    def test_orphan_recording_stopped_on_start(self):
        self.m.STATE_DIR.mkdir(parents=True, exist_ok=True)
        orphan = self.m.STATE_DIR / "own-1.wav"
        orphan_ready = self.m.STATE_DIR / "own-1.ready.json"
        orphan.write_bytes(b"x")
        orphan_ready.write_text("{}")
        self.f.procs[4242] = f"{self.m.VR_AUDIO} record {orphan} --max 600 --ready {orphan_ready}"
        self.f.procs[4343] = "/usr/bin/vim record notes"     # 別の命令は触らない
        st = self.start()
        self.assertIn((4242, self.m.signal.SIGKILL), self.f.signals)
        self.assertNotIn(4343, [p for p, _ in self.f.signals])
        self.assertFalse(orphan.exists())
        self.assertFalse(orphan_ready.exists())
        self.assertNotIn(st["pid"], [p for p, _ in self.f.signals])
        self.assertTrue(Path(st["wav"]).exists())

    def test_old_files_and_oversized_err_log_cleaned_on_start(self):
        self.m.STATE_DIR.mkdir(parents=True, exist_ok=True)
        old = self.m.STATE_DIR / "own-1.wav"
        fresh = self.m.STATE_DIR / "own-2.wav"
        old.write_bytes(b"x")
        fresh.write_bytes(b"x")
        os.utime(old, (self.f.t - 25 * 3600,) * 2)
        os.utime(fresh, (self.f.t - 3600,) * 2)
        err_log = self.m.STATE_DIR / "vr-audio.err"
        err_log.write_bytes(b"old line\n" * 40_000 + b"last line\n")   # 360KB > ERR_LOG_MAX
        self.start()
        self.assertFalse(old.exists())
        self.assertTrue(fresh.exists())
        trimmed = err_log.read_bytes()
        self.assertLessEqual(len(trimmed), self.m.ERR_LOG_KEEP)
        self.assertTrue(trimmed.endswith(b"last line\n"))

    # ---- 文字起こし・失敗・音 ----
    def test_start_failure_notifies_with_attention(self):
        self.f.fail.add("spawn")
        self.start()
        self.assertIn("録音を始められませんでした", self.f.notes[-1])
        self.assertEqual(self.f.sounds, ["Basso"])
        self.assertIsNone(self.state())

    def test_transcribe_failure_keeps_wav(self):
        st = self.start()
        Path(st["ready"]).write_text(json.dumps({"first_audio": 1}))
        self.m.toggle()
        self.f.fail.add("transcribe")
        self.run_spawned()
        self.assertTrue(Path(st["wav"]).exists())
        self.assertFalse(Path(st["ready"]).exists())
        self.assertIn("transcribe_failed", self.actions())
        self.assertIn(st["wav"], self.f.notes[-1])
        self.assertEqual(self.f.sounds[-1], "Basso")
        self.assertIsNone(self.state())
        self.assertEqual(self.f.pasted, [])

    def test_empty_transcript_not_pasted(self):
        self.f.own_text = ""
        st = self.start()
        self.m.toggle()
        self.run_spawned()
        self.assertEqual(self.f.pasted, [])
        self.assertIn("空でした", self.f.notes[-1])
        self.assertIn(st["wav"], self.f.notes[-1])
        self.assertEqual(self.f.sounds[-1], "Basso")
        self.assertTrue(Path(st["wav"]).exists())
        empty = [l for l in self.logs() if l["action"] == "empty"][0]
        self.assertEqual(empty["kept"], st["wav"])
        self.assertIn("rms_db", empty)

    def test_short_empty_transcript_removes_wav(self):
        self.f.own_text = ""
        st = self.start()
        Path(st["wav"]).write_bytes(b"\0" * 44 + b"\1\0" * 16000 * 2)   # 2秒（押し間違い）
        self.m.toggle()
        self.run_spawned()
        self.assertEqual(self.f.pasted, [])
        self.assertFalse(Path(st["wav"]).exists())

    def test_nearly_empty_not_pasted_and_wav_kept(self):
        self.f.own_text = "あ。"
        st = self.start()
        self.m.toggle()
        self.run_spawned()
        self.assertEqual(self.f.pasted, [])
        self.assertEqual(self.f.clip, [])
        self.assertEqual(self.f.sounds[-1], "Basso")
        self.assertIn("2 字しか", self.f.notes[-1])
        self.assertIn(st["wav"], self.f.notes[-1])
        self.assertTrue(Path(st["wav"]).exists())
        self.assertFalse(Path(st["ready"]).exists())
        self.assertIsNone(self.state())
        row = [l for l in self.logs() if l["action"] == "nearly_empty"][0]
        self.assertEqual((row["chars"], row["duration"], row["kept"]), (2, 5.0, st["wav"]))
        self.assertEqual((row["peak_db"], row["rms_db"]), (-90.3, -90.3))
        self.assertNotIn("pasted", self.actions())
        self.assertNotIn("あ。", self.m.LOG.read_text())

    def test_short_recording_with_few_chars_is_pasted(self):
        self.f.own_text = "はい"
        st = self.start()
        Path(st["wav"]).write_bytes(b"\0" * 44 + b"\1\0" * 16000 * 3)   # 3秒
        self.m.toggle()
        self.run_spawned()
        self.assertEqual(self.f.pasted, [("%0", "音声転写（3秒）\nはい")])
        self.assertEqual(self.f.sounds[-1], "Glass")

    def test_sparse_long_recording_is_pasted_and_wav_kept(self):
        self.f.own_text = "とりあえず電車に乗ってる"          # 12字 / 30秒
        st = self.start()
        Path(st["wav"]).write_bytes(b"\0" * 44 + b"\1\0" * 16000 * 30)
        self.m.toggle()
        self.run_spawned()
        self.assertEqual(self.f.pasted, [("%0", "音声転写（30秒）\nとりあえず電車に乗ってる")])
        self.assertEqual(self.f.sounds[-1], "Glass")
        self.assertTrue(Path(st["wav"]).exists())
        self.assertFalse(Path(st["ready"]).exists())
        row = [l for l in self.logs() if l["action"] == "transcribed"][0]
        self.assertEqual((row["chars_per_s"], row["kept"]), (0.4, st["wav"]))

    def test_dense_long_recording_removes_wav(self):
        self.f.own_text = "あ" * 40                            # 40字 / 10秒
        st = self.start()
        Path(st["wav"]).write_bytes(b"\0" * 44 + b"\1\0" * 16000 * 10)
        self.m.toggle()
        self.run_spawned()
        self.assertFalse(Path(st["wav"]).exists())
        row = [l for l in self.logs() if l["action"] == "transcribed"][0]
        self.assertEqual((row["chars_per_s"], row["kept"]), (4.0, None))

    def test_transcribed_logs_level(self):
        self.press_start_stop()
        self.run_spawned()
        row = [l for l in self.logs() if l["action"] == "transcribed"][0]
        self.assertEqual((row["peak_db"], row["rms_db"]), (-90.3, -90.3))

    def test_wav_level(self):
        with tempfile.TemporaryDirectory() as d:
            wav = Path(d) / "a.wav"
            loud = (16384).to_bytes(2, "little", signed=True)
            quiet = (-1638).to_bytes(2, "little", signed=True)
            wav.write_bytes(b"\0" * 44 + loud + quiet * 7)
            level = self.m.wav_level(wav)
            self.assertEqual(level["peak_db"], -6.0)
            self.assertLess(level["rms_db"], -6.0)
            wav.write_bytes(b"\0" * 44 + b"\0\0" * 100)
            self.assertEqual(self.m.wav_level(wav), {"peak_db": -120.0, "rms_db": -120.0})
            wav.write_bytes(b"\0" * 44 + b"\0\0" * 100 + b"\1")     # 1バイトずれて書かれた wav
            self.assertTrue(self.m.wav_level(wav)["odd_bytes"])
            wav.write_bytes(b"\0" * 44)
            self.assertEqual(self.m.wav_level(wav), {})
            self.assertEqual(self.m.wav_level(Path(d) / "none.wav"), {})
            # チャンク境界（256KB）をまたぐ録音でも同じ音量になる
            wav.write_bytes(b"\0" * 44 + loud * 200_000)
            self.assertEqual(self.m.wav_level(wav), {"peak_db": -6.0, "rms_db": -6.0})
            wav.write_bytes(b"\0" * 44 + b"\1")
            self.assertEqual(self.m.wav_level(wav), {"odd_bytes": True})

    def test_transcribe_command(self):
        text = self.m.transcribe_file("/x/a.wav", 5)
        self.assertEqual(text, "自作で文字にした文")
        self.assertEqual(self.f.runs[-1], ([self.m.VR_AUDIO, "transcribe", "/x/a.wav"], self.m.wait_limit(5)))

    def test_body_and_duration(self):
        text, n = self.m.build_body("  あ  ", 3725)
        self.assertEqual(text, "音声転写（1時間2分）\nあ")
        self.assertEqual(n, 1)
        self.assertEqual(self.m.build_body("   ", 5), ("", 0))
        self.assertEqual(self.m.fmt_duration(38.4), "38秒")
        self.assertEqual(self.m.fmt_duration(135.2), "2分15秒")

    def test_main_catches_unexpected(self):
        real = self.m.configure

        def configure(**k):          # 本物を通したうえで、命令の有無はこのマシンに頼らない
            real(**k)
            self.m.REQUIRED = []
        self.m.configure = configure

        def boom():
            raise self.m.CommandError("unexpected: boom")
        self.m.decide = boom
        self.assertEqual(self.m.main(["x", "toggle"]), 0)
        self.assertIn("失敗しました", self.f.notes[-1])

    def test_missing_command_notifies(self):
        self.m.REQUIRED = ["/nonexistent/vr-audio"]
        self.m.toggle()
        self.assertIn("/nonexistent/vr-audio", self.f.notes[-1])

    def test_real_notify_sounds_even_if_osascript_fails(self):
        m = load()
        m.LOG = self.m.LOG
        played = []
        m.play_sound = lambda path: played.append(path)

        def boom(*a, **k):
            raise m.CommandError("osascript: boom")
        m.run = boom
        m.notify("x", sound="pasted")
        self.assertEqual(played, ["/System/Library/Sounds/Glass.aiff"])
        self.assertTrue(any(l["action"] == "notify_failed" for l in self.logs()))
        played.clear()
        m.notify("y", sound=None)
        self.assertEqual(played, [])

    def test_sound_failure_does_not_block(self):
        def broken(path):
            raise OSError("afplay: no")
        self.m.play_sound = broken
        self.press_start_stop()
        self.assertEqual(self.state()["phase"], "transcribing")
        self.assertTrue(any(l["action"] == "sound_failed" for l in self.logs()))

    def test_missing_sound_file_is_logged(self):
        m = load()
        m.LOG = self.m.LOG
        m.SOUND_DIR = "/nonexistent"
        m.chime("stop")                        # 本物の play_sound。例外を外に出さない
        failed = [l for l in self.logs() if l["action"] == "sound_failed"]
        self.assertEqual(failed[0]["sound"], "stop")

    def test_real_play_sound_runs_afplay(self):
        m = load()
        seen = []

        class P:
            pid = 4321

        def popen(argv, **kw):
            seen.append((argv, kw.get("start_new_session")))
            return P()
        original = m.subprocess.Popen
        m.subprocess.Popen = popen
        try:
            path = "/System/Library/Sounds/Pop.aiff"
            self.assertEqual(m.play_sound(path), 4321)
            self.assertEqual(seen[-1], ([m.AFPLAY, path], True))
        finally:
            m.subprocess.Popen = original

    # ---- 設定ファイル ----
    def test_config_missing_uses_defaults(self):
        self.m.configure()
        self.assertEqual(self.m.SESSION_PREFIX, "")
        self.assertEqual(self.m.TERMINAL_APPS, ["Terminal"])
        self.assertEqual(self.m.SOUNDS, self.m.DEFAULT_SOUNDS)
        self.assertEqual(self.m.LOG, self.m.DEFAULT_LOG)
        self.assertEqual(self.m.MAX_SECONDS, 600)
        self.assertEqual(self.f.notes, [])
        self.assertEqual(self.m.REQUIRED, [self.m.VR_AUDIO, self.m.OSASCRIPT, self.m.PBCOPY, self.m.PS])
        self.assertNotIn(self.m.TMUX, self.m.REQUIRED)      # tmux は無くても動く

    def test_config_values_applied(self):
        log = Path(self.tmp.name) / "elsewhere" / "relay.jsonl"
        self.write_config({"session_prefix": "proj", "terminal_apps": ["iTerm2", "Terminal"],
                           "log": str(log), "sounds": {"pasted": "Hero"},
                           "tmux": "/x/tmux", "tmux_socket": "/x/sock",
                           "mic": "外付けのマイク", "max_seconds": 120, "vr_audio": "~/bin/vr-audio"})
        self.m.configure()
        self.assertEqual(self.m.SESSION_PREFIX, "proj")
        self.assertEqual(self.m.TERMINAL_APPS, ["iTerm2", "Terminal"])
        self.assertEqual(self.m.LOG, log)
        self.assertEqual(self.m.SOUNDS["pasted"], "Hero")
        self.assertEqual(self.m.SOUNDS["start"], "Tink")        # 書いていない音は既定のまま
        self.assertEqual((self.m.TMUX, self.m.TMUX_SOCKET), ("/x/tmux", "/x/sock"))
        self.assertEqual(self.m.MIC, "外付けのマイク")
        self.assertEqual(self.m.MAX_SECONDS, 120)
        self.assertEqual(self.m.VR_AUDIO, os.path.expanduser("~/bin/vr-audio"))
        self.assertEqual(self.m.REQUIRED[0], self.m.VR_AUDIO)

    def test_config_env_overrides_path(self):
        p = Path(self.tmp.name) / "other.json"
        p.write_text(json.dumps({"session_prefix": "dev"}), encoding="utf-8")
        os.environ["VOICE_RELAY_CONFIG"] = str(p)
        try:
            self.m.configure()
        finally:
            del os.environ["VOICE_RELAY_CONFIG"]
        self.assertEqual(self.m.SESSION_PREFIX, "dev")

    def test_config_broken_notifies_and_uses_defaults(self):
        for bad in ("{", "[1, 2]", json.dumps({"terminal_apps": "Terminal"}),
                    json.dumps({"max_seconds": 5}), json.dumps({"max_seconds": True}),
                    json.dumps({"mic": 3}), json.dumps({"keep_mic_open": "no"}),
                    json.dumps({"mic_linger_seconds": -1}), json.dumps({"mic_linger_seconds": "3m"})):
            self.f.notes.clear()
            self.write_config(bad)
            self.m.configure()
            self.assertEqual(self.m.SESSION_PREFIX, "")
            self.assertEqual(self.m.TERMINAL_APPS, ["Terminal"])
            self.assertIn("設定ファイルが読めない", self.f.notes[-1])
        self.assertEqual(len([l for l in self.logs() if l["action"] == "config_broken"]), 9)

    def test_config_broken_not_reported_in_deliver(self):
        self.write_config("{")
        self.m.configure(report=False)
        self.assertEqual(self.f.notes, [])

    def test_hotkey_valid(self):
        for ok in ("command+shift+m", "control+option+v", "Control+Option+Space", "option+1"):
            self.assertTrue(self.m.hotkey_valid(ok), ok)
        for bad in ("m", "shift+m", "command+command+m", "hyper+m", "command+shift+f13", "", 3, None):
            self.assertFalse(self.m.hotkey_valid(bad), bad)

    def test_config_hotkey_and_python(self):
        self.write_config({"hotkey": "command+shift+m", "python": "/opt/homebrew/bin/python3"})
        self.m.configure()
        self.assertEqual(self.f.notes, [])
        self.write_config({"hotkey": "shift+m"})
        self.m.configure()
        self.assertIn("hotkey", self.f.notes[-1])

    def test_find_command_search_order(self):
        d = Path(self.tmp.name)
        a, b = d / "a", d / "b"
        a.mkdir(); b.mkdir()
        exe = b / "herdr"
        exe.write_text("#!/bin/sh\n"); exe.chmod(0o755)
        (a / "herdr").write_text("not executable")         # 実行できないものは飛ばす
        self.m.SEARCH_DIRS = [a, b]
        self.assertEqual(self.m.find_command("herdr"), str(exe))
        self.assertEqual(self.m.find_command("tmux"), "tmux")  # 見つからなければ名前だけ
        self.assertEqual(self.m.find_command("herdr", "~/h"), os.path.expanduser("~/h"))

    def test_missing_vr_audio_notifies(self):
        self.write_config({"vr_audio": "/nonexistent/vr-audio"})
        self.m.configure()
        self.m.toggle()
        self.assertIn("命令が見つかりません: /nonexistent/vr-audio", self.f.notes[-1])

    def test_tmux_socket_from_uid(self):
        uid = os.getuid()
        self.assertEqual(self.m.tmux_socket_path({}), f"/private/tmp/tmux-{uid}/default")
        self.assertEqual(self.m.tmux_socket_path({"TMUX_TMPDIR": "/x/"}), f"/x/tmux-{uid}/default")

    # ---- 外との境目の読み取り ----
    def test_paste_via_terminal_maps_errors(self):
        m = load()
        sent = []

        def fails_with(msg):
            def run(argv, input=None, timeout=30):
                sent.append(argv)
                raise m.CommandError(msg)
            return run
        cases = [
            ("osascript: System Events でエラー: osascript にはキー操作の送信は許可されません。 (1002)", "許可が無い"),
            ("osascript: Terminal got an error: Can’t get window id 63. (-1728)", "閉じられていた"),
            ("osascript: execution error: tab gone (9001)", "閉じられていた"),
            ("osascript: execution error: not front (9002)", "前面にできなかった"),
        ]
        for msg, want in cases:
            m.run = fails_with(msg)
            with self.assertRaises(m.PasteBlocked) as cm:
                m.paste_via_terminal(63, "/dev/ttys003")
            self.assertIn(want, str(cm.exception))
        self.assertEqual(sent[0][-2:], ["63", "/dev/ttys003"])
        m.run = fails_with("osascript: Terminal got an error: Can’t get window id 10023. (-1728)")
        with self.assertRaises(m.PasteBlocked) as cm:
            m.paste_via_terminal(10023, "/dev/ttys003")
        self.assertIn("閉じられていた", str(cm.exception))
        m.run = fails_with("osascript: something else")
        with self.assertRaises(m.CommandError):
            m.paste_via_terminal(63, "/dev/ttys003")

    def test_front_app_and_tab_parses(self):
        m = load()
        m.LOG = self.m.LOG
        seen = []

        def answer(out):
            def run(argv, input=None, timeout=30):
                seen.append(timeout)
                return out
            return run
        cases = [
            ("Terminal\t63\t/dev/ttys003\n", ("Terminal", {"window": 63, "tty": "/dev/ttys003"})),
            ("Keynote\n", ("Keynote", None)),
            ("Terminal\n", ("Terminal", None)),
            ("Terminal\tgarbage\n", ("Terminal", None)),
        ]
        for out, want in cases:
            m.run = answer(out)
            self.assertEqual(m.front_app_and_tab(timeout=1.0), want, out)
        self.assertEqual(set(seen), {1.0})

        def boom(argv, input=None, timeout=30):
            raise m.CommandError("osascript: 1秒で時間切れ")
        m.run = boom
        self.assertEqual(m.front_app_and_tab(timeout=1.0), (None, None))

    def test_process_table_parses_tty(self):
        m = load()
        m.run = lambda argv, input=None, timeout=30: (
            "  203   202 Ss+  ttys013  claude\n"
            "  300     1 S    ??       /Applications/Google Chrome.app/Contents/MacOS/Google Chrome\n")
        rows = m.process_table()
        self.assertEqual(rows[0], {"pid": 203, "ppid": 202, "stat": "Ss+", "tty": "ttys013", "comm": "claude"})
        self.assertEqual(rows[1]["comm"], "Google Chrome")

    def test_tmux_clients_absent_or_down(self):
        m = load()
        m.LOG = self.m.LOG
        m.TMUX = "/nonexistent/tmux"
        self.assertEqual(m.tmux_clients(), [])
        m.TMUX = "/bin/sh"

        def no_server(*a, **k):
            raise m.CommandError("tmux list-clients: no server running")
        m.tmux = no_server
        self.assertEqual(m.tmux_clients(), [])
        m.tmux = lambda *a, **k: "5\t/dev/ttys005\tproj01\t%0\t100\n"
        self.assertEqual(m.tmux_clients(), [{"activity": 5, "tty": "/dev/ttys005", "session": "proj01",
                                             "pane": "%0", "pane_pid": 100}])

    def test_foreground_agent_under_handles_cycle(self):
        cyclic = [
            {"pid": 10, "ppid": 20, "stat": "S", "tty": "ttys001", "comm": "zsh"},
            {"pid": 20, "ppid": 10, "stat": "S", "tty": "ttys001", "comm": "zsh"},
        ]
        self.assertIsNone(self.m.foreground_agent_under(10, cyclic))


class AgentAndHerdrAppTest(RelayCase):
    """Antigravity CLI（agy）と Herdr.app の道。"""

    # ---- agy を4つの道で見つけて貼る ----
    def test_agy_tmux_route(self):
        self.use_agy(102)                       # script 101 の下の agy
        st = self.start()
        self.assertEqual((st["target"]["agent"], st["target"]["agent_pid"]), ("agy", 102))
        self.stop_and_deliver()
        self.assertEqual(len(self.f.pasted), 1)
        self.assertEqual(self.f.clip, [])
        self.assertIn("挿入しました（proj01 %0）。Enter は押していません", self.f.notes[-1])
        row = [l for l in self.logs() if l["action"] == "pasted"][0]
        self.assertEqual(row["agent"], "agy")
        started = [l for l in self.logs() if l["action"] == "started"][0]
        self.assertEqual(started["agent"], "agy")

    def test_agy_terminal_route(self):
        self.use_plain_terminal_tab()
        self.use_agy(203)
        st = self.start()
        self.assertEqual(st["target"], {"route": "terminal", "window": 63, "tty": "/dev/ttys003",
                                        "agent": "agy", "agent_pid": 203})
        self.stop_and_deliver()
        self.assertEqual(self.f.term_pasted, [(63, "/dev/ttys003")])

    def test_agy_terminal_route_directly_on_tab(self):
        # script で包まず、タブの tty で agy を直に起こした
        self.use_plain_terminal_tab()
        self.f.table = [r for r in self.f.table if r["pid"] not in (202, 203)]
        self.f.table.append({"pid": 205, "ppid": 201, "stat": "S+", "tty": "ttys003", "comm": "agy"})
        st = self.start()
        self.assertEqual((st["target"]["agent"], st["target"]["agent_pid"]), ("agy", 205))

    def test_agy_herdr_route(self):
        for fg in ([303], [304]):               # script の下・ペインの前面に直に
            self.f.herdr_pasted.clear()
            self.use_herdr_tab()
            self.use_agy(304)
            self.f.herdr_fg = fg
            st = self.start()
            self.assertEqual(st["target"], {"route": "herdr", "session": "", "pane": "w4:p1",
                                            "agent": "agy", "agent_pid": 304})
            self.stop_and_deliver()
            self.assertEqual(len(self.f.herdr_pasted), 1, fg)

    def test_agy_herdr_app_route(self):
        self.use_herdr_app("agy", wrapped=True)
        st = self.start()
        self.assertEqual(st["target"], {"route": "herdr-app", "terminal": "t3", "pane": "p0c88",
                                        "agent": "agy", "agent_pid": 401})
        self.stop_and_deliver()
        self.assertEqual(len(self.f.herdr_app_pasted), 1)

    # ---- agy が止まった・入れ替わった ----
    def test_agy_suspended_goes_to_clipboard(self):
        self.use_plain_terminal_tab()
        self.use_agy(203)
        self.row(203)["stat"] = "T"             # 始める前から Ctrl+Z で止めてある
        self.press_start_stop()
        self.run_spawned()
        self.assertEqual(self.f.term_pasted, [])
        self.assertIn("Terminal ttys003 で Claude Code・Antigravity が前面にいない", self.f.notes[-1])
        self.f.clip.clear()
        self.row(203)["stat"] = "Ss+"
        self.start()
        self.row(203)["stat"] = "T"             # 録音中に Ctrl+Z
        self.stop_and_deliver()
        self.assertEqual(self.f.term_pasted, [])
        self.assertEqual(len(self.f.clip), 1)
        self.assertIn("Terminal ttys003 で Antigravity が前面にいない", self.f.notes[-1])

    def test_agent_replaced_during_recording_goes_to_clipboard(self):
        # 録音中に agy が終わり、同じ pid で別の命令が前面になった（pid の使い回し）
        self.use_agy(102)
        self.start()
        self.row(102)["comm"] = "claude"
        self.stop_and_deliver()
        self.assertEqual(self.f.pasted, [])
        self.assertEqual(len(self.f.clip), 1)
        self.assertIn("proj01 %0 で Antigravity が前面にいない", self.f.notes[-1])

    # ---- herdr（CLI）の確認の画面の見張り ----
    def test_herdr_agy_skips_status_check(self):
        for status in ("unknown", "blocked", "idle", None):
            self.f.herdr_pasted.clear()
            self.f.clip.clear()
            self.f.marks.clear()
            self.use_herdr_tab()
            self.use_agy(304)
            self.f.herdr_status = status    # herdr は agy を見分けられず unknown や古い claude の状態を返す
            self.press_start_stop()
            self.run_spawned()
            self.assertEqual(len(self.f.herdr_pasted), 1, status)
            self.assertEqual(self.f.clip, [], status)
            self.assertEqual(self.f.marks[-1], ("w4:p1", self.m.DONE_LABEL, self.m.DONE_TTL_MS), status)

    def test_herdr_claude_status_check_kept(self):
        self.use_herdr_tab()
        self.f.herdr_status = "unknown"
        self.press_start_stop()
        self.run_spawned()
        self.assertEqual(self.f.herdr_pasted, [])
        self.assertIn("herdr w4:p1 の Claude Code が状態が分からない", self.f.notes[-1])

    # ---- Herdr.app の道 ----
    def test_herdr_app_pastes_claude_via_clipboard(self):
        self.use_herdr_app()
        st = self.start()
        self.assertEqual(st["target"], {"route": "herdr-app", "terminal": "t3", "pane": "p0c88",
                                        "agent": "claude", "agent_pid": 401})
        self.assertEqual(self.f.herdr_app_calls, [self.m.SNAPSHOT_TIMEOUT])
        self.assertIn("挿入先 Herdr t3", self.f.notes[-1])
        self.stop_and_deliver()
        # クリップボードに入れてから貼る（terminal.paste はクリップボードの中身を括弧付き貼り付けで入れる）
        self.assertEqual(len(self.f.clip), 1)
        self.assertEqual(self.f.herdr_app_pasted, [("t3", self.f.clip[0])])
        self.assertEqual(self.f.clip[0].splitlines()[0], "音声転写（5秒）")
        self.assertEqual((self.f.pasted, self.f.herdr_pasted, self.f.term_pasted), ([], [], []))
        self.assertIn("挿入しました（Herdr t3）。Enter は押していません", self.f.notes[-1])
        self.assertEqual(self.f.sounds, ["Pop", "Glass"])
        rows = {l["action"]: l for l in self.logs()}
        self.assertEqual((rows["started"]["route"], rows["started"]["terminal"], rows["started"]["agent"]),
                         ("herdr-app", "t3", "claude"))
        self.assertEqual((rows["pasted"]["route"], rows["pasted"]["terminal"], rows["pasted"]["agent"]),
                         ("herdr-app", "t3", "claude"))
        self.assertNotIn(self.f.own_text, self.m.LOG.read_text())     # 本文は記録に書かない
        self.assertIsNone(self.state())

    def test_herdr_app_focus_moved_still_pastes_to_start_terminal(self):
        # 控えた後に別のアプリ・Herdr の別のペインへ移っても、開始時の t3 に貼る（選び直さない）
        self.use_herdr_app()
        self.start()
        self.f.herdr_app = {"pane": "p9", "terminal": "t9"}
        self.f.front = "Google Chrome"
        self.stop_and_deliver()
        self.assertEqual([t for t, _ in self.f.herdr_app_pasted], ["t3"])
        self.assertEqual(len(self.f.herdr_app_calls), 1)

    def test_herdr_app_mark_does_not_call_herdr(self):
        # Herdr.app の宛先では herdr（CLI）を呼ばず、印のファイルだけを書く
        m = self.m
        popen = []
        m.subprocess = type("S", (), {"Popen": staticmethod(lambda *a, **k: popen.append(a)), "DEVNULL": None})
        self.real_herdr_mark({"route": "herdr-app", "terminal": "t3", "pane": "p0c88"}, "x")
        self.assertEqual(popen, [])
        self.assertEqual(json.loads(m.HERDR_APP_MARK.read_text())["terminal"], "t3")

    def test_herdr_app_unknown_terminal_goes_to_clipboard(self):
        for ha in ({"pane": "pmod", "terminal": None}, {"pane": None, "terminal": None}, None):
            self.f.clip.clear()
            self.use_herdr_app()
            self.f.herdr_app = ha               # mod のペイン・選ばれていない・herdr-app が答えない
            self.press_start_stop()
            self.run_spawned()
            self.assertEqual(self.f.herdr_app_pasted, [], ha)
            self.assertEqual(len(self.f.clip), 1, ha)
            self.assertIn("Herdr で選ばれているターミナルが分からない", self.f.notes[-1])

    def test_herdr_app_terminal_not_live_goes_to_clipboard(self):
        self.use_herdr_app()
        for core in ({"state": "finished", "foreground": None}, None):
            self.f.clip.clear()
            self.f.core["t3"] = core
            self.press_start_stop()
            self.run_spawned()
            self.assertEqual(self.f.herdr_app_pasted, [])
            self.assertEqual(len(self.f.clip), 1)
            self.assertIn("Herdr t3 が見つからない", self.f.notes[-1])

    def test_herdr_app_terminal_gone_at_delivery(self):
        self.use_herdr_app()
        for core in ({"state": "finished"}, None):
            self.f.clip.clear()
            self.f.core["t3"] = {"state": "live", "foreground": {"pid": 400}, "status": None}
            self.start()
            self.f.core["t3"] = core
            self.stop_and_deliver()
            self.assertEqual(self.f.herdr_app_pasted, [])
            self.assertEqual(len(self.f.clip), 1)
            self.assertIn("Herdr t3 が消えていた", self.f.notes[-1])

    def test_herdr_app_shell_or_suspended_goes_to_clipboard(self):
        self.use_herdr_app()
        self.row(401)["comm"] = "vim"           # 前面はエージェントでない
        self.press_start_stop()
        self.run_spawned()
        self.assertEqual(self.f.herdr_app_pasted, [])
        self.assertIn("Herdr t3 で Claude Code・Antigravity が前面にいない", self.f.notes[-1])
        self.row(401)["comm"] = "claude"
        self.f.clip.clear()
        self.start()
        self.row(401)["stat"] = "T"             # 録音中に Ctrl+Z
        self.stop_and_deliver()
        self.assertEqual(self.f.herdr_app_pasted, [])
        self.assertEqual(len(self.f.clip), 1)
        self.assertIn("Herdr t3 で Claude Code が前面にいない", self.f.notes[-1])

    def test_herdr_app_claude_blocked_goes_to_clipboard(self):
        for state, pasted in (("blocked", False), ("working", True), ("idle", True), ("done", True),
                              (None, True)):
            self.f.herdr_app_pasted.clear()
            self.f.clip.clear()
            self.use_herdr_app()
            self.f.core["t3"] = {"state": "live", "foreground": {"pid": 400},
                                 "status": {"app": "claude-code", "state": state} if state else None}
            self.press_start_stop()
            self.run_spawned()
            self.assertEqual(len(self.f.herdr_app_pasted), 1 if pasted else 0, state)
            self.assertEqual(len(self.f.clip), 1, state)      # 貼るときもクリップボードを経る
            if not pasted:
                self.assertIn("Herdr t3 の Claude Code が確認の画面で止まっている", self.f.notes[-1])
                self.assertEqual(self.logs()[-1]["action"], "clipboard")

    def test_herdr_app_agy_blocked_goes_to_clipboard(self):
        # Herdr.app では agy も状態を伝え、確認・質問の画面では blocked になる（herdr の道と違って見張る）
        for state, pasted in (("blocked", False), ("working", True), ("idle", True), ("done", True),
                              (None, True)):
            self.f.herdr_app_pasted.clear()
            self.f.clip.clear()
            self.f.table = [r for r in self.f.table if r["pid"] not in (400, 401, 402)]
            self.use_herdr_app("agy")
            self.f.core["t3"] = {"state": "live", "foreground": {"pid": 400},
                                 "status": {"app": "antigravity", "state": state} if state else None}
            self.press_start_stop()
            self.run_spawned()
            self.assertEqual(len(self.f.herdr_app_pasted), 1 if pasted else 0, state)
            self.assertEqual(len(self.f.clip), 1, state)
            if not pasted:
                self.assertIn("Herdr t3 の Antigravity が確認の画面で止まっている", self.f.notes[-1])
                self.assertEqual(self.logs()[-1]["action"], "clipboard")
            else:
                self.assertIn("挿入しました（Herdr t3）", self.f.notes[-1])

    def test_herdr_app_respects_session_prefix(self):
        self.m.SESSION_PREFIX = "proj"
        self.use_herdr_app()
        self.press_start_stop()
        self.run_spawned()
        self.assertEqual(self.f.herdr_app_calls, [])        # 聞きもしない
        self.assertEqual(self.f.herdr_app_pasted, [])
        self.assertEqual(len(self.f.clip), 1)
        self.assertIn("Herdr は tmux の外", self.f.notes[-1])

    def test_herdr_app_paste_failure_keeps_clipboard(self):
        self.use_herdr_app()
        self.f.herdr_app_fail = "herdr-app do terminal.paste: 30秒で時間切れ"
        self.press_start_stop()
        self.run_spawned()
        self.assertEqual(len(self.f.clip), 1)               # pbcopy は1回だけ
        self.assertIn("クリップボードにコピーしました（Herdr t3 に送れなかった: herdr-app do terminal.paste",
                      self.f.notes[-1])
        self.assertEqual(self.f.sounds[-1], "Basso")
        self.assertEqual(self.logs()[-1]["action"], "clipboard")
        self.assertIsNone(self.state())

    def test_herdr_app_not_asked_when_front_is_other_app(self):
        self.start()                                        # 既定は Terminal の tmux
        self.assertEqual(self.f.herdr_app_calls, [])

    def test_herdr_app_boundaries_parse(self):
        m = load()
        m.LOG = Path(self.tmp.name) / "b.jsonl"
        m.HERDR_APP, m.HERDR_CORE = "/x/herdr-app", "/x/herdr-core"
        sent = []
        replies = {
            ("status",): {"focused_pane": "p2", "agent": "t2"},
            ("ls",): {"spaces": [{"tabs": [{"terminals": [{"terminal": "t1", "pane": "p1"},
                                                          {"terminal": "t2", "pane": "p2"}]}]},
                                 {"tabs": []}]},
            ("get", "t2", "--json"): {"state": "live", "pid": 10, "foreground": {"pid": 11},
                                      "status": {"app": "claude-code", "state": "idle"}},
        }

        def run(argv, input=None, timeout=30):
            sent.append((argv, timeout))
            if argv[1] == "do":
                return ""
            return json.dumps(replies[tuple(argv[1:])])
        m.run = run
        self.assertEqual(m.herdr_app_focused(timeout=1.0), {"pane": "p2", "terminal": "t2"})
        self.assertEqual([a for a, _ in sent], [["/x/herdr-app", "status"], ["/x/herdr-app", "ls"]])
        self.assertEqual({t for _, t in sent}, {1.0})
        self.assertEqual(m.herdr_core_get("t2")["foreground"]["pid"], 11)
        self.assertEqual(sent[-1][0], ["/x/herdr-core", "get", "t2", "--json"])
        sent.clear()
        m.paste_to_herdr_app("t2")
        # herdr-core send（Enter まで送る）は使わない。ターミナルを選んでから、クリップボードを貼る
        self.assertEqual([a for a, _ in sent], [["/x/herdr-app", "do", "pane.focus", "--terminal", "t2"],
                                                ["/x/herdr-app", "do", "terminal.paste"]])
        replies[("status",)] = {"focused_pane": "pmod"}     # mod のペイン（ターミナルでない）
        self.assertEqual(m.herdr_app_focused(), {"pane": "pmod", "terminal": None})

        def boom(argv, input=None, timeout=30):
            raise m.CommandError(f"{os.path.basename(argv[0])}: 1秒で時間切れ")
        m.run = boom
        self.assertIsNone(m.herdr_app_focused())
        self.assertIsNone(m.herdr_core_get("t2"))
        with self.assertRaises(m.CommandError):
            m.paste_to_herdr_app("t2")
        m.run = lambda argv, input=None, timeout=30: "not json"
        self.assertIsNone(m.herdr_app_focused())
        self.assertIsNone(m.herdr_core_get("t2"))
        with self.assertRaises(m.CommandError):
            m.herdr_app_json("status")
        m.run = lambda argv, input=None, timeout=30: (json.dumps({"focused_pane": "p1"})
                                                      if argv[1] == "status" else "[]")
        self.assertIsNone(m.herdr_app_focused())            # ls が object でない
        acts = [json.loads(l)["action"] for l in m.LOG.read_text().splitlines()]
        self.assertIn("herdr_app_status_failed", acts)
        self.assertIn("herdr_app_ls_failed", acts)
        self.assertIn("herdr_core_get_failed", acts)

    # ---- 古い状態ファイル・設定 ----
    def test_old_state_with_claude_pid_only(self):
        # 更新の直前に録音を始めた状態（agent・agent_pid が無く claude_pid だけ）
        for setup, check in ((lambda: None, lambda: self.f.pasted),
                             (self.use_plain_terminal_tab, lambda: self.f.term_pasted),
                             (self.use_herdr_tab, lambda: self.f.herdr_pasted)):
            self.f.pasted.clear(); self.f.term_pasted.clear(); self.f.herdr_pasted.clear()
            self.f.tab = {"window": 31761, "tty": "/dev/ttys005"}
            setup()
            st = self.start()
            pid = st["target"].pop("agent_pid")
            del st["target"]["agent"]
            st["target"]["claude_pid"] = pid
            self.m.write_state(st)
            self.stop_and_deliver()
            self.assertEqual(len(check()), 1, st["target"]["route"])

    def test_old_state_claude_pid_not_claude_goes_to_clipboard(self):
        st = self.start()
        del st["target"]["agent"], st["target"]["agent_pid"]
        st["target"]["claude_pid"] = 100         # bash
        self.m.write_state(st)
        self.stop_and_deliver()
        self.assertEqual(self.f.pasted, [])
        self.assertIn("proj01 %0 で Claude Code が前面にいない", self.f.notes[-1])

    def test_agent_label(self):
        self.assertEqual(self.m.agent_label("claude"), "Claude Code")
        self.assertEqual(self.m.agent_label("agy"), "Antigravity")
        self.assertEqual(self.m.agent_label(None), "Claude Code")
        self.assertEqual(self.m.agent_label("other"), "other")
        self.assertEqual(self.m.SUPPORTED_AGENTS_LABEL, "Claude Code・Antigravity")

    def test_config_herdr_app_paths(self):
        self.write_config({"herdr_app": "/x/herdr-app", "herdr_core": "/x/herdr-core"})
        self.m.configure()
        self.assertEqual((self.m.HERDR_APP, self.m.HERDR_CORE), ("/x/herdr-app", "/x/herdr-core"))
        self.assertNotIn(self.m.HERDR_APP, self.m.REQUIRED)     # 無くても録音と貼り付けは止めない
        self.assertNotIn(self.m.HERDR_CORE, self.m.REQUIRED)
        for key in ("herdr_app", "herdr_core"):
            self.f.notes.clear()
            self.write_config({key: 1})
            self.m.configure()
            self.assertIn(f"{key} の型が違う", self.f.notes[-1])

class HerdrAppMarkTest(RelayCase):
    """Herdr.app のサイドバーの印（~/.cache/voice-relay/mark/herdr-app.json）。herdr（CLI）の印と同じ時に書き、同じ寿命にする。"""

    def setUp(self):
        super().setUp()
        self.m.herdr_mark = self.real_herdr_mark     # 印は本物で書く（herdr-app の宛先では herdr を呼ばない）
        self.popen = []
        self.m.subprocess = type("S", (), {"Popen": staticmethod(lambda argv, **k: self.popen.append(argv)),
                                           "DEVNULL": None})
        self.writes = []                             # 書いた (ラベル or None, ttl_ms)
        real_write = self.m.write_herdr_app_mark

        def write(terminal, label=None, ttl_ms=None):
            self.writes.append((label, ttl_ms))
            real_write(terminal, label, ttl_ms)
        self.m.write_herdr_app_mark = write

    def mark(self):
        p = self.m.HERDR_APP_MARK
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None

    def start_herdr_app(self, agent="claude"):
        self.use_herdr_app(agent)
        return self.start()

    def stop_recording_at(self, st, seconds):
        stop_at = self.f.t + seconds

        def on_poll():                                # seconds 秒後にキーで止めたことにする
            if self.f.t >= stop_at and self.state()["phase"] == "recording":
                cur = self.state()
                cur["phase"] = "transcribing"
                self.m.write_state(cur)
        return on_poll

    # ---- 6箇所の移り変わり ----
    def test_start_writes_preparing(self):
        self.start_herdr_app()
        mk = self.mark()
        self.assertEqual({k: mk[k] for k in ("version", "terminal", "label", "kind")},
                         {"version": 1, "terminal": "t3", "label": self.m.PREPARING_LABEL, "kind": "preparing"})
        self.assertEqual(mk["updated_at"], int(self.f.t * 1000))
        self.assertEqual(mk["expires_at"] - mk["updated_at"], self.m.MARK_TTL_MS)
        self.assertEqual(self.popen, [])                  # herdr（CLI）は呼ばない

    def test_start_writes_recording_when_first_audio_ready(self):
        self.use_herdr_app("agy")
        real_spawn = self.f.spawn_record

        def fast_spawn(wav, ready):
            pid = real_spawn(wav, ready)
            Path(ready).write_text(json.dumps({"first_audio": self.f.t + 0.05}))
            return pid
        self.m.spawn_record = fast_spawn
        self.start()
        self.assertEqual((self.mark()["label"], self.mark()["kind"]), (self.m.RECORDING_LABEL, "recording"))

    def test_first_audio_switches_to_recording(self):
        st = self.start_herdr_app()
        Path(st["ready"]).write_text(json.dumps({"first_audio": st["started_at"] + 1.5}))
        self.m.watch_start(st["id"], st)
        self.assertEqual(self.mark()["label"], self.m.RECORDING_LABEL)

    def test_guard_writes_meter_and_refreshes(self):
        st = self.start_herdr_app()
        self.write_wav_level(st, 8000)                    # 約 -12 dB
        self.f.on_poll = self.stop_recording_at(st, 45)
        self.writes.clear()
        self.m.guard(st["id"])
        meter = self.m.meter_label([-12] * 5)
        self.assertEqual(self.writes, [(meter, None)] * 3)    # 最初の表示、20秒、40秒の付け直し
        self.assertEqual((self.mark()["label"], self.mark()["kind"]), (meter, "recording"))

    def test_guard_writes_quiet(self):
        st = self.start_herdr_app()                       # 代役の wav は、ほぼ無音で始まる
        self.f.on_poll = self.stop_recording_at(st, 6)
        self.m.guard(st["id"])
        self.assertIn((self.m.QUIET_LABEL, None), self.writes)
        self.assertEqual((self.mark()["label"], self.mark()["kind"]), (self.m.QUIET_LABEL, "quiet"))

    def test_stop_writes_transcribing_with_wait_limit(self):
        self.start_herdr_app()
        self.f.t += 5
        self.m.toggle()
        mk = self.mark()
        self.assertEqual((mk["label"], mk["kind"]), (self.m.TRANSCRIBING_LABEL, "transcribing"))
        ttl = (self.m.wait_limit(self.state()["duration"]) + 60) * 1000
        self.assertEqual(mk["expires_at"] - mk["updated_at"], int(ttl))

    def test_paste_writes_done_and_keeps_it(self):
        for agent in ("claude", "agy"):
            self.f.herdr_app_pasted.clear()
            self.start_herdr_app(agent)
            self.f.t += 5
            self.m.toggle()
            self.run_spawned()
            self.assertEqual(len(self.f.herdr_app_pasted), 1, agent)
            mk = self.mark()                              # 片付けで消さず、寿命（5秒）で消える
            self.assertEqual((mk["label"], mk["kind"]), (self.m.DONE_LABEL, "done"), agent)
            self.assertEqual(mk["expires_at"] - mk["updated_at"], self.m.DONE_TTL_MS)
            self.assertEqual(self.writes[-1], (self.m.DONE_LABEL, self.m.DONE_TTL_MS))
            self.assertIsNone(self.state())
            self.f.table = [r for r in self.f.table if r["pid"] not in (400, 401, 402)]

    def test_clipboard_delivery_clears_mark(self):
        for breaks in ("paste_fails", "blocked", "empty"):
            self.f.herdr_app_fail = None
            self.f.own_text = "自作で文字にした文"
            self.start_herdr_app()
            if breaks == "paste_fails":
                self.f.herdr_app_fail = "herdr-app do terminal.paste: 30秒で時間切れ"
            elif breaks == "blocked":
                self.f.core["t3"]["status"] = {"app": "claude-code", "state": "blocked"}
            else:
                self.f.own_text = ""
            self.f.t += 10
            self.m.toggle()
            self.run_spawned()
            self.assertIsNone(self.mark(), breaks)        # 「挿入しました」は出さずに外す
            self.assertNotIn((self.m.DONE_LABEL, self.m.DONE_TTL_MS), self.writes, breaks)
            self.assertIsNone(self.state())
            self.f.core["t3"]["status"] = {"app": "claude-code", "state": "idle"}
            self.f.table = [r for r in self.f.table if r["pid"] not in (400, 401, 402)]

    def test_recording_failure_clears_mark(self):
        st = self.start_herdr_app()
        self.assertIsNotNone(self.mark())
        self.f.procs.pop(st["pid"], None)
        Path(st["ready"]).write_text(json.dumps({"exit": 1, "error": "device lost"}))
        self.m.guard(st["id"])
        self.assertIsNone(self.state())
        self.assertIsNone(self.mark())

    # ---- 書き方と失敗への強さ ----
    def test_write_is_atomic_and_leaves_no_temp(self):
        self.m.write_herdr_app_mark("t5", "🎙 ▃▇▂▅▁", 1234)
        self.assertEqual(sorted(p.name for p in self.m.HERDR_APP_MARK_DIR.iterdir()), ["herdr-app.json"])
        mk = self.mark()
        self.assertEqual((mk["terminal"], mk["label"], mk["kind"]), ("t5", "🎙 ▃▇▂▅▁", "recording"))
        self.assertEqual(mk["expires_at"] - mk["updated_at"], 1234)
        self.assertIn("🎙", self.m.HERDR_APP_MARK.read_text(encoding="utf-8"))   # 絵文字をそのまま書く
        self.m.write_herdr_app_mark("t5", None)
        self.assertIsNone(self.mark())
        self.m.write_herdr_app_mark("t5", None)           # 無いものを消しても失敗にしない
        self.assertNotIn("herdr_app_mark_failed", self.actions())

    def test_kind_for_each_label(self):
        k = self.m.herdr_app_mark_kind
        self.assertEqual([k(self.m.PREPARING_LABEL), k(self.m.RECORDING_LABEL), k(self.m.meter_label(None)),
                          k(self.m.QUIET_LABEL), k(self.m.TRANSCRIBING_LABEL), k(self.m.DONE_LABEL)],
                         ["preparing", "recording", "recording", "quiet", "transcribing", "done"])

    def test_write_failure_is_logged_and_paste_goes_on(self):
        self.m.HERDR_APP_MARK_DIR.parent.mkdir(parents=True, exist_ok=True)
        self.m.HERDR_APP_MARK_DIR.write_text("フォルダでなくファイル")   # mkdir も書き込みも失敗する
        self.use_herdr_app()
        self.press_start_stop()
        self.run_spawned()
        self.assertEqual(len(self.f.herdr_app_pasted), 1)               # 印が書けなくても貼る
        self.assertIn("挿入しました（Herdr t3）", self.f.notes[-1])
        self.assertIn("herdr_app_mark_failed", self.actions())
        self.assertIsNone(self.state())

    def test_remove_failure_is_logged(self):
        self.m.write_herdr_app_mark("t3", "x")

        def boom(self_, missing_ok=False):
            raise PermissionError(13, "Permission denied")
        orig = Path.unlink
        Path.unlink = boom
        try:
            self.m.write_herdr_app_mark("t3", None)
        finally:
            Path.unlink = orig
        row = [l for l in self.logs() if l["action"] == "herdr_app_mark_failed"][-1]
        self.assertEqual(row["error"], "Permission denied")

    # ---- ほかの道には書かない ----
    def test_other_routes_do_not_write(self):
        self.start_herdr()                                # herdr（CLI）の道
        self.assertIsNone(self.mark())
        self.assertTrue(self.popen)                       # herdr pane report-metadata を呼ぶ
        self.assertIn("report-metadata", self.popen[-1])
        self.f.t += 5
        self.m.toggle()
        self.run_spawned()
        self.assertIsNone(self.mark())
        for setup in (lambda: None, self.use_plain_terminal_tab):   # tmux・Terminal の道
            self.f.tab = {"window": 31761, "tty": "/dev/ttys005"}
            self.f.procs.pop(300, None)
            setup()
            self.press_start_stop()
            self.run_spawned()
            self.assertIsNone(self.mark())
        self.assertEqual(self.writes, [])

class RunErrorTest(unittest.TestCase):
    """命令の失敗の文に、引数で渡した本文（herdr send-text の書き起こし）を入れない。"""

    def test_timeout_and_oserror_do_not_carry_arguments(self):
        import subprocess
        m = load()
        secret = "社外秘の書き起こし"
        argv = ["/opt/homebrew/bin/herdr", "pane", "send-text", "w1:p1", secret]
        cases = {
            "timeout": subprocess.TimeoutExpired(cmd=argv, timeout=30),
            "oserror": FileNotFoundError(2, "No such file or directory", secret),
        }
        real = m.subprocess.run
        try:
            for name, exc in cases.items():
                def boom(*a, exc=exc, **kw):
                    raise exc
                m.subprocess.run = boom
                with self.assertRaises(m.CommandError) as cm:
                    m.run(argv)
                self.assertNotIn(secret, str(cm.exception), name)
                self.assertIn("herdr", str(cm.exception), name)
        finally:
            m.subprocess.run = real

    def test_cmd_label_omits_applescript_and_trailing_space(self):
        m = load()
        self.assertEqual(m._cmd_label(["/usr/bin/pbcopy"]), "pbcopy")
        self.assertEqual(m._cmd_label(["/usr/bin/osascript", "-e", m.PASTE_VIA_TERMINAL, "1", "/dev/ttys001"]),
                         "osascript")
        self.assertEqual(m._cmd_label(["/opt/homebrew/bin/herdr", "pane", "send-text", "w1:p1", "秘密"]),
                         "herdr pane send-text")


if __name__ == "__main__":
    unittest.main()
