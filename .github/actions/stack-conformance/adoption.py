"""Offline, rule-scoped adoption of inherited debt during a shared checker bump.

Parse old code as data, never import it. Only adoption needs the commit-to-capability registry.
"""
from __future__ import annotations

import argparse
import ast
import base64
import datetime
import hashlib
import importlib.util
import json
import pathlib
import re
import subprocess

HERE = pathlib.Path(__file__).resolve().parent
REGISTRY = HERE / "checker-capabilities.json"
CACHE_APPROVALS = HERE / "cache-safe-reads.json"
CACHE_RULE = "architecture/C1/cache-economy"
PORTABILITY_RULE = "architecture/C1/project-portability"
RUST_LITERAL_COVERAGE = PORTABILITY_RULE + "-rust-literals"
STACK_CONVERGENCE_RULE = "legacy/stack-convergence"
# Reviewed frozen regex recognizer; no other source may reopen this coverage.
LEGACY_PORTABILITY_SHA256 = "db21349c065cb1dee56d9b4aa4ce2c60de916d446efd30025f7be9752605f4cf"
PREFIX = ".github/actions/stack-conformance/"
RULE_MARKER = "# stack-rule-adopted-v1 "
STACK_USE = re.compile(
    r"^\s*-?\s*uses\s*:\s*['\"]?SylphxAI/\.github/\.github/actions/stack-conformance@([^\s'\"#]+)")


def workflow_files(tree):
    files = {}
    for path in tree.paths():
        if path.startswith((".github/workflows/", ".github/actions/")) and path.endswith((".yml", ".yaml")):
            text = tree.read(path)
            if text is None:
                raise ValueError("workflow input unreadable: " + path)
            files[path] = text
    return files


def pin_checker():
    path = HERE.parents[2] / "scripts/action_pin_drift_check.py"
    spec = importlib.util.spec_from_file_location("stack_action_pin_drift", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def sha_pin_errors(tree, repository):
    """Check reference format only, with no remote lookup or comment requirement."""
    return [f"{path}:{line}: {why}"
            for path, line, _, _, why in pin_checker().format_errors(workflow_files(tree))]


def checker_pins(tree, *, required=True):
    pins = set()
    for text in workflow_files(tree).values():
        for line in text.splitlines():
            match = STACK_USE.match(line)
            if match:
                if match[1] == "main":
                    pins.add("main")
                    continue
                if not re.fullmatch(r"[a-fA-F0-9]{40}", match[1]):
                    raise ValueError("old stack checker must use an immutable full SHA")
                pins.add(match[1].lower())
    if not pins and required:
        raise ValueError("no immutable old stack-conformance caller found at base")
    return sorted(pins)


def architecture_rules(source):
    """Extract literal rule identities from the recognizer's add calls."""
    tree = ast.parse(source)
    scan = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "scan_file")
    rules = set()
    for node in ast.walk(scan):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "add":
            if (len(node.args) < 3 or not all(isinstance(arg, ast.Constant) and isinstance(arg.value, str)
                                            for arg in node.args[1:3])):
                raise ValueError("unrecognized architecture rule capability; review the source")
            cls, rule = (arg.value for arg in node.args[1:3])
            if not re.fullmatch(r"C[1-7]", cls) or not re.fullmatch(r"[a-z-]+", rule):
                raise ValueError("invalid architecture rule identity")
            rules.add("architecture/" + cls + "/" + rule)
    if not rules:
        raise ValueError("no architecture rule capabilities found")
    return rules


def source_profile(tree):
    """Reviewable capability evidence from immutable git blobs, without execution."""
    sources, paths = {}, set(tree.paths())
    def bind(path, parse=None, *, required=None):
        value = tree.read(path)
        if value is None and (required or path in paths):
            raise ValueError((required or "unreadable checker source") + ": " + path)
        if value is not None and parse is not None:
            parse(value)
        sources[path] = hashlib.sha256(value.encode()).hexdigest() if value is not None else None
        return value

    texts = {name: bind(PREFIX + name)
             for name in ("action.yml", "stack_conformance.py", "architecture.py", "model_pins.py")}
    # Absent optional inputs must not change historical profile identities.
    tenant_path, force_path, deal_path, portable_path = (
        PREFIX + name for name in ("tenant_reads.py", "no_force_push.py", "deal_randomness.py", "project_portability.py"))
    domain_path = PREFIX + "cache-economy-profiles.json"
    for path in (tenant_path, force_path, domain_path, deal_path, portable_path, PREFIX + "craton_dag.py"):
        if path in paths:
            bind(path, json.loads if path == domain_path else ast.parse)

    action, stack, architecture = (texts[name] or "" for name in ("action.yml", "stack_conformance.py", "architecture.py"))
    if "portfolio_models.py" in action:
        bind(PREFIX + "portfolio_models.py", ast.parse, required="portfolio checker source missing")
    if "rust_reachability.py" in action:
        bind(PREFIX + "rust_reachability.py", ast.parse, required="Rust reachability checker source missing")
    if "../auth-surface-guard/check.py" in action:
        # Auth is conditional on caller inputs; bind source, not a rule entitlement.
        bind(".github/actions/auth-surface-guard/check.py", ast.parse, required="auth surface checker source missing")
    if deal_path in sources:
        bind("policy/deal-randomness-scope.json", json.loads, required="deal randomness scope policy missing")
    if "source_provenance" in stack:
        for path, parse in (("scripts/source_provenance.py", ast.parse), ("policy/source-relocations.json", json.loads)):
            bind(path, parse, required="source-relocation checker dependency missing")
    if "staged_retirement" in stack:
        bind(PREFIX + "staged_retirement.py", ast.parse, required="staged-retirement checker dependency missing")
    line_sources = {name: bind(PREFIX + name + ".py", ast.parse, required="line ratchet checker dependency missing")
                    for name in ("deployment_ratchets", "ssr_flash") if name in architecture or name in stack}
    for name in ("web_ratchets", "platform_ratchets", "storage_keys", "hosted_recipes"):
        if name in stack:
            missing = name + " checker dependency missing"
            bind(PREFIX + "source_scope.py", ast.parse, required=missing)
            line_sources[name] = bind(PREFIX + name + ".py", ast.parse, required=missing)
    if "delivery_ratchets" in stack:
        line_sources["delivery_ratchets"] = bind(PREFIX + "delivery_ratchets.py", ast.parse, required="delivery ratchet source missing")
        if '_load_sibling("runner_spend")' in line_sources["delivery_ratchets"]:
            for path in (PREFIX + "runner_spend.py", "scripts/private_runner_spend.py", "scripts/reusable_runner_spend.py"):
                source = bind(path, ast.parse, required="runner spend checker missing")
                if "from workflow_ref_policy import" in source:
                    bind("scripts/workflow_ref_policy.py", ast.parse, required="runner spend reference policy missing")
            bind("policy/runner-spend-pins.txt", required="runner spend pins missing")
        if PREFIX + "orphan_workspace.py" in paths: bind(PREFIX + "orphan_workspace.py", ast.parse)
        if '_load_script("trunk_verify"' in line_sources["delivery_ratchets"]:
            bind("scripts/trunk_verify.py", ast.parse, required="trunk verification policy missing")
        bind("scripts/merge_lane.py", ast.parse, required="delivery workflow evaluator missing")
        bind("policy/merge-runner-labels.json", json.loads, required="delivery runner policy missing")
    if "platform_ratchets" in line_sources:
        bind("policy/architecture-repositories.json", json.loads, required="product scope catalog missing")
        bind(portable_path, ast.parse, required="project portability checker source missing")
    if texts["stack_conformance.py"] is None or "stack_conformance.py" not in action:
        raise ValueError("unrecognized stack checker entrypoint")
    check = next(n for n in ast.parse(stack).body if isinstance(n, ast.FunctionDef) and n.name == "cmd_check")
    calls = {(node.func.value.id, node.func.attr) for node in ast.walk(check)
             if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
             and isinstance(node.func.value, ast.Name)}
    rules = {"private-runner-spend"} if PREFIX + "runner_spend.py" in sources else set()
    if ("architecture", "evaluate") in calls:
        if texts["architecture.py"] is None:
            raise ValueError("architecture checker source missing")
        rules |= architecture_rules(texts["architecture.py"])
        if "architecture/C1/deal-randomness" in rules and deal_path not in sources:
            raise ValueError("deal randomness checker source missing")
        if "architecture/C1/project-portability" in rules and portable_path not in sources:
            raise ValueError("project portability checker source missing")
        if "architecture/C2/tenant-read-functions" in rules and tenant_path not in sources:
            raise ValueError("tenant declaration checker source missing")
    if ("model_pins", "decide") in calls:
        if texts["model_pins.py"] is None:
            raise ValueError("model checker source missing")
        rules |= model_rules(texts["model_pins.py"])
    if ("no_force_push", "decide") in calls:
        if force_path not in sources:
            raise ValueError("force-push checker source missing")
        rules.add("force-push")
    if any(isinstance(n, ast.keyword) and n.arg == "allow_convergence_seed" for n in ast.walk(check)):
        rules.add(STACK_CONVERGENCE_RULE)
    functions = {n.func.id for n in ast.walk(check) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
    if "new_line_findings" in functions:
        for name, declarations in (("web_ratchets", {"CACHE_RULE", "CONVERSION_RULE"}),
                                    ("deployment_ratchets", {"CRONJOB_BOUNDS_RULE", "OPT_OUT_TTL_RULE", "FAL_KEY_RULE"}),
                                    ("platform_ratchets", {"APP_RULE", "ENGINE_RULE", "CRATON_RULE", "CONTAMINATION_RULE",
                                                           "OBSERVABILITY_SDK_RULE", "SILENT_SWALLOW_RULE",
                                                           "CONFLICT_SWALLOW_RULE", "MIGRATION_STATE_RULE",
                                                           "INFRA_WORKLOAD_RULE", "BROWSER_FLAGS_RULE",
                                                           "NO_NEW_RSA_RULE", "KEEL_PROPRIETARY_RULE",
                                                           "LEGACY_AI_COMPLETIONS_RULE",
                                                           "CELL_SYMMETRY_RULE", "RETRY_STRING_WHITELIST_RULE", "PUBLIC_SAAS_PLUMBING_RULE"})):
            if name in line_sources:
                rules |= {node.value.value for node in ast.parse(line_sources[name]).body
                          if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant)
                          and isinstance(node.value.value, str) and any(isinstance(target, ast.Name)
                          and target.id in declarations for target in node.targets)}
    if ("delivery_ratchets", "findings") in calls:
        declarations = {
            "PR_RUNNER", "TRUNK_CANCEL", "CRATE_GROWTH", "TEST_BINARY_BLOAT", "ORPHAN_WORKSPACE",
            "MIGRATION_NAME", "HARDCODED_MERGE_RUNNER", "PR_LABEL_RUNNER_ROUTING",
            "PUBLIC_ONLY_JOB_GATE", "SYLPHX_MIGRATE_LINT_PARITY",
            "DUAL_MIGRATION_DIRS", "UNBOUNDED_DUAL_TRACK",
        }
        rules |= {node.value.value for node in ast.parse(line_sources["delivery_ratchets"]).body
                  if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant)
                  and any(isinstance(target, ast.Name) and target.id in declarations for target in node.targets)}
    return {"sources": sources, "rules": sorted(rules)}


def model_rules(source):
    """Read declared coverage without importing a historical recognizer."""
    rules = {"model-pin"}
    for node in ast.parse(source).body:
        if isinstance(node, ast.Assign) and any(
                isinstance(target, ast.Name) and target.id == "SELECTOR_RULE" for target in node.targets):
            if not isinstance(node.value, ast.Constant) or node.value.value != "model-selector":
                raise ValueError("unrecognized model selector capability")
            rules.add(node.value.value)
    return rules


def current_rules():
    return architecture_rules((HERE / "architecture.py").read_text()) | model_rules((HERE / "model_pins.py").read_text()) | {"force-push", "legacy/solar2d", RUST_LITERAL_COVERAGE, STACK_CONVERGENCE_RULE}


def retired_rules():
    active = current_rules()
    return {r for p in load_registry()["profiles"].values() for r in p["rules"] if r.startswith("architecture/") and r not in active}


def profile_id(profile):
    return hashlib.sha256(json.dumps(profile, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def load_registry():
    data = json.loads(REGISTRY.read_text())
    if data.get("version") != 1 or set(data) != {"version", "commits", "profiles"}:
        raise ValueError("invalid checker capability registry")
    for sha, identity in data["commits"].items():
        if not re.fullmatch(r"[a-f0-9]{40}", sha) or identity not in data["profiles"]:
            raise ValueError("invalid checker capability provenance")
    for identity, profile in data["profiles"].items():
        if profile_id(profile) != identity:
            raise ValueError("checker capability profile hash mismatch")
    return data


class PublishedCheckerTree:
    """Read immutable public Git blobs through the existing provenance client."""

    def __init__(self, pin, gh=None):
        checker = pin_checker()
        self.gh = gh or checker.om.Gh()
        commit = checker.Commits(self.gh).commit(pin)
        tree_sha = commit["commit"]["tree"]["sha"]
        tree = self.gh.rest(f"repos/{checker.SHARED_REPO}/git/trees/{tree_sha}?recursive=1")
        if tree.get("truncated") or tree.get("sha") != tree_sha:
            raise ValueError("immutable checker tree is incomplete or mismatched")
        self.blobs = {row["path"]: row["sha"] for row in tree["tree"]
                      if row["type"] == "blob" and row.get("mode") in ("100644", "100755")}
        self.repo = checker.SHARED_REPO

    def paths(self):
        return list(self.blobs)

    def read(self, path):
        sha = self.blobs.get(path)
        if sha is None:
            return None
        blob = self.gh.rest(f"repos/{self.repo}/git/blobs/{sha}")
        if blob.get("sha") != sha or blob.get("encoding") != "base64":
            raise ValueError("immutable checker blob response mismatch")
        raw = base64.b64decode("".join(blob["content"].split()), validate=True)
        actual = hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()
        if actual != sha:
            raise ValueError("immutable checker blob content mismatch")
        return raw.decode("utf-8")


def old_checkers(base_tree, *, shared_repo=None, source_tree=None, tree_cache=None):
    registry = load_registry()
    evidence = []
    cache = {} if tree_cache is None else tree_cache
    def read_source(pin):
        if pin not in cache:
            cache[pin] = (_checker().Tree(shared_repo, pin) if shared_repo is not None
                          else (source_tree if source_tree is not None else PublishedCheckerTree)(pin))
        return cache[pin]
    for pin in checker_pins(base_tree):
        if pin == "main":
            raise ValueError("new baseline adoption requires immutable evidence of the prior checker")
        identity = registry["commits"].get(pin)
        actual = None
        if identity is None:
            unknown = "unknown old checker pin; register verified source capabilities before adoption: " + pin
            if shared_repo is None and source_tree is None:
                raise ValueError(unknown)
            try:
                actual = source_profile(read_source(pin))
            except (OSError, ValueError, RuntimeError, KeyError, TypeError, SyntaxError,
                    StopIteration, subprocess.SubprocessError) as error:
                raise ValueError(unknown + "; checker source is unavailable or invalid: " + str(error)) from None
            identity = profile_id(actual)
            if identity not in registry["profiles"]:
                raise ValueError(unknown + "; immutable source profile has not been reviewed")
        profile = registry["profiles"][identity]
        if shared_repo is not None:
            if actual is None:
                actual = source_profile(read_source(pin))
            if actual != profile:
                raise ValueError("old checker source capability provenance mismatch: " + pin)
        evidence.append({"commit": pin, "profile": identity, **profile})
    return evidence


def adopted_rules(text):
    return {line[len(RULE_MARKER):] for line in (text or "").splitlines() if line.startswith(RULE_MARKER)}


def cache_approval_errors(findings, repository):
    """Initial cache adoption admits only reviewed, exact read occurrences."""
    data = json.loads(CACHE_APPROVALS.read_text())
    if data.get("version") != 1 or not isinstance(data.get("reads"), list):
        raise ValueError("invalid cache read approval policy")
    approved = set()
    for read in data["reads"]:
        if not isinstance(read.get("reason"), str) or not read["reason"].strip() or not read.get("bindings"):
            raise ValueError("cache read approval requires a reason and exact bindings")
        for binding in read["bindings"]:
            repo, record = binding.get("repository"), binding.get("record")
            if (not isinstance(repo, str) or not re.fullmatch(r"[^/\s]+/[^/\s]+", repo)
                    or not isinstance(record, str)
                    or not re.fullmatch(r"architecture C1 cache-economy [^\s]+ [a-f0-9]{64} [1-9][0-9]*", record)):
                raise ValueError("invalid exact cache read approval binding")
            identity = (repo, record)
            if identity in approved:
                raise ValueError("duplicate cache read approval binding")
            approved.add(identity)
    return ["unapproved inherited cache read; fix or delete before adoption: " + row["path"]
            + ":" + str(row["line"])
            for row in findings if row["rule"] == "cache-economy" and not row.get("decision")
            and (repository, "architecture " + row["class"] + " " + row["rule"] + " "
                 + row["path"] + " " + row["span_sha256"] + " " + str(row["occurrence"])) not in approved]


def cache_adoption_requested(base_tree, head_tree, base_text, head_text):
    """A pin-only bump cannot skip initial approval by omitting its marker."""
    if CACHE_RULE in adopted_rules(head_text) - adopted_rules(base_text):
        return True
    before = checker_pins(base_tree, required=False)
    after = checker_pins(head_tree, required=False)
    # A pre-existing marker is not evidence that the prior checker enforced
    # approvals. Revalidate on pin adoption; unchanged-pin CI is unaffected.
    return bool(after) and before != after


def legacy_rules(profile, *, shared_repo=None, source_tree=None, tree_cache=None):
    """Prove category introduction from profile-bound old source, never execute it.

    Historical profile hashes and rule lists stay immutable. This additional
    conservative read treats any Solar2D literal in the old departures function
    as prior enforcement: a renamed adoption category cannot reset the guard.
    """
    cache = {} if tree_cache is None else tree_cache
    pin = profile["commit"]
    if pin not in cache:
        cache[pin] = (_checker().Tree(shared_repo, pin) if shared_repo is not None
                      else (source_tree if source_tree is not None else PublishedCheckerTree)(pin))
    tree = cache[pin]
    path = PREFIX + "stack_conformance.py"
    source = tree.read(path)
    if source is None or hashlib.sha256(source.encode()).hexdigest() != profile["sources"].get(path):
        raise ValueError("old legacy category source provenance mismatch")
    scan = next(node for node in ast.parse(source).body
                if isinstance(node, ast.FunctionDef) and node.name == "departures")
    return {"legacy/solar2d"} if any(isinstance(node, ast.Constant) and isinstance(node.value, str)
           and "solar2d" in node.value.lower() for node in ast.walk(scan)) else set()


def rust_literal_coverage_enforced(profile, *, shared_repo=None, source_tree=None, tree_cache=None):
    """Only a reviewed, profile-bound frozen recognizer predates this coverage.

    Historical profiles stay immutable. Unknown or lexical-aware source is
    conservatively already enforcing: registering a new profile cannot reset
    this one-time allowance. Historical code is read as data, never executed.
    """
    cache = {} if tree_cache is None else tree_cache
    pin = profile["commit"]
    if pin not in cache:
        cache[pin] = (_checker().Tree(shared_repo, pin) if shared_repo is not None
                      else (source_tree if source_tree is not None else PublishedCheckerTree)(pin))
    path = PREFIX + "project_portability.py"
    source = cache[pin].read(path)
    digest = hashlib.sha256(source.encode()).hexdigest() if source is not None else None
    if digest is None or digest != profile["sources"].get(path):
        raise ValueError("old Rust portability coverage source provenance mismatch")
    return digest != LEGACY_PORTABILITY_SHA256


def introduced_rules(base_tree, baseline_text, *, shared_repo=None, source_tree=None, head_tree=None):
    source_cache = {}
    if head_tree is not None and not checker_pins(base_tree, required=False):
        # Initial onboarding still requires an immutable candidate caller.
        checker_pins(head_tree)
        profiles = []
    else:
        profiles = old_checkers(base_tree, shared_repo=shared_repo, source_tree=source_tree, tree_cache=source_cache)
    enforced = {rule for profile in profiles for rule in profile["rules"]}
    # Whole-rule introduction already covers all inherited portability debt.
    # Otherwise every old enforcing pin must be the exact pre-lexer source.
    if (PORTABILITY_RULE not in enforced or
            any(rust_literal_coverage_enforced(profile, shared_repo=shared_repo,
                    source_tree=source_tree, tree_cache=source_cache)
                for profile in profiles if PORTABILITY_RULE in profile["rules"])):
        enforced.add(RUST_LITERAL_COVERAGE)
    for profile in profiles:
        # Only category adoption needs this extra immutable-source read.
        if "legacy/solar2d" not in adopted_rules(baseline_text):
            enforced |= legacy_rules(profile, shared_repo=shared_repo, source_tree=source_tree,
                                     tree_cache=source_cache)
    adopted = adopted_rules(baseline_text)
    if "# model-alias-ratchet-v1" in (baseline_text or "").splitlines():
        adopted.add("model-pin")
    if "# force-push-ratchet-v1" in (baseline_text or "").splitlines():
        adopted.add("force-push")
    if head_tree is None or not (set(checker_pins(head_tree, required=False))
                                 - set(checker_pins(base_tree, required=False))):
        enforced.add(STACK_CONVERGENCE_RULE)  # Only a checker pin bump can adopt it.
    return current_rules() - enforced - adopted, profiles


def baseline_validation(head_text, base_text, architecture):
    """Keep duplicate records and marker resets visible before parsing into sets."""
    errors = []
    for label, text in (("head", head_text), ("base", base_text)):
        entries = [" ".join(line.split("#", 1)[0].split()) for line in (text or "").splitlines()]
        seen = set()
        rules = adopted_rules(text)
        for entry in filter(None, entries):
            if entry in seen: errors.append("duplicate baseline record in " + label + ": " + entry)
            seen.add(entry)
            if entry.startswith("architecture ") and (len(entry.split()) != 6 or "architecture/" + "/".join(entry.split()[1:3]) not in rules):
                errors.append("architecture baseline record requires its rule adoption marker: " + entry)
        if architecture.LEGACY_BASELINE_MARKER in (text or "").splitlines():
            errors.append("legacy architecture baseline v1 requires explicit reviewed migration to v2")
    active, base_rules, head_rules = current_rules(), adopted_rules(base_text), adopted_rules(head_text)
    errors += ["rule adoption marker cannot be removed: " + r for r in sorted((base_rules & active) - head_rules)]
    errors += ["unknown rule adoption marker: " + r for r in sorted(head_rules - (active | (retired_rules() & base_rules)))]
    return errors


def seed_permissions(base_tree, head_text, base_text, grown_records, *, shared_repo=None, source_tree=None,
                     head_tree=None):
    requested = adopted_rules(head_text) - adopted_rules(base_text)
    if not grown_records and not requested:
        return set()
    introduced, _ = introduced_rules(base_tree, base_text, shared_repo=shared_repo, source_tree=source_tree,
                                     head_tree=head_tree)
    if requested - introduced:
        raise ValueError("cannot adopt rules already enforced by an old checker: " + ", ".join(sorted(requested - introduced)))
    # These coverage changes require explicit markers in the adopting bump.
    introduced -= {RUST_LITERAL_COVERAGE, STACK_CONVERGENCE_RULE} - requested
    return introduced


def _checker():
    spec = importlib.util.spec_from_file_location("adoption_stack_checker", HERE / "stack_conformance.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def migrate_portability_records(original, base_findings, head_findings, architecture, parse_baseline,
                                coverage_records=None):
    """Replace only base-proven malformed Rust identities; never seed debt."""
    records = parse_baseline(original) or set()
    mappings = architecture.portability_rekeys(base_findings, records)
    base_keys = {architecture.baseline_key(row) for row in base_findings
                 if row["rule"] == "project-portability"}
    head_keys = {architecture.baseline_key(row) for row in head_findings
                 if row["rule"] == "project-portability"}
    coverage = coverage_records is not None
    if (mappings or coverage) and head_keys - base_keys:
        raise ValueError("new head debt cannot be migrated: " + ", ".join(sorted(head_keys - base_keys)))
    covered = ((records & base_keys) | {key for members in mappings.values() for key in members}
               | (set(coverage_records or ()) & base_keys & head_keys))
    if (mappings or coverage) and head_keys - covered:
        raise ValueError("unrecorded portability debt cannot be migrated: " + ", ".join(sorted(head_keys - covered)))
    for old, members in mappings.items():
        if members - head_keys:
            raise ValueError("changed or removed portability constituent; no migration generated: " + old)
    # A broad legacy span can overlap an independently recorded executable
    # call. Emit each corrected identity once, including those retained as-is.
    corrected = {key for members in mappings.values() for key in members}
    lines, emitted = [], set()
    for line in (original or "").splitlines(keepends=True):
        old = next(iter(parse_baseline(line) or ()), "")
        body = line.rstrip("\r\n")
        ending = line[len(body):]
        _, marker, annotation = body.partition("#")
        if old in mappings:
            members = sorted(mappings[old] - emitted)
            if members:
                lines.append("\n".join(members) + (" #" + annotation if marker else "") + ending)
                emitted.update(members)
            elif marker:
                lines.append("#" + annotation + ending)
        elif old not in corrected or old not in emitted:
            lines.append(line)
            emitted.add(old)
        elif marker:
            lines.append("#" + annotation + ending)
    text = "".join(lines)
    if (parse_baseline(text) or set()) != (records - set(mappings)) | corrected:
        raise ValueError("portability correction did not produce the planned exact records")
    # The receipt contains identities and cardinalities, never source values.
    receipt = [{"old_record": old, "corrected_records": sorted(members),
                "constituent_count": len(members)} for old, members in sorted(mappings.items())]
    return text, receipt


def plan_adoption(base_tree, head_tree, repository, *, shared_repo, today, baseline=".github/stack-departures.txt"):
    """Return baseline text, introduced rules and evidence; never mutate either tree."""
    sc = _checker()
    original = sc.read_baseline(base_tree, baseline)
    if sc.read_baseline(head_tree, baseline) != original:
        raise ValueError("candidate baseline differs from base; preserve original bytes before adoption")
    errors = baseline_validation(original, original, sc.architecture)
    if errors:
        raise ValueError("; ".join(errors))
    introduced, profiles = introduced_rules(base_tree, original, shared_repo=shared_repo, head_tree=head_tree)
    base_arch = sc.architecture.evaluate(base_tree, repository, None, today, ignore_expired=True)
    head_arch = sc.architecture.evaluate(head_tree, repository, None, today)
    if head_arch["decision_errors"]:
        raise ValueError("; ".join(row["reason"] for row in head_arch["decision_errors"]))
    base_models = sc.model_pins.scan(base_tree, repository, None, sc.architecture.source_views)
    head_models = sc.model_pins.scan(head_tree, repository, None, sc.architecture.source_views)
    base_force = sc.no_force_push.scan(base_tree)
    head_force = sc.no_force_push.scan(head_tree)
    if any(report["unreadable"] for report in (base_arch, head_arch, base_models, head_models, base_force, head_force)):
        raise ValueError("adoption source unreadable; no baseline generated")
    if CACHE_RULE in introduced:
        errors = cache_approval_errors(head_arch["findings"], repository)
        if errors:
            raise ValueError("; ".join(errors))
    additions = set()
    initial = not profiles and original is None
    if initial or STACK_CONVERGENCE_RULE in introduced:
        existing = sc.parse_baseline(original) or set()
        inherited = set(sc.departures(base_tree))
        for line in sc.departures(head_tree):
            if line.startswith("solar2d "):
                continue  # Source-bound adoption is handled below.
            if initial or sc.stack_convergence_departure(line):
                if line not in inherited:
                    raise ValueError("new head stack departure cannot be adopted: " + line)
                if line not in existing:
                    additions.add(line)
    for before, after, key, rule_id in (
            (base_arch, head_arch, sc.architecture.baseline_key,
             lambda row: "architecture/" + row["class"] + "/" + row["rule"]),
            (base_models, head_models, sc.model_pins.baseline_key, sc.model_pins.rule_id),
            (base_force, head_force, sc.no_force_push.baseline_key, lambda row: "force-push")):
        eligible = (sc.architecture.adoption_eligible if before is base_arch else
                    lambda row, rules: rule_id(row) in rules)
        inherited = {key(row) for row in before["findings"]
                     if not row.get("scope_warning") and eligible(row, introduced)}
        for row in after["findings"]:
            if row.get("scope_warning"):
                continue
            if eligible(row, introduced):
                if key(row) not in inherited:
                    raise ValueError("new head debt cannot be adopted: " + key(row))
                if not row.get("decision"):
                    additions.add(key(row))
    migrated, rekeys = migrate_portability_records(original, base_arch["findings"], head_arch["findings"],
        sc.architecture, sc.parse_baseline,
        coverage_records=({sc.architecture.baseline_key(row) for row in base_arch["findings"]
                           if sc.architecture.adoption_eligible(row, {RUST_LITERAL_COVERAGE})}
                          & {sc.architecture.baseline_key(row) for row in head_arch["findings"]
                             if sc.architecture.adoption_eligible(row, {RUST_LITERAL_COVERAGE})})
                         if RUST_LITERAL_COVERAGE in introduced else None)
    retirement_text, retirement_additions = sc.staged_retirement.plan(
        base_tree, head_tree, migrated, introduced, sc.departures, sc.parse_baseline, baseline)
    additions |= retirement_additions
    existing = sc.parse_baseline(original) or set()
    additions -= existing
    lines = []
    if any(rule.startswith("architecture/") for rule in introduced) and sc.architecture.BASELINE_MARKER not in (original or "").splitlines():
        lines.append(sc.architecture.BASELINE_MARKER)
    if introduced & {"model-pin", "model-selector"} and sc.model_pins.BASELINE_MARKER not in (original or "").splitlines():
        lines.append(sc.model_pins.BASELINE_MARKER)
    if "force-push" in introduced and sc.no_force_push.BASELINE_MARKER not in (original or "").splitlines():
        lines.append(sc.no_force_push.BASELINE_MARKER)
    lines += [RULE_MARKER + rule for rule in sorted(introduced)]
    lines += sorted(additions)
    text = retirement_text
    if lines:
        text += ("\n" if text and not text.endswith("\n") else "") + "\n".join(lines) + "\n"
    return {"baseline_text": text, "introduced_rules": sorted(introduced),
            "evidence": {"old_checkers": profiles, "added_records": sorted(additions),
                         "portability_rekeys": rekeys, "rekeyed_records": len(rekeys),
                         "corrected_constituents": sum(r["constituent_count"] for r in rekeys)}}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    adopt = commands.add_parser("adopt")
    adopt.add_argument("--repo", required=True)
    adopt.add_argument("--base", required=True)
    adopt.add_argument("--head", required=True, help="immutable commit or tree OID, e.g. git write-tree")
    adopt.add_argument("--shared-repo", required=True, help="local shared repository with old checker git objects")
    adopt.add_argument("--repository", required=True)
    adopt.add_argument("--baseline", default=".github/stack-departures.txt")
    adopt.add_argument("--output", required=True)
    adopt.add_argument("--evidence", required=True)
    adopt.add_argument("--today", default="")
    register = commands.add_parser("register", help="emit a source profile for review into the bundled registry")
    register.add_argument("--shared-repo", required=True)
    register.add_argument("--rev", required=True)
    args = parser.parse_args(argv)
    sc = _checker()
    try:
        if args.command == "register":
            sha = sc.git(args.shared_repo, "rev-parse", "--verify", args.rev + "^{commit}").strip()
            profile = source_profile(sc.Tree(args.shared_repo, sha))
            print(json.dumps({"commit": sha, "profile": profile_id(profile), **profile}, indent=2))
            return 0
        base = sc.git(args.repo, "rev-parse", "--verify", args.base + "^{commit}").strip()
        head = sc.git(args.repo, "rev-parse", "--verify", args.head + "^{tree}").strip()
        today = datetime.date.fromisoformat(args.today) if args.today else datetime.datetime.now(datetime.timezone.utc).date()
        result = plan_adoption(sc.Tree(args.repo, base), sc.Tree(args.repo, head), args.repository,
                               shared_repo=args.shared_repo, today=today, baseline=args.baseline)
        evidence = {"repository": args.repository, "base_commit": base, "head_tree": head,
                    "introduced_rules": result["introduced_rules"], **result["evidence"]}
        pathlib.Path(args.output).parent.mkdir(parents=True, exist_ok=True)
        pathlib.Path(args.output).write_bytes(result["baseline_text"].encode())
        pathlib.Path(args.evidence).write_text(json.dumps(evidence, indent=2) + "\n")
        print(f"adopted {len(result['introduced_rules'])} newly introduced rules; added {len(evidence['added_records'])} inherited records; "
              f"corrected {evidence['rekeyed_records']} malformed portability records to {evidence['corrected_constituents']} exact constituents")
        return 0
    except (ValueError, OSError, StopIteration, SyntaxError, subprocess.CalledProcessError) as error:
        parser.exit(1, "adoption refused: " + str(error) + "\n")


if __name__ == "__main__":
    raise SystemExit(main())
