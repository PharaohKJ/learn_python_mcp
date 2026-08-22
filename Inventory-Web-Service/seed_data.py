"""サンプルデータを登録するスクリプト.

商品カタログ側(Product-Web-Service/seed_data.py)の SAMPLE_PRODUCTS を読み、
同じ product_id(1 から連番)・同じ製品名で在庫アイテムを作る。
各アイテムには過去 30 日以内に分散した変動履歴を 2〜5 件登録する
(乱数のシードは固定なので、何度実行しても同じデータになる)。

使い方:
    python Inventory-Web-Service/seed_data.py            # 既存データを保持したまま追加
    python Inventory-Web-Service/seed_data.py --reset    # 在庫と履歴を全削除してから登録
"""

from __future__ import annotations

import argparse
import ast
import random
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "Shared-Logging"))

import trace_log  # noqa: E402
from inventory_app import crud, models, schemas  # noqa: E402
from inventory_app.database import SessionLocal, init_db  # noqa: E402

#: 商品カタログ側のサンプルデータ定義(製品名と並び順の出どころ)
PRODUCT_SEED_PATH = (
    Path(__file__).resolve().parent.parent / "Product-Web-Service" / "seed_data.py"
)

#: 乱数のシード(同じデータを再現できるようにする)
RANDOM_SEED = 42

#: 変動履歴を分散させる期間(日)
HISTORY_DAYS = 30

#: 在庫が増える変動の理由
REASONS_IN = ["purchase", "return", "adjustment"]

#: 在庫が減る変動の理由
REASONS_OUT = ["sale", "shipment", "loss"]

#: 在庫切れ(quantity=0)のサンプルにする製品の並び順(0 始まり)
OUT_OF_STOCK_INDEX = 4


def load_product_names() -> list[str]:
    """商品カタログ側の SAMPLE_PRODUCTS から製品名を登録順(product_id と同じ順)で取り出す.

    商品カタログ側を import すると別サービスの DB を触ってしまうため、
    ソースを構文解析して定義だけを読み取る。
    """
    if not PRODUCT_SEED_PATH.exists():
        raise FileNotFoundError(f"商品カタログのサンプルデータが見つかりません: {PRODUCT_SEED_PATH}")
    tree = ast.parse(PRODUCT_SEED_PATH.read_text(encoding="utf-8"))
    for node in tree.body:
        targets = node.targets if isinstance(node, ast.Assign) else [getattr(node, "target", None)]
        names = [t.id for t in targets if isinstance(t, ast.Name)]
        if "SAMPLE_PRODUCTS" in names and node.value is not None:
            products = ast.literal_eval(node.value)
            return [str(product["name"]) for product in products]
    raise ValueError(f"SAMPLE_PRODUCTS が見つかりません: {PRODUCT_SEED_PATH}")


def _plan_movements(rng: random.Random, *, out_of_stock: bool) -> list[tuple[int, str]]:
    """在庫が負にならないように (増減数, 理由) の並びを作る."""
    if out_of_stock:
        # 在庫切れのサンプル: 入庫した分をすべて出庫して 0 個にする
        quantity = rng.randint(5, 40)
        return [(quantity, "initial"), (-quantity, "sale")]

    plan: list[tuple[int, str]] = []
    quantity = 0
    for step in range(rng.randint(2, 5)):
        if quantity == 0 or rng.random() < 0.5:
            delta = rng.randint(5, 40)
            reason = "initial" if step == 0 else rng.choice(REASONS_IN)
        else:
            delta = -rng.randint(1, quantity)
            reason = rng.choice(REASONS_OUT)
        quantity += delta
        plan.append((delta, reason))
    return plan


def _occurred_at_series(rng: random.Random, count: int) -> list[datetime]:
    """現在時刻から過去 HISTORY_DAYS 日以内に分散した日時を、古い順に count 件返す."""
    now = datetime.now(tz=timezone.utc)
    days_ago = sorted((rng.uniform(0.0, float(HISTORY_DAYS)) for _ in range(count)), reverse=True)
    return [now - timedelta(days=ago) for ago in days_ago]


def reset(db) -> None:  # noqa: ANN001
    """在庫アイテムと変動履歴を全削除する."""
    db.execute(models.StockMovement.__table__.delete())
    db.execute(models.InventoryItem.__table__.delete())
    db.commit()


def seed(*, do_reset: bool = False) -> None:
    init_db()
    db = SessionLocal()
    try:
        if do_reset:
            reset(db)

        rng = random.Random(RANDOM_SEED)
        created_items = 0
        created_movements = 0
        for index, product_name in enumerate(load_product_names()):
            product_id = index + 1  # 商品カタログ側の id と突き合わせるため 1 から連番
            plan = _plan_movements(rng, out_of_stock=index == OUT_OF_STOCK_INDEX)
            occurred_at_series = _occurred_at_series(rng, len(plan))
            if crud.get_item_by_product_id(db, product_id) is not None:
                continue  # すでに登録済みの製品は履歴が二重にならないよう飛ばす
            for (delta, reason), occurred_at in zip(plan, occurred_at_series, strict=True):
                crud.create_movement(
                    db,
                    schemas.MovementCreate(
                        product_id=product_id,
                        product_name=product_name,
                        delta=delta,
                        reason=reason,
                        note=f"サンプルデータ({reason})",
                        occurred_at=occurred_at,
                    ),
                )
                created_movements += 1
            created_items += 1

        summary = crud.stats(db)
        trace_log.log_event(
            "seed.done",
            target="product-inventory",
            summary=f"新規在庫 {created_items} 件 / 新規履歴 {created_movements} 件",
            data={
                "reset": do_reset,
                "created_items": created_items,
                "created_movements": created_movements,
                **summary,
            },
        )
        print(f"サンプルデータ登録完了: 新規在庫アイテム {created_items} 件 / 新規変動履歴 {created_movements} 件")
        print(
            "現在の状態: 在庫アイテム {item_count} 件 / 変動履歴 {movement_count} 件 / "
            "総在庫 {total_quantity} 個 / 在庫切れ {out_of_stock_count} 件".format(**summary)  # type: ignore[str-format]
        )
    finally:
        db.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="在庫管理のサンプルデータを登録する")
    parser.add_argument("--reset", action="store_true", help="既存データを削除してから登録する")
    args = parser.parse_args()
    trace_log.setup("inventory-seed")  # 共通のトレースログに登録作業も残す
    seed(do_reset=args.reset)


if __name__ == "__main__":
    main()
