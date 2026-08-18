"""nl_agent(ルールベースの自然言語 → MCP ツール変換)の単体テスト.

MCP サーバーや Web サービスは不要で、純粋関数だけを検証する。
"""

from __future__ import annotations

import pytest

import nl_agent
from nl_agent import (
    Plan,
    extract_amounts,
    extract_limit,
    extract_price_range,
    extract_product_id,
    extract_sort,
    extract_tags,
    format_answer,
    normalize,
    plan_from_query,
)

# --- normalize / extract_amounts ---------------------------------------


def test_normalize_converts_fullwidth_characters() -> None:
    assert normalize("　１万円以上　") == "1万円以上"
    assert normalize("ＩＤ　５") == "ID 5"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("1万円", 10000),
        ("10万", 100000),
        ("1,500円", 1500),
        ("3千円", 3000),
        ("1億円", 100_000_000),
    ],
)
def test_extract_amounts_reads_japanese_amounts(text: str, expected: int) -> None:
    amounts = extract_amounts(normalize(text))
    assert [a.value for a in amounts] == [expected]


def test_extract_amounts_ignores_bare_numbers() -> None:
    """単位も「円」も無い数字(件数や ID)は金額として扱わない."""
    assert extract_amounts("3件だけ教えて") == []
    assert extract_amounts("ID 5 の商品") == []


# --- 価格レンジの解釈 ---------------------------------------------------


def test_min_price_only_for_ijou() -> None:
    plan = plan_from_query("1万円以上の商品が欲しい")
    assert plan.tool == "search_products"
    assert plan.arguments["min_price"] == 10000
    assert "max_price" not in plan.arguments


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("5万円以下", (None, 50000)),
        ("10万円以下のパソコン", (None, 100000)),
        ("1万円から3万円まで", (10000, 30000)),
        ("1000円くらい", (800, 1200)),
        ("予算2万円", (None, 20000)),
        ("1万円以上", (10000, None)),
        ("3万円未満のもの", (None, 30000)),
        ("5000円以上1万円以下", (5000, 10000)),
        ("2万円以内で買えるもの", (None, 20000)),
        ("特に条件はない", (None, None)),
    ],
)
def test_extract_price_range(query: str, expected: tuple[int | None, int | None]) -> None:
    assert extract_price_range(normalize(query)) == expected


def test_fullwidth_digits_are_normalized() -> None:
    """全角数字「１万円以上」も半角と同じ結果になる."""
    assert extract_price_range(normalize("１万円以上")) == (10000, None)

    plan = plan_from_query("１万円以上の商品が欲しい")
    assert plan.tool == "search_products"
    assert plan.arguments["min_price"] == 10000
    assert "max_price" not in plan.arguments


def test_price_range_in_plan_arguments() -> None:
    plan = plan_from_query("1万円から3万円までの商品")
    assert plan.arguments["min_price"] == 10000
    assert plan.arguments["max_price"] == 30000


# --- タグ抽出 -----------------------------------------------------------


def test_extract_tags_direct_match(known_tags: list[str]) -> None:
    assert extract_tags("パソコンが欲しい", known_tags) == ["パソコン"]


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("パソコンが欲しい", ["パソコン"]),
        ("椅子が欲しい", ["家具"]),
        ("机を探している", ["家具"]),
        ("キーボードが欲しい", ["入力機器"]),
        ("マウスを見せて", ["入力機器"]),
        ("ヘッドホンが欲しい", ["オーディオ"]),
        ("PC を探している", ["パソコン"]),
    ],
)
def test_extract_tags_synonyms(query: str, expected: list[str], known_tags: list[str]) -> None:
    assert extract_tags(normalize(query), known_tags) == expected


def test_extract_tags_ignores_unknown_tags(known_tags: list[str]) -> None:
    assert extract_tags("ケーブルが欲しい", known_tags) == []


def test_extract_tags_no_duplicates(known_tags: list[str]) -> None:
    """タグ名と類義語の両方が出てきても重複しない."""
    assert extract_tags("パソコンとPCが欲しい", known_tags) == ["パソコン"]


def test_plan_includes_tags(known_tags: list[str]) -> None:
    plan = plan_from_query("パソコンが欲しい", known_tags)
    assert plan.tool == "search_products"
    assert plan.arguments["tags"] == ["パソコン"]
    assert plan.arguments.get("match_all_tags") is None


def test_plan_tags_with_synonym_and_price(known_tags: list[str]) -> None:
    plan = plan_from_query("10万円以下のパソコン", known_tags)
    assert plan.tool == "search_products"
    assert plan.arguments["max_price"] == 100000
    assert plan.arguments["tags"] == ["パソコン"]


def test_plan_match_all_tags(known_tags: list[str]) -> None:
    plan = plan_from_query("パソコンとオーディオの両方のタグが付いた商品", known_tags)
    assert plan.arguments["tags"] == ["パソコン", "オーディオ"]
    assert plan.arguments["match_all_tags"] is True


# --- sort / limit -------------------------------------------------------


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("安い順に見せて", "price_asc"),
        ("高い順に見せて", "price_desc"),
        ("新しい順で", "newest"),
        ("特に指定なし", "id"),
    ],
)
def test_extract_sort(query: str, expected: str) -> None:
    assert extract_sort(normalize(query), min_price=None, max_price=None) == expected


def test_sort_defaults_to_price_asc_when_price_condition_exists() -> None:
    assert extract_sort("1万円以上", min_price=10000, max_price=None) == "price_asc"


def test_plan_sort_from_query() -> None:
    assert plan_from_query("安い順に商品を見せて").arguments["sort"] == "price_asc"
    assert plan_from_query("高い順に商品を見せて").arguments["sort"] == "price_desc"


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("3件だけ教えて", 3),
        ("上位5件", 5),
        ("2つ教えて", 2),
        ("一番安い商品", 1),
        ("商品を見せて", None),
    ],
)
def test_extract_limit(query: str, expected: int | None) -> None:
    assert extract_limit(normalize(query)) == expected


def test_plan_limit_and_default() -> None:
    assert plan_from_query("3件だけ商品を見せて").arguments["limit"] == 3
    assert plan_from_query("商品を見せて").arguments["limit"] == 20


def test_plan_cheapest_means_limit_one_and_price_asc() -> None:
    plan = plan_from_query("一番安い商品を教えて")
    assert plan.tool == "search_products"
    assert plan.arguments["limit"] == 1
    assert plan.arguments["sort"] == "price_asc"


def test_plan_most_expensive_means_limit_one_and_price_desc() -> None:
    plan = plan_from_query("一番高い商品を教えて")
    assert plan.arguments["limit"] == 1
    assert plan.arguments["sort"] == "price_desc"


# --- ツールの振り分け ---------------------------------------------------


def test_plan_list_tags() -> None:
    plan = plan_from_query("タグの一覧を教えて")
    assert plan.tool == "list_tags"
    assert plan.arguments == {}
    assert plan.reason


def test_plan_catalog_stats() -> None:
    plan = plan_from_query("商品は全部で何件？")
    assert plan.tool == "catalog_stats"
    assert plan.arguments == {}


def test_plan_get_product() -> None:
    plan = plan_from_query("ID 5 の商品を教えて")
    assert plan.tool == "get_product"
    assert plan.arguments == {"product_id": 5}


def test_plan_delete_product() -> None:
    plan = plan_from_query("ID 5 の商品を削除して")
    assert plan.tool == "delete_product"
    assert plan.arguments == {"product_id": 5}


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("ID 5 の商品", 5),
        ("id=12 の詳細", 12),
        ("商品番号 7 を見せて", 7),
        ("3番の商品を教えて", 3),
        ("商品を見せて", None),
    ],
)
def test_extract_product_id(query: str, expected: int | None) -> None:
    assert extract_product_id(normalize(query)) == expected


def test_plan_create_product(known_tags: list[str]) -> None:
    plan = plan_from_query("マウスパッドを1500円で登録して", known_tags)
    assert plan.tool == "create_product"
    assert plan.arguments["name"] == "マウスパッド"
    assert plan.arguments["price"] == 1500


# --- format_answer ------------------------------------------------------


SEARCH_RESULT = {
    "total": 3,
    "items": [
        {
            "id": 4,
            "name": "メカニカルキーボード",
            "price": 14800,
            "description": "静音赤軸のキーボード",
            "tags": [{"id": 1, "name": "入力機器"}],
        },
        {"id": 8, "name": "外付け SSD 2TB", "price": 21800, "description": None, "tags": []},
        {"id": 1, "name": "ノートパソコン Pro 14", "price": 248000, "description": None, "tags": []},
    ],
}


def test_format_answer_search_products() -> None:
    plan = plan_from_query("1万円以上の商品が欲しい")
    answer = format_answer(plan, SEARCH_RESULT)

    assert "10,000円以上" in answer
    assert "3 件" in answer
    for name in ("メカニカルキーボード", "外付け SSD 2TB", "ノートパソコン Pro 14"):
        assert name in answer
    # 価格はカンマ区切りで表示される
    assert "14,800円" in answer
    assert "21,800円" in answer
    assert "248,000円" in answer
    assert "14800円" not in answer
    assert "表示中の価格帯: 14,800円 〜 248,000円" in answer
    assert "入力機器" in answer


def test_format_answer_search_products_shows_displayed_count() -> None:
    plan = plan_from_query("1万円以上の商品を3件")
    result = {"total": 9, "items": SEARCH_RESULT["items"]}
    answer = format_answer(plan, result)

    assert "9 件" in answer
    assert "3 件を表示します" in answer


def test_format_answer_search_products_empty() -> None:
    plan = plan_from_query("1億円以上の商品が欲しい")
    answer = format_answer(plan, {"total": 0, "items": []})

    assert answer == "100,000,000円以上 の条件に合う商品は見つかりませんでした。"


def test_format_answer_search_products_without_conditions() -> None:
    plan = plan_from_query("商品を見せて")
    assert format_answer(plan, {"total": 0, "items": []}) == "条件なし の条件に合う商品は見つかりませんでした。"


def test_format_answer_includes_tag_condition(known_tags: list[str]) -> None:
    plan = plan_from_query("10万円以下のパソコン", known_tags)
    answer = format_answer(plan, {"total": 1, "items": [SEARCH_RESULT["items"][0]]})

    assert "100,000円以下" in answer
    assert "タグ パソコン" in answer


def test_format_answer_get_product() -> None:
    plan = Plan(tool="get_product", arguments={"product_id": 4})
    answer = format_answer(plan, SEARCH_RESULT["items"][0])

    assert answer.startswith("商品の詳細です。")
    assert "[ID 4] メカニカルキーボード : 14,800円" in answer


def test_format_answer_catalog_stats() -> None:
    plan = Plan(tool="catalog_stats")
    answer = format_answer(
        plan,
        {"product_count": 16, "tag_count": 12, "min_price": 1980, "max_price": 248000, "avg_price": 47476.25},
    )

    assert "商品は 16 件" in answer
    assert "タグは 12 件" in answer
    assert "1,980円 〜 248,000円" in answer
    assert "47,476円" in answer


def test_format_answer_list_tags() -> None:
    plan = Plan(tool="list_tags")
    answer = format_answer(plan, {"total": 2, "items": [{"id": 1, "name": "家具", "description": "机や椅子"}, {"id": 2, "name": "パソコン"}]})

    assert "タグは 2 件あります。" in answer
    assert "[ID 1] 家具 — 机や椅子" in answer
    assert "[ID 2] パソコン" in answer


def test_format_answer_list_tags_empty() -> None:
    assert format_answer(Plan(tool="list_tags"), {"total": 0, "items": []}) == "タグは登録されていません。"


def test_format_answer_delete_product() -> None:
    plan = Plan(tool="delete_product", arguments={"product_id": 4})
    assert format_answer(plan, {"detail": "product id=4 を削除しました"}) == "product id=4 を削除しました"


def test_format_answer_falls_back_to_json_for_unknown_tool() -> None:
    """専用の整形が無いツールの結果は、読みやすい JSON として返る."""
    answer = format_answer(Plan(tool="some_unknown_tool"), {"status": "ok"})
    assert '"status": "ok"' in answer


def test_format_answer_health_check() -> None:
    answer = format_answer(
        Plan(tool="health_check"), {"api_base_url": "http://127.0.0.1:8765", "status": "ok"}
    )
    assert "http://127.0.0.1:8765" in answer
    assert "ok" in answer


def test_module_exposes_public_helpers() -> None:
    """テストが依存している公開関数が揃っていること."""
    for name in (
        "normalize",
        "extract_amounts",
        "extract_price_range",
        "extract_tags",
        "extract_limit",
        "extract_sort",
        "extract_product_id",
        "plan_from_query",
        "format_answer",
    ):
        assert callable(getattr(nl_agent, name))
