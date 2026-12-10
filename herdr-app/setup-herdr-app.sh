#!/bin/sh
# Herdr.app のサイドバーのエージェント一覧に、voice-relay の録音状態を出すための導入スクリプト。
#
# Herdr 付属の mod（sheet-side）とレイアウト（main）は書き換えず、複製（sheet-side-vr・main-vr）を作って改造する:
#   1. ~/.cache/voice-relay/mark を作る（voice-relay.py が印を書くフォルダ）
#   2. herdr-app do mod.clone / layout.clone で sheet-side-vr・main-vr を作る
#   3. vr-mark.js を sheet-side-vr に置き、main.js・agents.js に数行のつなぎを入れる
#   4. main-vr.json の id "agents" のブロックだけ、sheet-side-vr を使うようにする
#   5. herdr-app check で確かめ、main-vr に切り替える。失敗したら main に戻す
#
# Herdr.app を更新したら --reinstall で作り直す（前の複製は .bak-<日時> に退避する）。
# つなぎを入れる場所が見つからないとき（Herdr 側が大きく変わったとき）は、何も書き換えずに止まる。
# その場合は herdr-app/RECIPE.md を AI エージェントに渡して組み込む。
#
# 純正のレイアウトに戻すとき: herdr-app do layout.switch '{"name":"main"}'
set -eu

MOD=sheet-side-vr
LAYOUT=main-vr
HERE=$(cd "$(dirname "$0")" && pwd)
HOME_DIR=${HERDR_APP_HOME:-$HOME/.config/herdr-app}
MARK_DIR=$HOME/.cache/voice-relay/mark

fail() { echo "setup-herdr-app: $*" >&2; exit 1; }

usage() {
    echo "使い方: $0 [--reinstall]"
    echo "  --reinstall  既にある $MOD・$LAYOUT を退避して、いまの Herdr.app の sheet-side・main から作り直す"
}

reinstall=0
case "${1:-}" in
    "") ;;
    --reinstall) reinstall=1 ;;
    -h|--help) usage; exit 0 ;;
    *) usage >&2; exit 2 ;;
esac

HERDR_APP=$(command -v herdr-app 2>/dev/null || true)
[ -n "$HERDR_APP" ] || { [ -x "$HOME/.local/bin/herdr-app" ] && HERDR_APP=$HOME/.local/bin/herdr-app; } \
    || fail "herdr-app が見つかりません（Herdr.app のコマンドを ~/.local/bin などに入れてください）"
command -v python3 >/dev/null 2>&1 || fail "python3 が見つかりません"
[ -f "$HERE/vr-mark.js" ] || fail "$HERE/vr-mark.js が見つかりません"
[ -d "$HOME_DIR/mods/sheet-side" ] || fail "$HOME_DIR/mods/sheet-side が見つかりません（Herdr.app を一度起動してください）"
[ -f "$HOME_DIR/layouts/main.json" ] || fail "$HOME_DIR/layouts/main.json が見つかりません"

# いま表示しているレイアウト。Herdr.app が開いていなければ止める（複製の命令は開いているウィンドウに送る）
current=$("$HERDR_APP" status 2>/dev/null | python3 -c 'import json,sys; print(json.load(sys.stdin).get("layout") or "")') \
    || fail "Herdr.app に繋がりません。Herdr.app を開いてから実行してください"

if [ -e "$HOME_DIR/mods/$MOD" ] || [ -e "$HOME_DIR/layouts/$LAYOUT.json" ]; then
    [ "$reinstall" -eq 1 ] || fail "$MOD または $LAYOUT が既にあります。作り直すときは --reinstall を付けてください"
    if [ "$current" = "$LAYOUT" ]; then
        "$HERDR_APP" do layout.switch '{"name":"main"}' >/dev/null
        current=main
    fi
    stamp=$(date +%Y%m%d-%H%M%S)
    [ -e "$HOME_DIR/mods/$MOD" ] && mv "$HOME_DIR/mods/$MOD" "$HOME_DIR/mods/$MOD.bak-$stamp" \
        && echo "前の $MOD を $HOME_DIR/mods/$MOD.bak-$stamp に退避しました"
    [ -e "$HOME_DIR/layouts/$LAYOUT.json" ] && mv "$HOME_DIR/layouts/$LAYOUT.json" "$HOME_DIR/layouts/$LAYOUT.json.bak-$stamp" \
        && echo "前の $LAYOUT を $HOME_DIR/layouts/$LAYOUT.json.bak-$stamp に退避しました"
fi

back() {
    # 失敗したら、元のレイアウトに戻す（複製は残す。原因を見てから --reinstall で作り直す）
    "$HERDR_APP" do layout.switch "{\"name\":\"${current:-main}\"}" >/dev/null 2>&1 || true
    fail "$*（レイアウトは ${current:-main} に戻しました）"
}

mkdir -p "$MARK_DIR"
"$HERDR_APP" do mod.clone "{\"name\":\"sheet-side\",\"as\":\"$MOD\"}" >/dev/null || fail "mod.clone に失敗しました"
# layout.clone は複製を作ると、そのレイアウトに切り替える
"$HERDR_APP" do layout.clone "{\"name\":\"main\",\"as\":\"$LAYOUT\"}" >/dev/null || back "layout.clone に失敗しました"
[ -d "$HOME_DIR/mods/$MOD" ] && [ -f "$HOME_DIR/layouts/$LAYOUT.json" ] || back "複製が見つかりません"

cp "$HERE/vr-mark.js" "$HOME_DIR/mods/$MOD/vr-mark.js"

# つなぎを入れる。どれか1つでも場所が見つからなければ、どのファイルも書き換えない
python3 - "$HOME_DIR/mods/$MOD" "$HOME_DIR/layouts/$LAYOUT.json" "$MOD" <<'PY' || back "つなぎを入れられませんでした。herdr-app/RECIPE.md を使って組み込んでください"
import json, re, sys
from pathlib import Path

mod_dir, layout_path, mod_name = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
errors = []

def patch(text, name, pairs):
    for old, new in pairs:
        if isinstance(old, re.Pattern):
            found = old.findall(text)
            if len(found) != 1:
                errors.append(f"{name}: {old.pattern} が {len(found)} 箇所")
                continue
            text = old.sub(lambda m: new(m.group(0)), text)
            continue
        n = text.count(old)
        if n != 1:
            errors.append(f"{name}: {old.strip()[:60]!r} が {n} 箇所")
            continue
        text = text.replace(old, new)
    return text

agents_js = mod_dir / "agents.js"
main_js = mod_dir / "main.js"
agents = patch(agents_js.read_text(encoding="utf-8"), "agents.js", [
    (re.compile(r'^import \{[^}]*\} from "herdr";\n', re.M),
     lambda line: line + 'import { VoiceRelayMark, vrBadge } from "./vr-mark.js";\n'),
    ("    this.persist = persist;\n",
     "    this.persist = persist;\n    this.vrMark = new VoiceRelayMark(cx, persist);\n"),
    ("    const listed = new Map(list.map(a => [a.address, a.status]));\n",
     "    const vr = this.vrMark.active();\n    this.vrMark.addSynthetic(list, vr);\n"
     "    const listed = new Map(list.map(a => [a.address, a.status]));\n"),
    ("    setAgentOrder(ordered.map(({ agent }) => agent.address));\n",
     "    setAgentOrder(ordered.filter(({ agent }) => !agent._vrSynthetic).map(({ agent }) => agent.address));\n"),
    (".tooltip(`${a.space_name} · ${a.tab_name}`)",
     '.tooltip([a.space_name, a.tab_name, a.address === vr?.terminal ? vr.label : null].filter(Boolean).join(" · "))'),
    ("      .child(mark(t, a.status, true))));\n",
     "      .child(a.address === vr?.terminal ? vrBadge(t, vr, true) : mark(t, a.status, true))));\n"),
    ("      const open = idle ? this.idleOpen : !this.folded.has(id);\n",
     "      const open = members.some(({ agent }) => agent.address === vr?.terminal)"
     " || (idle ? this.idleOpen : !this.folded.has(id));\n"),
    ("    const duration = age(now - this.changed[a.address].at);\n",
     "    const duration = age(now - this.changed[a.address].at);\n"
     "    const vr = this.vrMark.activeFor(a.address);\n"),
    ("      .when(this.hovered !== a.address, el => el.child(div().flex_none().text_size(11.5).text_color(t.dim).child(duration)))\n"
     "      .child(mark(t, a.status, byPriority && !a.pinned));\n",
     "      .when(this.hovered !== a.address && !vr, el => el.child(div().flex_none().text_size(11.5).text_color(t.dim).child(duration)))\n"
     "      .child(vr ? vrBadge(t, vr, false) : mark(t, a.status, byPriority && !a.pinned));\n"),
])
main = patch(main_js.read_text(encoding="utf-8"), "main.js", [
    (".when(!narrow && agents().length === 0, el =>",
     ".when(!narrow && agents().length === 0 && !this.agents.vrMark.active(), el =>"),
    ("  render() {\n    const t = theme();\n",
     "  render(cx) {\n    this.agents?.vrMark.ensureWatching(cx);\n    const t = theme();\n"),
])

layout = json.loads(layout_path.read_text(encoding="utf-8"))
hits = []
def walk(node):
    if isinstance(node, dict):
        if node.get("id") == "agents" and isinstance(node.get("content"), dict) \
                and node["content"].get("mod") == "sheet-side":
            hits.append(node)
        for v in node.values():
            walk(v)
    elif isinstance(node, list):
        for v in node:
            walk(v)
walk(layout)
if len(hits) != 1:
    errors.append(f"{layout_path.name}: id \"agents\" で sheet-side を使うブロックが {len(hits)} 個")

if errors:
    print("\n".join(errors), file=sys.stderr)
    sys.exit(1)
hits[0]["content"]["mod"] = mod_name
agents_js.write_text(agents, encoding="utf-8")
main_js.write_text(main, encoding="utf-8")
layout_path.write_text(json.dumps(layout, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
PY

"$HERDR_APP" check "$HOME_DIR/mods/$MOD" || back "herdr-app check で問題が見つかりました"
"$HERDR_APP" do layout.switch "{\"name\":\"$LAYOUT\"}" >/dev/null || back "$LAYOUT に切り替えられませんでした"
status=$("$HERDR_APP" status) || back "herdr-app status が読めません"
printf '%s' "$status" | python3 -c '
import json, sys
s = json.load(sys.stdin)
if s.get("errors"):
    print("\n".join(map(str, s["errors"])), file=sys.stderr); sys.exit(1)
if s.get("layout") != sys.argv[1]:
    print("いまのレイアウトが " + str(s.get("layout")), file=sys.stderr); sys.exit(1)
' "$LAYOUT" || back "Herdr.app がエラーを報告しています"

echo "入れました。Herdr.app のレイアウトを $LAYOUT に切り替えました。"
echo "純正に戻すとき: herdr-app do layout.switch '{\"name\":\"main\"}'"
