#!/usr/bin/env python3
"""Resolve canonical GitHub Actions runner labels and event priority."""
from __future__ import annotations

import json
import os

SIZES = ("small", "standard", "large", "xlarge", "2xlarge")
PRIORITY_EVENTS = frozenset({"merge_group", "push", "release", "workflow_dispatch"})


def select_runners(
    *,
    event_name: str,
    visibility: str = "private",
) -> tuple[bool, dict[str, str]]:
    event = (event_name or "").strip().lower()
    priority = event in PRIORITY_EVENTS

    if (visibility or "").strip().lower() == "public":
        runners = {"control": "ubuntu-latest", **{size: "ubuntu-latest" for size in SIZES}}
        return priority, runners

    runners = {"control": "sylphx-linux-control", **{size: f"sylphx-linux-{size}" for size in SIZES}}
    return priority, runners


def write_outputs(priority: bool, runners: dict[str, str], output_path: str | None) -> None:
    lines = [
        f"priority={'true' if priority else 'false'}",
        f"control={runners['control']}",
        *(f"{size}={runners[size]}" for size in SIZES if size != "2xlarge"),
        f"runner-2xlarge={runners['2xlarge']}",
        f"runners={json.dumps(runners, sort_keys=True, separators=(',', ':'))}",
    ]
    payload = "\n".join(lines) + "\n"
    if output_path:
        with open(output_path, "a", encoding="utf-8") as fh:
            fh.write(payload)
    else:
        print(payload, end="")


def main() -> int:
    event_name = os.environ.get("RUNNER_SELECT_EVENT", "")
    visibility = os.environ.get("RUNNER_SELECT_VISIBILITY", "private") or "private"
    priority, runners = select_runners(
        event_name=event_name,
        visibility=visibility,
    )
    write_outputs(priority, runners, os.environ.get("GITHUB_OUTPUT"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
