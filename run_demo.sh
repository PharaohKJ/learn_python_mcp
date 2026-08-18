#!/usr/bin/env bash
# デモ一括実行スクリプト:
#   1. Web サービス(FastAPI)を起動
#   2. サンプルデータを登録
#   3. MCP-Client から自然言語で問い合わせ(既定: 「1万円以上の商品が欲しい」)
#
# 使い方:
#   ./run_demo.sh
#   ./run_demo.sh "5万円以下のパソコンが欲しい" "タグの一覧を教えて"
#   PORT=9000 ./run_demo.sh

set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT_DIR"

if [[ -x "$ROOT_DIR/.venv/bin/python" ]]; then
  PYTHON="$ROOT_DIR/.venv/bin/python"
else
  PYTHON="$(command -v python3)"
fi

PORT="${PORT:-8765}"
BASE_URL="http://127.0.0.1:${PORT}"
export CATALOG_API_BASE_URL="$BASE_URL"

QUESTIONS=("$@")
if [[ ${#QUESTIONS[@]} -eq 0 ]]; then
  QUESTIONS=("1万円以上の商品が欲しい")
fi

echo "=== 1. Web サービスを起動 (${BASE_URL}) ==="
"$PYTHON" -m uvicorn app.main:app --host 127.0.0.1 --port "$PORT" --app-dir WebService --log-level warning &
SERVER_PID=$!
cleanup() {
  if kill -0 "$SERVER_PID" 2>/dev/null; then
    kill "$SERVER_PID" 2>/dev/null || true
    wait "$SERVER_PID" 2>/dev/null || true
  fi
}
trap cleanup EXIT

for _ in $(seq 1 40); do
  if curl -sf "${BASE_URL}/health" >/dev/null; then
    break
  fi
  sleep 0.25
done
curl -sf "${BASE_URL}/health" >/dev/null || { echo "Web サービスの起動に失敗しました"; exit 1; }
echo "起動しました (OpenAPI: ${BASE_URL}/docs)"
echo

echo "=== 2. サンプルデータを登録 ==="
"$PYTHON" WebService/seed_data.py --reset
echo

echo "=== 3. MCP-Client から自然言語で問い合わせ ==="
"$PYTHON" MCP-Client/client.py "${QUESTIONS[@]}"
