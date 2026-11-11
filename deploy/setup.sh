#!/usr/bin/env bash
# VM (Debian / Ubuntu) の初回セットアップ. リポジトリ直下で `bash deploy/setup.sh` を実行する.
set -euo pipefail

cd "$(dirname "$0")/.."
APP_DIR="$(pwd)"
APP_USER="$(id -un)"

echo "==> パッケージをインストール"
sudo apt-get update -y
sudo apt-get install -y python3 python3-venv git

echo "==> Python 仮想環境を作成"
python3 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -r requirements.txt

mkdir -p data
chmod 700 data
if [ ! -f .env ]; then
    cp .env.example .env
    chmod 600 .env
    echo "!! .env を作成しました. DISCORD_TOKEN と CHANNEL_ID を書き込んでから再実行してください:"
    echo "   nano $APP_DIR/.env"
    exit 1
fi

chmod 600 .env  # トークンを他のユーザーから読めないようにする

echo "==> systemd に登録"
sed -e "s|__USER__|$APP_USER|g" -e "s|__DIR__|$APP_DIR|g" deploy/isikitabot.service \
    | sudo tee /etc/systemd/system/isikitabot.service > /dev/null
sudo systemctl daemon-reload
sudo systemctl enable --now isikitabot
sudo systemctl restart isikitabot

echo "==> 完了. 状態確認: sudo systemctl status isikitabot / ログ: journalctl -u isikitabot -f"
