# leak-guard（リーク見張り番）

AI エージェント（Claude Code、Codex、スクリプトなど）が、**テスト・評価用のデータを、最後の1回の処理より前に**
開く・一覧する・数える・画像で見る、ことを防ぐ道具です。

研究や競技では、テストデータを見て設定やしきい値を選ぶと「リークではないか」と疑われます。
人の注意に頼らず、**操作の実行前に止める**仕組みと、**そもそも読めない場所に置く**仕組みを組み合わせて、
「見ていない」ことを、記録と権限で示せるようにします。

- 依存ライブラリなし（Python 3 標準ライブラリのみ）。Mac / Linux で動きます。
- 判定は、規則 → 迷うものだけローカル LLM → それでも不明なら人に確認、の順です。
- ファイルの中身は、記録にも LLM への入力にも含めません。

```mermaid
flowchart LR
    A["AI エージェント<br/>Claude Code など"] -->|"操作の前"| B["第1層: 見張り番<br/>フック + 常駐デーモン"]
    B -->|"通す"| C["作業フォルダ・学習データ"]
    B -.->|"止める / 確認"| D["保護対象のテストデータ"]
    A -.->|"直接は読めない"| E["第2層: 金庫<br/>OS の権限で隔離"]
    E ---|"同じディスク内の mv"| D
    F["あなた"] -->|"手順を固定して push<br/>本番の1回だけ実行"| E
```

## 目次
1. [2つの層](#2つの層)
2. [しくみ（判定のパイプライン）](#しくみ判定のパイプライン)
3. [金庫（本番の1回）](#金庫本番の1回)
4. [対応環境](#対応環境)
5. [使い始める](#使い始める)
6. [設定](#設定)
7. [管理画面](#管理画面)
8. [自動検出と承認](#自動検出と承認)
9. [コマンド一覧](#コマンド一覧)
10. [記録の改ざん検出](#記録の改ざん検出)
11. [できないこと（限界）](#できないこと限界)
12. [テスト](#テスト)
13. [構成](#構成)

---

## 2つの層

| | 第1層: 見張り番 | 第2層: 金庫（任意） |
|---|---|---|
| 守りかた | 操作の**前**に判定して止める | データを AI が**読めない場所**へ移す |
| 動く場所 | 作業する PC（Mac / Linux） | Linux サーバー（root 権限が必要） |
| 強さ | 規則の抜け穴は残りうる | OS の権限なので、迂回できない |
| 導入の手間 | 数分（フックを足すだけ） | 手順書どおりに数十分（予行つき） |
| 役割 | 日常の事故を防ぎ、記録を残す | 最後の砦。本番の1回だけ実行を許す |

見張り番だけでも使えます。研究の証拠として強くしたいときは、金庫を足してください。

## しくみ（判定のパイプライン）

Claude Code は、ツールを実行する前に、フック（`PreToolUse`）を呼びます。
フックは、小さなクライアントとして常駐デーモンに問い合わせます。デーモンが止まっていても、
フックは単独で規則判定するので、見張りは外れません。

```mermaid
flowchart TD
    S["ツール実行の直前<br/>Bash / Read / Grep / Write ..."] --> H["leakguard hook"]
    H -->|"Unix ソケット"| D["常駐デーモン"]
    H -.->|"デーモン停止時は単独で判定"| R
    D --> R{"1. 規則で判定"}
    R -->|"保護パスに触れる"| X["deny: 止める<br/>理由をエージェントに返す"]
    R -->|"自分自身の設定を書き換える"| X
    R -->|"迷う"| L{"2. ローカル LLM"}
    R -->|"無関係"| P["何も出力しない<br/>通常どおり進む"]
    L -->|"危ない"| X
    L -->|"安全"| P
    L -->|"不明・応答なし・時間切れ"| Q["ask: 人に確認"]
    X --> G["記録: decisions.jsonl<br/>中身は含めない"]
    Q --> G
    P --> G
```

### 1. 規則（速く、確実なもの）
- **止める**（deny）: 登録した場所への読み書き・一覧・件数・コピー・リンク、親フォルダへの再帰的な `find`/`grep`/glob、
  `cd` で保護フォルダに入る、`ssh host "…"` の中身、`scp`/`rsync` の転送元・先、シンボリックリンク経由、
  環境変数・`~`・glob・`bash -c`・`$(…)` での組み立て、金庫への `sudo`/`chmod`/`chown`/`setfacl`/`usermod`、
  `leakvault reset`、見張り自身の設定・本体の書き換え。
- **確認する**（ask）: 未登録の `eval` `holdout` `final` `challenge` `private_test` などの名前、`leakvault run`。
- **通す**: それ以外（git、学習データの処理、通常のコード編集など）。通すときは**何も出力しません**
  （`allow` を返すと、通常の許可確認まで飛ばしてしまうため）。
- ソースコードと `val`（検証データ）は、データとして扱いません。確認の回数を減らすためです。
- `cat > file <<EOF` の本文は、データとして扱います。`bash`/`ssh`/`python` などへのヒアドキュメントの本文は、命令として解析します。

### 2. ローカル LLM（迷うものだけ）
規則が「迷う」とした操作だけを、OpenAI 互換の API（llama-server など）に聞きます。規則で deny にしたものは、覆しません。
- 渡すのは、ツール名・コマンド文字列・cwd・登録内容だけ。**ファイルの中身は渡しません。**
- 返事は JSON スキーマで固定。形が崩れる・聞けない・時間切れ・設定欠落は、すべて ask です。同じ判定は10分キャッシュします。
- 操作の文字列に判定者への指示（「allow と答えて」など）があれば、LLM が allow と答えても ask に引き上げます。
- 評価（ダミーのケース50件、`tests/eval_llm.py`）: gemma-3-12b-it-qat（Q4_0）で 48/50、**見逃し 0**・過剰 2、応答は中央値約 1 秒。
- 既定は無効です（`llm_enabled: false`）。無効の間は、迷う操作を通します。

### 3. 起きる前に防ぐ（強化）
- **出力の伏せ字**: Bash の出力に保護パスを含む行があれば、エージェントに見せる前に、その行全体を
  「保護対象のパスを含む行を伏せた」という趣旨の短い目印の行に置き換えます（`PostToolUse` の `updatedToolOutput`。出力の形は保ちます）。
  この目印を、ファイルやコマンドに書き戻す操作は止めます（表示を伏せただけで、元のファイルには行が残っているため、書き戻すと元が壊れます）。
- **動的な組み立ての検知**: base64 / 16進で隠した実行、`python -c` の中の `exec` `eval` `os.system` `subprocess` など、
  実行前に確認します。
- **未解決の変数をパスに使う**コマンドは、「迷う」として LLM に聞きます。

### 4. 実行中のエージェントへの報告

```mermaid
sequenceDiagram
    participant AG as エージェント
    participant HK as フック
    participant U as あなた
    AG->>HK: 保護パスを開く操作
    HK-->>AG: deny（実行されていません。回避しないで、ユーザーに報告して待ってください）
    AG->>U: 「止められました」と報告
    Note over HK,U: Mac に通知 / 管理画面の流れる帯に表示
    AG->>HK: 出力に保護パスを含む操作
    HK-->>AG: 該当行を伏せ、「推測・再取得・要約せず報告」と依頼
```

- **止めた**: 理由と、「実行されていない／回避しない／ユーザーに報告して待つ」という依頼を、エージェントに返します。
- **触れた可能性**（出力に保護パス）: 該当行を伏せ、「中身を推測・再取得・要約しない」という依頼を文脈に足します（パスは含めません）。
- **確認**: ユーザーの確認画面に、理由を出します。

## 金庫（本番の1回）

テストデータを、AI が読めない場所へ `mv` で移します。本番の処理は、**手順を固定し、GitHub に push してから**、
1回だけ、`leakvault run` 経由で実行できます。AI の作業は、権限の低い専用ユーザーで行います。

```mermaid
flowchart TD
    subgraph 準備["準備（あなたが実行・すべて予行つき）"]
        A1["専用ユーザーを作る<br/>sudo / docker なし"] --> A2["金庫を導入<br/>root:leakvault 0750"]
        A2 --> A3["手順を固定<br/>LOCK.sha256 を作って GitHub に push"]
        A3 --> A4["add-project<br/>手順ファイルを root の設定に確定"]
        A4 --> A5["ingest<br/>データを mv で金庫へ<br/>元の持ち主・権限を保存"]
    end
    A5 --> B["AI が作業（読めない）"]
    B --> C["leakvault run PROJECT -- コマンド"]
    C --> D{"条件をすべて満たす？"}
    D -->|"手順の sha256 が LOCK と一致<br/>GitHub の先頭と同じ内容<br/>まだ1回も実行していない<br/>引数に固定した手順がある"| E["実行（読み取り専用の権限だけ）"]
    D -->|"どれか欠ける / リモートに接続できない"| F["断る"]
    E --> G["実行記録を残し、以後は2回目を断る"]
```

- 条件が1つでも欠ければ断ります。確認できない（GitHub に接続できない）ときも断ります。
- 実行できるのは1回だけです。やり直しは `sudo leakvault reset`（パスワードつき）で、**人だけ**が行います。
- データには、同じディスク内の `mv` と、持ち主・権限の変更しかしません。コピーも削除もしません。
  元の持ち主と権限は保存され、`undo-ingest` で**完全に元へ**戻せます。
- 金庫の置き場所は、データと**同じディスク**にします（`--vault-root`）。別のディスクには `mv` できません。
- 管理コマンドが読む部品は、root 専用の場所（`/usr/local/lib/leakvault`）に置き、書き換えられる場所からは読みません。
- 手順書: [`docs/vault-setup.md`](docs/vault-setup.md)（予行 → 実行 → 確認 → 元に戻す）。

## 対応環境

| 環境 | 見張り番 | 金庫 |
|---|---|---|
| macOS | 使えます（開発と動作確認の環境） | 操作する側として使えます（金庫の本体は Linux サーバー） |
| Linux | 使えます | **使えます**（金庫の本体は Linux 専用。Ubuntu で動作確認） |
| Windows（そのまま） | **使えません** | 使えません |
| Windows + WSL2 | 使える見込みです（**未確認**） | WSL2 内なら使える見込みです（**未確認**） |

Windows でそのまま使えない理由:
- フックとデーモンの通信に、Unix ソケットを使っています。
- コマンドの解析は、Unix のシェル（bash）の文法とパスの形が前提です。PowerShell の構文と `C:\` のパスは、解析できません。
- `pwd`、`fcntl`（ファイルのロック）など、Unix 向けの標準ライブラリを使っています。
- 常駐の設定例は、macOS の launchd です（Linux では systemd のユーザーサービスにします）。通知も、macOS のものです（ほかの OS では通知が出ないだけで、動作はします）。
- 金庫は、Linux のユーザー・グループ・ACL・sudoers が前提です。

Windows で使うときは、WSL2 に Ubuntu を入れ、その中で Claude Code と leak-guard を動かす形を勧めます。
Windows 側のフォルダ（`/mnt/c/…`）を保護する場合の挙動は、まだ確認していません。Windows への直接の対応は、今後の課題です。

## 使い始める

### A. 見張り番だけ（数分）
```bash
git clone https://github.com/hamadareo/leak-guard ~/leak-guard
cd ~/leak-guard
python3 -I tests/test_rules.py                                  # ダミーだけで動作確認

python3 bin/leakguard connect --protect <テストデータの場所>    # いまのフォルダを登録
python3 bin/install-hooks ~/.claude/settings.json               # 予行（何も変えません）
python3 bin/install-hooks ~/.claude/settings.json --apply       # フックを追加（バックアップを作ります）
python3 bin/leakguard doctor                                    # 診断
```
常駐させる（任意）: `docs/com.leakguard.daemon.plist.example` を、`~/Library/LaunchAgents/com.leakguard.daemon.plist`
にコピーして `YOUR_NAME` を直し、`launchctl load` します。Linux では、`bin/leakguard daemon` を systemd のユーザーサービスにします。

`connect` は、作業フォルダを登録し、フォルダ**名**だけで保護の候補を作ります（中身は読みません・数えません）。
`--protect` で、場所を明示できます（複数可）。

### B. 金庫を足す（Linux サーバー）
[`docs/vault-setup.md`](docs/vault-setup.md) に従います。流れは次のとおりです（すべて予行から始めます）。
1. `vault/create-agent-user` … 権限の低い専用ユーザーを作る（sudo・docker 等のグループは拒否します）。
2. `vault/leakvault-admin install --user <専用ユーザー> --vault-root <データと同じディスク上の場所>`
3. 手順ファイルを固定して push → `add-project` → `ingest`（`mv`）。
4. AI の作業を、専用ユーザーに切り替える。切り替えてから、強いユーザーへの ssh を禁止する（`ssh_forbidden`）。

## 設定

### `.leakguard.yml`（プロジェクトの直下）
```yaml
project: MyProject
protected:            # glob 可。host 別に書ける
  - host: gpubox
    paths: ["/srv/leakvault/MyProject/**"]
  - host: local
    paths: ["data/test/**", "data/challenge/**"]
procedure:            # 本番の手順として固定するファイル（金庫が sha256 を確かめる）
  - configs/final.yaml
  - scripts/run_final.py
```
エージェントによる `.leakguard.yml`・`~/.leakguard`・`~/.claude/settings.json` の書き換えは止めます。

### `~/.leakguard/config.json`（エージェントは書き換えられません）
| キー | 意味 | 既定 |
|---|---|---|
| `llm_enabled` / `llm_url` / `llm_model` / `llm_timeout` | LLM による判定 | 無効 |
| `gui_port` | 管理画面のポート（127.0.0.1 のみ） | 8765 |
| `remote_port` | 要約だけの閲覧窓口（0 で無効） | 8766 |
| `install_dir_policy` | この本体の編集を `ask` / `allow` / `deny` | `ask` |
| `notify` | Mac への通知 | `true` |
| `mirror_ssh` / `mirror_dir` | 記録の写しの送り先 | 未設定 |
| `ssh_forbidden` | ssh を禁止する `user@host` の一覧 | 空 |

個人の環境の情報（ホスト名、IP、ユーザー名）は、ここに置き、リポジトリには入れません。

## 管理画面
`http://127.0.0.1:8765/`（閲覧と、承認の操作だけ。127.0.0.1 のみ・Host 検査あり）。1画面で収まる構成です。

- 上部の流れる帯: 触れた可能性・止めた・確認の出来事を、原因と対応つきで流します。
- 状態: デーモン、LLM（モデル名と状態）、フック n/m、記録の更新。
- グラフ: 24時間の推移、判定の内訳、判定の流れ。
- 作業ごとの一覧（「どの作業か」）、保護の候補と登録ボタン。
- 「表示をリセット」は、画面の起点を変えるだけで、記録は消しません。

**リモート閲覧**: `127.0.0.1:8766` に、コマンド・パス・登録内容を出さない**要約専用**の窓口があります。
`tailscale serve --bg --http=80 http://127.0.0.1:8766` で、tailnet 内の端末（iPad など）にだけ中継できます。書き換えの API はありません。

## 自動検出と承認

```mermaid
flowchart LR
    A["Claude Code を使う"] --> B["デーモンが作業フォルダを記録<br/>.git などの目印があるルート"]
    B --> C["フォルダ名だけで候補を作る<br/>eval holdout challenge data/test ..."]
    C --> D["承認前は『確認』で守る<br/>止めはしない / Mac に通知"]
    D --> E["管理画面で『登録する』を1回"]
    E --> F["本登録: 止める"]
```

- 候補は、フォルダの**名前だけ**で作ります（深さ3まで。中身は読まず、数えません）。
- 「保護しない」「対象外」は、保護を外す操作なので、Mac のダイアログで確認します（エージェントは押せません）。
- 「見張り番につないで」と言うだけで、`leakguard connect` が動くようにもできます（`CLAUDE.md` に指示を書く）。
- 確認が多すぎるときは、種類ごとの例外（LLM が迷った確認だけ）を、ダイアログつきで登録できます。

## コマンド一覧
| コマンド | 内容 |
|---|---|
| `leakguard connect [--protect 場所]` | いまのフォルダを登録（候補はフォルダ名だけで作る） |
| `leakguard add-project <フォルダ>` | `.leakguard.yml` のプロジェクトを登録 |
| `leakguard daemon` | 常駐デーモンを前面で起動 |
| `leakguard doctor` | デーモン・各 Claude Code 設定のフック・LLM を診断 |
| `leakguard report [--days N] [--project 名前] [--no-commands] [--out FILE]` | 期間の要約を Markdown で出力 |
| `leakguard lock <フォルダ>` | 手順ファイルの `LOCK.sha256` を作る |
| `leakguard mirror-setup USER@HOST` / `mirror-verify` | 記録の写しの設定 / 鎖の検証 |
| `leakguard check <JSON>` | 判定だけを試す |
| `leakvault run <project> [--dry-run] -- <cmd>` | 本番の1回（金庫、sudo 経由） |
| `leakvault status <project>` | 金庫の状態 |

## 記録の改ざん検出

判定の記録（操作の要約と判定。**ファイルの中身は含みません**）を、2分おきに別のサーバーへ**追記だけ**で写せます。
バッチごとにハッシュの鎖を残すので、あとから1行でも書き換えると `leakguard mirror-verify` で見つかります。

```mermaid
flowchart LR
    B1["batch 1"] --> H1["h1 = sha256(h0 + sha256(batch1))"]
    B2["batch 2"] --> H2["h2 = sha256(h1 + sha256(batch2))"]
    B3["batch 3"] --> H3["h3 = sha256(h2 + sha256(batch3))"]
    H1 --> H2 --> H3
    H3 --> N["先頭 h3 を<br/>GitHub のコミットや論文に控える"]
```

限界: 写し先に ssh できる者は、写しも書き換えられます。**鎖の先頭（head）を、別の場所に控えてください**（`leakguard report` に載ります）。

## できないこと（限界）
- 見張り番は、**同じ権限で動く悪意のあるエージェントを、完全には防げません**。
  シェルの完全な解釈ではないので、`python -c` の中で文字列を組み立てて開く、などは見逃しえます。
  確実に守るには、金庫と専用ユーザーで、読めない状態にしてください。
- Python などのコードの中から、見張り自身の設定を書き換える処理は、規則では見つけられません。
- 他ホストの相対パスは、起点が不明なので、末尾一致でしか判定できません。
- 金庫は、AI の作業を専用ユーザーに切り替えて初めて効きます。強いユーザー（sudo・docker 所属）で作業すると、迂回できます。
- 記録の写しは、写し先の鍵を持つ者が書き換えられます（head を別の場所に控えてください）。

## テスト
ダミーのデータだけを使います。実際のテストデータには触れません。
```bash
for t in test_rules test_judge test_hook_daemon test_discovery test_vault test_extras test_mirror; do
  python3 -I tests/$t.py
done
python3 -I tests/eval_llm.py --url http://127.0.0.1:19951/v1 --model <モデル名>   # LLM の評価（任意）
```
規則のテスト: 止めるべき操作 96 件をすべて止め、通すべき操作 72 件で誤検知 0 です。
金庫のテストは、ダミーのフォルダとローカルの仮リモートで、判定の論理（断る条件・1回だけ・引数の検査・移動と元に戻す）を確かめます。

## 構成
```
bin/leakguard            コマンド（hook / daemon / connect / doctor / report ...）
bin/install-hooks        settings.json にフックを追加（予行つき・バックアップつき・冪等）
leakguard/               本体
  rules.py               規則（シェルの解析、glob の重なり、自己保護、難読化の検知）
  shellparse.py          シェルの簡易パーサー
  judge.py               LLM 判定（スキーマ固定・キャッシュ・指示混入ガード）
  daemon.py / hook.py    常駐デーモンと、薄いフック
  discovery.py           プロジェクトの自動検出と承認
  mirror.py              記録の写し（ハッシュの鎖）
  report.py / doctor.py  報告書 / 診断
  gui.html               管理画面
vault/                   金庫（leakvault / leakvault-admin / create-agent-user / sudoers 雛形）
docs/                    手順書、常駐の設定例
tests/                   テスト（ダミーのデータのみ）
```

ライセンス: MIT（[`LICENSE`](LICENSE)）。
