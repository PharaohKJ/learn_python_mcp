"""サンプルデータを登録するスクリプト.

使い方:
    python Product-Web-Service/seed_data.py            # 既存データを保持したまま追加
    python Product-Web-Service/seed_data.py --reset    # 商品とタグを全削除してから登録
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "Shared-Logging"))

import trace_log  # noqa: E402
from product_app import crud, models, schemas  # noqa: E402
from product_app.database import SessionLocal, init_db  # noqa: E402

SAMPLE_PRODUCTS: list[dict[str, object]] = [
    {
        "name": "ノートパソコン Pro 14",
        "description": "開発用の高性能ノートPC。メモリ32GB、SSD 1TB。",
        "price": 248000,
        "tags": ["機材", "パソコン", "仕事"],
    },
    {
        "name": "デスクトップPC Tower",
        "description": "拡張性の高いタワー型デスクトップ。動画編集向け。",
        "price": 189000,
        "tags": ["機材", "パソコン"],
    },
    {
        "name": "4K モニター 27インチ",
        "description": "USB-C 給電対応の 27 インチ 4K ディスプレイ。",
        "price": 62000,
        "tags": ["機材", "周辺機器"],
    },
    {
        "name": "メカニカルキーボード",
        "description": "静音赤軸、日本語配列のメカニカルキーボード。",
        "price": 14800,
        "tags": ["周辺機器", "入力機器"],
    },
    {
        "name": "ワイヤレスマウス",
        "description": "静音クリックの充電式ワイヤレスマウス。",
        "price": 4980,
        "tags": ["周辺機器", "入力機器"],
    },
    {
        "name": "ノイズキャンセリングヘッドホン",
        "description": "会議と集中作業のためのワイヤレスヘッドホン。",
        "price": 39800,
        "tags": ["周辺機器", "オーディオ"],
    },
    {
        "name": "USB-C ハブ 7ポート",
        "description": "HDMI・LAN・SD カードリーダー付きのドッキングハブ。",
        "price": 8800,
        "tags": ["周辺機器", "アクセサリ"],
    },
    {
        "name": "外付け SSD 2TB",
        "description": "読込 1050MB/s のポータブル SSD。",
        "price": 21800,
        "tags": ["機材", "ストレージ"],
    },
    {
        "name": "Webカメラ 1080p",
        "description": "オートフォーカス対応のフル HD Web カメラ。",
        "price": 9800,
        "tags": ["周辺機器", "映像"],
    },
    {
        "name": "昇降式スタンディングデスク",
        "description": "電動で高さを変えられるデスク。幅 140cm。",
        "price": 74800,
        "tags": ["家具", "仕事"],
    },
    {
        "name": "エルゴノミクスチェア",
        "description": "腰を支えるランバーサポート付きのワークチェア。",
        "price": 52000,
        "tags": ["家具", "仕事"],
    },
    {
        "name": "デスクライト LED",
        "description": "色温度調整ができる目に優しい LED デスクライト。",
        "price": 6480,
        "tags": ["家具", "アクセサリ"],
    },
    {
        "name": "USB マイク",
        "description": "配信・会議用のコンデンサー USB マイク。",
        "price": 12800,
        "tags": ["周辺機器", "オーディオ"],
    },
    {
        "name": "モバイルバッテリー 20000mAh",
        "description": "PD 65W 出力対応でノートPCも充電できる大容量バッテリー。",
        "price": 7980,
        "tags": ["アクセサリ", "電源"],
    },
    {
        "name": "HDMI ケーブル 2m",
        "description": "8K 対応の HDMI 2.1 ケーブル。",
        "price": 1980,
        "tags": ["アクセサリ", "ケーブル"],
    },
    {
        "name": "マウスパッド 大判",
        "description": "デスク全面をカバーする布製マウスパッド。",
        "price": 2480,
        "tags": ["アクセサリ", "入力機器"],
    },
]

SAMPLE_TAG_DESCRIPTIONS = {
    "機材": "本体クラスの機材",
    "パソコン": "PC 本体",
    "周辺機器": "PC につないで使う機器",
    "家具": "デスクや椅子など",
    "アクセサリ": "小物・消耗品",
    "仕事": "業務効率化に役立つもの",
}


def reset(db) -> None:  # noqa: ANN001
    """商品・タグ・中間テーブルを全削除する."""
    db.execute(models.product_tags.delete())
    for product in db.query(models.Product).all():
        db.delete(product)
    for tag in db.query(models.Tag).all():
        db.delete(tag)
    db.commit()


def seed(*, do_reset: bool = False) -> None:
    init_db()
    db = SessionLocal()
    try:
        if do_reset:
            reset(db)

        for name, description in SAMPLE_TAG_DESCRIPTIONS.items():
            tag = crud.get_tag_by_name(db, name)
            if tag is None:
                crud.create_tag(db, schemas.TagCreate(name=name, description=description))
            elif tag.description is None:
                crud.update_tag(db, tag.id, schemas.TagUpdate(description=description))

        created = 0
        for item in SAMPLE_PRODUCTS:
            _, existing = crud.search_products(db, q=str(item["name"]), limit=1)
            if existing and existing[0].name == item["name"]:
                continue
            crud.create_product(db, schemas.ProductCreate(**item))  # type: ignore[arg-type]
            created += 1

        summary = crud.stats(db)
        trace_log.log_event(
            "seed.done",
            target="product-catalog",
            summary=f"新規商品 {created} 件",
            data={"reset": do_reset, "created": created, **summary},
        )
        print(f"サンプルデータ登録完了: 新規商品 {created} 件")
        print(
            "現在の状態: 商品 {product_count} 件 / タグ {tag_count} 件 / "
            "価格 {min_price}〜{max_price} 円".format(**summary)  # type: ignore[str-format]
        )
    finally:
        db.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="商品カタログのサンプルデータを登録する")
    parser.add_argument("--reset", action="store_true", help="既存データを削除してから登録する")
    args = parser.parse_args()
    trace_log.setup("product-seed")  # 共通のトレースログに登録作業も残す
    seed(do_reset=args.reset)


if __name__ == "__main__":
    main()
