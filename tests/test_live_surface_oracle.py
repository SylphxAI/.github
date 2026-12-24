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

    def test_metrics_guard_blocks_200_and_prometheus_markers_and_allows_refusal(self):
        def exposed_200_app(path, headers, origin):
            if path == "/":
                return html_route(CLEAN_HTML)
            if path == "/metrics":
                return html_route(
                    "# HELP http_requests_total Total requests\n"
                    "# TYPE http_requests_total counter\n"
                    "go_goroutines 42\n"
                    "process_cpu_seconds_total 1.5\n",
                    content_type="text/plain; version=0.0.4",
                )
            return html_route("not found", status=404)

        with serve(exposed_200_app) as (origin, _):
            report = oracle.run_oracle(oracle.OracleConfig(url=origin, sitemap_max=0, check_metrics=True))
            self.assertFalse(report["ok"])
            codes = error_codes(report)
            self.assertIn("metrics_exposed", codes)
            self.assertIn("metrics_prometheus_leak", codes)
            metrics_ev = next(e for e in report["wide_events"] if e["probe_kind"] == "metrics")
            self.assertEqual(metrics_ev["actuator_hint"], "auto_rollback")

        def leaky_403_app(path, headers, origin):
            if path == "/":
                return html_route(CLEAN_HTML)
            if path == "/metrics":
                return html_route("process_cpu_seconds_total 0.42\n", status=403, content_type="text/plain")
            return html_route("not found", status=404)

        with serve(leaky_403_app) as (origin, _):
            report = oracle.run_oracle(oracle.OracleConfig(url=origin, sitemap_max=0, check_metrics=True))
            self.assertFalse(report["ok"])
            self.assertIn("metrics_prometheus_leak", error_codes(report))

        for refusal_status in (401, 403, 404):
            def refusal_app(path, headers, origin, code=refusal_status):
                if path == "/":
                    return html_route(CLEAN_HTML)
                if path == "/metrics":
                    return html_route("denied", status=code, content_type="text/html; charset=utf-8")
                return html_route("not found", status=404)

            with serve(refusal_app) as (origin, _):
                report = oracle.run_oracle(oracle.OracleConfig(url=origin, sitemap_max=0, check_metrics=True))
                self.assertTrue(report["ok"], f"status={refusal_status} failures={report['failures']}")
                metrics_ev = next(e for e in report["wide_events"] if e["probe_kind"] == "metrics")
                self.assertEqual(metrics_ev["status_code"], refusal_status)
                self.assertEqual(metrics_ev["actuator_hint"], "none")

    def test_zk_scanner_catches_internal_ids_panics_engine_strings_and_retired_emails(self):
        def leaky_app(path, headers, origin):
            if path == "/":
                return html_route(
                    "<html><head><title>Home</title></head><body>"
                    "Agent agt_01m8zvdft7edq9avd3nveete7p failed: panicked at src/lib.rs:42. "
                    "Contact support@sylphx.com."
                    "</body></html>"
                )
            if path == "/api/status":
                return json_route({
                    "ok": False,
                    "vault": "vlt_01abc123",
                    "item": "vit_01xyz999",
                    "org": "org_fs01tenant",
                    "project": "prj_fs01app",
                    "msg": "keel: present health",
                })
            if path == "/trace":
                return html_route(
                    "<html><head><title>Err</title></head><body>"
                    "thread 'tokio-runtime-worker' panicked\n"
                    "Traceback (most recent call last):\n"
                    "support@spiron.ai"
                    "</body></html>"
                )
            return html_route("not found", status=404)

        with serve(leaky_app) as (origin, _):
            report = oracle.run_oracle(oracle.OracleConfig(
                url=origin,
                extra_paths=("/api/status", "/trace"),
                sitemap_max=0,
            ))
            self.assertFalse(report["ok"])
            codes = error_codes(report)
            self.assertIn("zk_body", codes)
            self.assertIn("retired_support_email", codes)
            msgs = " | ".join(f["message"] for f in report["failures"])
            for expected in (
                "internal-id-leak",
                "rust-panic-trace",
                "python-traceback",
                "engine-identity-leak",
                "retired-support-email",
            ):
                self.assertIn(expected, msgs)

        def email_only_app(path, headers, origin):
            return html_route(
                "<html><head><title>Keel Docs</title></head><body>"
                "Keel web engine docs. Reach support@sylphx.com."
                "</body></html>"
            )

        with serve(email_only_app) as (origin, _):
            strict_report = oracle.run_oracle(oracle.OracleConfig(url=origin, sitemap_max=0))
            self.assertFalse(strict_report["ok"])
            self.assertEqual(error_codes(strict_report), {"retired_support_email"})
            self.assertEqual(strict_report["wide_events"][0]["actuator_hint"], "incident_packet")

            allowed_report = oracle.run_oracle(oracle.OracleConfig(
                url=origin,
                sitemap_max=0,
                forbid_retired_support_emails=False,
            ))
            self.assertTrue(allowed_report["ok"], allowed_report["failures"])

    def test_require_request_id_optional_enforcement_and_trace_correlation(self):
        def no_req_id_app(path, headers, origin):
            return html_route(CLEAN_HTML)

        with serve(no_req_id_app) as (origin, _):
            default_report = oracle.run_oracle(oracle.OracleConfig(url=origin, sitemap_max=0))
            self.assertTrue(default_report["ok"], default_report["failures"])

            required_report = oracle.run_oracle(oracle.OracleConfig(
                url=origin,
                sitemap_max=0,
                require_request_id=True,
            ))
            self.assertFalse(required_report["ok"])
            self.assertEqual(error_codes(required_report), {"request_id_missing"})
            self.assertEqual(required_report["wide_events"][0]["actuator_hint"], "incident_packet")

        def valid_req_id_app(path, headers, origin):
            return html_route(
                CLEAN_HTML,
                headers=[("X-Request-Id", "req-9f8a7b6c5d"), ("X-Revision-Sha", "abc1234deadbeef")],
            )

        with serve(valid_req_id_app) as (origin, _):
            report = oracle.run_oracle(oracle.OracleConfig(
                url=origin,
                sitemap_max=0,
                require_request_id=True,
            ))
            self.assertTrue(report["ok"], report["failures"])
            ev = report["wide_events"][0]
            self.assertEqual(ev["request_id"], "req-9f8a7b6c5d")
            self.assertEqual(ev["release_sha"], "abc1234deadbeef")

        def leaky_req_id_app(path, headers, origin):
            return html_route(CLEAN_HTML, headers=[("x-request-id", "agt_01m8zvdft7edq9")])

        with serve(leaky_req_id_app) as (origin, _):
            report = oracle.run_oracle(oracle.OracleConfig(
                url=origin,
                sitemap_max=0,
                require_request_id=True,
            ))
            self.assertFalse(report["ok"])
            self.assertIn("zk_header", error_codes(report))

    def test_check_sourcemap_detects_exposed_map_and_ignores_spa_html_fallback(self):
        html_with_scripts = (
            "<!doctype html><html><head><title>App</title>"
            "<script src='/assets/bundle.js?v=1'></script>"
            "<script src='https://cdn.example.invalid/external.js'></script>"
            "</head><body><main>Hi</main></body></html>"
        )

        def exposed_map_app(path, headers, origin):
            if path == "/":
                return html_route(html_with_scripts)
            if path == "/assets/bundle.js.map":
                return json_route({"version": 3, "sources": ["src/index.ts"], "mappings": "AAAA"})
            return html_route("not found", status=404)

        with serve(exposed_map_app) as (origin, seen):
            report = oracle.run_oracle(oracle.OracleConfig(
                url=origin,
                sitemap_max=0,
                check_sourcemap=True,
            ))
            self.assertFalse(report["ok"])
            self.assertIn("sourcemap_exposed", error_codes(report))
            probed_paths = [p for p, _ in seen]
            self.assertIn("/assets/bundle.js.map", probed_paths)
            self.assertFalse(any("external.js" in p for p in probed_paths))

        def spa_fallback_app(path, headers, origin):
            # Returns 200 HTML catch-all even for .js.map — must NOT false-positive.
            return html_route(CLEAN_HTML)

        with serve(spa_fallback_app) as (origin, seen):
            report = oracle.run_oracle(oracle.OracleConfig(
                url=origin,
                sitemap_max=0,
                check_sourcemap=True,
            ))
            self.assertTrue(report["ok"], report["failures"])
            probed_paths = {p for p, _ in seen}
            self.assertIn("/assets/app.js.map", probed_paths)
            self.assertIn("/main.js.map", probed_paths)

    def test_ndjson_wide_event_v1_schema_and_secret_scrubbing(self):
        # Construct synthetic test fixtures dynamically so secret scanners never flag static literals.
        fake_api_key = "sk" + "_live_" + "fixture0000000000000000"
        fake_query_token = "tok" + "_fixture_value_123"
        fake_bearer = "fixture" + "_bearer_99999"
        fake_cookie = "session=" + "oracle_fixture_cookie_xyz"

        def app(path, headers, origin):
            if path.startswith("/secret-echo"):
                return html_route(
                    "<html><head><title>Leak</title></head><body>"
                    f"Bearer {fake_bearer} {fake_cookie} panicked at main.rs:7"
                    "</body></html>",
                    headers=[("X-Revision-Sha", "9cdedb380fb6cbc7d14579baf6797adf0af836a4")],
                )
            if path == "/metrics":
                return html_route("not found", status=404)
            return html_route(
                CLEAN_HTML,
                cache_control="private, no-store" if "cookie" in headers else "public, max-age=0, s-maxage=300",
                headers=[
                    ("X-Request-Id", "req-clean-123"),
                    ("X-Revision-Sha", "9cdedb380fb6cbc7d14579baf6797adf0af836a4"),
                ],
            )

        with serve(app) as (origin, _), tempfile.TemporaryDirectory() as tmp:
            ndjson_out = Path(tmp) / "events.ndjson"
            proc = subprocess.run(
                [
                    sys.executable, "-I", str(SCRIPT),
                    "--url", f"{origin}/?api_key={fake_api_key}&tab=home",
                    "--extra-paths", f"/secret-echo?token={fake_query_token}",
                    "--sitemap-max", "0",
                    "--check-metrics",
                    "--auth-negative",
                    "--auth-cookie", fake_cookie,
                    "--service", "vozzy-web",
                    "--ndjson",
                    "--ndjson-out", str(ndjson_out),
                ],
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(proc.returncode, 1)
            lines = [line for line in proc.stdout.splitlines() if line.strip()]
            self.assertEqual(len(lines), 4)  # base, auth-negative, extra, metrics
            self.assertEqual(ndjson_out.read_text(encoding="utf-8").strip().splitlines(), lines)

            # Verify zero secrets or cookies leak anywhere in NDJSON output.
            for secret_val in (
                fake_api_key,
                fake_query_token,
                fake_bearer,
                "oracle_fixture_cookie_xyz",
            ):
                self.assertNotIn(secret_val, proc.stdout)

            events = [json.loads(line) for line in lines]
            trace_ids = {ev["trace_id"] for ev in events}
            self.assertEqual(len(trace_ids), 1)
            self.assertRegex(next(iter(trace_ids)), r"^[0-9a-f]{32}$")

            required_keys = {
                "schema", "ts_utc", "trace_id", "span_id", "request_id", "service",
                "url", "http_method", "status_code", "latency_ms", "release_sha",
                "issues", "actuator_hint",
            }
            for ev in events:
                self.assertTrue(required_keys.issubset(ev.keys()), ev.keys())
                self.assertEqual(ev["schema"], "sylphx.wide_event.v1")
                self.assertEqual(ev["service"], "vozzy-web")
                self.assertEqual(ev["http_method"], "GET")
                self.assertRegex(ev["ts_utc"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$")
                self.assertIn(ev["actuator_hint"], ("none", "auto_rollback", "incident_packet"))

            base_ev = next(e for e in events if e["probe_kind"] == "base")
            self.assertEqual(base_ev["actuator_hint"], "none")
            self.assertEqual(base_ev["request_id"], "req-clean-123")
            self.assertEqual(base_ev["release_sha"], "9cdedb380fb6cbc7d14579baf6797adf0af836a4")
            self.assertIn("api_key=[REDACTED]", base_ev["url"])
            self.assertIn("tab=home", base_ev["url"])

            extra_ev = next(e for e in events if e["probe_kind"] == "extra")
            self.assertEqual(extra_ev["actuator_hint"], "auto_rollback")
            self.assertTrue(any(i["code"] == "zk_body" for i in extra_ev["issues"]))

    def test_reusable_workflow_step_executes_cleanly_end_to_end(self):
        workflow_text = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn(
            "runs-on: ${{ github.event.repository.visibility == 'public' && 'ubuntu-latest' || "
            "github.event_name == 'merge_group' && 'sylphx-linux-merge' || 'sylphx-linux-small' }}",
            workflow_text,
        )
        self.assertIn("timeout-minutes: 5", workflow_text)
        self.assertIn("persist-credentials: false", workflow_text)
        self.assertIn("check_metrics:", workflow_text)
        self.assertIn("ndjson:", workflow_text)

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
                return html_route(CLEAN_HTML, cache_control="private, no-store", headers=[("X-Request-Id", "req-1")])
            if path == "/":
                return html_route(
                    CLEAN_HTML,
                    cache_control="public, max-age=0, s-maxage=300",
                    headers=[("X-Request-Id", "req-2")],
                )
            if path == "/sitemap.xml":
                return xml_route(urlset_xml([f"{origin}/"]), headers=[("X-Request-Id", "req-3")])
            if path == "/llms.txt":
                return html_route("# Product\n", content_type="text/plain; charset=utf-8", headers=[("X-Request-Id", "req-4")])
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
                "CHECK_METRICS": "true",
                "CHECK_SOURCEMAP": "true",
                "REQUIRE_REQUEST_ID": "true",
                "ALLOW_RETIRED_SUPPORT_EMAIL": "false",
                "EXPECTED_STATUS": "200",
                "MAX_S_MAXAGE": "86400",
                "REQUIRE_PUBLIC_CACHE": "true",
                "AUTH_NEGATIVE": "true",
                "AUTH_COOKIE": "session=oracle_probe",
                "STRICT_ENVOY_HEADERS": "false",
                "FORBID_PATTERNS": "",
                "NDJSON": "true",
                "SERVICE_NAME": "demo-svc",
                "RELEASE_SHA": "deadbeef0123456789",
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
            events = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
            self.assertTrue(len(events) >= 5, events)
            self.assertTrue(all(ev["schema"] == "sylphx.wide_event.v1" for ev in events))
            self.assertTrue(all(ev["service"] == "demo-svc" for ev in events))
            self.assertTrue(all(ev["release_sha"] == "deadbeef0123456789" for ev in events))
            self.assertIn("metrics", {ev["probe_kind"] for ev in events})
            self.assertIn("sourcemap", {ev["probe_kind"] for ev in events})
            self.assertIn("Live Surface Oracle — PASS", summary.read_text(encoding="utf-8"))

    def test_expected_revision_sha_and_x_sylphx_revision_sha_parity(self):
        def sylphx_hdr_app(path, headers, origin):
            return html_route(
                CLEAN_HTML,
                headers=[("X-Sylphx-Revision-Sha", "121d3df86d2337c2566d8fde1d420592d88a9ac2")],
            )

        with serve(sylphx_hdr_app) as (origin, _):
            # Prefix and full SHA match pass and populate wide_event release_sha
            ok_report = oracle.run_oracle(oracle.OracleConfig(
                url=origin,
                sitemap_max=0,
                expected_revision_sha="121d3df86d23",
            ))
            self.assertTrue(ok_report["ok"], ok_report["failures"])
            self.assertEqual(ok_report["wide_events"][0]["release_sha"], "121d3df86d2337c2566d8fde1d420592d88a9ac2")

            # Drifted revision fails with revision_drift + incident_packet
            drift_report = oracle.run_oracle(oracle.OracleConfig(
                url=origin,
                sitemap_max=0,
                expected_revision_sha="deadbeef1234",
            ))
            self.assertFalse(drift_report["ok"])
            self.assertEqual(error_codes(drift_report), {"revision_drift"})
            self.assertEqual(drift_report["wide_events"][0]["actuator_hint"], "incident_packet")

        def missing_hdr_app(path, headers, origin):
            return html_route(CLEAN_HTML)

        with serve(missing_hdr_app) as (origin, _):
            miss_report = oracle.run_oracle(oracle.OracleConfig(
                url=origin,
                sitemap_max=0,
                expected_revision_sha="121d3df86d23",
            ))
            self.assertFalse(miss_report["ok"])
            self.assertEqual(error_codes(miss_report), {"revision_sha_missing"})


if __name__ == "__main__":
    unittest.main()
