# voice-relay

ショートカットキーで録音し、文字起こしした内容を Claude Code または Antigravity CLI（`agy`）の入力欄に挿入する macOS 用ツールです。

## 特徴

- ショートカットキーを押すと録音が始まり、もう一度押すと文字起こしされて Claude Code または Antigravity CLI の入力欄に挿入されます
- 挿入先は、録音を開始した時点のセッション（Terminal.app のタブ、tmux・herdr のペイン、または Herdr.app のペイン）です。録音中にほかのアプリに切り替えたり、席を離れたりしても、録音を開始したセッションに挿入されます
- 文字起こしは macOS の音声認識を使い、Mac 上で処理します（日本語のみ対応）
- 入力欄への挿入のみを行い、自動では送信しません。送信前に内容を確認・追記できます

### Claude Code の音声入力（`/voice`）との違い

Claude Code には音声入力（`/voice`）が組み込まれています。違いは次のとおりです（`/voice` の仕様は [Claude Code のドキュメント](https://code.claude.com/docs/en/voice-dictation) によります）。

| | voice-relay | `/voice` |
|---|---|---|
| 録音中のアプリの切り替え | できます。録音を開始したセッションに挿入されます | ターミナルの入力欄にフォーカスがある必要があります |
| 録音時間の上限 | 既定で10分（最大60分） | tap モードは10分（60秒間言葉が認識されないと止まります） |
| 音声の処理 | Mac 上で処理します | Anthropic のサーバーで処理します |
| 必要なアカウント | なし | Claude.ai のアカウント（API キーや Amazon Bedrock などでは使えません） |
| 対応言語 | 日本語のみ | 日本語を含む20言語 |

## 動作環境

| 要件 | 確認方法 |
|---|---|
| macOS 26 以降 | `sw_vers -productVersion` |
| Xcode または Command Line Tools | `swiftc --version`（未インストールの場合は `xcode-select --install`） |
| Python 3.9 以降 | `python3 --version`（Command Line Tools に含まれています） |
| Terminal.app または [Herdr.app](https://herdr.dev) で実行している Claude Code または Antigravity CLI（`agy`） | |

Terminal.app の中で tmux または [herdr](https://herdr.dev) を使っている場合は、選択中のペインの Claude Code または Antigravity CLI に挿入されます。

Herdr.app（デスクトップアプリ版）を使っている場合は、選択中のペインの Claude Code または Antigravity CLI に挿入されます。Herdr.app のコマンド（`herdr-app`、`herdr-core`）が `~/.local/bin` などにインストールされている必要があります。

Terminal.app 以外のターミナルアプリでは、文字起こしの結果は入力欄ではなくクリップボードにコピーされます（Cmd+V で貼り付けられます）。

## インストール

```sh
curl -fsSL https://raw.githubusercontent.com/kichinosukey/voice-relay/main/get.sh | sh
```

最新のリリースを `~/.local/share/voice-relay` にクローンし、アプリをビルドして、ログイン時に自動起動するよう登録したうえで起動します。管理者権限は不要です。最後に「入れました。」と表示されれば完了です。実行前に内容を確認したい場合は、[get.sh](get.sh) を参照してください。

- アプリはメニューバーと Dock のどちらにも表示されません。起動しているかどうかは `pgrep -fl voice-relay-key` で確認できます
- インストール先のディレクトリは、環境変数 `VOICE_RELAY_DIR` で変更できます
- アプリは、初回のインストール時にこの Mac で作成する自己署名の証明書（`voice-relay Local Code Signing`）で署名します。証明書は専用のキーチェーン `~/Library/Keychains/voice-relay.keychain-db` に保存されます。署名に別の ID を使う場合は、環境変数 `VOICE_RELAY_SIGN_IDENTITY` に指定します（`-` を指定すると ad-hoc 署名になります）

手動でインストールする場合は、リポジトリをクローンして `./install.sh` を実行します。

```sh
git clone https://github.com/kichinosukey/voice-relay.git
cd voice-relay
./install.sh
```

この場合は、クローンしたディレクトリがインストール先のディレクトリになります。ディレクトリを移動した場合は、移動先で `./install.sh` を実行し直してください。

### 権限の許可

初回の使用時に、次の権限を求められます。すべて許可してください。

| 権限 | 対象 | システム設定での場所 |
|---|---|---|
| マイク | `vr-audio` | プライバシーとセキュリティ > マイク |
| オートメーション（Terminal、System Events） | `VoiceRelay` | プライバシーとセキュリティ > オートメーション |
| アクセシビリティ | `VoiceRelay` | プライバシーとセキュリティ > アクセシビリティ |

`vr-audio` は録音と文字起こしを、`VoiceRelay` はショートカットキーの検出と入力欄への挿入を担当します。

`vr-audio` はログイン時に常駐し、有線・内蔵のマイクを開いたままにします。そのため、メニューバーのマイク使用中のインジケータ（オレンジの点）が常に表示されます。音声は録音の開始から終了までの間だけファイルに書き込まれ、それ以外の間はどこにも保存・送信されません。詳しくは「[開始の音が鳴るまでの時間](#開始の音が鳴るまでの時間)」を参照してください。

アクセシビリティが許可されていないと、文字起こしの結果はクリップボードにコピーされ、通知が表示されます。その場合は、システム設定で `VoiceRelay` をオンにしてください。誤って拒否した権限も、同じ場所から変更できます。

### 動作確認

1. Terminal.app で `claude`（または `agy`）を起動します
2. そのウィンドウを前面にしたまま `control+option+v` を押し、Tink の音が鳴ったら「テストです」と話します
3. もう一度 `control+option+v` を押します。入力欄に次のように挿入されれば成功です

```
音声転写（2秒）
テストです
```

1行目は毎回付加される見出しで、括弧内は録音時間です。

初回は音声認識の言語データをダウンロードするため、挿入されるまでに時間がかかります（インターネット接続が必要です）。Tink が鳴らない場合は、マイクの許可を求めるダイアログが表示されていないか確認し、許可してからもう一度試してください。

## 使い方

1. Claude Code または Antigravity CLI を実行している Terminal.app（または Herdr.app）のウィンドウを前面にして、`control+option+v` を押します
2. Tink の音が鳴ったら話します
3. もう一度 `control+option+v` を押すと、入力欄のカーソル位置に挿入されます。内容を確認して Enter で送信します

2回目にキーを押すときは、どのアプリが前面にあってもかまいません。挿入のされ方は、録音を開始したセッションの種類によって異なります。

| セッション | 挿入のされ方 |
|---|---|
| Terminal.app のタブ | 録音を開始したタブを選択し、Terminal.app を前面にしてから貼り付けます。貼り付けにクリップボードを使うため、クリップボードの内容は文字起こしの結果に置き換わります |
| tmux・herdr のペイン | 前面のアプリを変えずに、ペインに直接挿入します |
| Herdr.app のペイン | 前面のアプリを変えずに、録音を開始したペインに貼り付けます。Herdr.app の中では、録音を開始したペインが選択されます。貼り付けにクリップボードを使うため、クリップボードの内容は文字起こしの結果に置き換わります |

録音時間の上限は既定で10分です（設定の `max_seconds` で変更できます）。上限に達すると録音は止まり、それまでの内容が文字起こしされて、録音を開始したセッションに挿入されます。

### 開始の音が鳴るまでの時間

キーを押してから Tink が鳴るまでの時間は、マイクの種類によって異なります。

| マイク | 時間の目安 | 理由 |
|---|---|---|
| 有線・内蔵のマイク（USB、Thunderbolt など） | 約0.05秒 | 常駐している `vr-audio` がマイクを開いたままにしているため |
| Bluetooth のマイク（録音の後3分以内） | 約0.05秒 | 録音の後も、マイクを3分間開いたままにしているため |
| Bluetooth のマイク（それ以外） | 0.6〜1.2秒 | キーを押してからマイクを開くため。常に開いたままにすると、ヘッドホンが通話用の方式に切り替わったままになり、音楽の音質が下がります |

Bluetooth のマイクを録音の後も開いている3分間は、ヘッドホンが通話用の方式のままになり、音楽などの音質が下がります。この時間は設定の `mic_linger_seconds` で変更できます（`0` にすると、録音が終わるとすぐマイクを閉じます）。

マイク使用中のインジケータを常に表示させたくない場合は、設定の `keep_mic_open` を `false` にします。有線・内蔵のマイクでも、キーを押してからマイクを開くようになります（約0.15秒）。

常駐している `vr-audio` が止まっている場合も録音はできます。その場合は、キーを押すたびに `vr-audio` を起動してマイクを開くため、開始の音が鳴るまでに 0.5〜1.7秒かかります。

herdr のペインに挿入する場合は、herdr のサイドバーのエージェント一覧で、挿入先のペインの表示が次のように変わります。挿入が終わって5秒たつと、元の表示に戻ります。

| 表示 | 状態 |
|---|---|
| ⏳ 準備中 | ショートカットキーを押してから、録音が始まる（Tink が鳴る）まで |
| 🎙 ▃▇▂▅▁ | 録音中。直近1秒を5つに分けた、それぞれの音量です。話していると毎秒形が変わり、黙っていると ▁ が並びます |
| 🔇 音が届いていない | 録音中に、マイクにほとんど声が届かない状態が4秒続いている（マイクのミュートやゲインを確認してください） |
| 📝 文字起こし中 | 録音を止めてから、挿入されるまで |
| ✅ 挿入しました | 挿入が終わってから5秒間 |

#### Herdr.app のサイドバーに表示する

Herdr.app でも、サイドバーのエージェント一覧に同じ表示を出せます。挿入先のペインの行の右端に、状態がバッジで表示されます。Herdr.app を開いた状態で、インストール先のディレクトリで次を実行します。

```sh
./herdr-app/setup-herdr-app.sh
```

Herdr.app 付属のサイドバーの mod（`sheet-side`）とレイアウト（`main`）を複製し、`sheet-side-vr` と `main-vr` を作成して、レイアウトを `main-vr` に切り替えます。付属のファイルは変更しません。

- Herdr.app をアップデートした後は、`./herdr-app/setup-herdr-app.sh --reinstall` を実行して複製を作り直してください。前の複製は `.bak-<日時>` を付けて退避されます
- Herdr.app の変更が大きく、スクリプトが失敗した場合は、`herdr-app/RECIPE.md` を AI エージェントに渡して組み込んでください
- 元のレイアウトに戻すには、`herdr-app do layout.switch '{"name":"main"}'` を実行します。挿入はどちらのレイアウトでも同じように動作します

### 通知

録音の開始、挿入の完了、クリップボードへのコピーとその理由、エラーは、macOS の通知に表示されます。通知は画面右上にバナーで表示され、あとから通知センターで確認できます。通知のタイトルは「音声転写」です。

### 通知音

動作状態は通知音で確認できます。次のコマンドで各音を試聴できます。

```sh
afplay /System/Library/Sounds/Tink.aiff    # 録音開始
afplay /System/Library/Sounds/Pop.aiff     # 録音終了（文字起こし中）
afplay /System/Library/Sounds/Glass.aiff   # 挿入完了
afplay /System/Library/Sounds/Basso.aiff   # 要確認（クリップボードへのコピー、エラーなど）。通知を確認してください
```

録音中に Basso が鳴った場合は、録音開始から4秒間、マイクにほとんど声が届いていません（平均 −40 dBFS 未満）。録音は止まらないので、マイクのミュートやゲインを確認してから話し直してください。

## 設定

`~/.config/voice-relay/config.json` で設定を変更できます。ファイルがなければ既定値で動作します。

```json
{
  "hotkey": "command+shift+r",
  "mic": "MacBook Air のマイク",
  "max_seconds": 1200,
  "sounds": {"pasted": "Hero"}
}
```

| 項目 | 既定値 | 説明 |
|---|---|---|
| `hotkey` | `control+option+v` | 録音の開始・終了のショートカットキー。修飾キー（`control`、`option`、`command`、`shift`）とキー（`a`〜`z`、`0`〜`9`、`space`）を `+` でつなぎます。修飾キーが `shift` のみの組み合わせは使えません |
| `mic` | なし（システムの入力装置） | 使用するマイクの名前。インストール先のディレクトリで `build/vr-audio devices` を実行すると一覧が表示されます。指定したマイクが接続されていない場合は、システムの入力装置で録音し、通知します |
| `max_seconds` | `600` | 録音時間の上限（秒）。10〜3600 の範囲で指定します |
| `sounds` | `{"start": "Tink", "stop": "Pop", "pasted": "Glass", "attention": "Basso", "quiet": "Basso"}` | 通知音。`/System/Library/Sounds` にある音の名前を指定します。指定しなかった項目は既定値のままです |
| `keep_mic_open` | `true` | 有線・内蔵のマイクを開いたままにして、開始の音をすぐに鳴らします。Bluetooth のマイクは、この設定にかかわらず常には開いたままにしません |
| `mic_linger_seconds` | `180` | 録音の後に Bluetooth などのマイクを開いたままにする秒数。0〜3600 の範囲で指定します |

`mic`、`max_seconds`、`sounds`、`mic_linger_seconds` の変更は、次の録音から反映されます。`keep_mic_open` の変更は、2秒以内に反映されます。`hotkey` を変更した場合は、インストール先のディレクトリでアプリを再起動してください。

```sh
pkill -f voice-relay-key
open -g build/VoiceRelay.app
```

## アップデート

インストールと同じコマンドを実行します。最新のリリースに切り替えてから、ビルドし直します。

```sh
curl -fsSL https://raw.githubusercontent.com/kichinosukey/voice-relay/main/get.sh | sh
```

ビルドに失敗した場合は、それまでのバージョンがそのまま残ります。アップデート後も同じ証明書で署名するため、権限の許可は維持されます。

ad-hoc 署名だった旧バージョン（`codesign -dv build/vr-audio` に `Signature=adhoc` と表示されるもの）からアップデートした場合は、最初の 1 回だけ権限の許可をもう一度求められます。すべて許可してください。システム設定でオンになっているのに動作しない場合は、次のように許可し直してください。

- `VoiceRelay`: `tccutil reset All local.voice-relay.key` を実行してから、もう一度許可します
- `vr-audio`: システム設定 > プライバシーとセキュリティ > マイクで、`vr-audio` をオフにしてからオンにします。`vr-audio` はアプリバンドルではないため、`tccutil` では許可をリセットできません

旧バージョンで許可した `vr-audio` は、マイクの一覧に別の行として残ります。古い行は旧バージョンのバイナリにだけ有効なため、そのままにしておいても問題ありません。

手動でインストールした場合は、インストール先のディレクトリで `git pull` してから `./install.sh` を実行します。

## アンインストール

インストール先のディレクトリで次を実行します。自動起動の登録を解除し、アプリと常駐している `vr-audio` を終了します。

```sh
./install.sh --uninstall
```

設定、ログ、キャッシュ、署名用の証明書、権限の許可は残ります。不要であれば次のコマンドで削除してください。

```sh
rm -rf ~/.config/voice-relay ~/.local/state/voice-relay ~/.cache/voice-relay
rm -f ~/Library/Logs/voice-relay-key.log ~/Library/Logs/vr-audio.log
security delete-keychain ~/Library/Keychains/voice-relay.keychain-db
tccutil reset All local.voice-relay.key
```

| パス | 内容 |
|---|---|
| `~/.config/voice-relay` | 設定ファイル |
| `~/.local/state/voice-relay` | ログ |
| `~/.cache/voice-relay` | 録音データと一時ファイル（`vr-audio.err` など）。文字起こしに失敗した録音、5秒以上で空または5字以下だった録音、10秒以上で1秒あたり3字未満だった録音が残ります。24時間を過ぎた録音は、次の録音開始時に削除されます。`mark/herdr-app.json` は Herdr.app のサイドバーに表示する録音の状態です |
| `~/Library/Logs/voice-relay-key.log` | アプリのログ |
| `~/Library/Logs/vr-audio.log` | 常駐している `vr-audio` のログ |
| `~/Library/Keychains/voice-relay.keychain-db` | 署名に使う証明書と秘密鍵を保存した、専用のキーチェーン |

`tccutil` の行は、`VoiceRelay` に許可した権限を取り消します。`vr-audio` に許可したマイクと音声認識は、システム設定 > プライバシーとセキュリティ > マイク（音声認識）でオフにしてください。`vr-audio` はアプリバンドルではないため、`tccutil` では取り消せません。最後に、インストール先のディレクトリを削除してください。

## トラブルシューティング

### 入力欄ではなくクリップボードにコピーされた

理由は通知に表示されます。主な原因は次のとおりです。

- 録音開始時に、Terminal.app または Herdr.app が前面になかった
- 前面のウィンドウで Claude Code または Antigravity CLI が実行されていなかった（herdr・Herdr.app を使っている場合は、選択中のペインで実行されていなかった）
- アクセシビリティが許可されていない
- herdr・Herdr.app のペインの Claude Code が、確認や質問の画面を表示していた

いずれの場合も、Cmd+V で貼り付けられます。

### 「挿入しました」と通知されたのに、入力欄に文字がない

Claude Code が確認や質問の画面（コマンドの実行の確認、選択肢の質問など）を表示している間は、挿入した文字は入力されず、失われます。選択肢が選ばれることはありません。

- herdr・Herdr.app のペインでは、この状態を検出し、挿入する代わりにクリップボードへコピーします。ただし、herdr のペインの Antigravity CLI はこの検出の対象外です（herdr が Antigravity CLI の状態を判別できないため）。Herdr.app のペインでは、Antigravity CLI も検出の対象です
- Herdr.app のペインでは、文字起こしの結果がクリップボードに残っているため、画面を閉じてから Cmd+V で貼り付けられます
- Terminal.app のタブでは、文字起こしの結果がクリップボードに残っているため、画面を閉じてから Cmd+V で貼り付けられます
- tmux のペインでは、文字起こしの結果は残りません

### ショートカットキーを押しても反応しない

- `pgrep -fl voice-relay-key` でアプリが起動しているか確認してください。何も表示されなければ、インストール先のディレクトリで `open -g build/VoiceRelay.app` を実行します
- ほかのアプリが同じショートカットキーを使っている可能性があります。設定の `hotkey` を変更してください
- アプリのログは `~/Library/Logs/voice-relay-key.log` にあります

### 通知が表示されない

システム設定の「通知」で、通知がオフになっていないか確認してください。通知音は通知の設定とは関係なく鳴ります。

### 「マイクから音が来ませんでした」と通知される

録音開始から3秒以内にマイクから音声が入力されない場合は、新しいプロセスで録り直し、それでも音が来ないとき（合計約6秒）に録音を中止して通知します。マイクの権限と、設定の `mic` の名前を確認してください。

### `install.sh` が失敗する

- `swiftc: command not found` と表示される場合: `xcode-select --install` で Command Line Tools をインストールし、実行し直してください
- macOS 26 より前のバージョンには対応していません

### ログ

`~/.local/state/voice-relay/voice-relay.jsonl` に、操作ごとのログが1行ずつ記録されます。話した内容は記録されません。

### 不具合を報告する

[Issue](https://github.com/kichinosukey/voice-relay/issues/new?template=bug.md) から報告してください。テンプレートに沿って、macOS のバージョン、録音を開始したセッションの種類、ログの最後の20行を添えてください。ログにはペインの ID やターミナルの tty が含まれるため、貼り付ける前に内容を確認してください。

## ライセンス

MIT
