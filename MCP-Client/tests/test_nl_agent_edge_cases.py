"""自然言語解釈の細かいケース(誤解釈しやすい表現)のテスト."""

from __future__ import annotations

from nl_agent import Plan, extract_price_range, extract_product_id, extract_sort, format_answer, plan_from_query

KNOWN_TAGS = ["パソコン", "家具", "オーディオ", "入力機器", "周辺機器"]


def test_id_in_product_name_is_not_treated_as_product_id() -> None:
    """「Android 12」のような単語内の id は商品 ID として扱わない."""
    assert extract_product_id("Android 12 対応のスマホが欲しい") is None
    plan = plan_from_query("Android 12 対応のスマホが欲しい", KNOWN_TAGS)
    assert plan.tool == "search_products"


def test_explicit_id_is_still_detected() -> None:
    assert extract_product_id("ID 5 の商品") == 5
    assert extract_product_id("id:7 を見せて") == 7
    assert extract_product_id("商品番号 3 の詳細") == 3


def test_update_instruction_routes_to_update_product() -> None:
    plan = plan_from_query("ID 5 の商品を1万円に変更して", KNOWN_TAGS)
    assert plan.tool == "update_product"
    assert plan.arguments == {"product_id": 5, "price": 10000}


def test_update_instruction_can_replace_tags() -> None:
    plan = plan_from_query("ID 5 の商品のタグを家具に変更して", KNOWN_TAGS)
    assert plan.tool == "update_product"
    assert plan.arguments["product_id"] == 5
    assert plan.arguments["tags"] == ["家具"]


def test_update_keyword_without_new_value_falls_back_to_get_product() -> None:
    plan = plan_from_query("ID 5 の商品を変更したい", KNOWN_TAGS)
    assert plan.tool == "get_product"


def test_zero_yen_is_not_used_as_condition() -> None:
    assert extract_price_range("0円の商品") == (None, None)


def test_exact_amount_becomes_range() -> None:
    assert extract_price_range("ちょうど1万円の商品") == (10000, 10000)


def test_shinshii_without_jun_does_not_change_sort() -> None:
    """「新しいパソコンが欲しい」は並び順の指定ではない."""
    assert extract_sort("新しいパソコンが欲しい", min_price=None, max_price=None) == "id"
    assert extract_sort("新しい順で見せて", min_price=None, max_price=None) == "newest"


def test_format_answer_for_update_product() -> None:
    plan = Plan(tool="update_product", arguments={"product_id": 1, "price": 12000})
    result = {"id": 1, "name": "マウス", "price": 12000, "tags": [{"name": "入力機器"}]}
    answer = format_answer(plan, result)
    assert "更新しました" in answer
    assert "12,000円" in answer


def test_format_answer_for_health_check() -> None:
    plan = Plan(tool="health_check", arguments={})
    answer = format_answer(plan, {"api_base_url": "http://127.0.0.1:8765", "status": "ok"})
    assert "http://127.0.0.1:8765" in answer
    assert "ok" in answer


def test_format_answer_for_tag_tools() -> None:
    plan = Plan(tool="create_tag", arguments={"name": "季節限定"})
    answer = format_answer(plan, {"id": 20, "name": "季節限定", "description": None})
    assert "タグを登録しました。" in answer
    assert "季節限定" in answer


def test_format_answer_falls_back_to_readable_json() -> None:
    plan = Plan(tool="unknown_tool", arguments={})
    answer = format_answer(plan, {"名前": "値"})
    assert '"名前": "値"' in answer
