"""自然言語の問い合わせを MCP ツール呼び出しに変換するルールベースエージェント.

LLM の API キーが無い環境でも「1万円以上の商品が欲しい」のような日本語の問い合わせを
MCP のツール呼び出し(search_products など)に落とし込めるようにするための実装。
LLM を使う場合は llm_agent.py 側が使われる。
"""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any

# --- 数値表現の解析 -----------------------------------------------------

_KANJI_DIGITS = {"〇": 0, "一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}

_AMOUNT_RE = re.compile(
    r"(?P<num>[0-9]+(?:[,.][0-9]+)*|[〇一二三四五六七八九十]+)\s*(?P<unit>億|万|千)?\s*(?P<yen>円|えん)?"
)

_MIN_KEYWORDS = ("以上", "から", "超", "より高", "以降", "下限")
_MAX_KEYWORDS = ("以下", "以内", "まで", "未満", "より安", "上限", "を切る")
_APPROX_KEYWORDS = ("くらい", "ぐらい", "程度", "前後", "ほど")
_EXACT_KEYWORDS = ("ちょうど", "ぴったり", "きっかり")
_DELETE_KEYWORDS = ("削除", "消して", "消す")
_UPDATE_KEYWORDS = ("更新", "変更", "値下げ", "値上げ", "修正", "に直して", "直して")

_SORT_PATTERNS: tuple[tuple[str, str], ...] = (
    ("安い順", "price_asc"),
    ("価格の安い", "price_asc"),
    ("低い順", "price_asc"),
    ("高い順", "price_desc"),
    ("高価", "price_desc"),
    ("新しい順", "newest"),
    ("新着", "newest"),
)

_SYNONYM_TAGS: dict[str, str] = {
    "pc": "パソコン",
    "ぱそこん": "パソコン",
    "コンピュータ": "パソコン",
    "椅子": "家具",
    "いす": "家具",
    "机": "家具",
    "デスク": "家具",
    "ヘッドホン": "オーディオ",
    "イヤホン": "オーディオ",
    "マイク": "オーディオ",
    "キーボード": "入力機器",
    "マウス": "入力機器",
}


def normalize(text: str) -> str:
    """全角英数などを正規化する."""
    return unicodedata.normalize("NFKC", text).strip()


def _kanji_to_int(text: str) -> int | None:
    """「一」「十」「二十三」程度の簡単な漢数字を整数にする."""
    if not text or any(ch not in _KANJI_DIGITS and ch != "十" for ch in text):
        return None
    total = 0
    current = 0
    for ch in text:
        if ch == "十":
            total += (current or 1) * 10
            current = 0
        else:
            current = _KANJI_DIGITS[ch]
    return total + current


def _to_number(raw: str) -> float | None:
    kanji = _kanji_to_int(raw)
    if kanji is not None:
        return float(kanji)
    cleaned = raw.replace(",", "")
    try:
        return float(cleaned)
    except ValueError:
        return None


@dataclass
class Amount:
    """文中に現れた金額表現."""

    value: int
    start: int
    end: int
    had_unit: bool


def extract_amounts(text: str) -> list[Amount]:
    """テキストから金額(円)を抽出する. 「1万円」「10万」「1,500円」などに対応."""
    amounts: list[Amount] = []
    for match in _AMOUNT_RE.finditer(text):
        number = _to_number(match.group("num"))
        if number is None:
            continue
        unit = match.group("unit")
        yen = match.group("yen")
        multiplier = {"億": 100_000_000, "万": 10_000, "千": 1_000}.get(unit or "", 1)
        if unit is None and yen is None:
            # 単位も「円」も無い数字(件数や ID など)は金額として扱わない
            continue
        amounts.append(
            Amount(
                value=int(number * multiplier),
                start=match.start(),
                end=match.end(),
                had_unit=unit is not None,
            )
        )
    return amounts


def _first_keyword(tail: str, keywords: tuple[str, ...]) -> int | None:
    positions = [tail.find(k) for k in keywords if tail.find(k) >= 0]
    return min(positions) if positions else None


def extract_price_range(text: str) -> tuple[int | None, int | None]:
    """「1万円以上」「5万円以下」「1万円から3万円まで」などから (min_price, max_price) を求める."""
    min_price: int | None = None
    max_price: int | None = None
    pending: list[Amount] = []

    amounts = extract_amounts(text)
    for amount in amounts:
        tail = text[amount.end : amount.end + 8]
        min_pos = _first_keyword(tail, _MIN_KEYWORDS)
        max_pos = _first_keyword(tail, _MAX_KEYWORDS)
        if min_pos is not None and (max_pos is None or min_pos < max_pos):
            min_price = amount.value
        elif max_pos is not None:
            max_price = amount.value
        else:
            pending.append(amount)

    pending = [a for a in pending if a.value > 0]  # 「0円」は条件として扱わない
    if pending:
        if len(pending) >= 2 and min_price is None and max_price is None:
            values = sorted(a.value for a in pending)
            min_price, max_price = values[0], values[-1]
        elif any(k in text for k in _EXACT_KEYWORDS):
            value = pending[0].value
            min_price = value if min_price is None else min_price
            max_price = value if max_price is None else max_price
        elif any(k in text for k in _APPROX_KEYWORDS):
            value = pending[0].value
            if min_price is None:
                min_price = int(value * 0.8)
            if max_price is None:
                max_price = int(value * 1.2)
        elif min_price is None and max_price is None:
            # 「1万円で買えるもの」のように条件語が無い場合は予算(上限)とみなす
            max_price = pending[0].value

    return min_price, max_price


def extract_tags(text: str, known_tags: list[str]) -> list[str]:
    """問い合わせ文に含まれるタグ名(および類義語)を拾う."""
    lowered = text.lower()
    found: list[str] = []
    for tag in known_tags:
        if tag and tag in text and tag not in found:
            found.append(tag)
    for word, tag in _SYNONYM_TAGS.items():
        if word in lowered and tag in known_tags and tag not in found:
            found.append(tag)
    return found


def extract_limit(text: str) -> int | None:
    """「3件」「上位5件」「一番安い」などから件数を求める."""
    match = re.search(r"([0-9]+|[〇一二三四五六七八九十]+)\s*(件|個|つ)", text)
    if match:
        number = _to_number(match.group(1))
        if number:
            return max(1, min(int(number), 200))
    if any(word in text for word in ("一番", "最安", "最も安い", "最高", "最も高い", "トップ")):
        return 1
    return None


def extract_sort(text: str, *, min_price: int | None, max_price: int | None) -> str:
    for pattern, sort in _SORT_PATTERNS:
        if pattern in text:
            return sort
    if "最安" in text or "一番安" in text:
        return "price_asc"
    if "最高" in text or "一番高" in text:
        return "price_desc"
    if min_price is not None or max_price is not None:
        return "price_asc"
    return "id"


def extract_product_id(text: str) -> int | None:
    # 「Android 12」のような単語内の id に誘われないよう、前後の英字を除外する
    match = re.search(
        r"(?:(?<![A-Za-z])id(?![A-Za-z])|商品番号)\s*[:=＝]?\s*([0-9]+)",
        text,
        re.IGNORECASE,
    )
    if match:
        return int(match.group(1))
    match = re.search(r"([0-9]+)\s*番の商品", text)
    return int(match.group(1)) if match else None


@dataclass
class Plan:
    """自然言語から導いたツール呼び出し計画."""

    tool: str
    arguments: dict[str, Any] = field(default_factory=dict)
    reason: str = ""


def plan_from_query(query: str, known_tags: list[str] | None = None) -> Plan:
    """自然言語の問い合わせから、呼び出すべき MCP ツールと引数を決める."""
    text = normalize(query)
    tags = extract_tags(text, known_tags or [])

    if any(word in text for word in ("タグの一覧", "タグ一覧", "どんなタグ", "タグを教え", "タグは何")):
        return Plan(tool="list_tags", arguments={}, reason="タグの一覧を求めていると判断")

    if any(word in text for word in ("統計", "平均", "何件", "いくつある", "全部で", "商品数")):
        return Plan(tool="catalog_stats", arguments={}, reason="カタログ全体の統計を求めていると判断")

    product_id = extract_product_id(text)
    if product_id is not None:
        if any(word in text for word in _DELETE_KEYWORDS):
            return Plan(
                tool="delete_product",
                arguments={"product_id": product_id},
                reason=f"商品 ID {product_id} の削除を求めていると判断",
            )
        if any(word in text for word in _UPDATE_KEYWORDS):
            updated = _plan_update_product(text, product_id, tags)
            if updated is not None:
                return updated
        return Plan(
            tool="get_product",
            arguments={"product_id": product_id},
            reason=f"商品 ID {product_id} の詳細を求めていると判断",
        )

    if any(word in text for word in ("登録して", "追加して", "登録したい", "追加したい")):
        created = _plan_create_product(text, tags)
        if created is not None:
            return created

    min_price, max_price = extract_price_range(text)
    arguments: dict[str, Any] = {
        "sort": extract_sort(text, min_price=min_price, max_price=max_price),
        "limit": extract_limit(text) or 20,
    }
    if min_price is not None:
        arguments["min_price"] = min_price
    if max_price is not None:
        arguments["max_price"] = max_price
    if tags:
        arguments["tags"] = tags
        if "かつ" in text or "両方" in text or "どちらも" in text:
            arguments["match_all_tags"] = True

    reasons: list[str] = []
    if min_price is not None:
        reasons.append(f"{min_price:,}円以上")
    if max_price is not None:
        reasons.append(f"{max_price:,}円以下")
    if tags:
        reasons.append("タグ: " + " / ".join(tags))
    return Plan(
        tool="search_products",
        arguments=arguments,
        reason="商品検索として解釈(" + (", ".join(reasons) if reasons else "条件なし") + ")",
    )


def _plan_update_product(text: str, product_id: int, tags: list[str]) -> Plan | None:
    """「ID 5 の商品を 1万円に変更して」のような指示を解釈する."""
    arguments: dict[str, Any] = {"product_id": product_id}
    amounts = extract_amounts(text)
    if amounts:
        arguments["price"] = amounts[0].value
    if tags:
        arguments["tags"] = tags
    if len(arguments) == 1:
        return None
    changes = []
    if "price" in arguments:
        changes.append(f"値段を {arguments['price']:,}円に")
    if "tags" in arguments:
        changes.append("タグを " + "・".join(tags) + " に")
    return Plan(
        tool="update_product",
        arguments=arguments,
        reason=f"商品 ID {product_id} の" + "、".join(changes) + "更新すると判断",
    )


def _plan_create_product(text: str, tags: list[str]) -> Plan | None:
    """「〈商品名〉を〈値段〉円で登録して」という形の指示を解釈する."""
    match = re.search(r"(?P<name>.+?)\s*を\s*(?P<rest>.*?)(登録|追加)", text)
    if not match:
        return None
    name = match.group("name").strip("　 、,")
    amounts = extract_amounts(match.group("rest") or text)
    if not name or not amounts:
        return None
    arguments: dict[str, Any] = {"name": name, "price": amounts[0].value}
    if tags:
        arguments["tags"] = tags
    return Plan(
        tool="create_product",
        arguments=arguments,
        reason=f"商品「{name}」を {amounts[0].value:,}円で登録すると判断",
    )


# --- 結果の日本語整形 ---------------------------------------------------


def _format_product(product: dict[str, Any]) -> str:
    tag_names = ", ".join(tag.get("name", "") for tag in product.get("tags", []))
    line = f"- [ID {product.get('id')}] {product.get('name')} : {int(product.get('price', 0)):,}円"
    if tag_names:
        line += f" (タグ: {tag_names})"
    description = product.get("description")
    if description:
        line += f"\n    {description}"
    return line


def format_answer(plan: Plan, result: Any) -> str:
    """ツール呼び出し結果を日本語の回答文に整形する."""
    if plan.tool == "search_products" and isinstance(result, dict):
        items = result.get("items", [])
        total = result.get("total", len(items))
        conditions: list[str] = []
        if plan.arguments.get("min_price") is not None:
            conditions.append(f"{plan.arguments['min_price']:,}円以上")
        if plan.arguments.get("max_price") is not None:
            conditions.append(f"{plan.arguments['max_price']:,}円以下")
        if plan.arguments.get("tags"):
            conditions.append("タグ " + "・".join(plan.arguments["tags"]))
        condition_text = "・".join(conditions) if conditions else "条件なし"
        if not items:
            return f"{condition_text} の条件に合う商品は見つかりませんでした。"
        header = f"{condition_text} の条件に合う商品は {total} 件見つかりました。"
        if len(items) < total:
            header += f" そのうち {len(items)} 件を表示します。"
        prices = [int(item.get("price", 0)) for item in items]
        footer = f"\n表示中の価格帯: {min(prices):,}円 〜 {max(prices):,}円"
        return header + "\n" + "\n".join(_format_product(item) for item in items) + footer

    if plan.tool == "get_product" and isinstance(result, dict):
        return "商品の詳細です。\n" + _format_product(result)

    if plan.tool == "create_product" and isinstance(result, dict):
        return "商品を登録しました。\n" + _format_product(result)

    if plan.tool == "update_product" and isinstance(result, dict):
        return "商品を更新しました。\n" + _format_product(result)

    if plan.tool in {"delete_product", "delete_tag"} and isinstance(result, dict):
        return str(result.get("detail", "削除しました。"))

    if plan.tool in {"get_tag", "create_tag", "update_tag"} and isinstance(result, dict):
        prefix = {"get_tag": "タグの情報です。", "create_tag": "タグを登録しました。"}.get(
            plan.tool, "タグを更新しました。"
        )
        line = f"- [ID {result.get('id')}] {result.get('name')}"
        if result.get("description"):
            line += f" — {result.get('description')}"
        return prefix + "\n" + line

    if plan.tool == "health_check" and isinstance(result, dict):
        return (
            f"Web サービス {result.get('api_base_url')} の状態は "
            f"{result.get('status', '不明')} です。"
        )

    if plan.tool == "list_tags" and isinstance(result, dict):
        items = result.get("items", [])
        if not items:
            return "タグは登録されていません。"
        lines = [
            f"- [ID {tag.get('id')}] {tag.get('name')}"
            + (f" — {tag.get('description')}" if tag.get("description") else "")
            for tag in items
        ]
        return f"タグは {result.get('total', len(items))} 件あります。\n" + "\n".join(lines)

    if plan.tool == "catalog_stats" and isinstance(result, dict):
        avg = result.get("avg_price")
        avg_text = f"{int(avg):,}円" if avg is not None else "-"
        return (
            f"商品は {result.get('product_count')} 件、タグは {result.get('tag_count')} 件登録されています。\n"
            f"価格帯は {int(result.get('min_price') or 0):,}円 〜 {int(result.get('max_price') or 0):,}円、"
            f"平均は {avg_text} です。"
        )

    if isinstance(result, (dict, list)):
        return json.dumps(result, ensure_ascii=False, indent=2)
    return str(result)
