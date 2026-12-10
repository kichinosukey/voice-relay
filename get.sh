#!/bin/sh
# voice-relay を1行で入れる・更新する。最新のリリースのタグを取ってきて install.sh を実行する。
#
#   curl -fsSL https://raw.githubusercontent.com/kichinosukey/voice-relay/main/get.sh | sh
#
# 初回はクローンし、2回目からは同じ行で最新のタグに更新する。
# 入れる場所は VOICE_RELAY_DIR（既定 ~/.local/share/voice-relay）、取ってくる先は VOICE_RELAY_REPO で変えられる。
set -eu
REPO="${VOICE_RELAY_REPO:-https://github.com/kichinosukey/voice-relay.git}"
DIR="${VOICE_RELAY_DIR:-$HOME/.local/share/voice-relay}"

fail() { echo "voice-relay: $*" >&2; exit 1; }

major=$(sw_vers -productVersion 2>/dev/null | cut -d. -f1)
[ "${major:-0}" -ge 26 ] 2>/dev/null || fail "macOS 26 以降が必要です（いまは ${major:-不明}）"
xcode-select -p >/dev/null 2>&1 || fail "Xcode Command Line Tools が見つかりません。xcode-select --install で入れてから、もう一度実行してください"
command -v git >/dev/null 2>&1 || fail "git が見つかりません。xcode-select --install で Command Line Tools を入れてから、もう一度実行してください"
command -v swiftc >/dev/null 2>&1 || fail "swiftc が見つかりません。xcode-select --install で Command Line Tools を入れてから、もう一度実行してください"

if [ -d "$DIR/.git" ]; then
    echo "更新します: $DIR"
    git -C "$DIR" fetch --quiet --tags --force origin || fail "取ってこられませんでした（ネットワークを確かめてください）"
else
    [ -e "$DIR" ] && fail "$DIR が既にあり、git のクローンではありません。別の場所を VOICE_RELAY_DIR で指定してください"
    echo "入れます: $DIR"
    mkdir -p "$(dirname "$DIR")"
    git clone --quiet "$REPO" "$DIR" || fail "クローンできませんでした: $REPO"
fi

TAG=$(git -C "$DIR" -c versionsort.suffix=- tag --list 'v*' --sort=-v:refname | head -n 1)
[ -n "$TAG" ] || fail "リリースのタグ（v で始まるもの）が見つかりません"
git -C "$DIR" -c advice.detachedHead=false checkout --quiet "$TAG" \
    || fail "$TAG に切り替えられませんでした（$DIR で手を加えたファイルがあれば、片付けてから実行してください）"
echo "$TAG を組み立てます"
exec "$DIR/install.sh" "$@"
