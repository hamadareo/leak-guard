# 金庫（サーバー）の導入手順

**この手順の作業は、すべてユーザーご自身が実行します。** エージェントは実行しません（テストデータに触れないため）。
どのコマンドも、まず **予行（`--apply` なし）** で内容を確認してから、`--apply` を付けて実行します。

## データを壊さないための約束
- データには「**同じディスク内の `mv`（名前の付け替え）**」と「持ち主・権限の変更」しかしません。コピーも削除もしません。
- 中身を開く・読む・数えることはしません。
- 移動の前に、元の持ち主・権限を `/etc/leakvault/<project>.<名前>.modes.json`（root のみ）に保存します。`undo-ingest` で**完全に元へ**戻せます。
- 移動元と金庫が**別のディスク**なら、移動を断ります（下の「別のディスクの場合」）。
- 移動元が `/`、`/usr`、`/home` などの重要な場所、シンボリックリンク、金庫の中のとき、また移動先がすでにあるときも断ります。
- 本番用の `leakvault run` が与えるのは「読み取り（r-x）」だけです。データを書き換えられません。
- `leakvault reset` は、「やり直し可能」の印を付け替えるだけで、データには触れません（記録も消さず、退避します）。

## 0. 前提
- サーバー に Python 3 と git があること。
- 手順を固定するリポジトリ（作業ツリー）と、その GitHub のリモートがあること。
- サーバー から GitHub を**読む**ための、読み取り専用のデプロイキー（`/etc/leakvault/` に root だけが読める形で置く）。
  サーバー から push できなくても構いません（push は Mac から行います）。キーの用意は、手順 4 で説明します。

## 0.5 金庫の置き場所（重要）
データを `mv` で入れるには、金庫が**データと同じディスク**にある必要があります。既定の `/srv/leakvault` が別のディスクなら、
`--vault-root` で、データと同じディスクの場所（例: `/data/leakvault`）を指定してください（導入時に1回だけ。`/etc/leakvault/admin.json` に root が記録します）。

## 0.6 金庫が守れない場合（重要）
作業ユーザーが **`docker` グループ**（実質 root と同じ）や、パスワード不要の `sudo` を持つ場合、金庫の権限は破れます。
導入の前に、`id -nG <作業ユーザー>` を確認し、`docker` などが入っていないことを確かめてください。

## 0.7 AI 用の専用ユーザー（推奨の構成）
金庫は、AI が**権限の低いユーザー**で作業しているときに意味があります（docker・sudo に入った人は、金庫を迂回できます）。
1. Mac で、専用の鍵を作る: `ssh-keygen -t ed25519 -N "" -f ~/.ssh/leakguard_agent -C leakguard-agent`、公開鍵を サーバー へ `scp ~/.ssh/leakguard_agent.pub <あなた>@<サーバー>:~/agent.pub`
2. サーバー で、専用ユーザーを作る（予行 → `--apply`）: `sudo python3 vault/create-agent-user --name aiwork --extra-groups video,render --pubkey-file ~/agent.pub`
   （docker・sudo などの強いグループは、指定しても拒否します。GPU を使うなら video,render だけ。）
3. 専用ユーザーが作業するフォルダに、書き込みを許す: `sudo setfacl -R -m u:aiwork:rwX <作業フォルダ>`（デフォルトの権限も、`-d` 付きで足す）
4. 金庫の導入は、`--user aiwork` で行う（`leakvault run` を許すのは、この専用ユーザーだけ）。
5. Mac の `~/.leakguard/config.json` に、`"ssh_forbidden": ["<あなた>@<サーバーのアドレス>"]` を入れる。以後、AI が強いユーザーで ssh しようとすると止まります
   （専用ユーザーでの ssh は通ります）。**この設定は、AI の作業をすべて専用ユーザーに切り替えてから**入れてください（入れる前は、何も変わりません）。
6. Mac 側の限界: 同じ Mac の AI は、あなたの鍵（`~/.ssh`）を読めます。強いユーザーの鍵には、パスフレーズを付け、ssh-agent に載せっぱなしにしないでください。

## 1. 導入（予行 → 実行）
```
sudo python3 vault/leakvault-admin install --user <作業ユーザー> --vault-root <データと同じディスクのフォルダ>            # 予行：何も変えず、やることを表示
sudo python3 vault/leakvault-admin install --user <作業ユーザー> --vault-root <同じ値> --apply
```
- `leakvault` グループを作り、`/usr/local/sbin/leakvault` と `leakvault-admin` を置き、sudoers を `visudo -cf` で検査してから配置します。
- **作業ユーザーを `leakvault` グループに入れてはいけません。** スクリプトは入れません。
- 確認: `id <作業ユーザー>` に `leakvault` が**含まれていない**こと。

## 2. プロジェクトの登録（固定する手順の確定）
作業ツリーの `.leakguard.yml` の `procedure` に、固定する手順（本番で実行するスクリプトと設定）を書いておきます。
```
sudo leakvault-admin add-project <project> --repo <作業ツリー> --remote-url <GitHubのURL> --branch main \
     --ssh-key /etc/leakvault/deploy_key --known-hosts /etc/leakvault/known_hosts      # 予行
sudo leakvault-admin add-project ... --apply
```
- 表示された「登録する内容」（固定する手順の一覧）を確認してください。**ここで確定**し、以後は root だけが変えられます。
- 作業ユーザーが書き換えられる `.leakguard.yml` は、ここで一度読まれるだけで、実行時には信頼されません。

## 3. データの移動（中身を見ずに mv）
```
sudo leakvault-admin ingest <project> <移動元フォルダ> <金庫内の名前>            # 予行
sudo leakvault-admin ingest <project> <移動元フォルダ> <金庫内の名前> --apply
```
- 移動先は `/srv/leakvault/<project>/<名前>`（root:leakvault、フォルダ 0750・ファイル 0640）。
- 確認: 元の場所に何も残っていないこと、`ls -ld /srv/leakvault/<project>` が `root leakvault drwxr-x---` であること。
  作業ユーザーで `ls /srv/leakvault/<project>` が **Permission denied** になること（これが金庫の効果です）。
- **元に戻す**: `sudo leakvault-admin undo-ingest <project> <名前> --apply`（持ち主・権限もすべて元通り）。

### 別のディスクの場合（`mv` を断られたとき）
1. 金庫を、データと同じディスク上に作るのが一番安全です（`/srv/leakvault` をそのディスクの別名にする、など）。
2. どうしても別のディスクなら、ご自身で `rsync -a --checksum <元>/ <金庫>/` でコピーし、**コピーが一致したことを確認してから**、元を手作業で削除します。
   元の削除は、不可逆なので、バックアップがあることを確かめてから行ってください。

## 4. 固定（LOCK）と GitHub への push（Mac または作業ツリーで）
```
leakguard lock <作業ツリー>            # .leakguard.yml の procedure の sha256 を LOCK.sha256 に書く
git add LOCK.sha256 <手順ファイル>; git commit; git push
```
- サーバー は、root が持つ設定の URL・デプロイキーで、**リモートの先頭**を取得し、`LOCK.sha256` と手順ファイルが同じ内容かを確かめます。
  push していない、内容が違う、接続できない、のどれでも **実行を断ります**。
- デプロイキー: GitHub のリポジトリの Settings → Deploy keys に、読み取り専用の公開鍵を登録します。
  秘密鍵と known_hosts は `/etc/leakvault/`（root:root 0600）に置きます。

## 5. 本番の1回
```
sudo leakvault run <project> --dry-run -- python3 scripts/run_final.py ...   # 予行：条件を確認するだけ（実行も記録もしない）
sudo leakvault run <project> -- python3 scripts/run_final.py ...              # 本番（1回だけ）
sudo leakvault status <project>
```
- 断られる条件: ① LOCK と手順ファイルの sha256 が違う ② GitHub に push されていない ③ すでに1回実行した
  ④ コマンドの引数に、固定した手順のファイルがない。
- 実行は、あなたのユーザーに `leakvault` グループの権限を足して行われます（シェルを通さず、引数のまま）。
- 記録: `/var/log/leakvault/<project>.jsonl`（日時、実行者、コマンド、sha256、リモートの先頭、終了コード）。

## 6. やり直し（reset）
```
sudo leakvault reset <project>      # sudo のパスワードと、プロジェクト名の入力が必要。ご自身が端末で打つ
```
データには何もしません。記録は消さず、`used.json.<日時>` に退避します。

## 7. 取り外し
```
sudo leakvault-admin uninstall --apply
```
ラッパーと sudoers を外すだけで、金庫のデータ・設定・ログ・グループは**消しません**。

## 既知の限界
- 固定の確認から実行までの短い間に、手順ファイルが書き換えられる可能性があります。実行後にも sha256 を取り直し、
  変わっていれば記録に残します（`procedure_changed_during_run`）。
- `leakvault run` が与える権限で動くコマンドは、データを**読めます**。だから、手順ファイル（スクリプトと設定）を固定し、
  引数にそれを含めることを必須にしています。引数の値（入力フォルダなど）は固定されません。
- 作業ユーザーが root になれる（sudo に制限がない）環境では、金庫は破れます。sudoers は、このラッパーだけを許す形にしてください。
