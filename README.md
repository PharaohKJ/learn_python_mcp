# learn_python_mcp — 2 つの REST API × 2 つの MCP サーバー × チャットアプリ

MCP(Model Context Protocol) の可能性を検証するためのサンプル一式です。**起動するとプロンプトに入り、自然言語で書いた依頼を LLM が解釈して、適切な MCP サーバーのツールを選んで実行します。**

## 構成と役割分担

| ディレクトリ | 役割 | MCP 仕様上のロール |
| --- | --- | --- |
| `MCP-Application/` | チャットの入口。`.env` 読み込み・LLM 呼び出し・**複数の MCP クライアントの管理**・ツールの振り分け | **Host**(アプリ本体) |
| `MCP-Client/` | **MCP サーバー 1 台との接続**・ツール一覧の取得・ツール呼び出しだけを行う汎用ライブラリ(LLM を一切知らない) | **Client**(1 接続 = 1 インスタンス) |
| `Product-MCP-Server/` | 商品カタログ REST API をラップした MCP サーバー(ツール 12 個) | Server |
| `Product-Web-Service/` | 商品・タグを CRUD する REST API over JSON | サーバーがラップする外部サービス |
| `Inventory-MCP-Server/` | 在庫管理 REST API をラップした MCP サーバー(ツール 10 個) | Server |
| `Inventory-Web-Service/` | 製品の在庫数と変動履歴を扱う REST API over JSON | サーバーがラップする外部サービス |
| `Shared-Logging/` | **全モジュール共通のトレースログ**。リクエスト・レスポンスを 1 つのファイルに記録し、読むためのビューアも提供 | (MCP の外側) |

```
                                       +-- MCP-Client #1 --(stdio)--> Product-MCP-Server ---(REST/JSON)--> Product-Web-Service --> SQLite
[ユーザー] --自然言語--> MCP-Application --+
     ^                    |              +-- MCP-Client #2 --(stdio)--> Inventory-MCP-Server -(REST/JSON)--> Inventory-Web-Service --> SQLite
     |                    |
     +----回答------------+--function calling--> LLM API (Anthropic / OpenAI)
```

ポイント:

- **`MCP-Client` は 1 サーバーにつき 1 インスタンス**。`MCP-Application` が 2 つ(以上)のインスタンスを持ち、`tool_router.py` が全サーバーのツールを 1 つのカタログにまとめて LLM に渡します。ツール名は `product__search_products` / `inventory__adjust_stock` のように **サーバー名を接頭辞**にして衝突を避け、呼び出しは元のツール名へ戻して該当サーバーへ送ります。
- 自然言語の解釈はすべて LLM に任せています。**LLM の API キーは必須**で、キー無しで動くルールベースの代替実装は意図的に持っていません(MCP サーバーと LLM でどこまでできるかを検証するため)。
- MCP は stdio トランスポートなので、**MCP サーバーは Application が子プロセスとして起動**します(常駐は Web サービスだけ)。
- 上の矢印すべて(LLM との往復も含む)が **1 つのログファイルに時系列で記録**されます。詳細は「[ログ(モジュール連携の記録)](#ログモジュール連携の記録)」を参照。

## ディレクトリ構成

```
.
├── MCP-Application/           # ① チャットアプリ(Host)
│   ├── app.py                 #   起動するとプロンプト。/tools /servers /reset などのコマンド
│   ├── servers.py             #   接続する MCP サーバーの定義(スクリプト・環境変数・説明)
│   ├── tool_router.py         #   複数サーバーのツールを束ねて振り分ける
│   ├── llm_agent.py           #   LLM(function calling) にツールを渡し、会話履歴を保持する
│   ├── env_config.py          #   `.env` から API キーなどを読み込む
│   └── tests/                 #   ツール振り分け・LLM 往復(モック)・通しテスト
├── MCP-Client/                # ② 汎用 MCP クライアント(Client)
│   ├── mcp_client.py          #   ServerSpec / MCPClient / connect / connect_all
│   ├── sync_client.py         #   同期コードから使うためのブリッジ(SyncMCPSession)
│   └── tests/                 #   2 台同時接続・ツール一覧・呼び出しの振り分け
├── Product-MCP-Server/
│   ├── server.py              # ③ 商品カタログ REST をラップした MCP サーバー(ツール 12 個)
│   └── tests/                 #   MCP 経由のエンドツーエンドテスト
├── Product-Web-Service/       # ④ 商品・タグの REST API
│   ├── product_app/           #   main / database / models / schemas / crud / routers
│   ├── seed_data.py           #   サンプルデータ登録(商品 16 件・タグ 12 件)
│   └── tests/
├── Inventory-MCP-Server/
│   ├── server.py              # ⑤ 在庫管理 REST をラップした MCP サーバー(ツール 10 個)
│   └── tests/
├── Inventory-Web-Service/     # ⑥ 在庫数・変動履歴の REST API
│   ├── inventory_app/         #   main / database / models / schemas / crud / routers
│   ├── seed_data.py           #   サンプルデータ登録(在庫 16 件・変動履歴 52 件)
│   └── tests/
├── Shared-Logging/             # ⑧ 全モジュール共通のトレースログ
│   ├── trace_log.py            #   記録の本体(JSON Lines を 1 ファイルに追記 / trace の伝播)
│   ├── fastapi_trace.py        #   Web サービス用の HTTP ミドルウェア
│   ├── mcp_trace.py            #   MCP サーバー用のミドルウェア(ツール関数は無改造)
│   ├── show_trace.py           #   ログを時系列で読むビューア(--full / --stats)
│   └── tests/
├── logs/                       # ログの既定出力先(git 管理外)
├── conftest.py                 # テスト中はログを一時ファイルに逃がす
├── .env.example               # API キー設定のサンプル(コピーして .env を作る)
├── run_demo.sh                # デモ一括実行(2 サービス起動 → サンプル登録 → チャット)
└── requirements.txt
```

Python パッケージ名を `product_app` / `inventory_app` と分けているのは、2 つの Web サービスを同じプロセス(pytest など)で import しても衝突させないためです。

## データモデル(正規化)

### 商品カタログ (`Product-Web-Service`)

| テーブル | 内容 |
| --- | --- |
| `products` | 商品ID (`id`)、商品名 (`name`)、商品詳細 (`description`)、値段 (`price`, 円) |
| `tags` | タグID、タグ名 (`name`, 一意)、説明 |
| `product_tags` | 商品とタグの多対多を表す中間テーブル (複合主キー・CASCADE 削除) |

例: 「ノートパソコン Pro 14 / 248,000円 / タグ: 機材, パソコン, 仕事」。

### 在庫管理 (`Inventory-Web-Service`)

| テーブル | 内容 |
| --- | --- |
| `inventory_items` | 在庫ID (`id`)、製品ID (`product_id`, 一意)、製品名 (`product_name`)、在庫数 (`quantity`) |
| `stock_movements` | 変動履歴: 在庫ID (`item_id`, CASCADE 削除)、増減数 (`delta`)、変動後の在庫数 (`quantity_after`)、理由 (`reason`)、備考、**変動日時** (`occurred_at`) |

在庫数は必ず変動履歴を経由して変わります(`POST /movements`)。`product_id` は商品カタログ側の商品 ID と対応させてあります(サンプルデータも同じ並び)。

## セットアップ

```bash
python3 -m venv .venv           # 既にある場合は不要
.venv/bin/pip install -r requirements.txt
cp .env.example .env            # 必須。API キーを書き込む
```

`.env` は git 管理外(`.gitignore` 済み)です。**API キーがないとアプリケーションは起動しません**(設定方法を案内して終了します)。詳細は「API キーの設定方法」を参照してください。

## 最短のデモ実行

```bash
./run_demo.sh          # 2 つの Web サービスを起動 → サンプルデータ登録 → チャットのプロンプト
```

実行例(引数なしで起動すると対話モード):

```
=== 1. Web サービスを 2 つ起動 ===
商品カタログ を起動しました (OpenAPI: http://127.0.0.1:8765/docs)
在庫管理 を起動しました (OpenAPI: http://127.0.0.1:8766/docs)

=== 2. サンプルデータを登録 ===
サンプルデータ登録完了: 新規商品 16 件
サンプルデータ登録完了: 新規在庫アイテム 16 件 / 新規変動履歴 52 件

=== 3. MCP-Application (2 つの MCP サーバーに接続) ===
設定を読み込みました: /path/to/learn_python_mcp/.env
MCP サーバー 2 台に接続しました (ツール合計 22 個 / 商品カタログ: 12 個 / 在庫管理: 10 個)
- 商品カタログ: ok (対象 Web サービス: http://127.0.0.1:8765, ツール 12 個)
- 在庫管理: ok (対象 Web サービス: http://127.0.0.1:8766, ツール 10 個)
やりたいことを自然言語で入力してください (/help でコマンド一覧、exit で終了)

あなた> ワイヤレスマウスの値段と在庫を教えて
  → LLM (openai/gpt-4o-mini) がツールを選択します
  → MCP ツール呼び出し: product__search_products({"keyword": "ワイヤレスマウス"})
  → MCP ツール呼び出し: inventory__search_inventory({"product_name": "ワイヤレスマウス"})

アシスタント>
ワイヤレスマウスの値段は4,980円です。現在の在庫は0個です。情報は商品カタログと在庫管理をもとにしています。

あなた> そのマウスを5個入庫して
  → LLM (openai/gpt-4o-mini) がツールを選択します
  → MCP ツール呼び出し: inventory__adjust_stock({"product_id": 5, "product_name": "ワイヤレスマウス", "delta": 5, "reason": "入庫"})

アシスタント>
ワイヤレスマウスを5個入庫しました。現在の在庫は5個です。
```

1 つの依頼で **2 つの MCP サーバーを続けて呼ぶ**ところ、会話の文脈(「そのマウス」)を引き継ぐところが確認できます。回答の文面は LLM が生成するので実行ごとに変わります。

引数を渡すと単発の依頼として処理して終了します。

```bash
./run_demo.sh "1万円以上の商品が欲しい" "在庫が10個以上ある製品を教えて"
PORT=9000 INVENTORY_PORT=9001 ./run_demo.sh      # ポートを変える
```

依頼の例:

- 商品カタログ: 「1万円以上の商品が欲しい」「5万円以下のパソコン」「一番高い商品は？」「タグの一覧を教えて」「ミニ三脚を3000円で登録して」
- 在庫管理: 「在庫が10個以上ある製品を教えて」「在庫切れの製品は？」「マウスを5個入庫して」「昨日の在庫変動を教えて」「2026-08-01 から 2026-08-10 までの入出庫履歴」
- 両方: 「1万円以上の商品の在庫状況を教えて」「在庫が少ない商品の値段を知りたい」

## 個別に動かす

### ① 商品カタログ Web サービス

```bash
.venv/bin/python -m uvicorn product_app.main:app --app-dir Product-Web-Service --port 8765 --reload
.venv/bin/python Product-Web-Service/seed_data.py --reset      # サンプルデータ登録
open http://127.0.0.1:8765/docs                                # Swagger UI
```

| メソッド | パス | 説明 |
| --- | --- | --- |
| GET | `/products` | 検索・一覧。`q` / `min_price` / `max_price` / `tag`(複数可) / `match_all_tags` / `sort` / `limit` / `offset` |
| POST | `/products` | 登録。`{"name","description","price","tags":["機材","パソコン"]}`(未知タグは自動作成) |
| GET/PUT/DELETE | `/products/{id}` | 取得 / 部分更新(`tags` を渡すと置き換え) / 削除 |
| GET/POST | `/tags` | タグの一覧・登録 |
| GET/PUT/DELETE | `/tags/{id}` | タグの取得・更新・削除 |
| GET | `/health`, `/stats` | ヘルスチェック、統計(件数・最安・最高・平均) |

### ② 在庫管理 Web サービス

```bash
.venv/bin/python -m uvicorn inventory_app.main:app --app-dir Inventory-Web-Service --port 8766 --reload
.venv/bin/python Inventory-Web-Service/seed_data.py --reset
open http://127.0.0.1:8766/docs
```

| メソッド | パス | 説明 |
| --- | --- | --- |
| GET | `/items` | 在庫の検索・一覧。`product_id` / `product_name`(部分一致) / `min_quantity`(〜個以上) / `max_quantity`(〜個以下) / `sort` / `limit` / `offset` |
| POST | `/items` | 在庫の新規登録。`{"product_id","product_name","quantity","note"}`(`product_id` 重複は 409) |
| GET/PUT/DELETE | `/items/{id}` | 取得 / 製品名の更新 / 削除(履歴も CASCADE 削除) |
| GET | `/items/{id}/movements` | その製品の変動履歴 |
| POST | `/movements` | **在庫の増減**。`{"product_id","product_name","delta","reason","note","occurred_at"}`。`delta` は入庫が正・出庫が負。未登録の `product_id` は自動登録、在庫が負になる場合と製品名不一致は 409、`delta=0` は 422 |
| GET | `/movements` | 変動履歴の検索。`product_id` / `product_name` / `min_delta` / `max_delta` / `reason` / **`date_from` / `date_to`**(`YYYY-MM-DD` か ISO8601。日付のみの `date_to` はその日を含む) / `sort` / `limit` / `offset` |
| GET | `/health`, `/stats` | ヘルスチェック、統計(在庫件数・総在庫数・履歴件数・最小/最大在庫・在庫切れ件数) |

在庫数を直接書き換えるエンドポイントは意図的にありません(**履歴が必ず残る**ようにするため)。日時はすべて **UTC** で保存・比較し、応答もオフセットなしの UTC の ISO 文字列で返します(SQLite に合わせた割り切り)。`date_from` / `date_to` に `YYYY-MM-DD` を渡したときの「その日」も UTC 基準です。

```bash
curl "http://127.0.0.1:8766/items?min_quantity=10&sort=quantity_desc" | jq
curl -X POST http://127.0.0.1:8766/movements -H 'content-type: application/json' \
  -d '{"product_id":5,"product_name":"ワイヤレスマウス","delta":-2,"reason":"出荷"}'
curl "http://127.0.0.1:8766/movements?date_from=2026-08-01&date_to=2026-08-18" | jq
```

### ③ MCP サーバー

どちらも stdio トランスポートで、通常は `MCP-Application` が子プロセスとして起動します。単体で起動する場合:

```bash
CATALOG_API_BASE_URL=http://127.0.0.1:8765   .venv/bin/python Product-MCP-Server/server.py
INVENTORY_API_BASE_URL=http://127.0.0.1:8766 .venv/bin/python Inventory-MCP-Server/server.py
```

商品カタログのツール(12 個):

| ツール | 説明 |
| --- | --- |
| `search_products` | 条件検索。`keyword` / `min_price` / `max_price` / `tags` / `match_all_tags` / `sort` / `limit` / `offset` |
| `get_product` / `create_product` / `update_product` / `delete_product` | 商品の CRUD |
| `list_tags` / `get_tag` / `create_tag` / `update_tag` / `delete_tag` | タグの CRUD |
| `catalog_stats` / `health_check` | 統計、稼働確認 |

在庫管理のツール(10 個):

| ツール | 説明 |
| --- | --- |
| `search_inventory` | 在庫検索。`product_id` / `product_name` / `min_quantity` / `max_quantity` / `sort` / `limit` / `offset` |
| `adjust_stock` | 在庫の増減。`product_id` / `product_name` / `delta` / `reason` / `note` / `occurred_at` |
| `search_stock_movements` | 変動履歴の検索。`date_from` / `date_to` / `min_delta` / `max_delta` / `reason` など |
| `get_item_movements` | ある在庫の変動履歴 |
| `register_inventory_item` / `get_inventory_item` / `rename_inventory_item` / `delete_inventory_item` | 在庫アイテムの CRUD |
| `inventory_stats` / `health_check` | 統計、稼働確認 |

Claude Desktop などの既成の MCP ホストに登録する場合の設定例(この場合 `MCP-Application` は不要です):

```json
{
  "mcpServers": {
    "product-catalog": {
      "command": "/absolute/path/to/learn_python_mcp/.venv/bin/python",
      "args": ["/absolute/path/to/learn_python_mcp/Product-MCP-Server/server.py"],
      "env": { "CATALOG_API_BASE_URL": "http://127.0.0.1:8765" }
    },
    "product-inventory": {
      "command": "/absolute/path/to/learn_python_mcp/.venv/bin/python",
      "args": ["/absolute/path/to/learn_python_mcp/Inventory-MCP-Server/server.py"],
      "env": { "INVENTORY_API_BASE_URL": "http://127.0.0.1:8766" }
    }
  }
}
```

### ④ MCP-Application (チャットアプリ)

```bash
export CATALOG_API_BASE_URL=http://127.0.0.1:8765
export INVENTORY_API_BASE_URL=http://127.0.0.1:8766
.venv/bin/python MCP-Application/app.py                        # プロンプトに入る
.venv/bin/python MCP-Application/app.py "在庫切れの製品は？"      # 単発の依頼
.venv/bin/python MCP-Application/app.py --list-tools           # 接続先とツールの一覧
.venv/bin/python MCP-Application/app.py --server inventory     # 在庫管理サーバーだけに接続
.venv/bin/python MCP-Application/app.py --debug                # MCP サーバーのログも表示
```

プロンプトで使えるコマンド:

| 入力 | 動作 |
| --- | --- |
| `/tools` | 接続中の MCP サーバーが公開しているツールの一覧 |
| `/servers` | 各 MCP サーバーとラップ先 Web サービスの状態 |
| `/reset` | 会話履歴を消して最初から話す |
| `/help` | ヘルプ |
| `exit`, `quit`, Ctrl-D | 終了 |

主なオプション: `--server`(複数指定可) / `--product-api-base-url` / `--inventory-api-base-url` / `--env-file` / `--quiet`(ツール呼び出しログを隠す) / `--debug`。

### ⑤ MCP-Client をライブラリとして使う

`MCP-Client` は LLM を知らないので、自分のアプリから直接使えます。

```python
import sys; sys.path.insert(0, "MCP-Client")
import asyncio
from mcp_client import ServerSpec, connect, connect_all

product = ServerSpec(name="product", script="Product-MCP-Server/server.py",
                     title="商品カタログ", env={"CATALOG_API_BASE_URL": "http://127.0.0.1:8765"})
inventory = ServerSpec(name="inventory", script="Inventory-MCP-Server/server.py",
                       title="在庫管理", env={"INVENTORY_API_BASE_URL": "http://127.0.0.1:8766"})

async def main():
    async with connect(product) as client:                 # 1 サーバーだけ
        print(client.tool_names)
        print(await client.call("search_products", {"min_price": 10000}))

    async with connect_all([product, inventory]) as clients:  # 複数サーバー
        for client in clients:
            print(client.name, len(client.tools), await client.call("health_check"))

asyncio.run(main())
```

同期コードからは `sync_client.SyncMCPSession` を使います(テストでも利用しています)。

```python
from sync_client import SyncMCPSession

with SyncMCPSession([product, inventory]) as session:
    session.call("search_inventory", {"min_quantity": 10}, server="inventory")
    session.client("product").tool_names
```

## ログ(モジュール連携の記録)

研究目的で「どのモジュールがどう連携したのか」を後から追えるように、**全プロセスが 1 つのログファイルに追記**します。記録されるのは次の 4 層です。

1. **LLM との往復**(送った依頼とツール一覧、選ばれたツール、回答、トークン数)
2. **MCP ツール呼び出し**(クライアント側 = どの接続に何を渡したか / サーバー側 = 何を受け取って何を返したか)
3. **MCP サーバー → Web サービスの REST 呼び出し**(URL・クエリ・ボディ・ステータス・応答本文)
4. **Web サービスが受けた HTTP リクエストと返したレスポンス**

### 使い方(出力先の指定)

出力先は **環境変数 `MCP_LOG_FILE`**、または Application の **`--log-file`** で指定します(既定は `logs/mcp-trace.log`)。

```bash
./run_demo.sh "1万円以上の商品が欲しい"                    # 既定の logs/mcp-trace.log に記録
MCP_LOG_FILE=logs/exp-001.log ./run_demo.sh "..."          # 実験ごとにファイルを分ける
MCP_LOG_LEVEL=DEBUG MCP_LOG_MAX_CHARS=20000 ./run_demo.sh  # LLM への送信内容も全文記録
MCP_LOG_FILE=off ./run_demo.sh                             # ログを取らない

# 各モジュールを個別に起動する場合も同じファイルを渡すだけ
MCP_LOG_FILE=$PWD/logs/exp-001.log .venv/bin/python -m uvicorn product_app.main:app --app-dir Product-Web-Service --port 8765
MCP_LOG_FILE=$PWD/logs/exp-001.log .venv/bin/python MCP-Application/app.py "在庫切れの製品は？"
.venv/bin/python MCP-Application/app.py --log-file logs/exp-002.log "..."
```

`MCP-Application` は決定したパスを環境変数に書き戻すので、**子プロセスとして起動される MCP サーバーには自動で引き継がれます**(Web サービスは別に起動するので、`run_demo.sh` が同じ値を export して揃えています)。

### 読み方

```bash
.venv/bin/python Shared-Logging/show_trace.py --last 1          # 直前の依頼 1 件の流れ
.venv/bin/python Shared-Logging/show_trace.py --last 1 --full   # リクエスト/レスポンス本文も
.venv/bin/python Shared-Logging/show_trace.py --trace 3f2a1b    # trace ID で絞る
.venv/bin/python Shared-Logging/show_trace.py --stats           # モジュール別・イベント別の件数と遅い操作
.venv/bin/python Shared-Logging/show_trace.py --component mcp-application --event llm
tail -f logs/mcp-trace.log | jq -c '{ts,component,event,target}'   # 生の JSON を追いかける
```

表示例(1 依頼 = 1 trace。ひとつのツール呼び出しが 4 層を貫くのが見えます):

```
=== trace 60160a8e8a8ac710 | 2026-08-22T04:35:57.316Z | mcp-application, product-mcp-server, product-web-service
=== 依頼: 1万円以上の商品が欲しい
04:35:57.316 [mcp-application     ] → turn.request user "1万円以上の商品が欲しい"
04:35:57.317 [mcp-application     ]   → llm.request openai/gpt-4o-mini
04:35:57.317 [mcp-application     ]   ← llm.response openai/gpt-4o-mini "tool_calls" 812.4ms
04:35:57.317 [mcp-application     ]   → mcp.call.request product/search_products
04:35:57.318 [product-mcp-server  ]     → mcp.server.request tools/call search_products
04:35:57.318 [product-mcp-server  ]       → rest.request GET /products
04:35:57.321 [product-web-service ]         → web.request GET /products
04:35:57.327 [product-web-service ]         ← web.response GET /products "200" 6.1ms
04:35:57.329 [product-mcp-server  ]       ← rest.response GET /products "200" 11.0ms
04:35:57.330 [product-mcp-server  ]     ← mcp.server.response tools/call search_products 12.1ms
04:35:57.330 [mcp-application     ]   ← mcp.call.response product/search_products 11.9ms
04:35:57.331 [mcp-application     ]   → llm.request openai/gpt-4o-mini
04:35:57.930 [mcp-application     ]   ← llm.response openai/gpt-4o-mini "stop" 599.2ms
04:35:57.930 [mcp-application     ] ← turn.response user 1213.7ms
```

### 形式(1 行 1 イベントの JSON Lines)

```json
{"ts":"2026-08-22T04:35:57.318Z","component":"product-mcp-server","event":"rest.request",
 "trace":"60160a8e8a8ac710","span":"d25353f3","parent":"a001d907","pid":64871,
 "target":"GET /products","data":{"url":"http://127.0.0.1:8765/products","params":[["min_price",10000]]}}
```

| フィールド | 意味 |
| --- | --- |
| `ts` | UTC の ISO8601(ミリ秒) |
| `component` | どのモジュールが書いたか(`mcp-application` / `product-mcp-server` / `product-web-service` / `inventory-*` / `*-seed`) |
| `event` | `<種別>.request` / `.response` / `.error` の対 |
| `trace` | **ユーザーの 1 依頼に対して発番される ID**。モジュールを越えて伝播される |
| `span` / `parent` | 1 操作の ID と呼び出し元の ID(入れ子を表す) |
| `elapsed_ms` | 所要時間(レスポンス行にだけ付く) |
| `target` | 対象(`GET /products`, `product/search_products`, `openai/gpt-4o-mini` など) |
| `summary` | 1 行要約(依頼文、ステータス、エラーメッセージ) |
| `data` | リクエスト/レスポンスの中身(引数・ボディ・本文・トークン数など) |

主なイベント:

| イベント | 書くモジュール | 内容 |
| --- | --- | --- |
| `component.start` | 全部 | プロセス起動(ログファイル・DB URL・ラップ先 URL) |
| `turn.*` | MCP-Application | ユーザーの依頼 1 件と最終回答 |
| `llm.*` | MCP-Application | LLM へのリクエスト(メッセージ数・ツール数・直前のメッセージ)と応答(選んだツール・回答文・`usage`) |
| `mcp.connect` | MCP-Client | 接続と取得したツール一覧 |
| `mcp.call.*` | MCP-Client | ツール呼び出し(引数)と結果 |
| `mcp.server.*` | MCP サーバー | 受信した MCP リクエスト(`initialize` / `tools/list` / `tools/call`)と応答 |
| `rest.*` | MCP サーバー | ラップ先 Web サービスへの HTTP 呼び出しと応答 |
| `web.*` | Web サービス | 受けた HTTP リクエストと返したレスポンス |
| `seed.done` | seed スクリプト | サンプルデータ登録後の件数(実験時のデータ状態の記録) |

### trace の伝播(ここが設計の中身)

```
MCP-Application   new_trace() で 1 依頼に ID を発番
   │ MCP の _meta {"traceId", "parentSpanId"}      ← MCP-Client が付与
   ▼
MCP サーバー      ミドルウェアが ctx.meta から引き継ぐ
   │ HTTP ヘッダ X-Trace-Id / X-Parent-Span-Id
   ▼
Web サービス      ミドルウェアがヘッダから引き継ぐ(レスポンスにも X-Trace-Id を返す)
```

この仕組みのおかげで `grep <trace ID> logs/mcp-trace.log` だけで 1 依頼分の全モジュールの動きが揃います。プロセス内の入れ子は `contextvars` で追っているので、ツール関数に引数を追加する必要はありません(22 個のツール関数は無改造です)。

### 設計上の判断と制約

- **標準の `logging` + 追記モードの `FileHandler`** を使っています。POSIX では `O_APPEND` で開いたファイルへの 1 回の `write` は事実上アトミックなので、**1 イベント = 1 行 = 1 write** に収める限り複数プロセスが同じファイルに追記しても行が混ざりません(専用のログ収集プロセスや `SocketHandler` は不要と判断しました)。テストで 3 プロセス同時追記を検証しています。
- その前提を守るため、`data` は `MCP_LOG_MAX_CHARS`(既定 2000 文字)で**必ず切り詰め**ます(切り詰めた場合は `{"_truncated": 元の長さ, "text": 先頭 N 文字}`)。全文を残したい実験ではこの値を大きくしてください。
- **API キーなどの秘密は記録しません**。HTTP ヘッダ自体を記録しない上で、`api_key` / `authorization` / `token` / `secret` / `password` を含むキー名の値を `***` にし、LLM のキーは実値でも置換します。
- ログを有効にするのは各プロセスの起動時の `trace_log.setup(<モジュール名>)` だけです。**ライブラリとして使う `MCP-Client` は自分では `setup` しません**(記録するかどうかの判断は Host の責務)。ただし trace の伝播だけはログ無効でも行われます。
- ローテーションはしていません(実験ごとに `MCP_LOG_FILE` を分ける想定)。`logs/` は `.gitignore` 済みです。
- pytest 実行中はルートの `conftest.py` が一時ファイルに向けるので、`logs/mcp-trace.log` は汚れません。
- 実装: `Shared-Logging/trace_log.py`(本体) / `fastapi_trace.py`(FastAPI ミドルウェア) / `mcp_trace.py`(MCP サーバーミドルウェア)。各モジュールは `sys.path` に `Shared-Logging` を追加して `import trace_log` しています。

## API キーの設定方法(`.env` / 環境変数)

API キーは **`.env` ファイル**か **環境変数**のどちらでも設定できます(`python-dotenv` を使用)。`.env` はコマンドを打ち直しても残るので普段はこちらが便利です。

### 1. `.env` ファイルに書く(推奨)

```bash
cp .env.example .env
```

`.env` の中身(使うプロバイダのどちらか片方でよい):

```dotenv
# Anthropic を使う場合
ANTHROPIC_API_KEY=sk-ant-xxxxxxxx
#ANTHROPIC_MODEL=claude-sonnet-4-5

# OpenAI(または OpenAI 互換 API)を使う場合
#OPENAI_API_KEY=sk-xxxxxxxx
#OPENAI_MODEL=gpt-4o-mini
#OPENAI_BASE_URL=http://127.0.0.1:11434/v1   # Ollama / LM Studio などに向ける場合

# Web サービス側の設定も書けます
#CATALOG_API_BASE_URL=http://127.0.0.1:8765
#INVENTORY_API_BASE_URL=http://127.0.0.1:8766
```

書いたら、そのまま実行するだけです(`export` は不要)。

```bash
./run_demo.sh
#=> 設定を読み込みました: /path/to/learn_python_mcp/.env
#=>   → LLM (anthropic/claude-sonnet-4-5) がツールを選択します
```

### 2. 環境変数で渡す

```bash
export ANTHROPIC_API_KEY=sk-ant-xxxxxxxx        # または OPENAI_API_KEY
.venv/bin/python MCP-Application/app.py "在庫切れの製品は？"
```

### 読み込みのルール

- 探索順(先に見つかったファイルの値を採用): `--env-file` / `MCP_ENV_FILE`(旧名 `CATALOG_ENV_FILE` も可)で指定したファイル → `MCP-Application/.env` → プロジェクトルートの `.env` → カレントディレクトリの `.env`
- **既に `export` されている環境変数は `.env` で上書きされません**(一時的な上書きはシェルの環境変数で行う)
- 読み込んだファイルは起動時に `設定を読み込みました: <パス>` と表示されます
- 実装は `MCP-Application/env_config.py`(`load_env_files()`)。キー取得時に `llm_agent.py` の `LLMConfig.from_env()` からも呼ばれます

```bash
.venv/bin/python MCP-Application/app.py --env-file ~/secrets/mcp.env "在庫を教えて"
MCP_ENV_FILE=~/secrets/mcp.env ./run_demo.sh
```

> `.env` は API キーを含むため `.gitignore` で除外しています(コミットされるのは `.env.example` だけ)。

キーが無い場合は次のように終了します。

```
LLM の API キーが必要です。ANTHROPIC_API_KEY か OPENAI_API_KEY を設定してください(.env に書くか export する。詳細は README の「API キーの設定方法」)。
```

## テスト

```bash
.venv/bin/python -m pytest -q
#=> 275 passed
```

| 対象 | 件数 | 内容 |
| --- | --- | --- |
| `Product-Web-Service/tests` | 43 | 商品・タグの CRUD、検索の境界値、バリデーション、中間テーブルの CASCADE |
| `Inventory-Web-Service/tests` | 67 | 在庫の CRUD、在庫増減と履歴、在庫数の境界値、**変動日付での検索**、在庫不足・製品名不一致の 409、シードデータ |
| `Product-MCP-Server/tests` | 21 | Web サービスを実起動し、MCP 経由でツールを呼ぶエンドツーエンド |
| `Inventory-MCP-Server/tests` | 40 | 同上(在庫管理側)。在庫増減・日付検索・業務エラーを MCP 越しに検証 |
| `MCP-Client/tests` | 21 | 2 台の MCP サーバーへの同時接続、ツール一覧、呼び出しの振り分け、エラー |
| `MCP-Application/tests` | 83 | `.env` 読み込み、ツール振り分け(`tool_router`)、LLM 往復(`httpx.MockTransport` でモック)、**LLM だけモックして 2 サービスを通す通しテスト** |

テストは LLM の API を呼びません(キー不要)。実 LLM の確認は `./run_demo.sh` で行います。

## 主な環境変数

| 変数 | 用途 | 既定値 |
| --- | --- | --- |
| `CATALOG_DATABASE_URL` | 商品カタログの DB 接続先 | `sqlite:///Product-Web-Service/data/catalog.db` |
| `CATALOG_API_BASE_URL` | Product-MCP-Server がラップする URL | `http://127.0.0.1:8000` |
| `CATALOG_API_TIMEOUT` | 同 HTTP タイムアウト(秒) | `10` |
| `INVENTORY_DATABASE_URL` | 在庫管理の DB 接続先 | `sqlite:///Inventory-Web-Service/data/inventory.db` |
| `INVENTORY_API_BASE_URL` | Inventory-MCP-Server がラップする URL | `http://127.0.0.1:8001` |
| `INVENTORY_API_TIMEOUT` | 同 HTTP タイムアウト(秒) | `10` |
| `ANTHROPIC_API_KEY` / `OPENAI_API_KEY` | **必須**。どちらか一方(`.env` でも可) | 未設定 |
| `ANTHROPIC_MODEL` / `OPENAI_MODEL` | 使用するモデル名 | `claude-sonnet-4-5` / `gpt-4o-mini` |
| `ANTHROPIC_BASE_URL` / `OPENAI_BASE_URL` | API のエンドポイント(互換 API 用) | 各社の既定 URL |
| `MCP_ENV_FILE` | 読み込む `.env` のパス(`--env-file` と同じ。旧名 `CATALOG_ENV_FILE`) | 未設定 |
| `MCP_LOG_FILE` | 全モジュール共通のトレースログの出力先(`off` で無効化) | `logs/mcp-trace.log` |
| `MCP_LOG_MAX_CHARS` | 1 イベントの `data` の上限文字数(超えた分は切り詰め) | `2000` |
| `MCP_LOG_LEVEL` | `DEBUG` にすると LLM に送ったメッセージ全体も記録 | `INFO` |
| `MCP_LOG_STDERR` | `1` にすると標準エラー出力にも同じ行を出す | 未設定 |

`run_demo.sh` は `PORT`(商品カタログ, 既定 8765) と `INVENTORY_PORT`(在庫管理, 既定 8766) を見ます。

## 使用しているライブラリ

FastAPI / uvicorn(Web サービス)、SQLAlchemy 2.0 + SQLite(永続化)、Pydantic(スキーマ)、MCP Python SDK(`mcp`, サーバー・クライアント両方)、httpx(HTTP クライアント / テストでの LLM モック)、python-dotenv(`.env` の読み込み)、pytest(テスト)。
