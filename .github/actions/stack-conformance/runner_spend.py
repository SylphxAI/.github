"""Apply the private ruleset's policy to Git objects, not the working directory."""
from pathlib import Path, PurePosixPath
import sys

import yaml

RULE = "private-runner-spend"


def findings(head, workflow_path, row):
    # Resolve the shared policy and its sibling imports from the action, never the checkout.
    sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
    try:
        import private_runner_spend
    finally:
        sys.path.pop(0)

    # Local reusable calls need the entire proposed workflow set, including unchanged targets.
    directory = ".github/workflows"
    paths = sorted(p for p in head.entries() if workflow_path.fullmatch(p))
    head._prefetch(paths)
    files = {}
    try:
        for path in paths:
            text = head.read(path)
            if text is None:
                yield row(path, RULE, "Expected a regular workflow file.")
                return
            files[PurePosixPath(path).name] = text
        for reason in private_runner_spend.findings(files):
            yield row(directory, RULE, reason)
    except (yaml.YAMLError, ValueError, LookupError, TypeError, AttributeError):
        # YAML errors can quote arbitrary consumer source, including credentials.
        yield row(directory, RULE, "Cannot prove runner selection: invalid workflow data.")
