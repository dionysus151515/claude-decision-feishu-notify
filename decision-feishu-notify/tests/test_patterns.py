from __future__ import annotations

from pathlib import Path

import pytest

from decision_feishu_notify.agent_watch import load_pattern_rules, looks_like_prompt


def test_load_rules_from_patterns_yaml(tmp_path: Path) -> None:
    cfg = tmp_path / "patterns.yaml"
    cfg.write_text(
        "\n".join(
            [
                "prompt_patterns:",
                "  - 'go'",
                "standalone_decision_patterns:",
                "  - '^go$'",
                "numbered_decision_patterns:",
                "  - '^\\d+\\. go$'",
                "action_keywords:",
                "  - 'press'",
                "pair_keywords:",
                "  - 'go,stop'",
            ]
        ),
        encoding="utf-8",
    )

    rules = load_pattern_rules(str(cfg))

    assert looks_like_prompt("go", rules) is True
    assert looks_like_prompt("go press key", rules) is True
    assert looks_like_prompt("should we go?", rules) is True


def test_invalid_regex_in_patterns_yaml_raises(tmp_path: Path) -> None:
    cfg = tmp_path / "bad_patterns.yaml"
    cfg.write_text(
        "\n".join(
            [
                "prompt_patterns:",
                "  - '(unterminated'",
            ]
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError):
        load_pattern_rules(str(cfg))
