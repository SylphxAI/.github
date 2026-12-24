import os
import re
import subprocess

STORAGE_REPOS = {"sylphxai/infra", *("sylphxai/sylphx-" + name for name in
                                      ("cell", "os", "fabric", "data", "vcs"))}
STORAGE_KEY = re.compile(
    # Named consumer bindings in the platform's tenant overlay, plus the
    # engine credential file contracts. Deletions remain unrestricted.
    r"\b(?:SYLPHX_API_KEY|ACCESS_DELEGATE_KEY|MONEY_SECRET_KEY|SYLPHX_MONEY_API_KEY|"
    r"GODSMITH_AI_KEY|LOOTLING_AI_KEY|SPIRON_PROFILES_KEY|"
    r"(?:CELLD|FABRICD?|VCS(?:_LFS)?)_S3_CREDENTIALS_FILE)\b|"
    r"(?:s3|aws|object(?:s|storage)?|storage|r2|b2)[_.-]*"
    r"(?:access[_.-]*key|secret[_.-]*(?:access[_.-]*)?key|shared[_.-]*credentials[_.-]*file)", re.I)


def storage_errors(base_tree, head_tree, repository):
    """Reject new storage key bindings, including in extensionless deployment files."""
    if repository.lower() not in STORAGE_REPOS:
        return []
    repo, base, head = head_tree.repo, base_tree.rev, head_tree.rev
    # Ignore neither renames nor binary-classified configuration. Restrict output
    # to the file header: a matching line may contain credential material.
    cmd = ["git", "-C", repo, "diff", "--no-ext-diff", "--no-textconv", "--no-renames",
           "--text", "--color=never", "--unified=0", "--dst-prefix=b/", base, head, "--"]
    errors = []
    in_hunk = False
    path = None
    with subprocess.Popen(cmd, stdout=subprocess.PIPE, env={**os.environ, "GIT_NO_LAZY_FETCH": "1"}) as diff:
        for line in diff.stdout:
            if line.startswith(b"diff --git "):
                in_hunk = False
                path = None
            elif not in_hunk and line.startswith(b"+++ "):
                path = line[4:].rstrip().decode(errors="replace")
            elif line.startswith(b"@@ "):
                in_hunk = True
            elif in_hunk and path and line.startswith(b"+") and STORAGE_KEY.search(line.decode(errors="replace")):
                errors.append(f"new static-storage-key in {path!r}: use workload identity")
                path = None
        if diff.wait():
            raise SystemExit("storage key comparison failed")
    return errors
