#!/usr/bin/env python3
"""Unit tests for the image lane's credential and evidence tooling.

These are pure-policy tests: no cluster, no registry, no network. They pin the
exact-grant contract (one repository, pull+push, bounded lifetime) that makes
the lane's credential a repository-scoped identity rather than a broad one.
"""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
import io
import os
import subprocess
import sys
import contextlib
import re
import tempfile
import time
import unittest
from unittest import mock
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from merge_lane import expression

LANE_IMAGE = "registry.sylphx.com/library/sylphx-hands"


def load(module_name: str, relative: str):
    spec = importlib.util.spec_from_file_location(module_name, ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


mint = load("image_lane_mint", "scripts/mint-registry-auth.py")
pack = load("image_lane_pack", "scripts/pack-image-evidence.py")
readback = load("image_lane_readback", "scripts/read-registry-manifest.py")


def jwt(claims: dict) -> str:
    def segment(value: dict) -> str:
        raw = json.dumps(value, separators=(",", ":")).encode()
        return base64.urlsafe_b64encode(raw).decode().rstrip("=")

    return f"{segment({'alg': 'ES256'})}.{segment(claims)}.signature"


STALE_REPOSITORY_TARGET = re.compile(
    r"(?<![\w.-])(?:SylphxAI/cloud|cloud\s*,\s*identity)(?![\w.-])", re.IGNORECASE
)


def check_repository_targets(source: str, path: Path) -> None:
    # Inspect YAML scalars (including commands and expressions), not historical
    # comments or rename compatibility data in policy files and helpers.
    pending = [yaml.compose(source, Loader=yaml.SafeLoader)]
    if not isinstance(pending[0], yaml.MappingNode):
        raise ValueError(f"{path}: expected a YAML mapping")
    seen = set()
    while pending:
        node = pending.pop()
        if node in seen:
            continue
        seen.add(node)
        if isinstance(node, yaml.MappingNode):
            pending.extend(child for pair in node.value for child in pair)
        elif isinstance(node, yaml.SequenceNode):
            pending.extend(node.value)
        elif match := STALE_REPOSITORY_TARGET.search(node.value):
            raise ValueError(f"{path}:{node.start_mark.line + 1}: stale repository target {match[0]!r}")


class ImageLaneRepositoryTargetTests(unittest.TestCase):
    def test_builder_repositories_default_is_sylphx_identity(self) -> None:
        workflow = ROOT / ".github/workflows/image-lane.yml"
        doc = yaml.safe_load(workflow.read_text(encoding="utf-8"))
        inputs = doc.get("on", doc.get(True))["workflow_call"]["inputs"]
        self.assertEqual(inputs["builder-repositories"]["default"], "sylphx,identity")

    def test_live_workflow_and_action_yaml_has_no_stale_repository_target(self) -> None:
        for directory, stem in (
            (".github/workflows", "*"),
            (".github/actions", "**/action"),
            ("workflow-templates", "*"),
        ):
            paths = sorted(path for suffix in ("yml", "yaml")
                           for path in (ROOT / directory).glob(f"{stem}.{suffix}"))
            self.assertTrue(paths, f"No YAML found in {directory}")
            for path in paths:
                with self.subTest(path=path.relative_to(ROOT)):
                    check_repository_targets(path.read_text(encoding="utf-8"), path.relative_to(ROOT))

    def test_rejects_cloud_identity_default(self) -> None:
        source = 'inputs:\n  builder-repositories:\n    default: "cloud,identity"\n'
        with self.assertRaisesRegex(ValueError, r"stale repository target 'cloud,identity'"):
            check_repository_targets(source, Path("image-lane.yml"))

    def test_rejects_sylphxai_cloud_api_target_but_not_historical_comment(self) -> None:
        path = Path("action.yml")
        source = "# SylphxAI/cloud used to be the target\nruns:\n  steps:\n    - run: |\n"
        check_repository_targets(source + "        gh api repos/SylphxAI/sylphx/installation\n", path)
        with self.assertRaisesRegex(ValueError, r"stale repository target 'SylphxAI/cloud'"):
            check_repository_targets(source + "        gh api repos/SylphxAI/cloud/installation\n", path)


class ImageLaneSourceContractTests(unittest.TestCase):
    def setUp(self) -> None:
        self.workflow = (ROOT / ".github/workflows/image-lane.yml").read_text()
        self.doc = yaml.safe_load(self.workflow)

    def test_dispatched_source_binds_checkout_and_evidence(self) -> None:
        workflow = self.workflow
        source = "${{ inputs.source-sha || github.sha }}"
        self.assertIn("      source-sha:\n", workflow)
        self.assertIn(f"          ref: {source}\n", workflow)
        self.assertIn(f"          LANE_SOURCE_SHA: {source}\n", workflow)
        self.assertNotIn("          LANE_SOURCE_SHA: ${{ github.sha }}", workflow)

    def test_source_fetch_depth_defaults_to_one_commit(self) -> None:
        # PyYAML reads the key `on` as True.
        call = (self.doc.get("on") or self.doc[True])["workflow_call"]
        depth = call["inputs"]["source-fetch-depth"]
        self.assertEqual(depth["type"], "number")
        self.assertIs(depth["required"], False)
        self.assertEqual(depth["default"], 1)

    def test_source_fetch_depth_preserves_zero_for_full_history(self) -> None:
        source = self.doc["jobs"]["publish"]["steps"][0]
        self.assertRegex(source["uses"], r"^actions/checkout@[0-9a-f]{40}$")
        # A direct input reference preserves 0; an `|| 1` fallback would not.
        self.assertEqual(source["with"]["fetch-depth"], "${{ inputs['source-fetch-depth'] }}")
        self.assertEqual(source["with"]["ref"], "${{ inputs.source-sha || github.sha }}")
        self.assertIs(source["with"]["persist-credentials"], False)

    def test_source_fetch_depth_does_not_change_lane_checkouts(self) -> None:
        checkouts = [
            (job_name, step)
            for job_name in ("preflight", "publish")
            for step in self.doc["jobs"][job_name]["steps"]
            if step.get("uses", "").startswith("actions/checkout@")
        ]
        self.assertEqual(len(checkouts), 3)
        lane_checkouts = [
            (job_name, step["with"])
            for job_name, step in checkouts
            if step["with"].get("repository") == "SylphxAI/.github"
        ]
        self.assertEqual([job_name for job_name, _ in lane_checkouts], ["preflight", "publish"])
        for job_name, settings in lane_checkouts:
            with self.subTest(job=job_name):
                self.assertEqual(settings, {
                    "repository": "SylphxAI/.github",
                    "ref": "${{ inputs['lane-ref'] || job.workflow_sha || 'main' }}",
                    "path": ".image-lane",
                    "persist-credentials": False,
                })
        self.assertEqual(self.workflow.count("${{ inputs['source-fetch-depth'] }}"), 1)



class PullProbeWorkflowTests(unittest.TestCase):
    IMAGE = "registry.example.com/team/image"
    DIGEST = "sha256:" + "a0" * 32
    SOURCE = "f" * 40

    def setUp(self):
        self.workflow = yaml.safe_load((ROOT / ".github/workflows/image-lane.yml").read_text())
        self.call = self.workflow[True]["workflow_call"]
        self.jobs = self.workflow["jobs"]
        self.validate, self.checkout, self.verify = self.jobs["pull-probe"]["steps"]

    def assert_route(self, image, digest, expected):
        values = {"inputs.pull-probe-image": {image}, "inputs.pull-probe-digest": {digest}}
        enabled = set()
        for name, job in self.jobs.items():
            if "if" in job:
                errors = []
                result, = expression(job["if"], values, condition=True, errors=errors)
                self.assertEqual(errors, [])
                if result:
                    enabled.add(name)
            else:
                enabled.add(name)
        self.assertEqual(enabled, expected)

    def test_omitted_inputs_default_to_publish_with_preflight(self):
        defaults = []
        for name in ("pull-probe-image", "pull-probe-digest"):
            item = self.call["inputs"][name]
            self.assertEqual((item["type"], item["required"], item["default"]), ("string", False, ""))
            defaults.append(item["default"])
        self.assert_route(*defaults, {"preflight", "publish"})
        self.assertEqual(self.jobs["publish"]["needs"], "preflight")

    def test_credential_preflight_always_uses_control_runners(self):
        for requested, build in (
                ("sylphx-linux-standard-merge", "sylphx-linux-standard-merge"),
                ("sylphx-linux-xlarge-merge", "sylphx-linux-xlarge-merge"),
                ("sylphx-linux-standard", "sylphx-linux-standard"),
                ("sylphx-linux-xlarge", "sylphx-linux-xlarge"),
                ("sylphx-linux-2xlarge", "sylphx-linux-2xlarge"),
                ("ubuntu-latest", "sylphx-linux-standard")):
            with self.subTest(requested=requested):
                values = {"inputs.runner-class": {requested}}
                self.assertEqual(expression(self.jobs["preflight"]["runs-on"], values), {"sylphx-linux-control"})
                self.assertEqual(expression(self.jobs["publish"]["runs-on"], values), {build})

    def run_step(self, step, root, image=IMAGE, digest=DIGEST, tool_sha=SOURCE, **extra):
        # Run the actual YAML shell program, without caller credentials or a network.
        env = {"PATH": os.environ["PATH"], "IMAGE": image, "DIGEST": digest,
               "TOOL_REPOSITORY": "example/shared", "TOOL_SHA": tool_sha,
               "GITHUB_RUN_ID": "42", "GITHUB_SHA": self.SOURCE,
               "GITHUB_OUTPUT": str(root / "output"), "RUNNER_TEMP": str(root), **extra}
        return subprocess.run(["bash", "-euo", "pipefail", "-c", step["run"]], cwd=root,
                              env=env, text=True, capture_output=True, timeout=10)

    def test_probe_has_only_read_permissions_and_pins_its_own_checkout(self):
        self.assert_route(self.IMAGE, self.DIGEST, {"pull-probe"})
        job = self.jobs["pull-probe"]
        self.assertEqual(job["permissions"], {"contents": "read", "id-token": "write"})
        self.assertNotIn("needs", job)
        self.assertNotIn("secrets", str(job))
        self.assertNotIn("environment", job)
        self.assertRegex(self.checkout["uses"], r"^actions/checkout@[0-9a-f]{40}$")
        self.assertEqual(self.checkout["with"], {
            "repository": "${{ job.workflow_repository }}", "ref": "${{ job.workflow_sha }}",
            "path": ".image-lane", "persist-credentials": False,
        })
        self.assertEqual({key: self.call["outputs"]["pull_probe_" + key]["value"] for key in job["outputs"]},
                         {key: "${{ jobs.pull-probe.outputs." + key + " }}"
                          for key in ("run_id", "source_sha", "digest")})

    def test_missing_or_malformed_inputs_never_enable_publish_or_mint(self):
        for image, digest in (("", self.DIGEST), (self.IMAGE, ""), ("0", ""), (" ", ""),
                              (self.IMAGE, "sha256:" + "F" * 64), (self.IMAGE, "sha256:" + "a" * 63),
                              (self.IMAGE, self.DIGEST + "\n"), (self.IMAGE, "latest")):
            with self.subTest(image=image, digest=digest), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                self.assert_route(image, digest, {"pull-probe"})
                result = self.run_step(self.validate, root, image, digest)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("requires both", result.stdout)
                self.assertFalse((root / "output").exists())
        with tempfile.TemporaryDirectory() as directory:
            result = self.run_step(self.validate, Path(directory), tool_sha="main")
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("immutable", result.stdout)

    def install_helper_fixtures(self, root):
        tools = root / ".image-lane/scripts"
        tools.mkdir(parents=True)
        (tools / "mint-registry-auth.py").write_text('''import os, pathlib, sys
DEFAULT_REGISTRY_HOST = "registry.example.com"
if __name__ == "__main__":
    args = sys.argv[1:]
    assert args[:-1] == ["--identity", "github-oidc", "--actions", "pull", "--image",
                         "registry.example.com/team/image", "--run-id", "42", "--output-dir"]
    auth = pathlib.Path(args[-1])
    auth.mkdir()
    (auth / "skopeo-auth.json").write_text("mock-credential")
    print("mock-credential", file=sys.stderr)
    print("mock-credential")
    sys.exit(int(os.environ.get("MINT_EXIT", "0")))
''')
        (tools / "read-registry-manifest.py").write_text('''import os, pathlib, sys
args = sys.argv[1:]
assert args[:5] == ["--image", "registry.example.com/team/image", "--reference",
                    "sha256:" + "a0" * 32, "--auth-file"]
assert pathlib.Path(args[5]).read_text() == "mock-credential"
assert args[6] == "--output"
pathlib.Path(args[7]).write_text("{}")
print(os.environ.get("ACTUAL_DIGEST", args[3]))
''')

    def test_verified_digest_is_only_success_receipt_and_credentials_are_removed(self):
        for extra in ({}, {"MINT_EXIT": "1"}, {"ACTUAL_DIGEST": "sha256:" + "b" * 64}):
            with self.subTest(extra=extra), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                self.install_helper_fixtures(root)
                result = self.run_step(self.validate, root)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                result = self.run_step(self.verify, root, **extra)
                output = root / "output"
                self.assertNotIn("mock-credential", result.stdout + result.stderr)
                self.assertEqual(list(root.glob("image-pull-probe.*")), [])
                if extra:
                    self.assertNotEqual(result.returncode, 0)
                    self.assertFalse(output.exists())
                else:
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    receipt = f"run_id=42\nsource_sha={self.SOURCE}\ndigest={self.DIGEST}\n"
                    self.assertEqual(output.read_text(), receipt)
                    self.assertEqual(result.stdout, receipt)

    def test_malformed_or_foreign_image_is_refused_before_mint(self):
        for image in ("other.example.com/team/image", self.IMAGE + ":tag", self.IMAGE + "/../image"):
            with self.subTest(image=image), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                self.install_helper_fixtures(root)
                self.assert_route(image, self.DIGEST, {"pull-probe"})
                result = self.run_step(self.verify, root, image)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("bare repository", result.stderr)
                self.assertFalse((root / "output").exists())


class SplitImageReferenceTests(unittest.TestCase):
    def test_splits_host_and_repository(self) -> None:
        self.assertEqual(
            mint.split_image_reference(LANE_IMAGE),
            ("registry.sylphx.com", "library/sylphx-hands"),
        )

    def test_rejects_non_canonical_references(self) -> None:
        for bad in [
            "library/sylphx-hands",
            "registry.sylphx.com/",
            "registry.sylphx.com//x",
            "registry.sylphx.com/../x",
            "registry.sylphx.com/x/../y",
            "https://registry.sylphx.com/library/x",
            "registry.sylphx.com/library/x@sha256:" + "0" * 64,
        ]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                mint.split_image_reference(bad)


class RegistryTokenValidationTests(unittest.TestCase):
    def claims(self, grants, iat=None, exp=None, aud=None):
        now = int(time.time())
        return {
            "aud": aud or [mint.REGISTRY_TOKEN_SERVICE],
            "iat": now if iat is None else iat,
            "exp": now + 300 if exp is None else exp,
            "access": grants,
        }

    def test_accepts_exactly_one_repository_grant(self) -> None:
        token = jwt(self.claims([{"type": "repository", "name": "library/sylphx-hands", "actions": ["pull", "push"]}]))
        mint._validate_registry_token(token, int(time.time()), "library/sylphx-hands")

    def test_pull_only_requires_exact_actions_and_repository(self) -> None:
        for actions in [["pull"], ["pull", "push"], ["pull", "pull"], ["push"], ["*"]]:
            token = jwt(self.claims([{"type":"repository", "name":"library/sylphx-hands", "actions":actions}]))
            if actions == ["pull"]:
                mint._validate_registry_token(token, int(time.time()), "library/sylphx-hands", "pull")
            else:
                with self.subTest(actions=actions), self.assertRaises(ValueError):
                    mint._validate_registry_token(token, int(time.time()), "library/sylphx-hands", "pull")
        for grants in [
            [{"type":"repository", "name":"library/foreign", "actions":["pull"]}],
            [{"type":"repository", "name":"library/sylphx-hands", "actions":["pull"]}, {"type":"repository", "name":"library/foreign", "actions":["pull"]}],
        ]:
            with self.assertRaises(ValueError):
                mint._validate_registry_token(jwt(self.claims(grants)), int(time.time()), "library/sylphx-hands", "pull")

    def test_rejects_a_grant_for_another_repository(self) -> None:
        token = jwt(self.claims([{"type": "repository", "name": "library/other", "actions": ["pull", "push"]}]))
        with self.assertRaises(ValueError):
            mint._validate_registry_token(token, int(time.time()), "library/sylphx-hands")

    def test_rejects_authority_outside_the_requested_repository(self) -> None:
        token = jwt(
            self.claims(
                [
                    {"type": "repository", "name": "library/sylphx-hands", "actions": ["pull", "push"]},
                    {"type": "repository", "name": "library/other", "actions": ["pull", "push"]},
                ]
            )
        )
        with self.assertRaises(ValueError):
            mint._validate_registry_token(token, int(time.time()), "library/sylphx-hands")

    def test_rejects_wide_actions(self) -> None:
        token = jwt(self.claims([{"type": "repository", "name": "library/sylphx-hands", "actions": ["pull", "push", "delete"]}]))
        with self.assertRaises(ValueError):
            mint._validate_registry_token(token, int(time.time()), "library/sylphx-hands")

    def test_rejects_an_expired_token(self) -> None:
        now = int(time.time())
        token = jwt(self.claims([{"type": "repository", "name": "library/sylphx-hands", "actions": ["pull", "push"]}], iat=now - 1200, exp=now - 300))
        with self.assertRaises(ValueError):
            mint._validate_registry_token(token, now, "library/sylphx-hands")

    def test_rejects_an_overlong_token_lifetime(self) -> None:
        now = int(time.time())
        token = jwt(self.claims([{"type": "repository", "name": "library/sylphx-hands", "actions": ["pull", "push"]}], iat=now, exp=now + 4000))
        with self.assertRaises(ValueError):
            mint._validate_registry_token(token, now, "library/sylphx-hands")

    def test_rejects_a_foreign_audience(self) -> None:
        token = jwt(self.claims([{"type": "repository", "name": "library/sylphx-hands", "actions": ["pull", "push"]}], aud=["something-else"]))
        with self.assertRaises(ValueError):
            mint._validate_registry_token(token, int(time.time()), "library/sylphx-hands")


class SvidValidationTests(unittest.TestCase):
    def test_accepts_the_publisher_subject_and_audience(self) -> None:
        now = int(time.time())
        token = jwt({"sub": mint.SPIFFE_ID, "aud": [mint.SPIFFE_AUDIENCE], "iat": now, "exp": now + 300})
        mint._validate_svid(token, now)

    def test_rejects_another_subject(self) -> None:
        now = int(time.time())
        token = jwt({"sub": "spiffe://sylphx.local/role/other", "aud": [mint.SPIFFE_AUDIENCE], "iat": now, "exp": now + 300})
        with self.assertRaises(ValueError):
            mint._validate_svid(token, now)


class GitHubOidcTests(unittest.TestCase):
    def claims(self, **over) -> dict:
        now = int(time.time())
        claims = {"iss": mint.GITHUB_OIDC_ISSUER, "aud": mint.GITHUB_OIDC_AUDIENCE, "iat": now, "exp": now + 300}
        claims.update(over)
        return claims

    def test_accepts_a_github_token_for_the_registry_audience(self) -> None:
        mint._validate_github_oidc(jwt(self.claims()), int(time.time()))

    def test_rejects_another_issuer_audience_or_lifetime(self) -> None:
        now = int(time.time())
        for claims in [
            self.claims(iss="https://example.com"),
            self.claims(aud="sylphx-access"),
            self.claims(exp=now - 1),
            self.claims(exp=now + mint.MAX_GITHUB_OIDC_LIFETIME_SECONDS + 60),
        ]:
            with self.subTest(claims=claims):
                with self.assertRaises(ValueError):
                    mint._validate_github_oidc(jwt(claims), now)

    def test_requests_the_registry_audience_with_the_job_request_token(self) -> None:
        seen = {}

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self):
                return json.dumps({"value": jwt(GitHubOidcTests.claims(GitHubOidcTests()))}).encode()

        def urlopen(request, timeout):
            seen["url"] = request.full_url
            seen["auth"] = request.get_header("Authorization")
            return Response()

        env = {"ACTIONS_ID_TOKEN_REQUEST_URL": "https://gh.example/token?api-version=2.0",
               "ACTIONS_ID_TOKEN_REQUEST_TOKEN": "request-token"}
        opener = mock.Mock(open=urlopen)
        with mock.patch.dict(mint.os.environ, env), mock.patch.object(mint.urllib.request, "build_opener", return_value=opener) as build:
            token = mint._fetch_github_oidc_token(5)
        self.assertIs(build.call_args.args[0], mint._NoRedirect)
        self.assertTrue(token.count(".") == 2)
        self.assertIn("api-version=2.0&audience=registry.sylphx.com", seen["url"])
        self.assertEqual(seen["auth"], "Bearer request-token")

    def test_refuses_redirects_before_sending_token_to_target(self) -> None:
        import http.server, ssl, subprocess, threading
        hits = []
        with tempfile.TemporaryDirectory() as tmp:
            cert, key = Path(tmp) / "c.pem", Path(tmp) / "k.pem"
            subprocess.run(
                ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-keyout", str(key),
                 "-out", str(cert), "-days", "1", "-nodes", "-subj", "/CN=127.0.0.1",
                 "-addext", "subjectAltName=IP:127.0.0.1"],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )

            class Handler(http.server.BaseHTTPRequestHandler):
                def log_message(self, *_args):
                    return

                def do_GET(self):
                    hits.append((self.path, self.headers.get("Authorization")))
                    if self.path.startswith("/r/"):
                        code = int(self.path.split("?", 1)[0].rsplit("/", 1)[1])
                        self.send_response(code)
                        self.send_header("Location", f"https://127.0.0.1:{self.server.server_port}/leak")
                        self.send_header("Content-Length", "0")
                        self.send_header("Connection", "close")
                        self.end_headers()
                        return
                    self.send_response(200)
                    self.end_headers()

            server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            server.daemon_threads = True
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(certfile=str(cert), keyfile=str(key))
            server.socket = ctx.wrap_socket(server.socket, server_side=True)
            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
            thread.start()
            try:
                base = f"https://127.0.0.1:{server.server_port}"
                for code in (301, 302, 307, 308):
                    url = f"{base}/r/{code}"
                    hits.clear()
                    req = mint.urllib.request.Request(url, headers={"Authorization": "Bearer publisher-svid"})
                    with mock.patch.dict(mint.os.environ, {"SSL_CERT_FILE": str(cert)}), \
                            self.assertRaisesRegex(RuntimeError, f"HTTP {code}"):
                        mint._request_registry_token(req, url, 5)
                    self.assertEqual(hits, [(f"/r/{code}", "Bearer publisher-svid")])
                    hits.clear()
                    env = {"ACTIONS_ID_TOKEN_REQUEST_URL": url, "ACTIONS_ID_TOKEN_REQUEST_TOKEN": "gh-req-tok",
                           "SSL_CERT_FILE": str(cert)}
                    with mock.patch.dict(mint.os.environ, env), \
                            self.assertRaisesRegex(RuntimeError, f"HTTP {code}"):
                        mint._fetch_github_oidc_token(5)
                    self.assertEqual(len(hits), 1)
                    self.assertTrue(hits[0][0].startswith(f"/r/{code}?"))
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)

    def test_without_id_token_permission_it_fails_closed(self) -> None:
        with mock.patch.dict(mint.os.environ, {}, clear=True):
            with self.assertRaises(RuntimeError):
                mint._fetch_github_oidc_token(5)


class RegistryMintRetryTests(unittest.TestCase):
    """One issuer blip (connect timeout, 5xx) must not fail an image build;
    a refusal (4xx) must fail at once."""

    REPOSITORY = "library/sylphx-hands"

    def registry_token(self) -> str:
        now = int(time.time())
        return jwt({
            "aud": [mint.REGISTRY_TOKEN_SERVICE], "iat": now, "exp": now + 300,
            "access": [{"type": "repository", "name": self.REPOSITORY, "actions": ["pull", "push"]}],
        })

    def response(self):
        token = self.registry_token()

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def geturl(self):
                return mint.DEFAULT_MINT_URL + "?x=1"

            def read(self):
                return json.dumps({"token": token}).encode()

        return Response()

    def run_mint(self, outcomes):
        calls = []
        sleeps = []

        def urlopen(request, timeout):
            calls.append(timeout)
            outcome = outcomes[len(calls) - 1]
            if isinstance(outcome, BaseException):
                raise outcome
            return outcome

        opener = mock.Mock(open=urlopen)
        with mock.patch.object(mint.urllib.request, "build_opener", return_value=opener) as build, \
                mock.patch.object(mint.time, "sleep", sleeps.append):
            try:
                result = mint._mint_registry_token(
                    "svid", "gha:1", self.REPOSITORY, mint.DEFAULT_REGISTRY_HOST, 20
                )
            except RuntimeError as error:
                result = error
        if build.called:
            self.assertIs(build.call_args.args[0], mint._NoRedirect)
        return result, calls, sleeps

    @staticmethod
    def http_error(code: int):
        return mint.urllib.error.HTTPError(mint.DEFAULT_MINT_URL, code, "x", {}, None)

    def test_first_attempt_timeout_then_success(self) -> None:
        connect_timeout = mint.urllib.error.URLError(TimeoutError("timed out"))
        result, calls, sleeps = self.run_mint([connect_timeout, self.response()])
        self.assertIsInstance(result, str)
        self.assertEqual(len(calls), 2)
        self.assertEqual(sleeps, [mint.MINT_BACKOFF_SECONDS[0]])

    def test_pull_exchange_requests_only_pull(self) -> None:
        now = int(time.time())
        token = jwt({"aud":[mint.REGISTRY_TOKEN_SERVICE], "iat":now, "exp":now+300,
                     "access":[{"type":"repository", "name":self.REPOSITORY, "actions":["pull"]}]})
        with mock.patch.object(mint, "_request_registry_token", return_value={"token":token}) as exchange:
            self.assertEqual(mint._mint_registry_token("oidc", "gha:42", self.REPOSITORY, mint.DEFAULT_REGISTRY_HOST, 5, "pull"), token)
        request = exchange.call_args.args[0]
        self.assertTrue(request.has_header("Authorization"))
        self.assertNotIn("Authorization", request.headers)  # urllib copies only these headers on redirect.
        query = mint.urllib.parse.parse_qs(mint.urllib.parse.urlsplit(request.full_url).query)
        self.assertEqual(query["scope"], [f"repository:{self.REPOSITORY}:pull"])

    def test_pull_cli_keeps_credentials_private(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "auth"
            stdout = io.StringIO()
            args = ["mint-registry-auth", "--identity", "github-oidc", "--actions", "pull",
                    "--image", LANE_IMAGE, "--run-id", "42", "--output-dir", str(path)]
            with mock.patch.object(mint.sys, "argv", args), \
                    mock.patch.object(mint, "_fetch_github_oidc_token", return_value="private-oidc"), \
                    mock.patch.object(mint, "_mint_registry_token", return_value="private-registry") as exchange, \
                    contextlib.redirect_stdout(stdout):
                self.assertEqual(mint.main(), 0)
            self.assertEqual(exchange.call_args.args[-1], "pull")
            self.assertEqual(path.stat().st_mode & 0o777, 0o700)
            for name in ["config.json", "skopeo-auth.json"]:
                self.assertEqual((path/name).stat().st_mode & 0o777, 0o600)
            skopeo = json.loads((path/"skopeo-auth.json").read_text())
            encoded = skopeo["auths"][mint.DEFAULT_REGISTRY_HOST]["auth"]
            self.assertEqual(base64.b64decode(encoded).decode(), "oauth2accesstoken:private-registry")
            self.assertNotIn("private-oidc", stdout.getvalue())
            self.assertNotIn("private-registry", stdout.getvalue())

    def test_read_timeout_and_5xx_are_retried(self) -> None:
        result, calls, _ = self.run_mint([TimeoutError("read"), self.http_error(503), self.response()])
        self.assertIsInstance(result, str)
        self.assertEqual(len(calls), 3)

    def test_sustained_connect_outage_longer_than_the_old_budget_is_ridden_out(self) -> None:
        # Live 2026-10-07: a runner pool's connect to the issuer timed out for
        # whole minutes, so every attempt of the old 3-attempt/67 s budget fell
        # inside the same window and the build failed. Four consecutive connect
        # timeouts (past that old budget) must now reach a success.
        connect_timeout = mint.urllib.error.URLError(TimeoutError("timed out"))
        result, calls, sleeps = self.run_mint([connect_timeout] * 4 + [self.response()])
        self.assertIsInstance(result, str)
        self.assertEqual(len(calls), 5)
        self.assertEqual(sleeps, list(mint.MINT_BACKOFF_SECONDS[:4]))

    def test_gives_up_after_bounded_attempts(self) -> None:
        blips = [self.http_error(502)] * (mint.MINT_ATTEMPTS + 2)
        result, calls, sleeps = self.run_mint(blips)
        self.assertIsInstance(result, RuntimeError)
        self.assertEqual(len(calls), mint.MINT_ATTEMPTS)
        self.assertEqual(len(sleeps), mint.MINT_ATTEMPTS - 1)
        self.assertIn("HTTP 502", str(result))
        self.assertIn(f"{mint.MINT_ATTEMPTS} attempts", str(result))

    def test_refusal_is_not_retried(self) -> None:
        for code in (400, 401, 403, 404, 429):
            result, calls, sleeps = self.run_mint([self.http_error(code), self.response()])
            self.assertIsInstance(result, RuntimeError)
            self.assertIn(f"HTTP {code}", str(result))
            self.assertEqual(len(calls), 1)
            self.assertEqual(sleeps, [])

    def test_invalid_json_is_not_retried(self) -> None:
        class Bad:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def geturl(self):
                return mint.DEFAULT_MINT_URL

            def read(self):
                return b"not json"

        result, calls, _ = self.run_mint([Bad(), self.response()])
        self.assertIsInstance(result, RuntimeError)
        self.assertEqual(len(calls), 1)


class PerGrantSvidTests(unittest.TestCase):
    GRANT = mint.SPIFFE_ID + "/grant/gha-hands-publish/repository/library/sylphx-hands"

    def svid(self, sub: str) -> str:
        now = int(time.time())
        return jwt({"sub": sub, "aud": [mint.SPIFFE_AUDIENCE], "iat": now, "exp": now + 300})

    def test_accepts_the_per_grant_identity_only_for_its_own_repository(self) -> None:
        now = int(time.time())
        mint._validate_svid(self.svid(self.GRANT), now, "library/sylphx-hands")
        with self.assertRaises(ValueError):
            mint._validate_svid(self.svid(self.GRANT), now, "library/sylphx-data-edge")
        with self.assertRaises(ValueError):
            mint._validate_svid(self.svid(mint.SPIFFE_ID + "/grant//repository/library/x"), now, None)
        with self.assertRaises(ValueError):
            mint._validate_svid(self.svid(mint.SPIFFE_ID + "/grant/a/b/repository/library/x"), now, None)

    def test_picks_the_per_grant_svid_over_the_fixed_one(self) -> None:
        now = int(time.time())
        doc = {"svids": [{"svid": self.svid(mint.SPIFFE_ID)}, {"svid": self.svid(self.GRANT)},
                         {"svid": self.svid("spiffe://sylphx.local/role/other")}]}
        picked = mint._pick_svid(doc, now, "library/sylphx-hands")
        self.assertEqual(mint._jwt_claims(picked)["sub"], self.GRANT)
        fixed_only = {"svids": [{"svid": self.svid(mint.SPIFFE_ID)}]}
        self.assertEqual(mint._jwt_claims(mint._pick_svid(fixed_only, now, "library/sylphx-hands"))["sub"], mint.SPIFFE_ID)
        self.assertIsNone(mint._pick_svid({"svids": []}, now, "library/sylphx-hands"))


class EvidenceDocumentTests(unittest.TestCase):
    def build(self, tmp: Path) -> dict:
        oci = tmp / "image-oci"
        oci.mkdir(parents=True, exist_ok=True)
        (oci / "index.json").write_bytes(b'{"schemaVersion":2,"manifests":[]}\n')
        evidence = tmp / "evidence"
        evidence.mkdir(parents=True, exist_ok=True)
        environ = {
            "IMAGE": LANE_IMAGE,
            "IMAGE_TAG": "abcdef12",
            "PLATFORMS": "linux/amd64",
            "SOURCE_SHA": "a" * 40,
            "OCI_DIR": str(oci),
            "BUILD_EVIDENCE_DIR": str(evidence),
            "GITHUB_REPOSITORY": "SylphxAI/hands",
            "GITHUB_RUN_ID": "123",
            "GITHUB_RUN_ATTEMPT": "2",
        }
        return pack.build_document(environ)

    def test_binds_the_local_index_digest_and_source_revision(self) -> None:
        import hashlib
        import tempfile

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            document = self.build(root)
            expected = "sha256:" + hashlib.sha256(b'{"schemaVersion":2,"manifests":[]}\n').hexdigest()
            self.assertEqual(document["ociIndexDigest"], expected)
            self.assertEqual(document["schema"], pack.SCHEMA)
            self.assertEqual(document["sourceSha"], "a" * 40)
            self.assertEqual(document["sourceRepository"], "SylphxAI/hands")
            self.assertEqual(document["platforms"], ["linux/amd64"])

    def test_missing_oci_layout_fails_closed(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            oci = root / "image-oci"
            oci.mkdir()
            with self.assertRaises(SystemExit):
                pack.index_digest(oci)


class ReadbackResolvesWrapperTests(unittest.TestCase):
    """The readback must follow the entry the layout root names.

    `containers/image` resolves `oci:DIR` to that entry, so a caller that wraps a
    one-platform layout in an index (which it must, or the tag carries a bare
    manifest and index-resolving consumers get nothing) leaves the root naming the
    wrapper. The registry then reports the wrapper, and a readback that compared
    the root's children would refuse a correct push -- measured live 2026-09-18:
    `FATAL: registry references 1 manifests, locally built 1; refusing to promote`
    with the wrapper digest on the registry side and the platform manifest digest
    on the local side.
    """

    def setUp(self) -> None:
        self.workflow = (ROOT / ".github/workflows/image-lane.yml").read_text()

    def test_readback_follows_a_single_entry_index_root(self) -> None:
        self.assertIn("def resolved_entry", self.workflow)
        self.assertIn("local_index = resolved_entry(local_index, root_dir)", self.workflow)
        # The resolver must only follow an index entry, never a manifest entry.
        self.assertIn("application/vnd.oci.image.index.v1+json", self.workflow)


class ImageLaneNoArtifactTests(unittest.TestCase):
    """The lane hands nothing between jobs through GitHub Actions artifacts.

    Artifact storage is a metered org quota (GB-hours per billing cycle). The
    lane once moved multi-GiB OCI layouts compile -> publish as artifacts; on
    2026-10-06 the quota was spent and every platform image build failed at
    upload ("Artifact storage quota has been hit", SylphxAI/sylphx runs
    37478912835 and 37478912897). One job now builds, pushes and reads back.
    """

    def setUp(self) -> None:
        self.workflow = (ROOT / ".github/workflows/image-lane.yml").read_text()

    def test_no_artifact_upload_or_download(self) -> None:
        for action in ("actions/upload-artifact", "actions/download-artifact", "actions/cache"):
            self.assertNotIn(action, self.workflow, f"the lane must not use {action}")

    def test_one_job_builds_and_publishes(self) -> None:
        jobs = self.workflow.split("\njobs:\n", 1)[1]
        names = [line.strip().rstrip(":") for line in jobs.split("\n") if line.startswith("  ") and not line.startswith("   ") and line.strip().endswith(":")]
        self.assertEqual(names, ["pull-probe", "preflight", "publish"])

    def test_the_receipt_is_a_job_output(self) -> None:
        self.assertIn("value: ${{ jobs.publish.outputs.verify_receipt }}", self.workflow)
        self.assertIn("printf 'verify_receipt=%s\\n'", self.workflow)


class RegistryManifestReadbackTests(unittest.TestCase):
    def response(self, url, digest, body=b"", media_type=None):
        response = mock.MagicMock()
        response.__enter__.return_value = response
        response.geturl.return_value = url
        response.headers = {
            "Docker-Content-Digest": digest,
            "Content-Type": media_type or readback.MANIFEST_TYPES[0],
        }
        response.read.return_value = body
        return response

    def fixture(self, root, body):
        auth = root / "auth.json"
        auth.write_text(json.dumps({"auths": {"registry.sylphx.com": {
            "auth": base64.b64encode(b"oauth2accesstoken:scoped-test-jwt").decode(),
        }}}))
        output = root / "manifest.json"
        digest = "sha256:" + hashlib.sha256(body).hexdigest()
        base = "https://registry.sylphx.com/v2/library/sylphx-hands/manifests/"
        return auth, output, digest, base

    def test_promotes_the_head_selected_index_not_a_negotiated_child_hash(self):
        child = "sha256:" + "a" * 64
        body = json.dumps({"schemaVersion": 2, "mediaType": readback.MANIFEST_TYPES[0],
                           "manifests": [{"digest": child}]}).encode()
        with tempfile.TemporaryDirectory() as directory:
            auth, output, digest, base = self.fixture(Path(directory), body)
            opener = mock.Mock()
            opener.open.side_effect = [self.response(base + "release", digest),
                                       self.response(base + digest, digest, body)]
            with mock.patch.object(readback.urllib.request, "build_opener", return_value=opener):
                self.assertEqual(readback.read_manifest(LANE_IMAGE, "release", auth, output), digest)
            self.assertNotEqual(digest, child)
            self.assertEqual(output.read_bytes(), body)
            head, get = [call.args[0] for call in opener.open.call_args_list]
            self.assertEqual(head.get_method(), "HEAD")
            self.assertEqual(get.full_url, base + digest)
            self.assertEqual(get.get_method(), "GET")
            for request in (head, get):
                self.assertEqual(request.get_header("Accept"), readback.ACCEPT)
                self.assertEqual(request.get_header("Authorization"), "Bearer scoped-test-jwt")

    def test_single_manifest_is_read_by_its_authoritative_digest(self):
        body = b'{"schemaVersion":2,"config":{"digest":"sha256:config"},"layers":[]}'
        with tempfile.TemporaryDirectory() as directory:
            auth, output, digest, base = self.fixture(Path(directory), body)
            opener = mock.Mock()
            media = readback.MANIFEST_TYPES[2]
            opener.open.side_effect = [self.response(base + "release", digest, media_type=media),
                                       self.response(base + digest, digest, body, media)]
            with mock.patch.object(readback.urllib.request, "build_opener", return_value=opener):
                self.assertEqual(readback.read_manifest(LANE_IMAGE, "release", auth, output), digest)

    def test_missing_or_invalid_head_digest_never_falls_back_to_a_body_hash(self):
        for bad in ("", "sha256:short", "sha256:" + "A" * 64):
            with self.subTest(digest=bad), tempfile.TemporaryDirectory() as directory:
                auth, output, _, base = self.fixture(Path(directory), b"{}")
                opener = mock.Mock()
                opener.open.return_value = self.response(base + "release", bad)
                with mock.patch.object(readback.urllib.request, "build_opener", return_value=opener):
                    with self.assertRaises(ValueError):
                        readback.read_manifest(LANE_IMAGE, "release", auth, output)
                self.assertEqual(opener.open.call_count, 1)
                self.assertFalse(output.exists())

    def test_digest_get_must_match_head_identity_media_type_and_exact_bytes(self):
        for mismatch in ("identity", "media_type", "bytes"):
            with self.subTest(mismatch=mismatch), tempfile.TemporaryDirectory() as directory:
                auth, output, digest, base = self.fixture(Path(directory), b"{}")
                get = self.response(base + digest, digest, b"{}")
                if mismatch == "identity":
                    get.headers["Docker-Content-Digest"] = "sha256:" + "b" * 64
                elif mismatch == "media_type":
                    get.headers["Content-Type"] = readback.MANIFEST_TYPES[2]
                else:
                    get.read.return_value = b"{ }"
                opener = mock.Mock()
                opener.open.side_effect = [self.response(base + "release", digest), get]
                with mock.patch.object(readback.urllib.request, "build_opener", return_value=opener):
                    with self.assertRaises(ValueError):
                        readback.read_manifest(LANE_IMAGE, "release", auth, output)
                self.assertFalse(output.exists())

    def test_a_digest_not_present_in_the_registry_never_produces_a_receipt(self):
        with tempfile.TemporaryDirectory() as directory:
            auth, output, digest, base = self.fixture(Path(directory), b"{}")
            opener = mock.Mock()
            opener.open.side_effect = [self.response(base + "release", digest),
                readback.urllib.error.HTTPError(base + digest, 404, "Not Found", {}, None)]
            with mock.patch.object(readback.urllib.request, "build_opener", return_value=opener):
                with self.assertRaises(readback.urllib.error.HTTPError):
                    readback.read_manifest(LANE_IMAGE, "release", auth, output)
            self.assertFalse(output.exists())

    def test_credentials_do_not_follow_redirects_or_fall_back_to_static_auth(self):
        self.assertIsNone(readback.NoRedirect().redirect_request(None, None, 302, "", {}, "https://other.example/"))
        with tempfile.TemporaryDirectory() as directory:
            auth, output, _, _ = self.fixture(Path(directory), b"{}")
            auth.write_text(json.dumps({"auths": {"registry.sylphx.com": {
                "auth": base64.b64encode(b"static-user:static-password").decode(),
            }}}))
            with mock.patch.object(readback.urllib.request, "build_opener") as opener:
                with self.assertRaises(ValueError):
                    readback.read_manifest(LANE_IMAGE, "release", auth, output)
            opener.assert_not_called()
            self.assertFalse(output.exists())

    def test_image_and_evidence_readback_use_the_same_authoritative_path(self):
        workflow = yaml.safe_load((ROOT / ".github/workflows/image-lane.yml").read_text())
        publish = workflow["jobs"]["publish"]["steps"]
        self.assertEqual(str(publish).count("python3 .image-lane/scripts/read-registry-manifest.py"), 2)
        self.assertNotIn("hashlib.sha256(open(sys.argv[1]", str(publish))


if __name__ == "__main__":
    unittest.main()


class PublisherIdentityWaitTest(unittest.TestCase):
    """The runner identity may appear after the job starts (SPIRE entry sync)."""

    def test_waits_for_an_identity_that_appears_late(self) -> None:
        import json as _json
        import os
        import tempfile
        from unittest import mock

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            socket = root / "agent.sock"
            socket.touch()
            counter = root / "calls"
            agent = root / "spire-agent"
            agent.write_text(
                "#!/bin/sh\n"
                f"n=$(cat {counter} 2>/dev/null || echo 0); n=$((n+1)); echo $n > {counter}\n"
                '[ "$n" -ge 3 ] || exit 1\n'
                "cat <<'JSON'\n"
                + _json.dumps({"svids": [{"svid": "token"}]})
                + "\nJSON\n"
            )
            agent.chmod(0o755)
            with mock.patch.object(mint, "_pick_svid", return_value="token"), mock.patch.object(
                mint.time, "sleep"
            ):
                self.assertEqual(mint._fetch_svid(agent, socket, 60), "token")
            self.assertEqual(int(counter.read_text()), 3)

    def test_identity_deadline_can_expire_before_the_next_attempt(self) -> None:
        from unittest import mock

        with tempfile.TemporaryDirectory() as directory:
            socket = Path(directory) / "agent.sock"
            socket.touch()
            with mock.patch.object(mint.time, "monotonic", side_effect=[0, 1, 3, 7]), \
                 mock.patch.object(mint.time, "sleep") as sleep, \
                 mock.patch.object(mint.subprocess, "run", return_value=mock.Mock(returncode=1)) as run:
                with self.assertRaisesRegex(RuntimeError, "SPIRE Workload API refused"):
                    mint._fetch_svid(Path("spire-agent"), socket, 6)
            self.assertEqual(run.call_count, 1)
            sleep.assert_called_once_with(2)

    def test_the_identity_wait_outlasts_the_http_timeout(self) -> None:
        self.assertGreaterEqual(mint.DEFAULT_IDENTITY_WAIT_SECONDS, 120)
        self.assertLess(mint.DEFAULT_TIMEOUT_SECONDS, mint.DEFAULT_IDENTITY_WAIT_SECONDS)

