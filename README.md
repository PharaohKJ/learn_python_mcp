# learn_python_mcp — 商品カタログ REST API × MCP サーバー × MCP クライアント

MCP(Model Context Protocol) の可能性を検証するためのサンプル一式です。

1. **WebService** — 商品とタグを CRUD する REST API over JSON (FastAPI + SQLAlchemy + SQLite)
2. **MCP-Server** — 上記 Web サービスをラップした MCP サーバー (MCP Python SDK / stdio)
3. **MCP-Client** — MCP サーバーを使うクライアントアプリ。自然言語の質問に答える

```
[ユーザー] --自然言語--> MCP-Client --MCP(stdio)--> MCP-Server --REST/JSON--> WebService --> SQLite
```

## ディレクトリ構成

```
.
├── WebService/            # ① REST API over JSON
│   ├── app/
│   │   ├── main.py        #   FastAPI アプリ (ルーター登録・/health・/stats)
│   │   ├── database.py    #   DB 接続 (SQLite / CATALOG_DATABASE_URL で差し替え可)
│   │   ├── models.py      #   products / tags / product_tags(中間テーブル)
│   │   ├── schemas.py     #   Pydantic スキーマ
│   │   ├── crud.py        #   データアクセス層(検索・統計含む)
│   │   └── routers/       #   products.py / tags.py
│   ├── seed_data.py       #   サンプルデータ登録スクリプト
│   └── tests/             #   API のテスト
├── MCP-Server/
│   ├── server.py          # ② REST API をラップした MCP サーバー(ツール 12 個)
│   └── tests/             #   MCP 経由のエンドツーエンドテスト
├── MCP-Client/
│   ├── client.py          # ③ CLI クライアント(自然言語で質問)
│   ├── catalog_client.py  #   MCP サーバーへの接続ラッパ
│   ├── nl_agent.py        #   ルールベースの日本語解釈 + 回答整形
│   ├── llm_agent.py       #   LLM(function calling) でツールを選ぶ実装
│   └── tests/             #   自然言語解釈のテスト
├── run_demo.sh            # デモ一括実行(起動 → サンプル登録 → 自然言語で質問)
└── requirements.txt
```

## データモデル(正規化)

| テーブル | 内容 |
| --- | --- |
| `products` | 商品ID (`id`)、商品名 (`name`)、商品詳細 (`description`)、値段 (`price`, 円) |
| `tags` | タグID、タグ名 (`name`, 一意)、説明 |
| `product_tags` | 商品とタグの多対多を表す中間テーブル (複合主キー・CASCADE 削除) |

タグは複数付けられます。例: 「ノートパソコン Pro 14 / 248,000円 / タグ: 機材, パソコン, 仕事」。

## セットアップ

```bash
python3 -m venv .venv           # 既にある場合は不要
.venv/bin/pip install -r requirements.txt
```

## 最短のデモ実行

```bash
./run_demo.sh
```

Web サービスの起動 → サンプルデータ 16 件の登録 → MCP-Client から「1万円以上の商品が欲しい」と質問、までを一括で行います。実行例:

```
=== 3. MCP-Client から自然言語で問い合わせ ===
MCP サーバーに接続しました (公開ツール 12 個)
対象 Web サービス: http://127.0.0.1:8765 / 状態: ok

あなた> 1万円以上の商品が欲しい
  → 解釈: 商品検索として解釈(10,000円以上)
  → MCP ツール呼び出し: search_products({"sort": "price_asc", "limit": 20, "min_price": 10000})

アシスタント>
10,000円以上 の条件に合う商品は 9 件見つかりました。
- [ID 13] USB マイク : 12,800円 (タグ: オーディオ, 周辺機器)
    配信・会議用のコンデンサー USB マイク。
- [ID 4] メカニカルキーボード : 14,800円 (タグ: 入力機器, 周辺機器)
    静音赤軸、日本語配列のメカニカルキーボード。
...
- [ID 1] ノートパソコン Pro 14 : 248,000円 (タグ: パソコン, 仕事, 機材)
    開発用の高性能ノートPC。メモリ32GB、SSD 1TB。
表示中の価格帯: 12,800円 〜 248,000円
```

質問を指定することもできます。

```bash
./run_demo.sh "5万円以下のパソコンが欲しい" "1万円から3万円までの周辺機器" "一番高い商品は？"
```

## 個別に動かす

### ① Web サービス

```bash
.venv/bin/python -m uvicorn app.main:app --app-dir WebService --port 8765 --reload
.venv/bin/python WebService/seed_data.py --reset      # サンプルデータ登録
open http://127.0.0.1:8765/docs                        # Swagger UI
```

エンドポイント:

| メソッド | パス | 説明 |
| --- | --- | --- |
| GET | `/products` | 検索・一覧。`q` / `min_price` / `max_price` / `tag`(複数可) / `match_all_tags` / `sort` / `limit` / `offset` |
| POST | `/products` | 登録。`{"name","description","price","tags":["機材","パソコン"]}`(未知タグは自動作成) |
| GET | `/products/{id}` | 1 件取得 |
| PUT | `/products/{id}` | 部分更新(`tags` を渡すと置き換え) |
| DELETE | `/products/{id}` | 削除 |
| GET/POST | `/tags` | タグの一覧・登録 |
| GET/PUT/DELETE | `/tags/{id}` | タグの取得・更新・削除 |
| GET | `/health`, `/stats` | ヘルスチェック、統計(件数・最安・最高・平均) |

```bash
curl "http://127.0.0.1:8765/products?min_price=10000&sort=price_asc" | jq
curl -X POST http://127.0.0.1:8765/products -H 'content-type: application/json' \
  -d '{"name":"パソコン","description":"検証用","price":100000,"tags":["機材","パソコン"]}'
```

### ② MCP サーバー

`CATALOG_API_BASE_URL` で対象 Web サービスを指定し、stdio トランスポートで起動します(通常は MCP クライアント側が子プロセスとして起動します)。

```bash
CATALOG_API_BASE_URL=http://127.0.0.1:8765 .venv/bin/python MCP-Server/server.py
```

公開ツール:

| ツール | 説明 |
| --- | --- |
| `search_products` | 条件検索。`keyword` / `min_price` / `max_price` / `tags` / `match_all_tags` / `sort` / `limit` / `offset` |
| `get_product` / `create_product` / `update_product` / `delete_product` | 商品の CRUD |
| `list_tags` / `get_tag` / `create_tag` / `update_tag` / `delete_tag` | タグの CRUD |
| `catalog_stats` | 商品数・タグ数・価格統計 |
| `health_check` | ラップ先 Web サービスの稼働確認 |

Claude Desktop などの MCP ホストに登録する場合の設定例:

```json
{
  "mcpServers": {
    "product-catalog": {
      "command": "/absolute/path/to/learn_python_mcp/.venv/bin/python",
      "args": ["/absolute/path/to/learn_python_mcp/MCP-Server/server.py"],
      "env": { "CATALOG_API_BASE_URL": "http://127.0.0.1:8765" }
    }
  }
}
```

### ③ MCP クライアント

```bash
export CATALOG_API_BASE_URL=http://127.0.0.1:8765
.venv/bin/python MCP-Client/client.py "1万円以上の商品が欲しい"
.venv/bin/python MCP-Client/client.py --interactive     # 対話モード
.venv/bin/python MCP-Client/client.py --list-tools      # ツール一覧
```

解釈できる日本語の例:

- 「1万円以上の商品が欲しい」「5万円以下のパソコン」「1万円から3万円までの周辺機器」「3万円くらいの家具」
- 「一番高い商品は？」「安い順に3件」
- 「タグの一覧を教えて」「商品は全部で何件ある？」
- 「ID 4 の商品を教えて」「ID 4 の商品を削除して」
- 「ミニ三脚を3000円で登録して」

#### LLM を使う場合(任意)

`ANTHROPIC_API_KEY` または `OPENAI_API_KEY` を設定すると、MCP のツール定義をそのまま LLM の function calling に渡し、ツール選択と回答生成を LLM が行います(`--agent llm` で強制、`--agent rule` でルールベース固定)。

```bash
export ANTHROPIC_API_KEY=sk-...        # または OPENAI_API_KEY
.venv/bin/python MCP-Client/client.py "1万円以上の商品が欲しい"
```

キーが無い環境では、`MCP-Client/nl_agent.py` のルールベース解釈(金額表現・タグ・並び順・件数の抽出)が使われるため、オフラインでも同じ体験が得られます。

## テスト

```bash
.venv/bin/python -m pytest WebService/tests MCP-Client/tests MCP-Server/tests -q
```

- `WebService/tests` — REST API の CRUD・検索・境界値・バリデーション・中間テーブルの CASCADE
- `MCP-Client/tests` — 自然言語解釈(金額・タグ・意図)の単体テスト
- `MCP-Server/tests` — Web サービスを実際に起動し、MCP 経由でツールを呼ぶエンドツーエンドテスト

## 主な環境変数

| 変数 | 用途 | 既定値 |
| --- | --- | --- |
| `CATALOG_DATABASE_URL` | Web サービスの DB 接続先 | `sqlite:///WebService/data/catalog.db` |
| `CATALOG_API_BASE_URL` | MCP サーバーがラップする Web サービスの URL | `http://127.0.0.1:8000` |
| `CATALOG_API_TIMEOUT` | MCP サーバーの HTTP タイムアウト(秒) | `10` |
| `ANTHROPIC_API_KEY` / `OPENAI_API_KEY` | LLM を使う場合のみ | 未設定 |

## 使用しているライブラリ

FastAPI / uvicorn(Web サービス)、SQLAlchemy 2.0 + SQLite(永続化)、Pydantic(スキーマ)、MCP Python SDK(`mcp`, サーバー・クライアント両方)、httpx(HTTP クライアント)、pytest(テスト)。
