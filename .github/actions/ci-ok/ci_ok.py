#!/usr/bin/env python3
"""Fail-closed verdict over a workflow's explicit job dependencies.

The caller lists its required jobs in both `needs:` and `required`, and runs
its verdict job with `if: always()`. GitHub schedules the verdict only after
those dependencies finish; a check-run inventory cannot establish that fact.
The verdict permits optional path-filtered lanes to skip,
but every explicitly required job must be present and have succeeded.
"""
from __future__ import annotations

import json
import os
import sys


def names(value: str) -> set[str]:
    return {x.strip() for x in value.split(",") if x.strip()}


def cancel_class(job: str, event: str) -> str:
    """Name why a lane was cancelled, from what the action already has.

    The org's workflows cancel in progress only on `pull_request`
    (`cancel-in-progress: ${{ github.event_name == 'pull_request' }}`), so a
    cancelled lane there is a superseded push; on any other event nothing
    cancels the run by concurrency, so the run was stopped.
    """
    return f"{job}: CANCELLED (superseded push)" if event == "pull_request" \
        else f"{job}: CANCELLED (stopped run)"


def evaluate(needs: object, required: set[str]) -> list[str]:
    """Return every reason the declared dependencies cannot pass the gate."""
    if not isinstance(needs, dict) or not needs:
        return ["needs must be a nonempty object from toJSON(needs)"]
    if not required:
        return ["required must name the jobs that must run and succeed"]
    for job, value in needs.items():
        if (not isinstance(job, str) or not job or not isinstance(value, dict)
                or ("result" in value and not isinstance(value["result"], (str, type(None))))):
            return ["needs must map job IDs to their result objects"]
    event = os.environ.get("EVENT_NAME", "")
    bad = []
    for job in sorted(required - set(needs)):
        bad.append(f"{job}: required but not in needs")
    for job, value in sorted(needs.items()):
        result = value.get("result")
        if result == "cancelled":
            bad.append(cancel_class(job, event))
            continue
        if job in required and result != "success":
            bad.append(f"{job}: {result or 'no result'} (must succeed)")
        elif result not in {"success", "skipped"}:
            bad.append(f"{job}: {result or 'no result'}")
    return bad


def main() -> int:
    try:
        needs = json.loads(os.environ.get("NEEDS", ""))
    except (json.JSONDecodeError, TypeError):
        print("::error::needs must be the calling job's toJSON(needs)")
        return 1
    bad = evaluate(needs, names(os.environ.get("REQUIRED", "")))
    for reason in bad:
        print(f"::error::{reason}")
    if not bad:
        print("all required jobs succeeded: " + ", ".join(sorted(names(os.environ["REQUIRED"]))))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
