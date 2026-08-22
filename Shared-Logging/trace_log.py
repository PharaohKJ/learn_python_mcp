"""全モジュール共通のトレースログ基盤(1 プロセス 1 ファイルへ追記).

このプロジェクトは「Web サービス x2 / MCP サーバー x2 / MCP-Application」が
別プロセスで動く。研究目的でモジュール間の連携を追いたいので、**全プロセスが
同じ 1 つのログファイルに追記**し、後から時系列で読み返せるようにする。

記録される内容(1 行 = 1 イベントの JSON Lines):

    {"ts": "...", "component": "mcp-application", "event": "llm.request",
     "trace": "...", "span": "...", "parent": "...", "elapsed_ms": 12.3,
     "target": "openai/gpt-4o-mini", "summary": "...", "data": {...}, "pid": 123}

* `trace` は「ユーザーの 1 依頼」に対して発番される ID。Application → MCP-Client →
  MCP サーバー → Web サービスへ伝播させるので、1 つの依頼が各モジュールで何をしたのかを
  grep 1 回で追える(伝播は MCP は `_meta`、HTTP は `X-Trace-Id` ヘッダで行う)。
* `span` はその中の 1 操作(LLM 1 往復 / ツール 1 回 / REST 1 回)の ID、`parent` は
  呼び出し元の span。入れ子は contextvars で自動的に追跡する。

設定(環境変数。プロセス起動時に指定する):
    MCP_LOG_FILE      ログファイルのパス。既定は <プロジェクトルート>/logs/mcp-trace.log。
                      `off` / `none` / `-` を指定するとログを無効化する。
    MCP_LOG_MAX_CHARS 1 イベントの data を JSON 化したときの上限文字数 (既定 2000)。
                      超えた分は切り捨てて `_truncated` に元の長さを残す。
    MCP_LOG_STDERR    1 なら標準エラー出力にも同じ行を出す (既定は出さない)。
    MCP_LOG_LEVEL     DEBUG にすると LLM に送ったメッセージ全体など詳細も記録する。

使い方(記録する側):
    import trace_log
    trace_log.setup("product-web-service")            # 起動時に 1 回
    with trace_log.span("rest", target="GET /products") as sp:
        ...
        sp.finish(status=200, data=result)            # 省略しても response 行は出る

複数プロセスからの追記について:
    POSIX では追記モード(O_APPEND)で開いたファイルへの 1 回の write は事実上
    アトミックなので、1 イベント = 1 行 = 1 write に収める限り行が混ざらない。
    そのため data は MCP_LOG_MAX_CHARS で必ず切り詰める(既定 2000 文字)。
"""

from __future__ import annotations

import contextvars
import json
import logging
import os
import secrets
import sys
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_LOG_PATH = PROJECT_ROOT / "logs" / "mcp-trace.log"
DISABLED_VALUES = {"off", "none", "no", "false", "0", "-", "/dev/null"}
DEFAULT_MAX_CHARS = 2000

LOGGER_NAME = "mcp_trace"
TRACE_HEADER = "X-Trace-Id"
PARENT_SPAN_HEADER = "X-Parent-Span-Id"
TRACE_META_KEY = "traceId"
PARENT_SPAN_META_KEY = "parentSpanId"

# 値そのものを見つけたら伏せる秘密(API キーなど)
_SECRET_KEY_HINTS = ("api_key", "apikey", "api-key", "authorization", "secret", "token", "password")
_MASK = "***"

_trace_id: contextvars.ContextVar[str] = contextvars.ContextVar("mcp_trace_id", default="")
_span_id: contextvars.ContextVar[str] = contextvars.ContextVar("mcp_span_id", default="")

_component = "unknown"
_log_path: Path | None = None
_enabled = False
_secrets: set[str] = set()


# --- 設定 ---------------------------------------------------------------


def resolve_log_path(path: str | Path | None = None) -> Path | None:
    """使用するログファイルのパスを決める(引数 → 環境変数 → 既定値). 無効なら None."""
    raw = str(path) if path is not None else os.getenv("MCP_LOG_FILE", "")
    value = raw.strip()
    if value.lower() in DISABLED_VALUES:
        return None
    if not value:
        return DEFAULT_LOG_PATH
    resolved = Path(value).expanduser()
    return resolved if resolved.is_absolute() else (Path.cwd() / resolved)


def setup(
    component: str,
    *,
    path: str | Path | None = None,
    level: str | None = None,
    export_env: bool = False,
    **start_fields: Any,
) -> Path | None:
    """このプロセスのログ出力先を設定し、開始イベントを記録する.

    component はログに載るモジュール名(例: "product-mcp-server")。
    path を省略すると環境変数 MCP_LOG_FILE、それも無ければ既定パスを使う。
    export_env=True にすると、決定したパスを MCP_LOG_FILE に書き戻して
    子プロセス(MCP サーバーなど)に同じファイルを引き継がせる。
    戻り値は実際のログファイルのパス(無効化されている場合は None)。
    """
    global _component, _log_path, _enabled

    _component = component
    _log_path = resolve_log_path(path)
    logger = logging.getLogger(LOGGER_NAME)
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()
    logger.propagate = False
    logger.setLevel(getattr(logging, (level or os.getenv("MCP_LOG_LEVEL", "INFO")).upper(), logging.INFO))

    if _log_path is None:
        _enabled = False
        return None

    _log_path.parent.mkdir(parents=True, exist_ok=True)
    file_handler = logging.FileHandler(_log_path, mode="a", encoding="utf-8")
    file_handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(file_handler)
    if os.getenv("MCP_LOG_STDERR", "").strip() in {"1", "true", "yes"}:
        stderr_handler = logging.StreamHandler(sys.stderr)
        stderr_handler.setFormatter(logging.Formatter("%(message)s"))
        logger.addHandler(stderr_handler)
    _enabled = True

    if export_env:
        os.environ["MCP_LOG_FILE"] = str(_log_path)

    log_event("component.start", data={"log_file": str(_log_path), **start_fields})
    return _log_path


def is_enabled() -> bool:
    """ログが有効かどうか."""
    return _enabled


def log_path() -> Path | None:
    """現在のログファイルのパス."""
    return _log_path


def component() -> str:
    """このプロセスのモジュール名."""
    return _component


def register_secret(value: str | None) -> None:
    """ログに絶対出したくない値(API キーなど)を登録する."""
    if value and len(value) >= 8:
        _secrets.add(value)


def max_chars() -> int:
    try:
        return max(200, int(os.getenv("MCP_LOG_MAX_CHARS", str(DEFAULT_MAX_CHARS))))
    except ValueError:
        return DEFAULT_MAX_CHARS


def debug_enabled() -> bool:
    """MCP_LOG_LEVEL=DEBUG のときだけ詳細(LLM のメッセージ全体など)を記録する."""
    return logging.getLogger(LOGGER_NAME).isEnabledFor(logging.DEBUG)


# --- trace / span -------------------------------------------------------


def new_id(size: int = 4) -> str:
    return secrets.token_hex(size)


def new_trace(trace_id: str | None = None) -> str:
    """新しい trace(ユーザーの 1 依頼)を開始する."""
    value = trace_id or new_id(8)
    _trace_id.set(value)
    _span_id.set("")
    return value


def adopt(trace_id: str | None, parent_span: str | None = None) -> str:
    """他モジュールから受け取った trace を引き継ぐ(無ければ新規発番)."""
    value = (trace_id or "").strip() or new_id(8)
    _trace_id.set(value)
    _span_id.set((parent_span or "").strip())
    return value


def current_trace() -> str:
    return _trace_id.get()


def current_span() -> str:
    return _span_id.get()


def trace_headers() -> dict[str, str]:
    """HTTP で下流へ trace を伝播させるためのヘッダ."""
    headers = {TRACE_HEADER: current_trace() or new_trace()}
    if current_span():
        headers[PARENT_SPAN_HEADER] = current_span()
    return headers


def trace_meta() -> dict[str, str]:
    """MCP の `_meta` で下流へ trace を伝播させるための辞書."""
    meta = {TRACE_META_KEY: current_trace() or new_trace()}
    if current_span():
        meta[PARENT_SPAN_META_KEY] = current_span()
    return meta


def adopt_headers(headers: Mapping[str, str] | None) -> str:
    """HTTP ヘッダから trace を引き継ぐ."""
    lookup = {key.lower(): value for key, value in (headers or {}).items()}
    return adopt(lookup.get(TRACE_HEADER.lower()), lookup.get(PARENT_SPAN_HEADER.lower()))


def adopt_meta(meta: Mapping[str, Any] | None) -> str:
    """MCP の `_meta` から trace を引き継ぐ."""
    data = dict(meta or {})
    trace = data.get(TRACE_META_KEY)
    parent = data.get(PARENT_SPAN_META_KEY)
    return adopt(str(trace) if trace else None, str(parent) if parent else None)


# --- 記録 ---------------------------------------------------------------


def _mask_secrets(text: str) -> str:
    for secret in _secrets:
        text = text.replace(secret, _MASK)
    return text


def _redact(value: Any) -> Any:
    """キー名から秘密を推測して伏せる(再帰)."""
    if isinstance(value, Mapping):
        redacted: dict[str, Any] = {}
        for key, item in value.items():
            name = str(key).lower()
            redacted[str(key)] = _MASK if any(hint in name for hint in _SECRET_KEY_HINTS) else _redact(item)
        return redacted
    if isinstance(value, (list, tuple)):
        return [_redact(item) for item in value]
    return value


def _serialize(data: Any) -> Any:
    """data を JSON 化できる形にし、長すぎる場合は切り詰める."""
    if data is None:
        return None
    limit = max_chars()
    text = _mask_secrets(json.dumps(_redact(data), ensure_ascii=False, default=str))
    if len(text) <= limit:
        return json.loads(text)
    return {"_truncated": len(text), "text": text[:limit]}


def log_event(
    event: str,
    *,
    target: str = "",
    summary: str = "",
    data: Any = None,
    elapsed_ms: float | None = None,
    span: str = "",
    parent: str = "",
    level: int = logging.INFO,
) -> None:
    """1 イベントを 1 行の JSON として追記する."""
    if not _enabled:
        return
    record = {
        "ts": datetime.now(tz=timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        "component": _component,
        "event": event,
        "trace": current_trace(),
        "span": span or current_span(),
        "parent": parent,
        "pid": os.getpid(),
    }
    if target:
        record["target"] = target
    if summary:
        record["summary"] = _mask_secrets(summary)
    if elapsed_ms is not None:
        record["elapsed_ms"] = round(elapsed_ms, 1)
    if data is not None:
        record["data"] = _serialize(data)
    logging.getLogger(LOGGER_NAME).log(level, json.dumps(record, ensure_ascii=False, default=str))


class Span:
    """1 操作(リクエスト → レスポンス)を表すログの単位."""

    def __init__(self, kind: str, span_id: str, parent: str, target: str) -> None:
        self.kind = kind
        self.id = span_id
        self.parent = parent
        self.target = target
        self.started = time.perf_counter()
        self._response_fields: dict[str, Any] = {}

    @property
    def elapsed_ms(self) -> float:
        return (time.perf_counter() - self.started) * 1000

    def finish(self, *, summary: str = "", data: Any = None, **extra: Any) -> None:
        """レスポンス行に載せる内容を設定する(span を抜けるときに出力される)."""
        if summary:
            self._response_fields["summary"] = summary
        if data is not None:
            self._response_fields["data"] = data
        if extra:
            merged = dict(self._response_fields.get("data") or {})
            merged.update(extra)
            self._response_fields["data"] = merged

    def note(self, event: str, **fields: Any) -> None:
        """この span に属する補助的なイベントを記録する."""
        log_event(event, span=self.id, parent=self.parent, target=self.target, **fields)


@contextmanager
def span(
    kind: str,
    *,
    target: str = "",
    summary: str = "",
    data: Any = None,
    trace_id: str | None = None,
) -> Iterator[Span]:
    """`<kind>.request` と `<kind>.response`(失敗時は `<kind>.error`) を対で記録する.

    入れ子にすると、内側の span の parent に外側の span が入る。
    """
    if trace_id is not None:
        new_trace(trace_id)
    elif not current_trace():
        new_trace()

    parent = current_span()
    current = Span(kind, new_id(), parent, target)
    log_event(f"{kind}.request", target=target, summary=summary, data=data, span=current.id, parent=parent)
    token = _span_id.set(current.id)
    try:
        yield current
    except BaseException as exc:
        log_event(
            f"{kind}.error",
            target=target,
            summary=f"{type(exc).__name__}: {exc}",
            elapsed_ms=current.elapsed_ms,
            span=current.id,
            parent=parent,
            level=logging.ERROR,
        )
        raise
    else:
        log_event(
            f"{kind}.response",
            target=target,
            elapsed_ms=current.elapsed_ms,
            span=current.id,
            parent=parent,
            **current._response_fields,
        )
    finally:
        _span_id.reset(token)
