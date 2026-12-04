#!/usr/bin/env python3
"""Deterministic unit and local HTTP integration tests for scripts/live_surface_oracle.py."""

from __future__ import annotations

from contextlib import contextmanager
import gzip
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Thread
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "live_surface_oracle.py"
WORKFLOW = ROOT / ".github" / "workflows" / "live-surface-oracle.yml"

SPEC = importlib.util.spec_from_file_location("live_surface_oracle", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
oracle = importlib.util.module_from_spec(SPEC)
sys.modules["live_surface_oracle"] = oracle
SPEC.loader.exec_module(oracle)

DEFAULT_HSTS = "max-age=31536000; includeSubDomains"
CLEAN_HTML = (
    "<!doctype html><html><head><title data-rh='true'>Example &amp; Docs</title></head>"
    "<body><main><h1>Welcome</h1><p>Production content.</p></main></body></html>"
)


def html_route(
    body: str = CLEAN_HTML,
    *,
    status: int = 200,
    headers: list[tuple[str, str]] | None = None,
    cache_control: str | None = "public, max-age=0, s-maxage=300, stale-while-revalidate=60",
    hsts: str | None = DEFAULT_HSTS,
    content_type: str = "text/html; charset=utf-8",
    gzip_body: bool = False,
) -> tuple[int, list[tuple[str, str]], bytes]:
    hdrs: list[tuple[str, str]] = [("Content-Type", content_type)]
    if cache_control is not None:
        hdrs.append(("Cache-Control", cache_control))
    if hsts is not None:
        hdrs.append(("Strict-Transport-Security", hsts))
    if headers:
        hdrs.extend(headers)
    payload = body.encode("utf-8")
    if gzip_body:
        payload = gzip.compress(payload)
        hdrs.append(("Content-Encoding", "gzip"))
    return status, hdrs, payload


def xml_route(
    body: str,
    *,
    status: int = 200,
    headers: list[tuple[str, str]] | None = None,
    hsts: str | None = DEFAULT_HSTS,
) -> tuple[int, list[tuple[str, str]], bytes]:
    hdrs: list[tuple[str, str]] = [("Content-Type", "application/xml; charset=utf-8")]
    if hsts is not None:
        hdrs.append(("Strict-Transport-Security", hsts))
    if headers:
        hdrs.extend(headers)
    return status, hdrs, body.encode("utf-8")


def json_route(
    obj: object,
    *,
    status: int = 200,
    headers: list[tuple[str, str]] | None = None,
    cache_control: str | None = "no-store",
    hsts: str | None = DEFAULT_HSTS,
) -> tuple[int, list[tuple[str, str]], bytes]:
    hdrs: list[tuple[str, str]] = [("Content-Type", "application/json")]
    if cache_control is not None:
        hdrs.append(("Cache-Control", cache_control))
    if hsts is not None:
        hdrs.append(("Strict-Transport-Security", hsts))
    if headers:
        hdrs.extend(headers)
    return status, hdrs, json.dumps(obj).encode("utf-8")


@contextmanager
def serve(handler_fn):
    """Run a local ThreadingHTTPServer backed by handler_fn(path, headers, origin)."""
    requests_seen: list[tuple[str, dict[str, str]]] = []
    origin_holder: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            req_headers = {k.lower(): v for k, v in self.headers.items()}
            requests_seen.append((self.path, req_headers))
            status, hdrs, body = handler_fn(self.path, req_headers, origin_holder[0])
            self.send_response(status)
            for k, v in hdrs:
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        origin = f"http://127.0.0.1:{server.server_port}"
        origin_holder.append(origin)
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        try:
            yield origin, requests_seen
        finally:
            server.shutdown()
            thread.join()


def urlset_xml(urls: list[str]) -> str:
    entries = "".join(f"<url><loc>{u}</loc></url>" for u in urls)
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{entries}</urlset>'
    )


def sitemapindex_xml(sitemaps: list[str]) -> str:
    entries = "".join(f"<sitemap><loc>{u}</loc></sitemap>" for u in sitemaps)
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{entries}</sitemapindex>'
    )


def error_codes(report: dict[str, object]) -> set[str]:
    return {item["code"] for item in report["failures"]}


def warning_codes(report: dict[str, object]) -> set[str]:
    return {item["code"] for item in report["warnings"]}


class UnitHelpersTest(unittest.TestCase):
    def test_deterministic_sample_covers_endpoints_and_bounds(self):
        items = [f"u{i}" for i in range(50)]
        sampled = oracle.deterministic_sample(items, 12)
        self.assertEqual(len(sampled), 12)
        self.assertEqual(sampled[0], "u0")
        self.assertEqual(sampled[-1], "u49")
        self.assertEqual(sampled, oracle.deterministic_sample(items, 12))
        self.assertEqual(oracle.deterministic_sample(items[:5], 12), items[:5])
        self.assertEqual(oracle.deterministic_sample(items, 1), ["u0"])
        self.assertEqual(oracle.deterministic_sample(items, 0), [])

    def test_extract_html_title_ignores_script_and_empty_titles(self):
        self.assertEqual(oracle.extract_html_title(CLEAN_HTML), "Example & Docs")
        self.assertIsNone(oracle.extract_html_title("<script>const x = '<title>Fake</title>';</script><div>hi</div>"))
        self.assertEqual(oracle.extract_html_title("<html><head><title>   </title></head></html>"), "")

    def test_parse_cache_control_and_hsts(self):
        directives, errors = oracle.parse_cache_control([
            'public, max-age=0, s-maxage=300, stale-while-revalidate="86400"'
        ])
        self.assertEqual(errors, [])
        self.assertIn("public", directives)
        self.assertEqual(directives["s-maxage"], "300")
        self.assertEqual(directives["stale-while-revalidate"], "86400")
        self.assertEqual(oracle.parse_hsts_max_age(["max-age=31536000; includeSubDomains"]), 31536000)
        self.assertIsNone(oracle.parse_hsts_max_age(["max-age=0; includeSubDomains"]))
        self.assertIsNone(oracle.parse_hsts_max_age(["includeSubDomains"]))


class LiveSurfaceOracleTest(unittest.TestCase):
    def test_clean_site_with_sitemap_extra_paths_llms_and_gzip_passes(self):
        def app(path, headers, origin):
            if path == "/":
                return html_route(CLEAN_HTML, gzip_body=True)
            if path == "/docs":
                return html_route("<html><head><title>Docs</title></head><body>Sylphx docs</body></html>")
            if path == "/pricing":
                # Dynamic page inside sitemap may legally use private, no-store while base is public.
                return html_route(
                    "<html><head><title>Pricing</title></head><body>Plans</body></html>",
                    cache_control="private, no-store",
                )
            if path == "/api/health":
                return json_route({"status": "ok"})
            if path == "/llms.txt":
                return html_route(
                    "# Product\n\nSummary text.\n",
                    content_type="text/plain; charset=utf-8",
                    cache_control="public, max-age=0, s-maxage=300",
                )
            if path == "/sitemap.xml":
                return xml_route(urlset_xml([f"{origin}/", f"{origin}/docs", f"{origin}/pricing"]))
            return html_route("not found", status=404)

        with serve(app) as (origin, _):
            report = oracle.run_oracle(oracle.OracleConfig(
                url=origin + "/",
                extra_paths=("/api/health",),
                check_llms_txt=True,
                require_public_cache=True,
                sitemap_max=12,
            ))
            self.assertTrue(report["ok"], report["failures"])
            self.assertEqual(report["summary"]["errors"], 0)
            self.assertEqual(report["summary"]["sitemap_discovered"], 3)
            self.assertEqual(report["summary"]["sitemap_sampled"], 2)  # /docs and /pricing (base / deduped)
            kinds = {p["probe_kind"] for p in report["probes"]}
            self.assertEqual(kinds, {"base", "extra", "llms-txt", "sitemap", "sitemap-url"})

    def test_hsts_missing_and_zero_max_age_fail(self):
        def missing_hsts(path, headers, origin):
            return html_route(CLEAN_HTML, hsts=None)

        with serve(missing_hsts) as (origin, _):
            report = oracle.run_oracle(oracle.OracleConfig(url=origin, sitemap_max=0))
            self.assertFalse(report["ok"])
            self.assertIn("hsts_missing", error_codes(report))

            relaxed = oracle.run_oracle(oracle.OracleConfig(url=origin, sitemap_max=0, require_hsts=False))
            self.assertTrue(relaxed["ok"], relaxed["failures"])

        def zero_hsts(path, headers, origin):
            return html_route(CLEAN_HTML, hsts="max-age=0; includeSubDomains")

        with serve(zero_hsts) as (origin, _):
            report = oracle.run_oracle(oracle.OracleConfig(url=origin, sitemap_max=0))
            self.assertFalse(report["ok"])
            self.assertIn("hsts_invalid", error_codes(report))

    def test_one_year_s_maxage_cache_poison_fails_on_html_and_markdown(self):
        def poisoned(path, headers, origin):
            if path == "/":
                return html_route(CLEAN_HTML, cache_control="public, s-maxage=31536000")
            if path == "/guide.md":
                return html_route(
                    "# Guide\n\nBody\n",
                    content_type="text/markdown; charset=utf-8",
                    cache_control="public, s-maxage=31536000",
                )
            if path == "/boundary":
                return html_route(CLEAN_HTML, cache_control="public, s-maxage=86400")
            if path == "/bundle.js":
                return html_route(
                    "console.log('ok');",
                    content_type="application/javascript",
                    cache_control="public, max-age=31536000, s-maxage=31536000, immutable",
                )
            return html_route("not found", status=404)

        with serve(poisoned) as (origin, _):
            report = oracle.run_oracle(oracle.OracleConfig(
                url=origin,
                extra_paths=("/guide.md", "/boundary", "/bundle.js"),
                sitemap_max=0,
            ))
            self.assertFalse(report["ok"])
            poisoned_urls = {f["url"] for f in report["failures"] if f["code"] == "cache_control_s_maxage_excessive"}
            self.assertEqual(poisoned_urls, {f"{origin}/", f"{origin}/guide.md"})

    def test_set_cookie_on_public_or_s_maxage_cache_fails(self):
        def app(path, headers, origin):
            if path == "/":
                return html_route(
                    CLEAN_HTML,
                    cache_control="public, max-age=0, s-maxage=300",
                    headers=[("Set-Cookie", "sid=abc; Path=/; HttpOnly; Secure")],
                )
            if path == "/safe-login":
                return html_route(
                    CLEAN_HTML,
                    cache_control="private, no-store",
                    headers=[("Set-Cookie", "sid=abc; Path=/; HttpOnly; Secure")],
                )
            return html_route("not found", status=404)

        with serve(app) as (origin, _):
            report = oracle.run_oracle(oracle.OracleConfig(
                url=origin,
                extra_paths=("/safe-login",),
                sitemap_max=0,
            ))
            self.assertFalse(report["ok"])
            bad = [f for f in report["failures"] if f["code"] == "set_cookie_on_public_cache"]
            self.assertEqual(len(bad), 1)
            self.assertEqual(bad[0]["url"], f"{origin}/")

    def test_require_public_cache_fails_when_base_is_private(self):
        def app(path, headers, origin):
            return html_route(CLEAN_HTML, cache_control="private, no-store")

        with serve(app) as (origin, _):
            report = oracle.run_oracle(oracle.OracleConfig(
                url=origin,
                sitemap_max=0,
                require_public_cache=True,
            ))
            self.assertFalse(report["ok"])
            self.assertIn("public_cache_required", error_codes(report))

    def test_auth_negative_cookie_probe_pass_and_leak_cases(self):
        def safe_auth_app(path, headers, origin):
            if "cookie" in headers:
                return html_route(CLEAN_HTML, cache_control="private, no-store")
            return html_route(CLEAN_HTML, cache_control="public, max-age=0, s-maxage=300")

        with serve(safe_auth_app) as (origin, seen):
            report = oracle.run_oracle(oracle.OracleConfig(
                url=origin,
                sitemap_max=0,
                require_public_cache=True,
                auth_negative=True,
            ))
            self.assertTrue(report["ok"], report["failures"])
            cookies = [h.get("cookie") for _, h in seen if "cookie" in h]
            self.assertEqual(cookies, ["session=oracle_probe"])

        def leaky_auth_app(path, headers, origin):
            return html_route(CLEAN_HTML, cache_control="public, max-age=0, s-maxage=300")

        with serve(leaky_auth_app) as (origin, _):
            report = oracle.run_oracle(oracle.OracleConfig(
                url=origin,
                sitemap_max=0,
                auth_negative=True,
            ))
            self.assertFalse(report["ok"])
            self.assertIn("auth_negative_public_cache_leak", error_codes(report))

        def missing_cc_auth_app(path, headers, origin):
            cc = None if "cookie" in headers else "public, s-maxage=300"
            return html_route(CLEAN_HTML, cache_control=cc)

        with serve(missing_cc_auth_app) as (origin, _):
            report = oracle.run_oracle(oracle.OracleConfig(
                url=origin,
                sitemap_max=0,
                auth_negative=True,
            ))
            self.assertFalse(report["ok"])
            self.assertIn("auth_negative_cache_control_missing", error_codes(report))

    def test_envoy_headers_warn_by_default_and_fail_in_strict_mode(self):
        def app(path, headers, origin):
            return html_route(
                CLEAN_HTML,
                headers=[
                    ("x-envoy-upstream-service-time", "12"),
                    ("Server", "envoy"),
                ],
            )

        with serve(app) as (origin, _):
            default_report = oracle.run_oracle(oracle.OracleConfig(url=origin, sitemap_max=0))
            self.assertTrue(default_report["ok"], default_report["failures"])
            self.assertIn("zk_envoy_header", warning_codes(default_report))
            self.assertEqual(default_report["summary"]["warnings"], 2)

            strict_report = oracle.run_oracle(oracle.OracleConfig(
                url=origin,
                sitemap_max=0,
                strict_envoy_headers=True,
            ))
            self.assertFalse(strict_report["ok"])
            self.assertIn("zk_envoy_header", error_codes(strict_report))
            self.assertEqual(strict_report["summary"]["warnings"], 0)

    def test_zero_knowledge_header_body_and_json_leaks_fail(self):
        def app(path, headers, origin):
            if path == "/":
                return html_route(
                    "<html><head><title>Leak</title></head><body>"
                    "pureStatusSelfTransition thread 'worker' panicked at src/main.rs:9"
                    "</body></html>",
                    headers=[("Sylphx-Upstream-Provider", "openrouter")],
                )
            if path == "/api/version":
                return json_route({
                    "status": "ok",
                    "imageDigest": "sha256:abcdef",
                    "meta": {"pod_name": "api-0"},
                })
            return html_route("not found", status=404)

        with serve(app) as (origin, _):
            report = oracle.run_oracle(oracle.OracleConfig(
                url=origin,
                extra_paths=("/api/version",),
                sitemap_max=0,
            ))
            self.assertFalse(report["ok"])
            codes = error_codes(report)
            self.assertIn("zk_header", codes)
            self.assertIn("zk_body", codes)
            self.assertIn("zk_json_key", codes)
            json_messages = [f["message"] for f in report["failures"] if f["code"] == "zk_json_key"]
            self.assertTrue(any("$.imageDigest" in m for m in json_messages), json_messages)
            self.assertTrue(any("$.meta.pod_name" in m for m in json_messages), json_messages)

    def test_cross_entity_and_ai_slop_and_custom_forbid_patterns(self):
        def app(path, headers, origin):
            if path == "/":
                return html_route(
                    "<html><head><title>Landing</title></head><body>"
                    "Powered by mark.sylphx.com, trading as Sylphx Money, cname.sylphx.com. "
                    "Quote by Sarah Chen at Acme Corp. InternalTokenXYZ."
                    "</body></html>",
                    headers=[("Link", "<https://mark.sylphx.com/logo.svg>; rel=preload")],
                )
            if path == "/independent":
                return html_route(
                    "<html><head><title>Standalone</title></head><body>Copyright Sylphx Limited</body></html>"
                )
            return html_route("not found", status=404)

        with serve(app) as (origin, _):
            report = oracle.run_oracle(oracle.OracleConfig(
                url=origin,
                sitemap_max=0,
                entity_kind="sylphx",
                forbid_patterns=(r"InternalTokenXYZ",),
            ))
            self.assertFalse(report["ok"])
            codes = error_codes(report)
            self.assertIn("cross_entity_header", codes)
            self.assertIn("cross_entity_body", codes)
            self.assertIn("ai_slop_body", codes)
            self.assertIn("forbidden_pattern", codes)
            body_msgs = " | ".join(f["message"] for f in report["failures"])
            for expected in ("retired-mark-host", "retired-trading-name", "internal-cname-host",
                             "placeholder-person-sarah-chen", "placeholder-company-acme-corp"):
                self.assertIn(expected, body_msgs)

            indep_report = oracle.run_oracle(oracle.OracleConfig(
                url=origin + "/independent",
                sitemap_max=0,
                entity_kind="independent",
            ))
            self.assertFalse(indep_report["ok"])
            self.assertIn("cross_entity_body", error_codes(indep_report))

    def test_ssr_sanity_rejects_empty_and_missing_title_html(self):
        def app(path, headers, origin):
            if path == "/":
                return html_route("")
            if path == "/no-title":
                return html_route("<html><body><div>Missing title</div></body></html>")
            return html_route("not found", status=404)

        with serve(app) as (origin, _):
            report = oracle.run_oracle(oracle.OracleConfig(
                url=origin,
                extra_paths=("/no-title",),
                sitemap_max=0,
            ))
            self.assertFalse(report["ok"])
            self.assertEqual(error_codes(report), {"ssr_empty_html", "ssr_missing_title"})

    def test_sitemapindex_crawl_dead_404_and_cross_origin_entry(self):
        def app(path, headers, origin):
            if path == "/":
                return html_route(CLEAN_HTML)
            if path == "/sitemap.xml":
                return xml_route(sitemapindex_xml([
                    f"{origin}/sitemaps/pages-1.xml",
                    f"{origin}/sitemaps/pages-2.xml",
                ]))
            if path == "/sitemaps/pages-1.xml":
                return xml_route(urlset_xml([f"{origin}/p1", f"{origin}/p2", f"{origin}/dead-link"]))
            if path == "/sitemaps/pages-2.xml":
                return xml_route(urlset_xml([f"{origin}/p3", "https://foreign.invalid/leak"]))
            if path in ("/p1", "/p2", "/p3"):
                return html_route(f"<html><head><title>Page {path}</title></head><body>ok</body></html>")
            return html_route("<html><head><title>Missing</title></head><body>404</body></html>", status=404)

        with serve(app) as (origin, _):
            report = oracle.run_oracle(oracle.OracleConfig(url=origin, sitemap_max=12))
            self.assertFalse(report["ok"])
            codes = error_codes(report)
            self.assertIn("unexpected_status", codes)
            self.assertIn("sitemap_cross_origin", codes)
            dead_failures = [
                f for f in report["failures"]
                if f["code"] == "unexpected_status" and f["url"].endswith("/dead-link")
            ]
            self.assertEqual(len(dead_failures), 1)
            self.assertEqual(dead_failures[0]["probe_kind"], "sitemap-url")

    def test_sitemapindex_deterministic_sampling_bounds_large_sitemap(self):
        def app(path, headers, origin):
            if path == "/":
                return html_route(CLEAN_HTML)
            if path == "/sitemap.xml":
                return xml_route(sitemapindex_xml([f"{origin}/sm-a.xml", f"{origin}/sm-b.xml"]))
            if path == "/sm-a.xml":
                return xml_route(urlset_xml([f"{origin}/page/{i}" for i in range(1, 21)]))
            if path == "/sm-b.xml":
                return xml_route(urlset_xml([f"{origin}/page/{i}" for i in range(21, 41)]))
            if path.startswith("/page/"):
                return html_route(f"<html><head><title>{path}</title></head><body>ok</body></html>")
            return html_route("not found", status=404)

        with serve(app) as (origin, _):
            report = oracle.run_oracle(oracle.OracleConfig(url=origin, sitemap_max=6))
            self.assertTrue(report["ok"], report["failures"])
            self.assertEqual(report["summary"]["sitemap_discovered"], 40)
            self.assertEqual(report["summary"]["sitemap_sampled"], 6)
            sampled = [p["url"] for p in report["probes"] if p["probe_kind"] == "sitemap-url"]
            self.assertEqual(len(sampled), 6)

    def test_sitemap_optional_skips_404_while_default_fails(self):
        def app(path, headers, origin):
            if path == "/":
                return html_route(CLEAN_HTML)
            return html_route("not found", status=404)

        with serve(app) as (origin, _):
            strict = oracle.run_oracle(oracle.OracleConfig(url=origin, sitemap_max=12))
            self.assertFalse(strict["ok"])
            self.assertIn("unexpected_status", error_codes(strict))

            optional = oracle.run_oracle(oracle.OracleConfig(
                url=origin,
                sitemap_max=12,
                sitemap_optional=True,
            ))
            self.assertTrue(optional["ok"], optional["failures"])
            self.assertTrue(optional["summary"]["sitemap_skipped"])

    def test_cli_outputs_json_summary_and_nonzero_exit_code(self):
        def app(path, headers, origin):
            if path == "/":
                return html_route("<html><head><title>Bad</title></head><body>Sarah Chen</body></html>")
            return html_route("not found", status=404)

        with serve(app) as (origin, _), tempfile.TemporaryDirectory() as tmp:
            json_out = Path(tmp) / "report.json"
            summary_out = Path(tmp) / "summary.md"
            proc = subprocess.run(
                [
                    sys.executable, "-I", str(SCRIPT),
                    "--url", origin,
                    "--sitemap-max", "0",
                    "--json-out", str(json_out),
                    "--summary-out", str(summary_out),
                ],
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(proc.returncode, 1)
            parsed_stdout = json.loads(proc.stdout)
            self.assertFalse(parsed_stdout["ok"])
            self.assertEqual(json.loads(json_out.read_text()), parsed_stdout)
            self.assertIn("### Failures", proc.stderr)
            self.assertIn("ai_slop_body", summary_out.read_text())

    def test_reusable_workflow_step_executes_cleanly_end_to_end(self):
        workflow_text = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn(
            "runs-on: ${{ github.event.repository.visibility == 'public' && 'ubuntu-latest' || 'sylphx-linux-control' }}",
            workflow_text,
        )
        self.assertIn("timeout-minutes: 5", workflow_text)
        self.assertIn("persist-credentials: false", workflow_text)

        # Extract the run block from the workflow step (works with or without PyYAML).
        marker = "        run: |\n"
        self.assertIn(marker, workflow_text)
        run_lines = []
        for line in workflow_text.split(marker, 1)[1].splitlines():
            if line.startswith("          "):
                run_lines.append(line[10:])
            elif not line.strip():
                run_lines.append("")
            else:
                break
        script_body = "\n".join(run_lines)
        self.assertIn("live-surface-oracle/scripts/live_surface_oracle.py", script_body)

        def app(path, headers, origin):
            if path == "/" and "cookie" in headers:
                return html_route(CLEAN_HTML, cache_control="private, no-store")
            if path == "/":
                return html_route(CLEAN_HTML, cache_control="public, max-age=0, s-maxage=300")
            if path == "/sitemap.xml":
                return xml_route(urlset_xml([f"{origin}/"]))
            if path == "/llms.txt":
                return html_route("# Product\n", content_type="text/plain; charset=utf-8")
            return html_route("not found", status=404)

        with serve(app) as (origin, _), tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            target_scripts = work / "live-surface-oracle" / "scripts"
            target_scripts.mkdir(parents=True)
            (target_scripts / "live_surface_oracle.py").write_text(SCRIPT.read_text(encoding="utf-8"), encoding="utf-8")
            summary = work / "step_summary.md"

            env = {
                **os.environ,
                "TARGET_URL": origin,
                "EXTRA_PATHS": "",
                "ENTITY_KIND": "sylphx",
                "SITEMAP_MAX": "12",
                "SITEMAP_PATH": "/sitemap.xml",
                "SITEMAP_OPTIONAL": "false",
                "CHECK_LLMS_TXT": "true",
                "EXPECTED_STATUS": "200",
                "MAX_S_MAXAGE": "86400",
                "REQUIRE_PUBLIC_CACHE": "true",
                "AUTH_NEGATIVE": "true",
                "AUTH_COOKIE": "session=oracle_probe",
                "STRICT_ENVOY_HEADERS": "false",
                "FORBID_PATTERNS": "",
                "TIMEOUT_SECONDS": "10",
                "CONCURRENCY": "4",
                "GITHUB_STEP_SUMMARY": str(summary),
            }
            proc = subprocess.run(
                ["bash", "--noprofile", "--norc", "-euo", "pipefail", "-c", script_body],
                cwd=work,
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            report = json.loads(proc.stdout)
            self.assertTrue(report["ok"])
            self.assertIn("Live Surface Oracle — PASS", summary.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
