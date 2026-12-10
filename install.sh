#!/bin/sh
# voice-relay を入れる: 録音と文字起こしの命令（vr-audio）と、キーを受けるアプリ（VoiceRelay.app）を
# 手元で組み立てて署名し、ログイン時にアプリと常駐の録音（vr-audio serve）を起こす LaunchAgent を入れて、いま起こす。
#
#   ./install.sh             組み立てて、ログイン時に起こすよう登録し、いま起こす
#   ./install.sh --no-login  組み立てるだけ（LaunchAgent は入れない）
#   ./install.sh --uninstall LaunchAgent を外し、アプリを止める（組み立てたものは消さない）
#
# 要るもの: macOS 26 以上、Swift の組み立て道具（Xcode か xcode-select --install）
set -eu
cd "$(dirname "$0")"
ROOT=$(pwd)
APP="$ROOT/build/VoiceRelay.app"
LABEL=local.voice-relay.key
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
AUDIO_LABEL=local.voice-relay.audio
AUDIO_PLIST="$HOME/Library/LaunchAgents/$AUDIO_LABEL.plist"

stop_app() {
    launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
    launchctl bootout "gui/$(id -u)/$AUDIO_LABEL" 2>/dev/null || true
    pkill -f "VoiceRelay.app/Contents/MacOS/voice-relay-key" 2>/dev/null || true
    pkill -f "$ROOT/build/vr-audio serve" 2>/dev/null || true
}

case "${1:-}" in
    ""|--no-login|--uninstall)
        if [ "$#" -gt 1 ]; then
            echo "使い方: $0 [--no-login | --uninstall]" >&2
            exit 64
        fi
        ;;
    *)
        echo "使い方: $0 [--no-login | --uninstall]" >&2
        exit 64
        ;;
esac

if [ "${1:-}" = "--uninstall" ]; then
    stop_app
    rm -f "$PLIST" "$AUDIO_PLIST"
    echo "LaunchAgent を外し、アプリと常駐の録音を止めました"
    exit 0
fi

# 署名。ad-hoc 署名（codesign -s -）は組み立てるたびに別のアプリとみなされ、権限の許可が外れる。
# そこで、この Mac で初回だけ作る自己署名証明書で署名し、組み立て直しても許可が残るようにする。
# 証明書は専用のキーチェーン（空パスワード）に置くので、管理者権限もダイアログも要らない。
#   VOICE_RELAY_SIGN_IDENTITY を指定すると、その署名 ID を使う（"-" なら ad-hoc）
#   CI では ad-hoc（証明書は作らない）
SIGN_CN="voice-relay Local Code Signing"
SIGN_KC="$HOME/Library/Keychains/voice-relay.keychain-db"

local_cert_hash() {
    [ -f "$SIGN_KC" ] || return 1
    security find-certificate -c "$SIGN_CN" -Z "$SIGN_KC" 2>/dev/null | awk '/^SHA-1 hash:/ { print $3; exit }'
}

# 証明書を作って専用のキーチェーンに入れる。秘密鍵は一時ディレクトリにだけ置き、入れたら消す
make_local_cert() {
    tmp=$(mktemp -d) || return 1
    chmod 700 "$tmp"
    pass=$(/usr/bin/openssl rand -hex 16) &&
    /usr/bin/openssl req -x509 -newkey rsa:2048 -nodes -days 3650 \
        -subj "/CN=$SIGN_CN" \
        -addext "basicConstraints=critical,CA:FALSE" \
        -addext "keyUsage=critical,digitalSignature" \
        -addext "extendedKeyUsage=codeSigning" \
        -keyout "$tmp/key.pem" -out "$tmp/cert.pem" 2>/dev/null &&
    /usr/bin/openssl pkcs12 -export -in "$tmp/cert.pem" -inkey "$tmp/key.pem" \
        -out "$tmp/cert.p12" -passout "pass:$pass" &&
    { [ ! -e "$SIGN_KC" ] || security delete-keychain "$SIGN_KC"; } &&
    security create-keychain -p "" "$SIGN_KC" &&
    security set-keychain-settings "$SIGN_KC" &&
    security unlock-keychain -p "" "$SIGN_KC" &&
    security import "$tmp/cert.p12" -k "$SIGN_KC" -P "$pass" -T /usr/bin/codesign >/dev/null &&
    security set-key-partition-list -S apple-tool:,apple: -s -k "" "$SIGN_KC" >/dev/null
    st=$?
    rm -rf "$tmp"
    return $st
}

SIGN_KEYCHAIN=""
if [ -n "${VOICE_RELAY_SIGN_IDENTITY:-}" ]; then
    IDENTITY=$VOICE_RELAY_SIGN_IDENTITY
    SIGN_LABEL=$IDENTITY
elif [ -n "${CI:-}" ]; then
    IDENTITY=-
    SIGN_LABEL=ad-hoc
else
    IDENTITY=$(local_cert_hash || true)
    if [ -z "$IDENTITY" ]; then
        if make_local_cert; then
            echo "署名用のローカル証明書を作りました: ${SIGN_CN}（${SIGN_KC}）"
            IDENTITY=$(local_cert_hash || true)
        fi
    fi
    if [ -n "$IDENTITY" ]; then
        SIGN_KEYCHAIN=$SIGN_KC
        SIGN_LABEL=$SIGN_CN
    else
        echo "警告: 署名用のローカル証明書を作れませんでした。ad-hoc 署名で続けます（アップデートのたびに権限の再許可が必要になります）" >&2
        IDENTITY=-
        SIGN_LABEL=ad-hoc
    fi
fi
[ "$IDENTITY" = "-" ] && SIGN_LABEL=ad-hoc
echo "署名: $SIGN_LABEL"

# 署名に失敗したら止める（無言で ad-hoc に落とすと、許可済みの権限が外れるため）
sign() {
    if [ -n "$SIGN_KEYCHAIN" ]; then
        # キーチェーンがロックされたままだと、codesign が解除のダイアログを待って止まる
        security unlock-keychain -p "" "$SIGN_KEYCHAIN"
        codesign -s "$IDENTITY" --keychain "$SIGN_KEYCHAIN" -f "$@"
    else
        codesign -s "$IDENTITY" -f "$@"
    fi
}

# 新しい版は build/.new に組み立てて署名まで通し、通ってから今の版と入れ替える。
# 組み立てに失敗しても、今の版（build/vr-audio と build/VoiceRelay.app）はそのまま動き続ける
NEW="$ROOT/build/.new"
rm -rf "$NEW"
mkdir -p "$NEW/VoiceRelay.app/Contents/MacOS"
trap 'st=$?; rm -rf "$NEW"; [ $st -eq 0 ] || echo "組み立てに失敗しました。今の版はそのまま残しています" >&2' EXIT

echo "vr-audio を組み立てる"
swiftc -O -parse-as-library swift/vr-audio.swift -o "$NEW/vr-audio" \
    -Xlinker -sectcreate -Xlinker __TEXT -Xlinker __info_plist -Xlinker swift/Info.plist
sign -i local.voice-relay.vr-audio "$NEW/vr-audio"

echo "VoiceRelay.app を組み立てる"
cp swift/App-Info.plist "$NEW/VoiceRelay.app/Contents/Info.plist"
swiftc -O swift/voice-relay-key.swift -o "$NEW/VoiceRelay.app/Contents/MacOS/voice-relay-key"
sign "$NEW/VoiceRelay.app"

# 入れ替え（ここから先は組み立て済みのものを動かすだけ）
if [ "${1:-}" = "--no-login" ]; then
    rm -rf "$APP"
    mv "$NEW/VoiceRelay.app" "$APP"
    mv -f "$NEW/vr-audio" "$ROOT/build/vr-audio"
    trap 'rm -rf "$NEW"' EXIT
    echo "組み立てました: $APP"
    exit 0
fi

stop_app
rm -rf "$APP"
mv "$NEW/VoiceRelay.app" "$APP"
mv -f "$NEW/vr-audio" "$ROOT/build/vr-audio"
trap 'rm -rf "$NEW"' EXIT

mkdir -p "$HOME/Library/LaunchAgents" "$HOME/Library/Logs"
cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
	<key>Label</key><string>$LABEL</string>
	<key>ProgramArguments</key>
	<array><string>/usr/bin/open</string><string>-g</string><string>$APP</string></array>
	<key>RunAtLoad</key><true/>
</dict>
</plist>
EOF
launchctl bootstrap "gui/$(id -u)" "$PLIST"

# 常駐の録音。オーディオの仕組みにつないだままにし、有線・内蔵のマイクは開いたままにして、開始の音をすぐ鳴らす。
# 落ちたら launchd が起こし直す。止まっていても録音はできる（押すたびに vr-audio が自分でマイクを開く。遅いだけ）
cat > "$AUDIO_PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
	<key>Label</key><string>$AUDIO_LABEL</string>
	<key>ProgramArguments</key>
	<array><string>$ROOT/build/vr-audio</string><string>serve</string></array>
	<key>RunAtLoad</key><true/>
	<key>KeepAlive</key>
	<dict><key>SuccessfulExit</key><false/></dict>
	<key>StandardErrorPath</key><string>$HOME/Library/Logs/vr-audio.log</string>
</dict>
</plist>
EOF
launchctl bootstrap "gui/$(id -u)" "$AUDIO_PLIST"
echo "入れました。キーは設定の hotkey（無ければ control+option+v）。記録: ~/Library/Logs/voice-relay-key.log・~/Library/Logs/vr-audio.log"
echo "初回は、マイク（vr-audio）・自動操作とアクセシビリティ（VoiceRelay）の許可を求められます"
