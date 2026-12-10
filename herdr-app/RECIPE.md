# voice-relay の録音状態の表示（sheet-side-vr）

Herdr.app のサイドバーのエージェント一覧で、voice-relay の挿入先ターミナルの行に、録音の状態（準備中・音量・音が届いていない・文字起こし中・挿入しました）をバッジで表示します。Herdr 付属の `sheet-side` mod と `main` レイアウトを複製し、エージェント一覧のブロックだけを差し替えます。

このファイルは、`setup-herdr-app.sh` がつなぎを入れられなくなったとき（Herdr.app の更新で `sheet-side` の作りが大きく変わったとき）に、AI エージェントに渡して組み込み直すための手順書です。

## What you see

- サイドバーのエージェント一覧（main レイアウトの `id: "agents"` のブロック）は、付属の一覧と同じ見た目です。
- voice-relay の印があるあいだ、挿入先ターミナルの行の右端に、経過時間と状態の印の代わりにバッジが表示されます。
  - 高さ 18px、左右の余白 6px、角丸 5px、文字 11px（`font_medium`）。背景は文字色に透明度 `26`（16進）を付けた色です。
  - バッジの文字は印の `label` のまま表示します（例 `🎙 ▃▇▂▅▁`）。

| 印の `kind` | 文字の例 | 色（`theme()` の名前） |
|---|---|---|
| `preparing` | `⏳ 準備中` | `working` |
| `recording` | `🎙 ▃▇▂▅▁` | `accent` |
| `quiet` | `🔇 音が届いていない` | `blocked` |
| `transcribing` | `📝 文字起こし中` | `working` |
| `done` | `✅ 挿入しました` | `done` |

- 幅の狭いサイドバー（rail、160px 未満）では、バッジは1文字（`⏳`・`🎙`・`🔇`・`📝`・`✅`）だけになり、ツールチップに `label` を加えます。

## How it behaves

- voice-relay は録音中、`~/.cache/voice-relay/mark/herdr-app.json` に印を書きます。

  ```json
  {"version": 1, "terminal": "t3", "label": "🎙 ▃▇▂▅▁", "kind": "recording",
   "updated_at": 1796792000000, "expires_at": 1796792030000}
  ```

- mod はこのフォルダを `watchFolder` で見張り、変わるたびに `readTextFile` で読み直します。録音中は約1秒ごとに書き換わり、音量のバーが動きます。
- `expires_at`（エポックミリ秒）を過ぎた印は表示しません。期限の時刻にタイマーで消し、描画のときにも時刻で確かめ直します。voice-relay が途中で落ちても、最大 30 秒で消えます。「挿入しました」の寿命は 5 秒です。
- 次のいずれかに当たる印は表示しません。
  - 印のファイルが無い
  - JSON として読めない
  - `version` が 1 でない
  - `terminal` または `label` が空の文字列
- 印の宛先が `agents()` に無いとき（Antigravity CLI の `agy` は状態を報告しないので載りません）は、印があるあいだだけ、`panes()`・`spaces()` から組み立てた仮の行を一覧に足します。仮の行の状態は `working` として並べ、`setAgentOrder` には含めません。
- 並べ方が Priority のとき、印のある行を含むグループは、折りたたまれていても開いて表示します（`Idle` も含む）。印が消えると、元の開閉に戻ります。
- 行のクリックは付属の一覧と同じです（`pane.focus`）。
- 状態ごとの見た目は付属の一覧と同じです（working・blocked・done・idle）。印のある行だけ、右端がバッジになります。

## Built from

- レイアウト: `herdr-app do layout.clone '{"name":"main","as":"main-vr"}'` で複製し、`layouts/main-vr.json` の `id: "agents"` のブロックの `content.mod` だけを `"sheet-side"` から `"sheet-side-vr"` にします。ほかのブロック（`sidebar-top`・`spaces`・`sidebar-footer`）は付属の `sheet-side` のままです。
- mod: `herdr-app do mod.clone '{"name":"sheet-side","as":"sheet-side-vr"}'` で複製し、`vr-mark.js` を置きます。
- `vr-mark.js`（このリポジトリの `herdr-app/vr-mark.js`）:
  - `parseMark(text, now)`: 印の JSON を確かめて `{terminal, label, kind, expires_at}` か `null` を返す。
  - `vrBadge(t, vr, compact)`: バッジの要素を返す。
  - `class VoiceRelayMark`: `constructor(cx, persist)`、`ensureWatching(cx)`（見張りのループ。`persist` が false なら何もしない）、`reload(cx)`、`active()`、`activeFor(address)`、`addSynthetic(list, vr)`。
  - 使う `herdr` の関数: `home`、`readTextFile`、`watchFolder`、`window`、`panes`、`spaces`。`cx.spawn`、`cx.sleep`、`cx.timer.after`、`cx.notify`。
- `sheet-side-vr/agents.js` のつなぎ:
  1. `import { VoiceRelayMark, vrBadge } from "./vr-mark.js";`
  2. `AgentList` のコンストラクタで `this.vrMark = new VoiceRelayMark(cx, persist);`
  3. `rows()` で一覧（`list`）を作った直後に `const vr = this.vrMark.active(); this.vrMark.addSynthetic(list, vr);`
  4. `_vrSynthetic` の行を除いてから `setAgentOrder` を呼ぶ。
  5. rail のセル: 右端を `a.address === vr?.terminal ? vrBadge(t, vr, true) : mark(...)` にし、ツールチップに `vr.label` を加える。
  6. グループの開閉: `const open = members.some(({ agent }) => agent.address === vr?.terminal) || (元の条件);`
  7. `row()`: `const vr = this.vrMark.activeFor(a.address);` を求め、`vr` があるあいだは経過時間を出さず、右端を `vrBadge(t, vr, false)` にする。
- `sheet-side-vr/main.js` のつなぎ:
  1. 「Agents show up here …」の空の案内は、`this.agents.vrMark.active()` があるときは出さない。
  2. `render(cx)` の先頭で `this.agents?.vrMark.ensureWatching(cx);`（ウィンドウが隠れて見張りを止めたあと、再開する）。
- 外部のプログラムは実行しません。ネットワークには接続しません。読むファイルは `~/.cache/voice-relay/mark/herdr-app.json` だけです。

## Watch out

- 付属の `mods/sheet-side/` と `layouts/main.json` は起動のたびに置き換えられます。直接編集せず、必ず複製を編集します。
- 複製は Herdr.app の更新に追従しません。更新後は `./herdr-app/setup-herdr-app.sh --reinstall` で作り直します。
- `herdr-app check` の間は `checking()` が true になります。この間は見張り・タイマー・ファイルの読み込みを始めません（`persist` が false）。
- `~/.cache/voice-relay/` の直下には録音中の wav が書き込まれ続けます。見張るのは `mark/` のフォルダだけにします。
- `watchFolder` は、フォルダが無いと失敗します。ウィンドウが表示されているあいだは 5 秒ごとに見張り直し、隠れているあいだは止めて、次の描画で再開します。
- 印の `terminal` は、この Mac のターミナルの番号（`t3` など）です。別のマシンのターミナルには対応していません。
- 複製した mod は、付属の mod と `localStorage` を共有しないことがあります。その場合、`Idle` の開閉や経過時間の記録は最初の状態から始まります。

## Done when

- `herdr-app check ~/.config/herdr-app/mods/sheet-side-vr` が「check passed」を表示し、終了コードが 0 になる。
- `herdr-app status` の `errors` が空で、`layout` が `"main-vr"` になる。
- 次の印を書くと、`t3` の行に `🎙 ▃▇▂▅▁` のバッジが表示され、約 3 秒後に消える。

  ```sh
  mkdir -p ~/.cache/voice-relay/mark
  python3 -c 'import json,time; t=int(time.time()*1000); print(json.dumps({"version":1,"terminal":"t3","label":"🎙 ▃▇▂▅▁","kind":"recording","updated_at":t,"expires_at":t+3000}, ensure_ascii=False))' > ~/.cache/voice-relay/mark/herdr-app.json
  ```

- 印のファイルに JSON として読めない文字を書いても、何も表示されず、`herdr-app status` にエラーが出ない。
- voice-relay で録音すると、挿入先の行が「準備中 → 音量 → 文字起こし中 → 挿入しました」と変わり、挿入の 5 秒後にバッジが消える。Antigravity CLI（`agy`）のターミナルでも同じように表示される。
