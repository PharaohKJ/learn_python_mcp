"""`.env` からの設定読み込み(env_config)のテスト."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

import app
import env_config
from llm_agent import LLMConfig

API_KEY_VARIABLES = (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_MODEL",
    "ANTHROPIC_BASE_URL",
    "OPENAI_API_KEY",
    "OPENAI_MODEL",
    "OPENAI_BASE_URL",
    "CATALOG_API_BASE_URL",
    "INVENTORY_API_BASE_URL",
    "MCP_ENV_FILE",
    "CATALOG_ENV_FILE",
    "DEMO_VALUE",
)


@pytest.fixture
def sandbox(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """一時ディレクトリを「プロジェクトルート」に見せかけ、環境変数を隔離する."""
    original_environ = dict(os.environ)
    for name in API_KEY_VARIABLES:
        monkeypatch.delenv(name, raising=False)

    app_dir = tmp_path / "MCP-Application"
    work_dir = tmp_path / "work"
    app_dir.mkdir()
    work_dir.mkdir()
    monkeypatch.setattr(env_config, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(env_config, "APP_DIR", app_dir)
    monkeypatch.chdir(work_dir)
    env_config.reset_cache()

    yield tmp_path

    env_config.reset_cache()
    # .env 経由で os.environ に入った値をテスト後に残さない
    os.environ.clear()
    os.environ.update(original_environ)


def test_loads_api_key_from_project_root_env(sandbox: Path) -> None:
    (sandbox / ".env").write_text("ANTHROPIC_API_KEY=sk-ant-root\n", encoding="utf-8")

    loaded = env_config.load_env_files()

    assert loaded == [sandbox / ".env"]
    assert os.environ["ANTHROPIC_API_KEY"] == "sk-ant-root"


def test_loads_env_from_application_directory(sandbox: Path) -> None:
    (env_config.APP_DIR / ".env").write_text("OPENAI_API_KEY=sk-client\n", encoding="utf-8")

    loaded = env_config.load_env_files()

    assert loaded == [env_config.APP_DIR / ".env"]
    assert os.environ["OPENAI_API_KEY"] == "sk-client"


def test_application_env_takes_precedence_over_project_root(sandbox: Path) -> None:
    (env_config.APP_DIR / ".env").write_text("ANTHROPIC_API_KEY=sk-client\n", encoding="utf-8")
    (sandbox / ".env").write_text("ANTHROPIC_API_KEY=sk-root\n", encoding="utf-8")

    loaded = env_config.load_env_files()

    assert len(loaded) == 2
    assert os.environ["ANTHROPIC_API_KEY"] == "sk-client"


def test_exported_environment_variable_wins_over_env_file(
    sandbox: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """export 済みの値は `.env` で上書きされない(override=False)."""
    (sandbox / ".env").write_text("ANTHROPIC_API_KEY=sk-from-file\n", encoding="utf-8")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-exported")

    env_config.load_env_files()

    assert os.environ["ANTHROPIC_API_KEY"] == "sk-exported"


def test_override_true_replaces_existing_value(
    sandbox: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (sandbox / ".env").write_text("ANTHROPIC_API_KEY=sk-from-file\n", encoding="utf-8")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-exported")

    env_config.load_env_files(override=True)

    assert os.environ["ANTHROPIC_API_KEY"] == "sk-from-file"


def test_explicit_path_has_highest_priority(sandbox: Path) -> None:
    explicit = sandbox / "secrets" / "custom.env"
    explicit.parent.mkdir()
    explicit.write_text("ANTHROPIC_API_KEY=sk-explicit\n", encoding="utf-8")
    (sandbox / ".env").write_text("ANTHROPIC_API_KEY=sk-root\n", encoding="utf-8")

    loaded = env_config.load_env_files(explicit)

    assert loaded[0] == explicit
    assert os.environ["ANTHROPIC_API_KEY"] == "sk-explicit"


def test_explicit_path_from_environment_variable(
    sandbox: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    explicit = sandbox / "custom.env"
    explicit.write_text("OPENAI_API_KEY=sk-env-var\n", encoding="utf-8")
    monkeypatch.setenv("MCP_ENV_FILE", str(explicit))

    loaded = env_config.load_env_files()

    assert explicit in loaded
    assert os.environ["OPENAI_API_KEY"] == "sk-env-var"


def test_legacy_catalog_env_file_variable_is_accepted(
    sandbox: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """以前の名前 CATALOG_ENV_FILE でも指定できる(互換)."""
    explicit = sandbox / "legacy.env"
    explicit.write_text("OPENAI_API_KEY=sk-legacy\n", encoding="utf-8")
    monkeypatch.setenv("CATALOG_ENV_FILE", str(explicit))

    loaded = env_config.load_env_files()

    assert explicit in loaded
    assert os.environ["OPENAI_API_KEY"] == "sk-legacy"


def test_mcp_env_file_wins_over_catalog_env_file(
    sandbox: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    new_style = sandbox / "new.env"
    new_style.write_text("OPENAI_API_KEY=sk-new\n", encoding="utf-8")
    legacy = sandbox / "legacy.env"
    legacy.write_text("OPENAI_API_KEY=sk-legacy\n", encoding="utf-8")
    monkeypatch.setenv("MCP_ENV_FILE", str(new_style))
    monkeypatch.setenv("CATALOG_ENV_FILE", str(legacy))

    loaded = env_config.load_env_files()

    assert loaded[0] == new_style
    assert legacy not in loaded
    assert os.environ["OPENAI_API_KEY"] == "sk-new"


def test_missing_explicit_path_raises(sandbox: Path) -> None:
    with pytest.raises(FileNotFoundError):
        env_config.load_env_files(sandbox / "not-exists.env")


def test_no_env_file_keeps_environment_untouched(sandbox: Path) -> None:
    before = dict(os.environ)

    assert env_config.load_env_files() == []
    assert dict(os.environ) == before


def test_comments_quotes_and_export_are_handled(sandbox: Path) -> None:
    (sandbox / ".env").write_text(
        "# コメント行\n"
        "\n"
        'ANTHROPIC_API_KEY="sk-ant-quoted"\n'
        "export OPENAI_API_KEY=sk-openai\n"
        "DEMO_VALUE=1  # 行末コメント\n",
        encoding="utf-8",
    )

    env_config.load_env_files()

    assert os.environ["ANTHROPIC_API_KEY"] == "sk-ant-quoted"
    assert os.environ["OPENAI_API_KEY"] == "sk-openai"
    assert os.environ["DEMO_VALUE"] == "1"


def test_result_is_cached_until_force(sandbox: Path) -> None:
    assert env_config.load_env_files() == []

    (sandbox / ".env").write_text("ANTHROPIC_API_KEY=sk-later\n", encoding="utf-8")

    assert env_config.load_env_files() == []  # キャッシュが返る
    assert env_config.load_env_files(force=True) == [sandbox / ".env"]
    assert os.environ["ANTHROPIC_API_KEY"] == "sk-later"


def test_loaded_files_reports_read_files(sandbox: Path) -> None:
    assert env_config.loaded_files() == []

    (sandbox / ".env").write_text("DEMO_VALUE=1\n", encoding="utf-8")
    env_config.load_env_files()

    assert env_config.loaded_files() == [sandbox / ".env"]


def test_candidate_order(sandbox: Path) -> None:
    candidates = env_config.candidate_env_files(sandbox / "custom.env")

    assert candidates == [
        sandbox / "custom.env",
        env_config.APP_DIR / ".env",
        sandbox / ".env",
        Path.cwd() / ".env",
    ]


def test_llm_config_from_env_uses_env_file_for_anthropic(sandbox: Path) -> None:
    (sandbox / ".env").write_text(
        "ANTHROPIC_API_KEY=sk-ant-file\nANTHROPIC_MODEL=claude-test\n", encoding="utf-8"
    )

    config = LLMConfig.from_env()

    assert config is not None
    assert config.provider == "anthropic"
    assert config.api_key == "sk-ant-file"
    assert config.model == "claude-test"


def test_llm_config_from_env_uses_env_file_for_openai(sandbox: Path) -> None:
    (sandbox / ".env").write_text(
        "OPENAI_API_KEY=sk-openai-file\nOPENAI_BASE_URL=http://127.0.0.1:11434/v1/\n",
        encoding="utf-8",
    )

    config = LLMConfig.from_env()

    assert config is not None
    assert config.provider == "openai"
    assert config.api_key == "sk-openai-file"
    assert config.base_url == "http://127.0.0.1:11434/v1"


def test_llm_config_from_env_returns_none_without_keys(sandbox: Path) -> None:
    (sandbox / ".env").write_text("CATALOG_API_BASE_URL=http://127.0.0.1:8765\n", encoding="utf-8")

    assert LLMConfig.from_env() is None
    assert os.environ["CATALOG_API_BASE_URL"] == "http://127.0.0.1:8765"


def test_cli_accepts_env_file_option() -> None:
    parser = app.build_parser()

    assert parser.parse_args([]).env_file is None
    assert parser.parse_args(["--env-file", "/tmp/x.env"]).env_file == "/tmp/x.env"


def test_resolve_llm_config_uses_env_file(sandbox: Path) -> None:
    (sandbox / ".env").write_text("OPENAI_API_KEY=sk-openai-file\n", encoding="utf-8")

    config = app.resolve_llm_config()

    assert config.provider == "openai"
    assert config.api_key == "sk-openai-file"


def test_resolve_llm_config_requires_key(sandbox: Path) -> None:
    """キーが無い場合はフォールバックせず、設定方法を案内して終了する."""
    with pytest.raises(SystemExit) as excinfo:
        app.resolve_llm_config()

    message = str(excinfo.value)
    assert "ANTHROPIC_API_KEY" in message
    assert "OPENAI_API_KEY" in message
    assert ".env" in message


def test_cli_has_no_rule_based_agent_option() -> None:
    """ルールベースへの切り替えオプションは存在しない(LLM 必須)."""
    with pytest.raises(SystemExit):
        app.build_parser().parse_args(["--agent", "rule"])


def test_env_file_variables_order() -> None:
    assert env_config.ENV_FILE_VARIABLES == ("MCP_ENV_FILE", "CATALOG_ENV_FILE")
