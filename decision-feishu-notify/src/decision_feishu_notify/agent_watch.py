#!/usr/bin/env python3
"""Wrap an interactive CLI and alert Feishu when approval-style prompts appear."""

from __future__ import annotations

import argparse
import codecs
import collections
import dataclasses
import fcntl
import hashlib
import json
import os
import pty
import queue
import re
import selectors
import signal
import struct
import sys
import termios
import threading
import time
import tty
import urllib.error
import urllib.request
from pathlib import Path
from typing import Deque, Dict, List, Optional, Pattern, Sequence, Tuple


ANSI_ESCAPE_RE = re.compile(r"\x1B\[[0-?]*[ -/]*[@-~]")
DEFAULT_PROMPT_PATTERNS = [
    r"(?:\b(?:yes/no|y/n)\b|^\s*(?:\d+[\.\)]\s*)?(?:yes|no)\b)",
    r"\b(?:approve|approval|allow|deny|reject)\b",
    r"\b(?:confirm|confirmation|need\s+input|requires?\s+input)\b",
    r"\b(?:do you want to|would you like to|continue|proceed)\b",
    r"(?:\[\s*y\s*/\s*n\s*\]|\[\s*yes\s*/\s*no\s*\]|\(\s*y\s*/\s*n\s*\)|\(\s*yes\s*/\s*no\s*\))",
    r"(?:\u662f\u5426\u7ee7\u7eed|\u9700\u8981\u786e\u8ba4|\u6279\u51c6|\u62d2\u7edd|\u5141\u8bb8)",
]
DEFAULT_STANDALONE_DECISION_PATTERNS = [r"^\s*(?:yes|no)\s*$"]
DEFAULT_NUMBERED_DECISION_PATTERNS = [r"^\s*(?:[>\-*]\s*)?\d+[\.\)]\s*(?:yes|no)\b"]
DEFAULT_ACTION_KEYWORDS = ["enter", "type", "input", "choose", "select", "option"]
DEFAULT_PAIR_KEYWORDS = [("yes", "no"), ("approve", "deny")]

USER_DECISION_RE = re.compile(
    r"^\s*(?:y|yes|n|no|approve|approved|allow|deny|denied|reject|rejected)\s*$",
    re.IGNORECASE,
)
RESOLUTION_OUTPUT_RE = re.compile(
    r"\b(?:approved|denied|rejected|cancelled|aborted|continuing|proceeding|resumed)\b",
    re.IGNORECASE,
)
MAX_LINE_LENGTH = 600


@dataclasses.dataclass
class PatternRules:
    prompt_patterns: List[Pattern[str]]
    standalone_decision_patterns: List[Pattern[str]]
    numbered_decision_patterns: List[Pattern[str]]
    action_keywords: List[str]
    pair_keywords: List[Tuple[str, str]]


@dataclasses.dataclass
class PromptEvent:
    prompt_hash: str
    tool_name: str
    cwd: str
    matched_line: str
    context: str
    timestamp: str


def strip_ansi(text: str) -> str:
    return ANSI_ESCAPE_RE.sub("", text)


def normalize_line(text: str) -> str:
    return strip_ansi(text).strip()


def _parse_scalar(raw: str) -> object:
    value = raw.strip()
    if not value:
        return ""
    if value.startswith(("'", '"')) and value.endswith(("'", '"')):
        return value[1:-1]
    lowered = value.lower()
    if lowered == "true":
        return True
    if lowered == "false":
        return False
    return value


def parse_simple_yaml_file(path: Path) -> Dict[str, object]:
    data: Dict[str, object] = {}
    current_key: Optional[str] = None

    for line_no, raw_line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue

        if line.startswith("- "):
            if current_key is None:
                raise ValueError(f"{path}:{line_no} list item without a key")
            current = data.get(current_key)
            if not isinstance(current, list):
                raise ValueError(f"{path}:{line_no} key '{current_key}' is not a list")
            current.append(_parse_scalar(line[2:]))
            continue

        if ":" not in line:
            raise ValueError(f"{path}:{line_no} expected 'key: value' or list item")

        key, rest = line.split(":", 1)
        key = key.strip()
        rest = rest.strip()
        if not key:
            raise ValueError(f"{path}:{line_no} missing key")

        if not rest:
            data[key] = []
            current_key = key
        else:
            data[key] = _parse_scalar(rest)
            current_key = None

    return data


def _as_string_list(raw: object, key: str) -> List[str]:
    if not isinstance(raw, list):
        raise ValueError(f"'{key}' must be a list")
    out: List[str] = []
    for item in raw:
        if not isinstance(item, str):
            raise ValueError(f"'{key}' only accepts string items")
        out.append(item)
    return out


def _compile_patterns(patterns: Sequence[str], key: str) -> List[Pattern[str]]:
    compiled: List[Pattern[str]] = []
    for pattern in patterns:
        try:
            compiled.append(re.compile(pattern, re.IGNORECASE))
        except re.error as exc:
            raise ValueError(f"invalid regex in '{key}': {pattern} ({exc})") from exc
    return compiled


def _parse_pair_keywords(items: Sequence[str]) -> List[Tuple[str, str]]:
    pairs: List[Tuple[str, str]] = []
    for item in items:
        left, sep, right = item.partition(",")
        if not sep:
            raise ValueError("'pair_keywords' item must be 'left,right'")
        left = left.strip().lower()
        right = right.strip().lower()
        if not left or not right:
            raise ValueError("'pair_keywords' item must contain two non-empty words")
        pairs.append((left, right))
    return pairs


def _default_pattern_rules() -> PatternRules:
    return PatternRules(
        prompt_patterns=_compile_patterns(DEFAULT_PROMPT_PATTERNS, "prompt_patterns"),
        standalone_decision_patterns=_compile_patterns(
            DEFAULT_STANDALONE_DECISION_PATTERNS,
            "standalone_decision_patterns",
        ),
        numbered_decision_patterns=_compile_patterns(
            DEFAULT_NUMBERED_DECISION_PATTERNS,
            "numbered_decision_patterns",
        ),
        action_keywords=[keyword.lower() for keyword in DEFAULT_ACTION_KEYWORDS],
        pair_keywords=[(left.lower(), right.lower()) for left, right in DEFAULT_PAIR_KEYWORDS],
    )


def _candidate_default_pattern_paths() -> List[Path]:
    module_file = Path(__file__).resolve()
    candidates = [
        module_file.parents[2] / "patterns.yaml",
        module_file.with_name("patterns.yaml"),
    ]
    ordered: List[Path] = []
    for path in candidates:
        if path not in ordered:
            ordered.append(path)
    return ordered


def resolve_patterns_path(explicit: str) -> Optional[Path]:
    if explicit:
        path = Path(explicit).expanduser()
        if not path.exists():
            raise FileNotFoundError(f"patterns file not found: {path}")
        return path

    env_path = os.getenv("AGENT_WATCH_PATTERNS_FILE", "").strip()
    if env_path:
        path = Path(env_path).expanduser()
        if not path.exists():
            raise FileNotFoundError(f"patterns file not found: {path}")
        return path

    for path in _candidate_default_pattern_paths():
        if path.exists():
            return path
    return None


def _candidate_default_config_paths() -> List[Path]:
    module_file = Path(__file__).resolve()
    return [module_file.parents[2] / "config.yaml"]


def resolve_config_path(explicit: str) -> Optional[Path]:
    if explicit:
        path = Path(explicit).expanduser()
        if not path.exists():
            raise FileNotFoundError(f"config file not found: {path}")
        return path

    env_path = os.getenv("AGENT_WATCH_CONFIG_FILE", "").strip()
    if env_path:
        path = Path(env_path).expanduser()
        if not path.exists():
            raise FileNotFoundError(f"config file not found: {path}")
        return path

    for path in _candidate_default_config_paths():
        if path.exists():
            return path
    return None


def load_webhook_url_from_config(explicit_path: str = "") -> str:
    path = resolve_config_path(explicit_path)
    if path is None:
        return ""

    parsed = parse_simple_yaml_file(path)
    raw_value = parsed.get("feishu_webhook_url", "")
    if raw_value is None:
        return ""
    if not isinstance(raw_value, str):
        raise ValueError("'feishu_webhook_url' must be a string")
    return raw_value.strip()


def resolve_webhook_url(cli_webhook_url: str, explicit_config_path: str) -> str:
    if cli_webhook_url.strip():
        return cli_webhook_url.strip()

    env_webhook = os.getenv("FEISHU_WEBHOOK_URL", "").strip()
    if env_webhook:
        return env_webhook

    return load_webhook_url_from_config(explicit_config_path)


def load_pattern_rules(explicit_path: str = "") -> PatternRules:
    rules = _default_pattern_rules()
    path = resolve_patterns_path(explicit_path)
    if path is None:
        return rules

    parsed = parse_simple_yaml_file(path)
    if "prompt_patterns" in parsed:
        rules.prompt_patterns = _compile_patterns(
            _as_string_list(parsed["prompt_patterns"], "prompt_patterns"),
            "prompt_patterns",
        )
    if "standalone_decision_patterns" in parsed:
        rules.standalone_decision_patterns = _compile_patterns(
            _as_string_list(parsed["standalone_decision_patterns"], "standalone_decision_patterns"),
            "standalone_decision_patterns",
        )
    if "numbered_decision_patterns" in parsed:
        rules.numbered_decision_patterns = _compile_patterns(
            _as_string_list(parsed["numbered_decision_patterns"], "numbered_decision_patterns"),
            "numbered_decision_patterns",
        )
    if "action_keywords" in parsed:
        rules.action_keywords = [
            item.lower() for item in _as_string_list(parsed["action_keywords"], "action_keywords")
        ]
    if "pair_keywords" in parsed:
        rules.pair_keywords = _parse_pair_keywords(
            _as_string_list(parsed["pair_keywords"], "pair_keywords")
        )

    return rules


def looks_like_prompt(line: str, rules: PatternRules) -> bool:
    if not line:
        return False
    if len(line) > MAX_LINE_LENGTH:
        return False
    if not any(pattern.search(line) for pattern in rules.prompt_patterns):
        return False

    lowered = line.lower()
    if any(pattern.search(line) for pattern in rules.standalone_decision_patterns):
        return True
    if any(pattern.search(line) for pattern in rules.numbered_decision_patterns):
        return True
    if "?" in line:
        return True
    if any(keyword in lowered for keyword in rules.action_keywords):
        return True
    if any(left in lowered and right in lowered for left, right in rules.pair_keywords):
        return True
    return False


def now_iso() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S %z", time.localtime())


class DecisionDetector:
    def __init__(
        self,
        tool_name: str,
        cwd: str,
        cooldown_sec: float,
        context_lines: int,
        rules: PatternRules,
    ) -> None:
        self.tool_name = tool_name
        self.cwd = cwd
        self.cooldown_sec = cooldown_sec
        self.rules = rules
        self.recent_lines: Deque[str] = collections.deque(maxlen=context_lines)
        self.last_sent_at: Dict[str, float] = {}
        self.active_prompt_hash: Optional[str] = None
        self.output_buffer = ""
        self.input_buffer = ""
        self._last_partial_seen = ""

    def feed_output(self, text: str) -> List[PromptEvent]:
        events: List[PromptEvent] = []
        normalized = text.replace("\r", "\n")
        self.output_buffer += normalized

        while "\n" in self.output_buffer:
            line, self.output_buffer = self.output_buffer.split("\n", 1)
            clean = normalize_line(line)
            if not clean:
                self._last_partial_seen = ""
                continue
            events.extend(self._process_candidate(clean, add_to_context=True))
            self._last_partial_seen = ""

        partial_clean = normalize_line(self.output_buffer)
        if partial_clean and partial_clean != self._last_partial_seen:
            events.extend(self._process_candidate(partial_clean, add_to_context=False))
            self._last_partial_seen = partial_clean
        if not partial_clean:
            self._last_partial_seen = ""

        return events

    def feed_input(self, text: str) -> None:
        if "\x03" in text or "\x04" in text:
            self.active_prompt_hash = None
        normalized = text.replace("\r", "\n")
        self.input_buffer += normalized
        while "\n" in self.input_buffer:
            line, self.input_buffer = self.input_buffer.split("\n", 1)
            clean = line.strip()
            if self.active_prompt_hash and USER_DECISION_RE.match(clean):
                self.active_prompt_hash = None

    def _process_candidate(self, clean: str, add_to_context: bool) -> List[PromptEvent]:
        events: List[PromptEvent] = []
        if add_to_context:
            self.recent_lines.append(clean)
        if self.active_prompt_hash and RESOLUTION_OUTPUT_RE.search(clean):
            self.active_prompt_hash = None
        if looks_like_prompt(clean, self.rules):
            event = self._maybe_create_event(clean)
            if event is not None:
                events.append(event)
        return events

    def _maybe_create_event(self, matched_line: str) -> Optional[PromptEvent]:
        # Keep one notification per active decision cycle to avoid spam.
        if self.active_prompt_hash:
            return None
        context_lines = list(self.recent_lines)
        if not context_lines or context_lines[-1] != matched_line:
            context_lines.append(matched_line)
        context_text = "\n".join(context_lines)
        hash_input = f"{matched_line}\n--\n{context_text[-700:]}"
        prompt_hash = hashlib.sha1(hash_input.encode("utf-8")).hexdigest()[:12]
        now_ts = time.time()
        last_ts = self.last_sent_at.get(prompt_hash, 0.0)
        if (now_ts - last_ts) < self.cooldown_sec:
            return None
        self.last_sent_at[prompt_hash] = now_ts
        self.active_prompt_hash = prompt_hash
        return PromptEvent(
            prompt_hash=prompt_hash,
            tool_name=self.tool_name,
            cwd=self.cwd,
            matched_line=matched_line,
            context=context_text,
            timestamp=now_iso(),
        )


class FeishuNotifier:
    def __init__(
        self,
        webhook_url: str,
        timeout_sec: float,
        retries: int,
        dry_run: bool,
    ) -> None:
        self.webhook_url = webhook_url
        self.timeout_sec = timeout_sec
        self.retries = retries
        self.dry_run = dry_run
        self.queue: "queue.Queue[Optional[PromptEvent]]" = queue.Queue()
        self.thread = threading.Thread(target=self._worker, daemon=True)
        self._stopped = False
        self.thread.start()

    def enqueue(self, event: PromptEvent) -> None:
        self.queue.put(event)

    def stop(self, flush: bool = True, timeout_sec: float = 10.0) -> None:
        if self._stopped:
            return
        if flush:
            self.queue.join()
        self.queue.put(None)
        self.thread.join(timeout=timeout_sec)
        self._stopped = True

    def _worker(self) -> None:
        while True:
            event = self.queue.get()
            try:
                if event is None:
                    return
                self._send_with_retries(event)
            finally:
                self.queue.task_done()

    def _send_with_retries(self, event: PromptEvent) -> None:
        if self.dry_run:
            payload = self._build_payload(event)
            print(
                "[agent-watch] dry-run Feishu payload:\n"
                + json.dumps(payload, ensure_ascii=False, indent=2),
                file=sys.stderr,
            )
            return

        if not self.webhook_url:
            print(
                "[agent-watch] webhook URL is empty; skipping notification.",
                file=sys.stderr,
            )
            return

        for attempt in range(self.retries + 1):
            try:
                self._post_payload(self._build_payload(event))
                return
            except Exception as exc:  # pylint: disable=broad-except
                is_last = attempt == self.retries
                if is_last:
                    print(
                        f"[agent-watch] failed to notify Feishu: {exc}",
                        file=sys.stderr,
                    )
                    return
                sleep_sec = min(2.0 * (2**attempt), 8.0)
                time.sleep(sleep_sec)

    def _build_payload(self, event: PromptEvent) -> Dict[str, object]:
        context = event.context
        if len(context) > 900:
            context = context[-900:]
        text = (
            f"[Decision needed] {event.tool_name} is waiting for your input.\n"
            f"Time: {event.timestamp}\n"
            f"Project: {event.cwd}\n"
            f"Prompt: {event.matched_line}\n"
            f"Prompt ID: {event.prompt_hash}\n"
            "Context:\n"
            f"{context}\n\n"
            "Action: return to terminal and answer yes/no."
        )
        return {"msg_type": "text", "content": {"text": text}}

    def _post_payload(self, payload: Dict[str, object]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            self.webhook_url,
            data=body,
            headers={"Content-Type": "application/json; charset=utf-8"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_sec) as response:
                status = response.getcode()
                content = response.read().decode("utf-8", errors="ignore")
        except urllib.error.URLError as exc:
            raise RuntimeError(f"network error: {exc}") from exc

        if status < 200 or status >= 300:
            raise RuntimeError(f"http status {status}")

        if not content:
            return
        try:
            parsed = json.loads(content)
        except json.JSONDecodeError:
            return
        status_code = parsed.get("StatusCode", parsed.get("code", 0))
        if status_code not in (0, "0", None):
            message = parsed.get("StatusMessage", parsed.get("msg", "unknown error"))
            raise RuntimeError(f"Feishu API error {status_code}: {message}")


def get_window_size(fd: int) -> Optional[bytes]:
    try:
        return fcntl.ioctl(fd, termios.TIOCGWINSZ, struct.pack("HHHH", 0, 0, 0, 0))
    except OSError:
        return None


def set_window_size(fd: int, winsz: Optional[bytes]) -> None:
    if winsz is None:
        return
    try:
        fcntl.ioctl(fd, termios.TIOCSWINSZ, winsz)
    except OSError:
        return


def decode_exit_status(status: int) -> int:
    if os.WIFEXITED(status):
        return os.WEXITSTATUS(status)
    if os.WIFSIGNALED(status):
        return 128 + os.WTERMSIG(status)
    return 1


def safe_register_fd(selector: selectors.BaseSelector, fd: int) -> bool:
    try:
        selector.register(fd, selectors.EVENT_READ)
        return True
    except OSError:
        return False


def run_wrapped_command(
    command: List[str],
    detector: DecisionDetector,
    notifier: FeishuNotifier,
) -> int:
    pid, master_fd = pty.fork()
    if pid == 0:
        os.execvp(command[0], command)
        os._exit(127)

    stdin_fd = sys.stdin.fileno()
    stdout_fd = sys.stdout.fileno()
    stdin_is_tty = os.isatty(stdin_fd)
    use_raw_stdin = stdin_is_tty
    old_term_settings = None
    child_status: Optional[int] = None

    winsz = get_window_size(stdin_fd) if stdin_is_tty else None
    set_window_size(master_fd, winsz)

    previous_sigwinch = None
    if stdin_is_tty:
        previous_sigwinch = signal.getsignal(signal.SIGWINCH)

        def on_sigwinch(_: int, __: object) -> None:
            set_window_size(master_fd, get_window_size(stdin_fd))

        signal.signal(signal.SIGWINCH, on_sigwinch)

    out_decoder = codecs.getincrementaldecoder("utf-8")(errors="ignore")
    in_decoder = codecs.getincrementaldecoder("utf-8")(errors="ignore")
    selector = selectors.DefaultSelector()
    selector.register(master_fd, selectors.EVENT_READ)
    stdin_registered = safe_register_fd(selector, stdin_fd)
    if not stdin_registered:
        print(
            "[agent-watch] stdin is not selectable in this environment; input forwarding disabled.",
            file=sys.stderr,
        )

    try:
        if use_raw_stdin and stdin_registered:
            old_term_settings = termios.tcgetattr(stdin_fd)
            tty.setraw(stdin_fd)

        while True:
            for key, _ in selector.select(timeout=0.2):
                if key.fd == master_fd:
                    try:
                        data = os.read(master_fd, 4096)
                    except OSError:
                        data = b""
                    if not data:
                        selector.unregister(master_fd)
                        os.close(master_fd)
                        master_fd = -1
                        continue
                    os.write(stdout_fd, data)
                    output_text = out_decoder.decode(data)
                    for event in detector.feed_output(output_text):
                        notifier.enqueue(event)
                elif key.fd == stdin_fd:
                    try:
                        data = os.read(stdin_fd, 1024)
                    except OSError:
                        data = b""
                    if not data:
                        selector.unregister(stdin_fd)
                        continue
                    if master_fd != -1:
                        try:
                            os.write(master_fd, data)
                        except OSError:
                            pass
                    input_text = in_decoder.decode(data)
                    detector.feed_input(input_text)

            if child_status is None:
                waited_pid, status = os.waitpid(pid, os.WNOHANG)
                if waited_pid == pid:
                    child_status = status
            if master_fd == -1 and child_status is not None:
                break

        if child_status is None:
            _, child_status = os.waitpid(pid, 0)
        return decode_exit_status(child_status)
    finally:
        if use_raw_stdin and old_term_settings is not None:
            termios.tcsetattr(stdin_fd, termios.TCSADRAIN, old_term_settings)
        if stdin_is_tty and previous_sigwinch is not None:
            signal.signal(signal.SIGWINCH, previous_sigwinch)
        try:
            selector.close()
        except Exception:  # pylint: disable=broad-except
            pass
        if master_fd != -1:
            try:
                os.close(master_fd)
            except OSError:
                pass


def parse_args(argv: List[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Wrap an interactive CLI in a PTY and send Feishu webhook alerts when "
            "approval-style prompts are detected."
        )
    )
    parser.add_argument("--webhook-url", default="")
    parser.add_argument("--config-file", default="")
    parser.add_argument("--tool-name", default="")
    parser.add_argument("--cooldown-sec", type=float, default=120.0)
    parser.add_argument("--context-lines", type=int, default=8)
    parser.add_argument("--timeout-sec", type=float, default=3.0)
    parser.add_argument("--retries", type=int, default=2)
    parser.add_argument("--patterns-file", default="")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument(
        "command",
        nargs=argparse.REMAINDER,
        help="Command to run, for example: -- codex",
    )
    args = parser.parse_args(argv)

    if args.command and args.command[0] == "--":
        args.command = args.command[1:]
    if not args.command:
        parser.error("missing wrapped command, example: -- codex")
    if args.context_lines < 1:
        parser.error("--context-lines must be >= 1")
    if args.cooldown_sec < 0:
        parser.error("--cooldown-sec must be >= 0")
    if args.timeout_sec <= 0:
        parser.error("--timeout-sec must be > 0")
    if args.retries < 0:
        parser.error("--retries must be >= 0")
    return args


def main(argv: Optional[List[str]] = None) -> int:
    args = parse_args(argv if argv is not None else sys.argv[1:])
    try:
        rules = load_pattern_rules(args.patterns_file)
        webhook_url = resolve_webhook_url(args.webhook_url, args.config_file)
    except (FileNotFoundError, ValueError) as exc:
        print(f"[agent-watch] invalid configuration: {exc}", file=sys.stderr)
        return 2

    tool_name = args.tool_name or os.path.basename(args.command[0])
    detector = DecisionDetector(
        tool_name=tool_name,
        cwd=os.getcwd(),
        cooldown_sec=args.cooldown_sec,
        context_lines=args.context_lines,
        rules=rules,
    )
    notifier = FeishuNotifier(
        webhook_url=webhook_url,
        timeout_sec=args.timeout_sec,
        retries=args.retries,
        dry_run=args.dry_run,
    )

    if not webhook_url and not args.dry_run:
        print(
            "[agent-watch] webhook URL is empty (CLI/env/config not set); notifications are disabled.",
            file=sys.stderr,
        )

    try:
        return run_wrapped_command(args.command, detector, notifier)
    finally:
        notifier.stop(flush=True)


def console_main() -> None:
    raise SystemExit(main())


def _fixed_tool_main(tool: str) -> int:
    argv = list(sys.argv[1:])
    if "--" not in argv:
        argv.extend(["--", tool])
    return main(argv)


def codex_watch_main() -> None:
    raise SystemExit(_fixed_tool_main("codex"))


def claude_watch_main() -> None:
    raise SystemExit(_fixed_tool_main("claude"))


if __name__ == "__main__":
    console_main()
