#!/usr/bin/env python3
"""Script entrypoint for skill usage without package installation."""

from __future__ import annotations

import os
import sys


def _bootstrap_src_path() -> None:
    script_dir = os.path.dirname(os.path.abspath(__file__))
    skill_root = os.path.dirname(script_dir)
    src_path = os.path.join(skill_root, "src")
    if src_path not in sys.path:
        sys.path.insert(0, src_path)


def main() -> int:
    _bootstrap_src_path()
    from decision_feishu_notify.agent_watch import main as module_main

    return module_main(sys.argv[1:])


if __name__ == "__main__":
    raise SystemExit(main())
