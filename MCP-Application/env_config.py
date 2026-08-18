"""`.env` ファイルから API キーなどの設定を読み込むヘルパー.

python-dotenv を使って `.env` を読み、環境変数として利用できるようにする。
ANTHROPIC_API_KEY / OPENAI_API_KEY を export せずにファイルで管理できる。

探索順(先に見つかったファイルの値が優先):
    1. 明示指定されたファイル(CLI の --env-file か 環境変数 MCP_ENV_FILE / CATALOG_ENV_FILE)
    2. MCP-Application/.env
    3. プロジェクトルートの .env
    4. カレントディレクトリの .env

既に export されている環境変数は上書きしない(override=False)。
"""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

APP_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = APP_DIR.parent
ENV_FILE_NAME = ".env"
#: `.env` のパスを指定できる環境変数(前が優先。CATALOG_ENV_FILE は以前の名前との互換)
ENV_FILE_VARIABLES = ("MCP_ENV_FILE", "CATALOG_ENV_FILE")

_loaded_files: list[Path] | None = None


def _env_file_from_environment() -> str | None:
    """環境変数で指定された `.env` のパスを返す."""
    for name in ENV_FILE_VARIABLES:
        value = os.getenv(name)
        if value:
            return value
    return None


def candidate_env_files(explicit: str | os.PathLike[str] | None = None) -> list[Path]:
    """読み込み候補の `.env` を優先順に返す(重複は除去する)."""
    candidates: list[Path] = []
    if explicit is None:
        explicit = _env_file_from_environment()
    if explicit:
        candidates.append(Path(explicit).expanduser())
    candidates.append(APP_DIR / ENV_FILE_NAME)
    candidates.append(PROJECT_ROOT / ENV_FILE_NAME)
    candidates.append(Path.cwd() / ENV_FILE_NAME)

    unique: list[Path] = []
    seen: set[str] = set()
    for path in candidates:
        key = str(path.expanduser().absolute())
        if key not in seen:
            seen.add(key)
            unique.append(path)
    return unique


def load_env_files(
    explicit: str | os.PathLike[str] | None = None,
    *,
    override: bool = False,
    force: bool = False,
) -> list[Path]:
    """`.env` を読み込み、実際に読み込んだファイルの一覧を返す.

    2 回目以降の呼び出しはキャッシュを返す(明示指定または force=True のときは再読込)。
    明示指定されたファイルが存在しない場合は FileNotFoundError を投げる。
    """
    global _loaded_files
    if _loaded_files is not None and not force and explicit is None:
        return _loaded_files

    if explicit is None:
        explicit = _env_file_from_environment()
    if explicit and not Path(explicit).expanduser().is_file():
        raise FileNotFoundError(f".env ファイルが見つかりません: {explicit}")

    loaded: list[Path] = []
    for path in candidate_env_files(explicit):
        if path.is_file():
            load_dotenv(path, override=override)
            loaded.append(path)
    _loaded_files = loaded
    return loaded


def loaded_files() -> list[Path]:
    """これまでに読み込んだ `.env` の一覧(未読込なら空リスト)."""
    return list(_loaded_files or [])


def reset_cache() -> None:
    """読み込み済みフラグを消す(主にテスト用)."""
    global _loaded_files
    _loaded_files = None
