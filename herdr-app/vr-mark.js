// voice-relay の録音状態を、Herdr.app のサイドバーのエージェント一覧に出す（sheet-side-vr から使う）。
//
// voice-relay.py は録音中、~/.cache/voice-relay/mark/herdr-app.json に印を書く:
//   {"version": 1, "terminal": "t3", "label": "🎙 ▃▇▂▅▁", "kind": "recording",
//    "updated_at": <エポックミリ秒>, "expires_at": <エポックミリ秒>}
// このモジュールはそのフォルダを見張り、印を読んで、挿入先ターミナルの行にバッジを出す。
// 印には寿命（expires_at）があり、voice-relay が途中で落ちても寿命が来れば消える。
//
// MIT License. Herdr 付属のコードは含まない。
import { div } from "gpui-kit";
import { h_flex } from "gpui-base";
import { home, panes, readTextFile, spaces, watchFolder, window } from "herdr";

// 種類ごとのバッジの色（theme() の色の名前）と、狭いサイドバー（rail）で出す1文字
const KINDS = {
  preparing: { color: "working", glyph: "⏳" },
  recording: { color: "accent", glyph: "🎙" },
  quiet: { color: "blocked", glyph: "🔇" },
  transcribing: { color: "working", glyph: "📝" },
  done: { color: "done", glyph: "✅" },
};
const RETRY_MS = 5000;     // 見張るフォルダがまだ無いときに、見張り直すまでの間隔
const EXPIRY_SLACK_MS = 50;

/** 印の JSON を読む。形が違う・寿命が過ぎた印は null（何も出さない）。 */
export function parseMark(text, now = Date.now()) {
  if (typeof text !== "string" || !text) return null;
  let m;
  try { m = JSON.parse(text); } catch { return null; }
  if (!m || typeof m !== "object" || m.version !== 1) return null;
  if (typeof m.terminal !== "string" || !m.terminal) return null;
  if (typeof m.label !== "string" || !m.label) return null;
  if (typeof m.expires_at !== "number" || !Number.isFinite(m.expires_at) || now >= m.expires_at) return null;
  return { terminal: m.terminal, label: m.label, kind: KINDS[m.kind] ? m.kind : "recording", expires_at: m.expires_at };
}

/** 印のバッジ。compact（rail）では1文字だけ出す。 */
export function vrBadge(t, vr, compact = false) {
  const kind = KINDS[vr.kind] ?? KINDS.recording;
  const color = t[kind.color] ?? t.accent;
  return h_flex().h(18).px(compact ? 3 : 6).flex_none().items_center().justify_center().rounded(5)
    .bg(color + "26").text_color(color).text_size(11).font_medium()
    .child(div().flex_none().child(compact ? kind.glyph : vr.label));
}

export class VoiceRelayMark {
  constructor(cx, persist) {
    this.persist = persist;       // false の間（herdr-app check）は見張らない・読まない
    this.current = null;
    this.gen = 0;                 // 寿命のタイマーの世代。新しい印が来たら古いタイマーは何もしない
    this.watching = false;
    this.dir = `${home()}/.cache/voice-relay/mark`;
    this.path = `${this.dir}/herdr-app.json`;
    this.ensureWatching(cx);
  }

  /** 見張りを始める。見張り中なら何もしない。ウィンドウが隠れて止めたときは、描画のたびにここから再開する。 */
  ensureWatching(cx) {
    if (!this.persist || this.watching) return;
    this.watching = true;
    cx.spawn(async cx => {
      try {
        for (;;) {
          await this.reload(cx);  // 見張りは回収されることがあるので、見張りを始めるたびに読み直す
          try {
            await watchFolder(this.dir);
          } catch {
            // フォルダがまだ無い（voice-relay が一度も印を書いていない）など。隠れている間は待たずに止める
            if (!window()?.visible) return;
            await cx.sleep(RETRY_MS);
          }
        }
      } catch {
        // mod が閉じた・読み込み直された（cx が使えなくなった）。見張りを終える
      } finally {
        this.watching = false;
      }
    });
  }

  async reload(cx) {
    let text = null;
    try { text = await readTextFile(this.path); } catch {}
    const next = parseMark(text);
    const prev = this.current;
    this.current = next;
    if (JSON.stringify(prev) !== JSON.stringify(next)) cx.notify();
    if (!next) return;
    const gen = ++this.gen;
    cx.timer.after(Math.max(0, next.expires_at - Date.now()) + EXPIRY_SLACK_MS, cx => {
      if (gen !== this.gen || !this.current) return;
      if (Date.now() >= this.current.expires_at) {
        this.current = null;
        cx.notify();
      }
    });
  }

  /** 寿命内の印。タイマーが遅れても、描画のときに時刻で確かめ直す。 */
  active() {
    return this.current && Date.now() < this.current.expires_at ? this.current : null;
  }

  activeFor(address) {
    const vr = this.active();
    return vr && vr.terminal === address ? vr : null;
  }

  /**
   * 印の宛先が agents() に無いとき（agy は状態を報告しないので載らない）、印のある間だけ一覧に仮の行を足す。
   * 行は panes()・spaces() から組み立てる。ペインの無いターミナルには足さない。
   */
  addSynthetic(list, vr) {
    if (!vr || list.some(a => a.address === vr.terminal)) return;
    const pane = panes().find(p => p.terminal === vr.terminal);
    if (!pane) return;
    let space = null;
    let tab = null;
    for (const s of spaces()) {
      tab = (s.tabs ?? []).find(x => x.id === pane.tab) ?? null;
      if (tab) { space = s; break; }
    }
    const row = {
      address: vr.terminal, pane: pane.pane, space: space?.id ?? "", space_name: space?.name ?? "",
      tab: pane.tab, tab_index: tab?.index ?? 0, tab_name: tab?.name ?? "", status: "working",
      since: null, app: pane.app, program: pane.program, title: pane.title, pane_name: pane.name,
      seq: 0, pinned: false, focused: pane.focused, _vrSynthetic: true,
    };
    // 同じスペースの行の後ろに入れる（スペースごとに並べたとき、別のグループとして末尾に出ないように）
    const last = list.findLastIndex(a => a.space === row.space);
    if (last >= 0) list.splice(last + 1, 0, row);
    else list.push(row);
  }
}
