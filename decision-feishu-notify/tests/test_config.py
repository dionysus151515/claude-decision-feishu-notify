from __future__ import annotations

from pathlib import Path

import pytest

from decision_feishu_notify.agent_watch import resolve_webhook_url


def test_resolve_webhook_url_from_config_file(tmp_path: Path, monkeypatch) -> None:
    cfg = tmp_path / "config.yaml"
    cfg.write_text('feishu_webhook_url: "https://open.feishu.cn/open-apis/bot/v2/hook/test"\n', encoding="utf-8")
    monkeypatch.delenv("FEISHU_WEBHOOK_URL", raising=False)

    value = resolve_webhook_url("", str(cfg))

    assert value.endswith("/test")


def test_env_webhook_has_priority_over_config(tmp_path: Path, monkeypatch) -> None:
    cfg = tmp_path / "config.yaml"
    cfg.write_text('feishu_webhook_url: "https://example.com/from-config"\n', encoding="utf-8")
    monkeypatch.setenv("FEISHU_WEBHOOK_URL", "https://example.com/from-env")

    value = resolve_webhook_url("", str(cfg))

    assert value == "https://example.com/from-env"


def test_missing_explicit_config_raises() -> None:
    with pytest.raises(FileNotFoundError):
        resolve_webhook_url("", "/tmp/not-exists-config.yaml")
