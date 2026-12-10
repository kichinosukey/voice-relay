# TODOS

## Claude Code・Antigravity CLI 以外のエージェントにも届ける

- **What:** Claude Code と Antigravity CLI（`agy`）に加えて、Codex、Gemini CLI などにも届ける。また、herdr が Antigravity CLI の状態を判別できるようになったら、herdr の経路でも Antigravity CLI の確認の画面への挿入を避ける（Herdr.app の経路は対応済み）。
- **Why:** 話した内容を、使っているエージェントの種類によらず挿入できる。Antigravity CLI は今のところ、herdr の経路だけ確認の画面を検出できず（herdr 0.9.5 は `unknown` や前に動いていた `claude` の状態を返す）、確認の画面に挿入した文字は失われる。
- **Cons:** 届ける相手ごとに、括弧付き貼り付けで送信されないことを手で確かめる必要がある。
- **Context:** 届ける相手は、複数行の文字が入力欄に入り、送信されないことを確かめた種類に限る。追加するときは `voice-relay.py` の `AGENTS` に、ps のプロセス名と、herdr の状態で確認の画面を検出するか（`herdr_status_check`）を書く。エージェントが前面にいるかは、今までどおり前面のプロセスで確かめる（Ctrl+Z で止めたものを弾くため）。
- **Depends on / blocked by:** herdr の経路での Antigravity CLI の確認の画面の検出は、herdr 側が Antigravity CLI を認識するのを待つ。
