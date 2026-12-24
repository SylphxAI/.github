"""Operational jobs: semantic contracts plus centrally reviewed executable profiles."""
import hashlib
import json
import re

import yaml

CLASSES = {"deploy.yml", "mobile.yml", "mobile-build.yml", "live-canary.yml"}
MAIN = "github.ref == 'refs/heads/main'"
HOST_GUARD = MAIN + """ && ((github.event_name == 'workflow_dispatch' && inputs.target == 'preview') || (github.event_name == 'workflow_run' && github.event.workflow_run.conclusion == 'success' && github.event.workflow_run.head_repository.full_name == github.repository && github.event.workflow_run.head_branch == 'main' && contains(fromJSON('["push", "workflow_dispatch"]'), github.event.workflow_run.event)))"""
BROKER = "SylphxAI/.github/.github/actions/broker-write-token@"
MOBILE = {
    "mobile.yml": ("epiow-desk", "mobile-main", {"mobile-test", "mobile-android", "mobile-ios"}),
    "mobile-build.yml": ("epiow", "mobile-build-main", {"android-apk", "ios-preflight", "ios-build"}),
    "mobile-release.yml": ("epiow-minutes", "mobile-release-env", {"android-apk", "android-kvm-smoke"}),
}
READ = {"contents": "read"}


class StrictSafeLoader(yaml.SafeLoader):
    """Rejects duplicate mapping keys, anchors, aliases, and merge keys."""

    def compose_node(self, parent, index):
        if isinstance(self.peek_event(), yaml.AliasEvent):
            mark = self.peek_event().start_mark
            raise yaml.YAMLError(f"YAML aliases are forbidden (line {mark.line + 1}).")
        node = super().compose_node(parent, index)
        if getattr(self, "_last_anchor", None):
            raise yaml.YAMLError("YAML anchors are forbidden.")
        return node

    def compose_document(self):
        self.anchors = {}
        return super().compose_document()

    def _no_anchor(self, anchor):
        if anchor is not None: raise yaml.YAMLError("YAML anchors are forbidden.")
    def compose_mapping_node(self, anchor): self._no_anchor(anchor); return super().compose_mapping_node(anchor)
    def compose_sequence_node(self, anchor): self._no_anchor(anchor); return super().compose_sequence_node(anchor)
    def compose_scalar_node(self, anchor): self._no_anchor(anchor); return super().compose_scalar_node(anchor)

    def construct_mapping(self, node, deep=False):
        mapping: dict = {}
        for key_node, value_node in node.value:
            if key_node.tag == "tag:yaml.org,2002:merge":
                raise yaml.YAMLError(f"YAML merge key '<<' is forbidden (line {key_node.start_mark.line + 1}).")
            key = self.construct_object(key_node, deep=deep)
            if not isinstance(key, (str, int, float, bool, type(None))):
                raise yaml.YAMLError(f"Unhashable YAML key at line {key_node.start_mark.line + 1}.")
            if key in mapping:
                raise yaml.YAMLError(f"Duplicate YAML mapping key {key!r} (line {key_node.start_mark.line + 1}).")
            mapping[key] = self.construct_object(value_node, deep=deep)
        return mapping


def profile_digest(text):
    # Preserve scalar spelling (SafeLoader collapses e.g. 'on' and 'yes').
    tree = yaml.load(text, Loader=yaml.BaseLoader)
    payload = json.dumps(tree, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()


def _events(name, events):
    if not isinstance(events, dict) or "workflow_dispatch" not in events:
        return False
    if name == "deploy.yml":
        dispatch = events["workflow_dispatch"]
        return (set(events) == {"workflow_run", "workflow_dispatch"}
                and events["workflow_run"] == {"branches": ["main"], "types": ["completed"], "workflows": ["Desk CI"]}
                and dispatch["inputs"]["target"]["options"] == ["preview"])
    if name == "mobile-release.yml":
        return set(events) == {"workflow_dispatch"}
    if name in MOBILE:
        return set(events) == {"push", "workflow_dispatch"} and events["push"]["branches"] == ["main"]
    return (set(events) == {"schedule", "workflow_dispatch"} and isinstance(events["schedule"], list)
            and len(events["schedule"]) == 1 and set(events["schedule"][0]) == {"cron"})


def _cargo(name, steps, policy):
    repo, lane, _ = MOBILE[name]
    expected = BROKER + "main"
    if name == "mobile-release.yml":
        expected = policy["broker_publish_policy"]["broker_by_filename"][name]
        if not re.fullmatch(re.escape(BROKER) + "[0-9a-f]{40}", expected):
            return False
    brokers = [s for s in steps if s.get("uses", "").startswith(BROKER)]
    if len(brokers) != 1 or brokers[0]["uses"] != expected or "if" in brokers[0]:
        return False
    inputs = brokers[0]["with"]
    org = inputs["access-org"]
    return (bool(re.fullmatch("org_[a-z0-9]+", org)) and inputs == {
        "access-org": org, "repository": "SylphxAI/cargo-index", "read-only": "true",
        "permissions": '{"contents":"read"}', "ci-name": f"cargo-index-{repo}-{lane}",
        "trust-policy": f"orgs/{org}/trust_policies/cargo-index-{repo}-read",
    })


def _contract(name, doc, policy):
    if not isinstance(doc, dict) or doc.get("permissions") != {}:
        return "Require explicit top-level permissions: {}."
    if True in doc:
        if "on" in doc:
            return "Duplicate workflow trigger."
        doc["on"] = doc.pop(True)
    if set(doc) - {"name", "on", "jobs", "permissions", "concurrency", "env"} or not _events(name, doc["on"]):
        return "Unexpected workflow fields or triggers."
    jobs = doc["jobs"]
    expected = MOBILE[name][2] if name in MOBILE else {
        "deploy.yml": {"release"}, "live-canary.yml": {"canary"},
    }[name]
    if not isinstance(jobs, dict) or set(jobs) != expected:
        return "Unexpected or missing operational jobs."
    for key, job in jobs.items():
        guard = HOST_GUARD if name == "deploy.yml" else MAIN
        if key == "ios-build":
            guard += " && github.event_name == 'workflow_dispatch' && inputs.build_ios == true"
        if key == "android-kvm-smoke":
            guard += " && inputs.run_kvm_emulator"
        if " ".join(job["if"].split()) != guard:
            return f"{key}: exact trusted main guard required."
        perms = {**READ, "id-token": "write"} if name in MOBILE else READ
        if job.get("permissions") != perms or set(job) - {
            "if", "name", "runs-on", "timeout-minutes", "env", "permissions", "steps", "concurrency", "environment",
        }:
            return f"{key}: unexpected job fields or permissions."
        if name == "mobile-release.yml" and job.get("environment") != "release":
            return "Mobile signing requires the release environment."
        steps = job["steps"]
        if not re.fullmatch(r"actions/checkout@[a-f0-9]{40}", steps[0]["uses"]) or steps[0]["with"].get("persist-credentials") is not False:
            return f"{key}: pinned credential-free checkout required."
        if name in MOBILE and not _cargo(name, steps, policy):
            return f"{key}: expected one approved read-only Cargo broker."
        if name == "deploy.yml" and job["env"]["RELEASE_SHA"] != "$" + "{{ github.event.workflow_run.head_sha || github.sha }}":
            return "Hosting must use the green head SHA or dispatch SHA."
    return None


def validate(name, text, policy, repository, loader):
    try:
        doc = yaml.load(text, Loader=loader)
        problem = _contract(name, doc, policy)
        if problem:
            return problem
        # Bind every action/input, script, secret placement and runner to central review.
        approved = policy["operational_profiles"][name]
        expected = next((v for k, v in approved.items() if k.lower() == repository.lower()), None)
        if not expected or profile_digest(text) != expected:
            return f"{name}: unreviewed operational profile for {repository}; central review required."
    except (yaml.YAMLError, ValueError, TypeError, AttributeError, IndexError, KeyError, RecursionError, OverflowError):
        return f"{name}: malformed or disallowed operational workflow."
    return None


def delivery_digest(text):
    tree = yaml.load(text, Loader=yaml.BaseLoader)
    for job in tree['jobs'].values():
        for step in job.get('steps', []):
            if 'run' in step:
                step['run'] = hashlib.sha256(step['run'].encode()).hexdigest()
    return profile_digest(json.dumps(tree))


# These two existing release graphs have no protected-ref job template. Bind
# their original source as well as the parsed graph (including every command).
MCP_RELEASE_SOURCES = {
    'sylphxai/mcp-kit': '0af7f9b41b645ffc5cdbc0cd6d370d8984f837b582ec8383a29f02cb6840bc0a',
    'sylphxai/anymd': '53667ba380f9ca5e30537b4f67227ebfc72bf17b8eba5920c2f3f68534b2e390',
}


def delivery_contract(text, expected, repository, name):
    """Apply common trust invariants before matching the complete reviewed caller."""
    if not expected:
        return 'No reviewed delivery contract for this repository and filename.'
    if name == 'release.yml' and (source := MCP_RELEASE_SOURCES.get(repository.lower())):
        if hashlib.sha256(text.encode()).hexdigest() != source:
            return 'Release source differs from the reviewed MCP workflow; central review required.'
    error = delivery_shape(text, repository, name)
    if error:
        return error
    try:
        if delivery_digest(text) != expected:
            return 'Delivery workflow differs from reviewed caller; see policy/delivery.'
    except (yaml.YAMLError, ValueError, TypeError, AttributeError, RecursionError, KeyError):
        return 'Malformed delivery profile.'
    return None


def delivery_shape(text, repository='', name=''):
    try:
        doc = yaml.load(text, Loader=StrictSafeLoader)
        provider = name == 'release.yml' and repository.lower() == 'sylphxai/mcp-kit'
        caller = name == 'release.yml' and repository.lower() == 'sylphxai/anymd'
        if 'on' in doc and True in doc:
            return 'Ambiguous delivery trigger.'
        events = doc.get('on', doc.get(True))
        if provider:
            if set(events) != {'workflow_call'} or 'permissions' in doc:
                return 'MCP provider must be callable only, with no workflow-level grants.'
        elif doc['permissions'] not in ({}, READ):
            return 'Unexpected delivery permissions.'
        elif caller:
            release = doc['jobs']['release']
            ref = release['with']['kit-ref']
            if (set(events) != {'push', 'workflow_dispatch'} or events['push'] != {'branches': ['main']}
                    or events['workflow_dispatch'] not in (None, '') or not re.fullmatch('[a-f0-9]{40}', ref)
                    or release['uses'] != f'SylphxAI/mcp-kit/.github/workflows/release.yml@{ref}'):
                return 'Require main push or dispatch and matching pinned MCP provider.'
        elif not events or set(events) - {'push', 'workflow_dispatch', 'schedule', 'branch_protection_rule'}:
            return 'Delivery cannot be a PR, merge or upstream workflow verdict.'
        for key, job in doc['jobs'].items():
            if caller and key != 'release':
                if "github.repository_visibility == 'public'" not in job['if'] or not job['needs']:
                    return f'{key}: require public release dependency.'
            elif not provider and not caller:
                guard = job['if']
                if 'github.ref_protected &&' not in guard or not any(ref in guard for ref in (
                    MAIN, "github.ref == 'refs/heads/master'", "startsWith(github.ref, 'refs/tags/v')",
                )):
                    return f'{key}: require protected source ref.'
            if key in {'ci-ok', 'gates-ok'} or 'continue-on-error' in job or 'secrets' in job:
                return f'{key}: unexpected delivery authority.'
            for step in job.get('steps', []):
                action = step.get('uses', '')
                args = step.get('with', {})
                if action.startswith('actions/checkout@'):
                    if provider:
                        if 'persist-credentials' in args or not re.fullmatch('actions/checkout@[a-f0-9]{40}', action):
                            return f'{key}: require reviewed pinned provider checkout.'
                    elif args.get('persist-credentials') is not False:
                        return f'{key}: require credential-free checkout.'
                # Only the existing Craton publisher may propose index changes.
                # The full job graph and script bodies must also match the reviewed digest.
                if (repository.lower() == 'sylphxai/craton' and name == 'release.yml'
                        and key == 'package' and action == BROKER + 'main'
                        and step.get('if') == '!inputs.dry-run' and args == {
                            'access-org': 'org_fs01afbdccgn8xdk1ghj5y47w0vtph',
                            'trust-policy': 'orgs/org_fs01afbdccgn8xdk1ghj5y47w0vtph/trust_policies/cargo-index-craton-publish',
                            'ci-name': 'cargo-index-craton-publish',
                            'repository': 'SylphxAI/cargo-index',
                            'permissions': '{"contents":"write","pull_requests":"write"}',
                        }):
                    continue
                if action.startswith(BROKER) and (args['read-only'] != 'true' or args['repository'] != 'SylphxAI/cargo-index'
                                                  or args['permissions'] != '{"contents":"read"}'):
                    return f'{key}: only read-only Cargo access permitted.'
                if action.endswith('/run-store@main') and ('run-id' in args or 'required' in args):
                    return f'{key}: require same-run artifact.'
    except (yaml.YAMLError, ValueError, TypeError, AttributeError, IndexError, KeyError, RecursionError, OverflowError):
        return 'Malformed delivery workflow.'
    return None
