# Git over a sealed proxy

Use only in a trusted, isolated single-user sandbox. Supply the short-lived
proxy prefix on stdin, not in Git arguments, config, environment or remotes.
In a Bash invocation with the prefix supplied as $1 by the caller, disable
tracing and use the absolute path to this script:

    set +x
    relay=/path/to/.github/scripts/git_relay.py
    rg_git() { printf '%s' "$1" | python3 "$relay" "$2" "${@:3}"; }
    rg_git "$1" SylphxAI/craton clone --depth=1 URL craton
    cd craton
    rg_git "$1" SylphxAI/craton fetch URL main:refs/remotes/origin/main
    git rebase origin/main
    # Run repository checks here. Push only authorized commits.
    rg_git "$1" SylphxAI/craton push URL HEAD:refs/heads/main
    rg_git "$1" SylphxAI/craton ls-remote URL refs/heads/main

URL is a literal placeholder. Git sees only a canonical GitHub URL and a
per-process loopback rewrite. Use the wrapper again for every network operation.
No partial clones: lazy fetches would run outside the wrapper. The embedded
HTTP server dies with the wrapper, accepts one repository, enables receive-pack
only for push, and rejects redirects, arbitrary paths and upstream error bodies.
Local processes can use the listener while it exists. Only use trusted Git
configs and hooks. Smart HTTP request bodies are limited to 128 MiB; responses
stream. If a previous tool stored a capability, rotate it and scrub the old
checkout separately. Check with grep -rIl 'vlh_' .git (filenames only).
