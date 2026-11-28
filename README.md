# IsikitaBot

AtCoder で AC した問題の difficulty をポイントに換算し、Discord で集計・通知する Bot です。

- Discord アカウントと AtCoder ID を紐づける
- その週に**初めて** AC した問題の difficulty 合計をポイントとする（再 AC は数えない／diff 未設定は 0 点）
- 週は **金曜 24:00（日本時間）** 区切り（土曜 0:00〜金曜 24:00）。毎週金曜 24 時にその週のランキングを自動通知
- AtCoder のコンテスト開始 **15 分前** にリマインド（既定は ABC のみ。ARC / AGC / AHC も設定で追加可）

データは [AtCoder Problems](https://kenkoooo.com/atcoder/) の API から取得します。

## コマンド

Bot は `.env` の `CHANNEL_ID` で指定したチャンネルでのみ反応します（`!ping` を除く）。

連打対策として、`!showstatus` は 1 人 30 秒、`!weeklyreport` はチャンネルで 5 分、`!idregister` は 1 人 10 秒に 1 回までです（それ以上は無視されます）。

| コマンド | 内容 |
| --- | --- |
| `!idregister <AtCoder ID>` | 自分の Discord アカウントに AtCoder ID を登録 |
| `!showstatus` | 今週と累計の AC 数・ポイントを表示 |
| `!weeklyreport` | 今週（土曜 0 時〜現在）のランキングを表示 |
| `!weekly` / `!weekly on` / `!weekly off` | 週間通知の状態確認／再開／停止（変更は「サーバー管理」権限が必要） |
| `!reminder` / `!reminder <abc\|arc\|agc\|ahc> <on\|off>` | リマインド対象の確認／変更（例: `!reminder arc on`。変更は「サーバー管理」権限が必要） |
| `!ping` | 動作確認（`pong!` と返す） |
| `!help` | コマンド一覧 |

## 構成

```
IsikitaBot/
├── isikitabot/          # Bot 本体 (python -m isikitabot で起動)
│   ├── __main__.py      # エントリポイント: 設定読込 → DB 初期化 → Bot 起動
│   ├── config.py        # .env / 環境変数の読み込み
│   ├── bot.py           # Discord のコマンド, 週間通知・リマインドのタスク
│   ├── weekly.py        # 週の区切り・ポイント集計・ランキング作成
│   ├── atcoder.py       # AtCoder / AtCoder Problems API の呼び出し
│   ├── contests.py      # 予定されたコンテストの取得とリマインド判定
│   └── db.py            # SQLite の読み書き
├── tests/               # ユニットテスト
├── deploy/              # GCE VM 用 (systemd ユニット, セットアップ/更新スクリプト)
├── data/                # SQLite DB (自動生成, git 管理外)
├── .env.example         # 設定ファイルの雛形
└── requirements.txt
```

依存関係は `bot → weekly → atcoder → db`、`bot → contests` の一方向です。

### 処理の流れ

1. `!idregister` の直後（バックグラウンド）と、`!showstatus` や週間通知のタイミングで、各ユーザーの新しい提出だけを API から差分取得（`atcoder.sync_submissions`）
2. AC した問題と**初 AC 時刻**を DB (`atcoder_ac_problems`) に保存
3. 期間内に初 AC した問題の difficulty を合計（difficulty は 1 時間キャッシュ）

### 週間通知

- 週の区切りを金曜 24 時にしているのは、土日のコンテストの問題に difficulty が付くまで数日かかるためです
  （ポイントは通知を作る時点の difficulty で計算します）
- 5 分ごとに「直近の終了済み週が通知済みか」を確認し、未通知なら送信します（起動直後も確認）
- その週に終わったコンテスト（金曜夜の ABC など）の問題で difficulty がまだ付いていないものがあれば、
  付くまで作成を保留します（30 分ごとに再集計、週の終わりから最大 48 時間）。
  AHC や unrated のコンテストなど difficulty が付かない問題では待ちません
- ランキングの各行には diff 未設定の問題数も表示します
- 提出履歴を取得できない人がいても、週の終わりから 2 時間を過ぎたら DB にある前回取得分で集計し、
  「⚠️最新の提出を取得できず」と注記して送ります
- 週の終わりから 3 日（保留の上限 + 1 日）たっても作成できていない週は、古いので送らずに飛ばします。
  ただし作成を試みて失敗し続けていた週なら、その旨を 1 回だけチャンネルに通知します
- 表示名の取得（`fetch_member`）は本文を新しく作るときだけ行い、10 分キャッシュします
- 本文は最初に作成した時点で DB (`weekly_reports`) に保存し、ページごとに送信済みを記録します。
  API 取得や送信に失敗した場合は次のチェックで再試行します
- Bot が止まっている間は送信できないので、常時起動しておいてください（下記 VM 運用）

### コンテストのリマインド

- [AtCoder のコンテスト一覧](https://atcoder.jp/contests/) の「予定されたコンテスト」を 30 分ごとに読み込みます（公式 API が無いため）
- 1 分ごとに確認し、開始 15 分前〜開始までの対象コンテストを 1 回だけ通知します。開始後は送りません
- 種類はコンテスト ID の先頭（`abc484` → ABC）で判定します。企業コンなどはリマインド対象外です

### データベース

`data/user_data.db`（`DB_PATH` で変更可）。テーブル構成は旧バージョンと互換なので、
以前の `user_data.db` をそのまま `data/` に移せば引き継げます。

| テーブル | 内容 |
| --- | --- |
| `user_mapping` | Discord ユーザー ID ↔ AtCoder ID |
| `atcoder_sync` | AtCoder ID ごとの取得済み提出時刻（差分取得用） |
| `atcoder_ac_problems` | AC 済み問題と初 AC 時刻 |
| `bot_settings` | 週間通知の ON/OFF、リマインド対象 |
| `weekly_reports` | 週間通知の本文と送信済みフラグ |
| `contest_reminders` | リマインド送信済みのコンテスト |

## 事前準備（Discord）

1. [Discord Developer Portal](https://discord.com/developers/applications) でアプリと Bot を作成し、トークンを控える
2. **Bot > Privileged Gateway Intents** で **MESSAGE CONTENT INTENT** を ON
3. OAuth2 > URL Generator で `bot` スコープ、権限は「メッセージを送信」「メッセージ履歴を読む」「チャンネルを見る」を付けてサーバーに招待
4. Discord の開発者モードを ON にし、通知先チャンネルを右クリック →「ID をコピー」

## Google Cloud VM で常時稼働させる

### 1. VM を作成

Google Cloud Console → Compute Engine → VM インスタンス → 「インスタンスを作成」

- マシンタイプ: `e2-micro`（無料枠の対象リージョン: `us-west1` / `us-central1` / `us-east1`）
- ブートディスク: Debian 12 または Ubuntu 24.04 LTS（標準永続ディスク 30GB まで無料枠）
- ファイアウォール: 受信ポートを開ける必要はありません（Bot は外向き通信のみ）

### 2. GitHub から取得できるようにする（デプロイキー）

リポジトリは非公開なので、VM 専用の読み取り専用キーを登録します。Console の「SSH」ボタンで VM に入り、以下を実行します。

```bash
sudo apt-get update && sudo apt-get install -y git
ssh-keygen -t ed25519 -f ~/.ssh/ishikita_deploy -N "" -C "isikitabot-vm"
cat >> ~/.ssh/config <<'CONF'
Host github.com
    IdentityFile ~/.ssh/ishikita_deploy
    IdentitiesOnly yes
CONF
chmod 600 ~/.ssh/config
cat ~/.ssh/ishikita_deploy.pub      # 表示された 1 行をコピー
```

GitHub のリポジトリ → **Settings → Deploy keys → Add deploy key** に貼り付けます
（タイトルは `GCE VM` など。**Allow write access はチェックしない**）。

```bash
ssh -T git@github.com               # 初回は yes。"successfully authenticated" と出れば OK
```

### 3. セットアップ

```bash
git clone git@github.com:Shou3377/Ishikita.git IsikitaBot
cd IsikitaBot
bash deploy/setup.sh          # 初回は .env を作って止まる
nano .env                     # DISCORD_TOKEN と CHANNEL_ID を記入
bash deploy/setup.sh          # 再実行すると systemd に登録されて起動する
```

`setup.sh` は Python 仮想環境（`.venv`）を作り、`deploy/isikitabot.service` を systemd に登録します。
これで VM の再起動やクラッシュ時にも自動で起動し直します。
Bot プロセスは一般ユーザー権限で動き、書き込めるのは `data/` だけに制限しています（`DB_PATH` を `data/` の外に変える場合は、ユニットの `ReadWritePaths` も変更してください）。

### 4. 運用コマンド

```bash
sudo systemctl status isikitabot     # 状態確認
journalctl -u isikitabot -f          # ログを追う
journalctl -u isikitabot --since today
sudo systemctl restart isikitabot    # 再起動
sudo systemctl stop isikitabot       # 停止
bash deploy/update.sh                # git pull → 依存更新 → 再起動
```

### 旧バージョンからの移行（VM に旧版の clone がある場合）

手順 2 のデプロイキーを登録してから、既存のフォルダで以下を実行します。
リポジトリを作り直して履歴が変わったため、`git pull` ではなく `reset` で合わせます
（`.env` と DB は git 管理外なので消えません）。

```bash
sudo systemctl stop isikitabot 2>/dev/null   # 旧 Bot を動かしていれば止める
cd ~/IsikitaBot
git remote set-url origin git@github.com:Shou3377/Ishikita.git
git fetch origin
git reset --hard origin/main
mkdir -p data && [ -f user_data.db ] && mv user_data.db data/user_data.db
bash deploy/setup.sh
```

旧版を `nohup python main.py &` や `screen` などで動かしていた場合は、そのプロセスも止めてください
（二重起動すると通知が重複します）。

### バックアップ

DB は 1 ファイルなので、定期的にコピーしておくと安心です。

```bash
sqlite3 data/user_data.db ".backup data/backup-$(date +%F).db"   # sqlite3 は apt で導入
```

## ローカルでの開発

```bash
python -m venv .venv
.venv\Scripts\activate          # Windows (macOS/Linux は source .venv/bin/activate)
pip install -r requirements.txt
copy .env.example .env          # 中身を記入 (テスト用サーバー/チャンネル推奨)
python -m isikitabot
```

テスト:

```bash
python -m unittest discover -s tests -t . -v
```
