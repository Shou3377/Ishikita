#!/usr/bin/env bash
# 最新版に更新して再起動する. リポジトリ直下で `bash deploy/update.sh` を実行する.
set -euo pipefail

cd "$(dirname "$0")/.."
git pull --ff-only
.venv/bin/pip install -r requirements.txt
sudo systemctl restart isikitabot
sleep 3
sudo systemctl --no-pager status isikitabot | head -n 5
