from __future__ import annotations

from decision_feishu_notify.agent_watch import (
    DecisionDetector,
    PromptEvent,
    FeishuNotifier,
    load_pattern_rules,
    safe_register_fd,
)


class _BadSelector:
    def register(self, _fd: int, _event: int) -> None:
        raise OSError("unsupported")


def _new_detector() -> DecisionDetector:
    rules = load_pattern_rules("")
    return DecisionDetector(
        tool_name="test",
        cwd="/tmp",
        cooldown_sec=0,
        context_lines=5,
        rules=rules,
    )


def test_detects_prompt_without_newline() -> None:
    detector = _new_detector()
    events = detector.feed_output("Do you want to continue?")

    assert len(events) == 1
    assert events[0].matched_line == "Do you want to continue?"


def test_single_notification_per_cycle_then_reset_on_input() -> None:
    detector = _new_detector()
    first = detector.feed_output("Do you want to continue?\n1. Yes\n2. No")

    assert len(first) == 1

    detector.feed_input("yes\n")
    second = detector.feed_output("Do you want to continue?\n")

    assert len(second) == 1


def test_safe_register_fd_handles_oserror() -> None:
    assert safe_register_fd(_BadSelector(), 0) is False


def test_notifier_stop_flushes_queue(monkeypatch) -> None:
    sent: list[str] = []

    def fake_send(self: FeishuNotifier, event: PromptEvent) -> None:
        sent.append(event.prompt_hash)

    monkeypatch.setattr(FeishuNotifier, "_send_with_retries", fake_send)
    notifier = FeishuNotifier(webhook_url="", timeout_sec=0.1, retries=0, dry_run=False)
    notifier.enqueue(
        PromptEvent(
            prompt_hash="abc123",
            tool_name="test",
            cwd="/tmp",
            matched_line="Do you want to continue?",
            context="Do you want to continue?",
            timestamp="2026-01-01 00:00:00 +0000",
        )
    )

    notifier.stop(flush=True, timeout_sec=1.0)

    assert sent == ["abc123"]
