"""Closed workflow contract for manual AMO metadata previews and publication."""
import importlib.util
from pathlib import Path
import re

import yaml

_spec = importlib.util.spec_from_file_location(
    "ci_std_mc_for_amo", Path(__file__).with_name("ci_standard_money_catalogue.py")
)
_MC = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_MC)

_KEY = "amo_metadata_workflows"
_FILE = "amo-metadata.yml"


def _configured(policy):
    return policy.get("amo_metadata_policy") == {"manifest_key": _KEY, "filename": _FILE}


def validate_amo_metadata_names(ci_cfg, policy):
    names = ci_cfg.get(_KEY, [])
    if names == []:
        return [], []
    if names != [_FILE] or not _configured(policy):
        return [], [_MC._row("sylphx.toml", f"[ci] {_KEY} requires amo_metadata_policy and only allows ['{_FILE}'].")]
    return names, []


# Literal keys and values are exhaustive; patterns match entire static strings.
_CONTRACT = {
    "name": re.compile(r"[A-Za-z0-9][A-Za-z0-9 .:/_-]*"),
    "on": {"workflow_dispatch": {"inputs": {"apply": {
        "description": re.compile(r"[A-Za-z0-9][A-Za-z0-9 .,:()/_-]*"),
        "type": "boolean", "required": True, "default": False,
    }}}},
    "permissions": {"contents": "read"},
    "concurrency": re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]*"),
    "jobs": {"sync": {
        "if": "github.ref == 'refs/heads/main'",
        "runs-on": "sylphx-linux-standard",
        "timeout-minutes": range(1, 6),
        "steps": [
            {"uses": re.compile(r"actions/checkout@[0-9a-f]{40}"),
             "with": {"persist-credentials": False}},
            {"uses": re.compile(r"actions/setup-node@[0-9a-f]{40}"),
             "with": {"node-version": re.compile(r"[0-9]+\.[0-9]+\.[0-9]+"), "package-manager-cache": False}},
            {"run": "node --test test/amo.test.js"},
            {"run": "node scripts/sync-amo.mjs --dry-run"},
            {"if": re.compile(r"inputs\.apply(?: == true)?"),
             "run": "node scripts/sync-amo.mjs --apply",
             "env": {
                 "AMO_JWT_ISSUER": "${{ secrets.AMO_JWT_ISSUER }}",
                 "AMO_JWT_SECRET": "${{ secrets.AMO_JWT_SECRET }}",
             }},
        ],
    }},
}


def _matches(value, expected):
    if isinstance(expected, re.Pattern):
        return isinstance(value, str) and expected.fullmatch(value) is not None
    if isinstance(expected, range):
        return type(value) is int and value in expected
    if type(value) is not type(expected):  # YAML booleans must not compare equal to 0/1.
        return False
    if isinstance(expected, dict):
        return value.keys() == expected.keys() and all(_matches(value[k], v) for k, v in expected.items())
    if isinstance(expected, list):
        return len(value) == len(expected) and all(_matches(a, b) for a, b in zip(value, expected))
    return value == expected


def check_amo_metadata_workflow(path, text, policy):
    if not _configured(policy):
        return [_MC._row(path, "Missing or invalid amo_metadata_policy.")]
    try:
        doc = yaml.load(text, Loader=_MC._StrictYaml12Loader)
    except (yaml.YAMLError, ValueError, RecursionError, OverflowError):
        return [_MC._row(path, "Invalid AMO metadata YAML.")]
    if not isinstance(doc, dict) or doc.keys() != _CONTRACT.keys():
        return [_MC._row(path, "Unexpected or missing AMO metadata workflow keys.")]
    return [_MC._row(path, f"AMO metadata '{key}' violates the manual sync contract.")
            for key, expected in _CONTRACT.items() if not _matches(doc[key], expected)]
