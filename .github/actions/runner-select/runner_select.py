#!/usr/bin/env python3
"""Resolve canonical GitHub Actions runner labels and event priority."""
from __future__ import annotations

import json
import os
from pathlib import Path

CONTRACT_PATH = Path(__file__).resolve().parents[3] / "policy/merge-runner-labels.json"

SIZES = ("small", "standard", "large", "xlarge", "2xlarge")
PRIORITY_EVENTS = frozenset({"merge_group", "push", "release", "workflow_dispatch"})
MAIN_EVENTS = frozenset({"push", "workflow_dispatch"})
# Orgs whose sylphx-linux-large scale set auto-derives sylphx-linux-large-main
# on local_queue=main-ci (sylphx-hands main_listener::expand, guarded by /opt/main-job-started.sh).
SERVED_LARGE_MAIN_OWNERS = frozenset({"sylphxai", "epiowai", "ozyrixltd", "cubeage"})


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


def serves_large_main(owner: str) -> bool:
    return (owner or "").strip().lower() in SERVED_LARGE_MAIN_OWNERS


def select_runners(
    *,
    event_name: str,
    owner: str = "",
    visibility: str = "private",
    ref: str = "",
    ref_protected: bool = False,
) -> tuple[bool, dict[str, str]]:
    event = (event_name or "").strip().lower()
    priority = event in PRIORITY_EVENTS

    if (visibility or "").strip().lower() == "public":
        runners = {"control": "ubuntu-latest", **{size: "ubuntu-latest" for size in SIZES}}
        return priority, runners

    protected_main = (
        event in MAIN_EVENTS
        and (ref or "").strip() == "refs/heads/main"
        and bool(ref_protected)
    )
    served = served_merge_labels(owner) if event == "merge_group" or protected_main else set()
    runners = {}
    for size in ("control", *SIZES):
        bare = f"sylphx-linux-{size}"
        merge = f"{bare}-merge"
        if merge in served and (event == "merge_group" or size == "control"):
            runners[size] = merge
        elif size == "large" and protected_main and serves_large_main(owner):
            runners[size] = f"{bare}-main"
        else:
            runners[size] = bare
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
    ref = os.environ.get("RUNNER_SELECT_REF", "")
    ref_protected = os.environ.get("RUNNER_SELECT_REF_PROTECTED", "").strip().lower() == "true"
    priority, runners = select_runners(
        event_name=event_name,
        owner=os.environ.get("RUNNER_SELECT_OWNER", ""),
        visibility=visibility,
        ref=ref,
        ref_protected=ref_protected,
    )
    write_outputs(priority, runners, os.environ.get("GITHUB_OUTPUT"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
