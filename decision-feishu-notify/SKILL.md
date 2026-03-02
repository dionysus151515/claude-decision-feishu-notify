---
name: decision-feishu-notify
description: Wrap Codex or Claude CLI sessions and send Feishu webhook alerts whenever the terminal appears to be waiting for a yes/no or approval decision.
---

# Decision Feishu Notify

Use this skill when the user wants decision prompts from CLI agents (Codex, Claude, or similar) pushed to Feishu so they do not miss yes/no confirmations while multitasking.

## What this skill provides

- A PTY wrapper script: `scripts/agent_watch.py`
- Convenience launchers: `scripts/codex-watch` and `scripts/claude-watch`
- A reusable Python package entrypoint: `src/decision_feishu_notify/agent_watch.py`
- Decision prompt detection from terminal output
- Feishu webhook notifications with context, dedupe, and cooldown
- Configurable detection rules in `patterns.yaml`
- YAML webhook config via `config.yaml` (`feishu_webhook_url`)

## Quick start

1. Set webhook URL:

```bash
cp config.yaml.example config.yaml
# then edit config.yaml and fill feishu_webhook_url
```

2. Run your agent through the wrapper:

```bash
python3 scripts/agent_watch.py -- codex
```

Claude example:

```bash
python3 scripts/agent_watch.py -- claude
```

3. Optional alias:

```bash
alias codex-watch='/ABS_PATH/decision-feishu-notify/scripts/codex-watch'
alias claude-watch='/ABS_PATH/decision-feishu-notify/scripts/claude-watch'
```

## Common options

- `--webhook-url`: Override `FEISHU_WEBHOOK_URL`
- `--config-file`: Load webhook config YAML (default: `config.yaml` when present)
- `--cooldown-sec`: Avoid duplicate notifications for repeated prompts (default `120`)
- `--context-lines`: Number of recent lines included in notification (default `8`)
- `--patterns-file`: Load custom pattern config from a YAML file
- `--dry-run`: Print notification payload locally instead of sending webhook

## Notes

- The wrapper only sees sessions started through it.
- If a tool renders approvals in a non-terminal UI, this script cannot detect those prompts.
- Tune detection rules in `patterns.yaml` or pass `--patterns-file`.
