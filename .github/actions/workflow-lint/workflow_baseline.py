"""Read the event baseline for workflow pin grandfathering."""
import base64
import os
import subprocess


def git_output(root, *args, env=None):
    try:
        result = subprocess.run(["git", "-C", str(root), *args], env=env,
                                capture_output=True, timeout=60, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return result.stdout if result.returncode == 0 else None


def available_base(root, base):
    if not base:
        return ""
    if git_output(root, "cat-file", "-e", f"{base}^{{commit}}") is None:
        # A shallow caller may not have fetched the exact event base. Use the
        # token only for the configured GitHub server, never for a PR URL.
        server = os.environ.get("GITHUB_SERVER_URL", "https://github.com").rstrip("/")
        token = os.environ.get("GITHUB_TOKEN", "")
        args = []
        env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
        if token:
            # Reset any persisted checkout header before adding the job token.
            args.extend(("-c", f"http.{server}/.extraheader=",
                         f"--config-env=http.{server}/.extraheader=WORKFLOW_LINT_AUTH"))
            credential = base64.b64encode(f"x-access-token:{token}".encode()).decode("ascii")
            env["WORKFLOW_LINT_AUTH"] = "AUTHORIZATION: basic " + credential
        git_output(root, *args, "fetch", "--quiet", "--no-tags", "--no-write-fetch-head",
                   "--depth=1", "origin", base, env=env)
    return base if git_output(root, "cat-file", "-e", f"{base}^{{commit}}") is not None else ""
