#!/usr/bin/env bash
# デモ一括実行スクリプト:
#   1. 2 つの Web サービス(商品カタログ / 在庫管理)を起動
#   2. それぞれにサンプルデータを登録
#   3. MCP-Application を起動(引数なしならプロンプトに入る。引数があればその依頼を実行)
#
# LLM の API キーが必須です(未設定の場合は 3. で設定方法を案内して終了します)。
#
# 使い方:
#   ./run_demo.sh                                  # チャットのプロンプトに入る
#   ./run_demo.sh "1万円以上の商品が欲しい"           # 単発の依頼
#   ./run_demo.sh "在庫が10個以上ある製品を教えて" "マウスを5個入庫して"
#   PORT=9000 INVENTORY_PORT=9001 ./run_demo.sh
#   MCP_LOG_FILE=logs/demo.log ./run_demo.sh          # トレースログの出力先を変える
#
# 全モジュール(Web サービス x2 / MCP サーバー x2 / MCP-Application)のリクエスト・
# レスポンスと LLM との往復は 1 つのログファイル($MCP_LOG_FILE)に記録される。
# 読むとき: python Shared-Logging/show_trace.py --last 1 --full
#
# API キーは .env に書くか export する(詳細は README 「API キーの設定方法」):
#   cp .env.example .env
#   MCP_ENV_FILE=~/secrets/mcp.env ./run_demo.sh   # 別の場所の .env を使う場合

set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT_DIR"

if [[ -x "$ROOT_DIR/.venv/bin/python" ]]; then
  PYTHON="$ROOT_DIR/.venv/bin/python"
else
  PYTHON="$(command -v python3)"
fi

PORT="${PORT:-8765}"
INVENTORY_PORT="${INVENTORY_PORT:-8766}"
export CATALOG_API_BASE_URL="http://127.0.0.1:${PORT}"
export INVENTORY_API_BASE_URL="http://127.0.0.1:${INVENTORY_PORT}"

# 全プロセスで同じログファイルに追記する(子プロセスにも引き継がれる)
export MCP_LOG_FILE="${MCP_LOG_FILE:-$ROOT_DIR/logs/mcp-trace.log}"
if [[ "${MCP_LOG_FILE}" != "off" ]]; then
  mkdir -p "$(dirname "$MCP_LOG_FILE")"
fi

PIDS=()
cleanup() {
  for pid in "${PIDS[@]:-}"; do
    if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null; then
      kill "$pid" 2>/dev/null || true
      wait "$pid" 2>/dev/null || true
    fi
  done
}
trap cleanup EXIT

start_service() {  # 名前 / モジュール / ディレクトリ / ポート
  local label="$1" module="$2" app_dir="$3" port="$4"
  "$PYTHON" -m uvicorn "$module" --host 127.0.0.1 --port "$port" --app-dir "$app_dir" --log-level warning &
  PIDS+=("$!")
  local base_url="http://127.0.0.1:${port}"
  for _ in $(seq 1 40); do
    if curl -sf "${base_url}/health" >/dev/null; then
      echo "${label} を起動しました (OpenAPI: ${base_url}/docs)"
      return 0
    fi
    sleep 0.25
  done
  echo "${label} の起動に失敗しました"
  exit 1
}

echo "=== 0. トレースログ ==="
echo "全モジュールのリクエスト・レスポンスを記録: ${MCP_LOG_FILE}"
echo

echo "=== 1. Web サービスを 2 つ起動 ==="
start_service "商品カタログ" "product_app.main:app" "Product-Web-Service" "$PORT"
start_service "在庫管理" "inventory_app.main:app" "Inventory-Web-Service" "$INVENTORY_PORT"
echo

echo "=== 2. サンプルデータを登録 ==="
"$PYTHON" Product-Web-Service/seed_data.py --reset
"$PYTHON" Inventory-Web-Service/seed_data.py --reset
echo

echo "=== 3. MCP-Application (2 つの MCP サーバーに接続) ==="
"$PYTHON" MCP-Application/app.py "$@"

echo
echo "=== 4. ログの確認 ==="
echo "直前の依頼の流れ: $PYTHON Shared-Logging/show_trace.py --last 1"
echo "本文も見る     : $PYTHON Shared-Logging/show_trace.py --last 1 --full"
echo "集計         : $PYTHON Shared-Logging/show_trace.py --stats"
