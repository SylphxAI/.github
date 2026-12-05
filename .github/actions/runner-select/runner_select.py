#!/usr/bin/env python3
"""Centralized Zero-Knowledge priority-runner selector for transitional GitHub Actions (DM #712 / DM #1153).

Product repositories invoke this once in a lightweight `sylphx-linux-control` plan job and
consume `${{ needs.plan.outputs.runner-standard }}` instead of hand-coding `-merge` labels
or PR-label priority ternaries across workflow files. Priority is derived strictly from
authoritative GitHub event truth (`merge_group`, `push`, `release`, `workflow_dispatch`) —
never from client-mutable PR labels or caller overrides.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

CONTRACT_PATH = Path(__file__).resolve().parents[3] / "policy/merge-runner-labels.json"
SIZES = ("small", "standard", "large", "xlarge", "2xlarge")
PRIORITY_EVENTS = frozenset({"merge_group", "push", "release", "workflow_dispatch"})


def load_contract(path: Path = CONTRACT_PATH) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def served_merge_labels(owner: str, contract: dict | None = None) -> set[str]:
    data = contract if contract is not None else load_contract()
    orgs = data.get("orgs") or {}
    owner_low = (owner or "").strip().lower()
    for org_name, labels in orgs.items():
        if org_name.lower() == owner_low:
            return {label for label in labels if isinstance(label, str)}
    return set()


def select_runners(
    *,
    event_name: str,
    owner: str,
    visibility: str = "private",
    contract: dict | None = None,
) -> tuple[bool, dict[str, str]]:
    event = (event_name or "").strip().lower()
    priority = event in PRIORITY_EVENTS

    if (visibility or "").strip().lower() == "public":
        runners = {"control": "ubuntu-latest", **{size: "ubuntu-latest" for size in SIZES}}
        return priority, runners

    served = served_merge_labels(owner, contract)
    runners: dict[str, str] = {"control": "sylphx-linux-control"}
    for size in SIZES:
        plain = f"sylphx-linux-{size}"
        merge = f"{plain}-merge"
        runners[size] = merge if (priority and merge in served) else plain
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
    owner = os.environ.get("RUNNER_SELECT_OWNER", "")
    visibility = os.environ.get("RUNNER_SELECT_VISIBILITY", "private") or "private"
    priority, runners = select_runners(
        event_name=event_name,
        owner=owner,
        visibility=visibility,
    )
    write_outputs(priority, runners, os.environ.get("GITHUB_OUTPUT"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
