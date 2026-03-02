# decision-feishu-notify

终端里的 `codex` / `claude` 出现审批或确认（如 `Yes/No`）时，自动通过飞书 Webhook 推送提醒。

## 目标使用方式

你发布到 GitHub 后，用户只需要：

1. `git clone` 项目
2. 写入自己的 `config.yaml`（飞书 webhook）
3. 配置 `codex-watch` / `claude-watch` alias
4. 直接运行 `codex-watch` 或 `claude-watch`

## 1. Clone 项目

```bash
git clone <your-repo-url>
cd decision-feishu-notify
```

## 2. 配置飞书 webhook（YAML）

复制示例文件并填写自己的地址：

```bash
cp config.yaml.example config.yaml
```

编辑 `config.yaml`：

```yaml
feishu_webhook_url: "https://open.feishu.cn/open-apis/bot/v2/hook/你的token"
```

说明：`config.yaml` 已被 `.gitignore` 忽略，避免误提交密钥。

## 3. 配置 alias

将以下内容加入 `~/.zshrc`（或你的 shell rc 文件）：

```zsh
export DECISION_FEISHU_NOTIFY_HOME="$HOME/path/to/decision-feishu-notify"
alias codex-watch="$DECISION_FEISHU_NOTIFY_HOME/scripts/codex-watch"
alias claude-watch="$DECISION_FEISHU_NOTIFY_HOME/scripts/claude-watch"
```

生效：

```bash
source ~/.zshrc
```

## 4. 使用

```bash
# 新建终端窗口使用
codex-watch
# 或
claude-watch
```

## 5. 可选参数

如果需要临时覆盖配置，可直接调用底层脚本：

```bash
python3 scripts/agent_watch.py \
  --webhook-url "https://open.feishu.cn/open-apis/bot/v2/hook/override" \
  --patterns-file ./patterns.yaml \
  --cooldown-sec 120 \
  --context-lines 8 \
  --timeout-sec 3 \
  --retries 2 \
  -- codex
```

参数优先级：

1. `--webhook-url`
2. `FEISHU_WEBHOOK_URL` 环境变量
3. `config.yaml` 中的 `feishu_webhook_url`

## 6. patterns.yaml 规则配置

默认读取 `patterns.yaml`，可通过 `--patterns-file` 指定其他文件。

可配置字段：

- `prompt_patterns`
- `standalone_decision_patterns`
- `numbered_decision_patterns`
- `action_keywords`
- `pair_keywords`（格式 `left,right`）

## 7. 快速自测

```bash
python3 scripts/agent_watch.py \
  --dry-run -- bash -lc 'echo "Do you want to continue?"; echo "1. Yes"; echo "2. No"; sleep 1'
```

## 8. 开发测试

```bash
python3 -m pip install -e '.[dev]'
pytest -q
```
