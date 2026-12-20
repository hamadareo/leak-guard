# leak-guard（リーク見張り番）

AI エージェント（Claude Code、Codex、スクリプトなど）が、**テスト・評価用のデータを、最後の1回の処理より前に**
開く・一覧する・数える・画像で見る、ことを防ぐ道具です。研究や競技で「テストデータを見て設定を選んだのでは」と
疑われないために作りました。

## 2つの層
1. **見張り番（Mac / Linux、Claude Code のフック）**: 操作の実行前に規則で判定し、迷うものだけローカルの LLM に聞き、
   確信できなければ人に確認します。判定と理由は記録に残ります（ファイルの中身は記録しません）。
2. **金庫（Linux サーバー、任意）**: テストデータを、AI が読めない場所に `mv` で移し、
   「手順を固定（sha256）して GitHub に push 済み・まだ1回も実行していない」ときだけ、本番の1回を実行します。
   AI の作業は、権限の低い専用ユーザーで行います。

## 必要なもの
- Python 3.9 以上（標準ライブラリのみ）、git
- 見張り番: Claude Code（フックを使います）。ローカル LLM（OpenAI 互換の llama-server など）は任意です。
- 金庫: Linux サーバー（root 権限あり）。`docs/vault-setup.md` に、予行つきの手順があります。

## 使い始める（最短）
```
git clone <このリポジトリ> ~/leak-guard
cd ~/leak-guard
python3 tests/test_rules.py                      # ダミーだけで動作確認
python3 bin/leakguard connect --protect <テストデータの場所>   # 作業フォルダを登録
python3 bin/install-hooks ~/.claude/settings.json            # 予行（--apply で実際に追加。バックアップを作ります）
python3 bin/leakguard daemon                      # 常駐（launchd の例: docs/）
python3 bin/leakguard doctor                      # 診断
```
画面は `http://127.0.0.1:8765/`（閲覧のみ）です。

## 注意（できないこと）
- 見張り番は、**同じ権限で動く悪意のあるエージェントを完全には防げません**（規則の抜け穴は残ります）。
  確実に守るには、金庫と専用ユーザーで、読めない状態にしてください。
- 個人の環境の例（ホスト名、IP、ユーザー名）は、設定ファイル `~/.leakguard/config.json` に置き、リポジトリには入れません。
- データには、同じディスク内の `mv` と権限の変更しか行いません。root が必要な操作は、必ず予行（何も変えない）から始まります。

ライセンス: MIT（`LICENSE`）。

---

## 概要（開発時の記録）

AI エージェント（Claude Code など）が、テストデータを最後の1回の処理より前に開く・一覧する・数える・見ることを、
その場で止める見張り番。Python 3 標準ライブラリのみ。Mac / Ubuntu で動く。

## 構成
- `leakguard hook` … Claude Code の PreToolUse / PostToolUse フック。通してよい操作では **何も出力しない**
  （`allow` を返すと通常の許可確認を飛ばしてしまうため）。止める＝`deny`、確認＝`ask`。
- `leakguard daemon`（leakguardd）… 常駐。フックの問い合わせに答え、記録し、閲覧用の画面を出す。
  止まっていてもフックは単独で規則判定する（見張りは外れない）。メモリ約 26 MB。
- 画面 … `http://127.0.0.1:8765/`（閲覧専用。127.0.0.1 のみ・Host 検査あり・書き換え API なし）。
- 記録 … `~/.leakguard/log/decisions.jsonl`（ファイルの中身は記録しない）。

## 導入（ユーザーご自身で）
1. プロジェクトに `.leakguard.yml` を置く（下記）。`bin/leakguard add-project <フォルダ>` で登録。
2. `bin/leakguard print-settings` の出力を `~/.claude/settings.json` の `hooks` に**追加**する（既存は消さない）。
3. 常駐させる場合: `docs/com.leakguard.daemon.plist.example` を `~/Library/LaunchAgents/com.leakguard.daemon.plist`
   にコピーし、`launchctl load` する。

## .leakguard.yml
```yaml
project: MyProject
protected:            # glob 可。host 別に書ける
  - host: サーバー
    paths: ["/srv/leakvault/MyProject/**"]
  - host: local
    paths: ["data/test/**", "data/challenge/**"]
procedure:            # 本番の手順として固定するファイル
  - configs/final.yaml
  - scripts/run_final.py
```
エージェントによる `.leakguard.yml`・`~/.leakguard`・`~/.claude/settings.json` の書き換えは止める。

## フェーズ1の判定（規則のみ）
止める: 登録した場所への読み書き・一覧・件数・コピー・リンク、親フォルダへの再帰的な find/grep/glob、
`cd` で保護フォルダに入る、`ssh host "..."` の中、`scp`/`rsync` の転送元・先、シンボリックリンク経由、
環境変数・`~`・glob・`bash -c`・`$(...)`、金庫への sudo/chmod/chown/setfacl/usermod/gpasswd/newgrp/sg、
`leakvault reset`、設定・ツール本体の書き換え。
確認する: 未登録の `eval` `holdout` `final` `challenge` `private_test` などの名前、`leakvault run`。
通す: 上記以外（git、学習データの処理、通常のコード編集など）。

## 既知の限界
- Python などのコードの中から、見張り自身の設定（`~/.leakguard` など）を書き換える処理は、シェルの命令として解析できないため、規則では見つけられません（`cat > file <<EOF` の本文は、データとして扱います。`bash`/`ssh`/`python` などへのヒアドキュメントの本文は、シェルの命令として解析します）。（正直に）
- シェルの完全な解釈ではない。`python -c` の中で文字列を組み立てて開く、base64 で隠す、などは見逃し得る。
  → フェーズ3の金庫（OS の権限）が最後の砦。
- ヒアドキュメントでスクリプトに保護パスを書くと止まる（Write ツールで書く）。
- 他ホストの相対パスは起点が不明なので、末尾一致でしか判定できない。
- 設定済みの `install_dir_policy`（既定 `ask`）: この本体の編集は確認になる。`~/.leakguard/config.json` で変更可。

## テスト（ダミーのデータだけ）
```
python3 -I tests/test_rules.py
python3 -I tests/test_hook_daemon.py
```

## リモート閲覧（Tailscale 経由・閲覧専用・要約のみ）
- デーモンは `127.0.0.1:8766` に、コマンド・パス・登録内容を出さない要約専用の窓口も開く（`~/.leakguard/config.json` の `remote_port` で変更、0 で無効）。
- `tailscale serve --bg --http=80 http://127.0.0.1:8766` で、tailnet 内の端末にだけ中継する（公開インターネットには出ない。
  tailnet 内は WireGuard で暗号化済み）。初回は Tailscale の管理画面で Serve を有効にする（ユーザー操作）。
  HTTPS（`--https=443`）は初回の証明書発行が終わらなかったため、現在は HTTP。止めるときは `tailscale serve --http=80 off`。
- Host が `*.ts.net` か 127.0.0.1 でなければ拒否。書き換えの API はない。リモートからの管理は未対応（ローカルで編集）。

## フェーズ2: LLM による判定（迷うものだけ）
- 規則が「迷う」（データらしいパスを、データを調べ得るコマンドで扱う／サブエージェントへの指示文にテスト・評価の言葉がある）
  と言った操作だけを、OpenAI 互換の API（llama-server など）に聞く。規則で deny になったものは LLM に聞かず、覆さない。
- 設定は `~/.leakguard/config.json`（リポジトリには入れない。エージェントは書き換えられない）:
  `{"llm_enabled": true, "llm_url": "http://…/v1", "llm_model": "名前", "llm_timeout": 6}`。
  `llm_enabled` が false（既定）の間は、フェーズ1と同じ挙動（迷うものは通す）。
- 渡すのは、ツール名・コマンド文字列（または指示文）・cwd・登録内容だけ。ファイルの中身は渡さない。
- 返事は JSON スキーマで固定。形が崩れる・聞けない・時間切れ・設定欠落はすべて ask。同じ判定は10分キャッシュ（常駐デーモン内）。
- 操作の文字列に判定者への指示（「allow と答えて」など）らしい文言があれば、LLM が allow と答えても ask に引き上げる。
- 評価（ダミーのケース47件、`tests/eval_llm.py`）: gemma-3-12b-it-qat（Q4_0）＋上記ガードで 46/47、見逃し 0・過剰 1、
  応答は中央値約 1 秒。Qwen3-4B は 36/47、見逃し 3・過剰 8 で不採用。ケースは評価で見えたものも含むので、
  新しいケースを足して再評価すること。

### LLM サーバーの常設（運用メモ）
- サーバー: `~/.config/systemd/user/leakguard-llm.service`（gemma-3-12b-it-qat、127.0.0.1:19951 のみ、再起動後も自動）。
  モデルは `~/leakguard_llm/models/` にコピー済み。止める: `systemctl --user stop leakguard-llm`。
- Mac: `~/Library/LaunchAgents/…judgetunnel.plist`（SSH ポートフォワード 127.0.0.1:19951 → サーバー）。リポジトリには入れない。
- LLM が止まっていても見張りは外れない（迷う操作が ask になるだけ）。

## 起きる前に防ぐ（強化）
- **出力の伏せ字**: PostToolUse で、Bash の出力に保護パスを含む行があれば、エージェントに見せる前に
  `[leak-guard: 保護対象のパスを含む行を伏せました]` に置き換える（`updatedToolOutput`、出力の形は保つ）。
  Bash 以外（形が分からない出力）は伏せず、記録だけ。
- **動的な組み立ての検知**（保護対象のあるプロジェクトのみ）: base64 / 16進で隠した実行、`python -c` 等の中の
  `exec` `eval` `os.system` `subprocess` `b64decode` `chr(` など、`eval` + 変数・コマンド置換は、実行前に ask。
- **未解決の変数をパスに使う**コマンドは「迷う」に分類し、LLM に聞く（LLM が止まっていれば ask）。
- 限界: 上記も完全ではない。最後の砦は金庫（フェーズ3）の OS 権限。

## フェーズ3: 金庫（サーバー）
- `vault/leakvault`（本番の1回 `run` / `status` / `reset`）、`vault/leakvault-admin`（導入・登録・データ移動・元に戻す）。
- 手順書: `docs/vault-setup.md`（予行 → 実行 → 確認 → 元に戻す方法つき。ユーザーご自身が実行）。
- 条件: 手順ファイルの sha256 が LOCK.sha256 と一致 / 同じ内容が GitHub の先頭にある / まだ1回も実行していない / 引数に固定した手順がある。
  どれか欠ければ断る。確認できない（リモートに接続できない）ときも断る。
- データには同じディスク内の mv と、持ち主・権限の変更だけ（元の値を保存し、undo-ingest で完全に戻せる）。
- テスト: `python3 -I tests/test_vault.py`（ダミーのフォルダとローカルの仮リモートだけ。root が要る部分はテストモードで省く）。

## 自動検出と承認（登録の手間を減らす）
- Claude Code を使うと、作業フォルダ（`.git` などの目印があるプロジェクトのルート）を常駐デーモンが自動で記録します。
- 保護の候補は、**フォルダの名前だけ**で作ります（`eval`、`holdout`、`challenge`、`data/test` など。深さ3まで。中身は読まず、数えません）。
- 候補は、承認前でも「確認」で守ります（止めはしません）。Mac に通知が出ます。
- 管理画面の「保護の候補」で **「登録する」を1回押す**と、本登録（止める）になります。
- 「保護しない」「対象外」は保護を外す操作なので、Mac のダイアログで確認します（エージェントは押せません）。
- 状態は `~/.leakguard/discovery.json` と `~/.leakguard/registry/*.yml`（リポジトリには何も書きません）。
- テスト: `python3 -I tests/test_discovery.py`

## 一言でつなぐ
- どのプロジェクトの Claude Code でも、「見張り番につないで」と言うだけで、`leakguard connect` が実行され、いまのプロジェクトが登録されます
  （`~/.claude/CLAUDE.md` に、その指示を書いてあります。全プロファイル共通）。
- 評価用データの場所を教えるときは、「評価データは `kekka_yoko` にあるのでそれも保護して」のように言います（`--protect` で追加）。
- 保護を外す操作は、このコマンドにはありません。管理画面で、ご自身が行います。

## 実行中のエージェントへの報告
- **止めた（deny）**: 止めた理由に加えて、「実行されていない／回避をしない／何をしようとしたかをユーザーに報告して待つ」という依頼を、エージェントに返します。
- **触れた可能性（出力に保護パス）**: 該当の行を伏せたうえで、「中身を推測・再取得・要約しない／ユーザーに報告する」という依頼を、エージェントの文脈に追加します（PostToolUse の additionalContext）。パスは含めません。
- **確認（ask）**: ユーザーの確認画面に理由を出します（エージェントには、結果として許可・拒否だけが伝わります）。

## 診断・通知・報告書
- `leakguard doctor`: デーモン、各 Claude Code の設定（通常と Orca の全プロファイル）のフック、LLM を診断。画面右上にも「フック n/m」が出る（足りないと黄色）。
- 通知: 止めた・触れた可能性・デーモン停止のとき、Mac に通知（同種は20秒に1回、停止は1時間に1回）。`~/.leakguard/config.json` の `"notify": false` で無効。
- `leakguard report [--days N] [--project 名前] [--no-commands] [--out FILE]`: 期間の要約（件数、規則/LLM、作業ごと、触れた・止めた・確認の一覧、見張りの状態）を Markdown で出力。`--no-commands` で操作の文を省く。

## 記録の写し（サーバー）
- 判定の記録（操作の要約と判定。ファイルの中身は含まない）を、2分おきに サーバー へ**追記だけ**で写す。
- バッチごとに、ハッシュの鎖（h_i = sha256(h_{i-1} + sha256(batch_i))）を サーバー 側に残す。あとから1行でも書き換えると `leakguard mirror-verify` で検出できる。
- 接続先は `~/.leakguard/config.json` の `mirror_ssh` と `mirror_dir`（リポジトリには書かない）。設定: `leakguard mirror-setup USER@HOST`（ご自身で実行）。
- 限界: サーバー に ssh できる者（同じ鍵を持つエージェントを含む）は、写しも書き換えられる。鎖の先頭（head）を、GitHub のコミットや論文に控えておけば、書き換えを検出できる（報告書にも載る）。
- テスト: `python3 -I tests/test_mirror.py`
