# Red main handler helpers.
WORK_DIR="${RUNNER_TEMP}/red-main"
STATE_DIR="$WORK_DIR/state"
export WORK_DIR STATE_DIR GIT_TERMINAL_PROMPT=0
mkdir -p "$STATE_DIR"
# No-action is terminal for subsequent steps, not just the resolver.
# In particular, a non-proof optional/diagnostic failure cannot reach
# revert after the resolver exits successfully.
if [ -f "$STATE_DIR/quiet" ]; then exit 0; fi

# say <line>: append a line to the summary the final step posts.
say() { printf '%s\n' "$*" >>"$WORK_DIR/summary.md"; }

state_set() { printf '%s' "$2" >"$STATE_DIR/$1"; }
state_get() { cat "$STATE_DIR/$1" 2>/dev/null || true; }

# Who the writes belong to, for the messages that name a missing grant.
if [ "$(state_get token-mode)" = yes ]; then
  GRANT_HOLDER="the workflow token on $REPO"
else
  GRANT_HOLDER="the App installation on $REPO"
fi

# grant_of <surface>: granted | read-only | missing | unknown
grant_of() {
  awk -F'\t' -v k="$1" '$1==k {print $2}' "$STATE_DIR/grant.tsv" 2>/dev/null | head -1
}

# require_grant <surface> <permission> <what>: fail closed, naming the
# permission the installation does not hold. The caller stops.
require_grant() {
  local verdict
  verdict=$(grant_of "$1")
  # The probe writes `granted` (token mode) or `granted (<holder>)`.
  if [ "$verdict" != "granted" ] && [ "${verdict#granted (}" = "$verdict" ]; then
    printf '::error::%s does not grant %s (grant probe: %s); %s was not performed\n' \
      "$GRANT_HOLDER" "$2" "${verdict:-unknown}" "$3" >&2
    state_set blocked "$2"
    return 1
  fi
}

# write_refused <stderr> <permission> <what>: report a write the forge
# refused for want of a permission. Rejected credentials (HTTP 401: an
# expired or revoked token) are no missing grant: the step fails at
# once, so a handler that acted on nothing never reads as a success.
write_refused() {
  if grep -qE 'HTTP 401|Bad credentials' <<<"$1"; then
    printf '::error::%s failed: the forge rejected the credentials (HTTP 401, an expired or revoked token)\n' "$3" >&2
    exit 1
  fi
  if grep -qE 'HTTP (403|404)' <<<"$1"; then
    printf '::error::%s was refused: %s is missing %s\n' \
      "$3" "$GRANT_HOLDER" "$2" >&2
    state_set blocked "$2"
  else
    printf '::error::%s failed: %s\n' "$3" "$(head -c 300 <<<"$1" | tr '\n' ' ')" >&2
  fi
  return 1
}

# commit_prs <sha> <jq filter>: the pull requests a commit landed
# through, filtered. A failed read is not "no pull request": the
# forge's answer is named and the call returns non-zero, so the caller
# stops instead of reading an error body as a pull request number.
commit_prs() {
  local out err
  err=$(mktemp)
  if ! out=$(gh api "repos/$REPO/commits/$1/pulls" --jq "$2" 2>"$err"); then
    printf '::error::reading the pull requests of %s failed: %s\n' "$1" "$(head -c 300 "$err" | tr '\n' ' ')" >&2
    rm -f "$err"
    return 1
  fi
  rm -f "$err"
  printf '%s' "$out"
}

# git_c <git args...>: git with the App token as an in-memory
# credential. The token is read from the environment at call time and
# never written to a configuration file, a remote URL, or a prompt.
git_c() {
  # shellcheck disable=SC2016
  git -c credential.helper= \
      -c credential.helper='!f() { printf "username=x-access-token\npassword=%s\n" "$GH_TOKEN"; }; f' \
      "$@"
}

# push_branch <branch>: push HEAD normally to a fresh branch.
push_branch() {
  local branch="$1"
  [ "$#" -eq 1 ] || return 2
  git_c push origin "HEAD:refs/heads/$branch"
}

# Explicit identities must be complete and survive Git's normalization.
validate_commit_identity() {
  python3 - "$1" "$2" <<'PYTHON'
import re
import sys

name, email = sys.argv[1:]
if not name or not email:
    sys.exit("::error::Set commit-author-name and commit-author-email together or omit both")
if not name.isprintable() or not name.strip() or re.search(r"[<>]", name):
    sys.exit("::error::Invalid commit-author-name: expected a printable Git name")

local, _, domain = email.partition("@")
atom = r"[a-zA-Z0-9!#$%&'*+/=?^_~{|}-]+"
label = r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?"
if (len(email) > 254 or len(local) > 64
        or not re.fullmatch(rf"{atom}(?:[.]{atom})*", local)
        or not re.fullmatch(rf"{label}(?:[.]{label})+", domain)):
    sys.exit("::error::Invalid commit-author-email: expected a plain address such as user@example.org")
PYTHON
}

bot_identity() {
  local slug="${APP_SLUG:-red-main}" name="${RED_MAIN_AUTHOR_NAME:-}" email="${RED_MAIN_AUTHOR_EMAIL:-}"
  if [[ -n $name || -n $email ]]; then
    validate_commit_identity "$name" "$email" || return 1
    if [[ $(GIT_AUTHOR_NAME="$name" GIT_AUTHOR_EMAIL="$email" git var GIT_AUTHOR_IDENT) != "$name <$email> "* ]]; then
      echo '::error::Git cannot preserve commit-author-name or commit-author-email exactly' >&2
      return 1
    fi
    export GIT_AUTHOR_NAME="$name"
    export GIT_AUTHOR_EMAIL="$email"
  else
    export GIT_AUTHOR_NAME="${slug}[bot]"
    export GIT_AUTHOR_EMAIL="${APP_ID:-0}+${slug}[bot]@users.noreply.github.com"
  fi
  export GIT_COMMITTER_NAME="$GIT_AUTHOR_NAME"
  export GIT_COMMITTER_EMAIL="$GIT_AUTHOR_EMAIL"
}

# labels_that_exist <name>...: JSON array of the labels the repository
# actually defines. A label the repository does not define is not a
# reason to lose the whole record.
labels_that_exist() {
  local have want out='[]'
  have=$(gh api "repos/$REPO/labels?per_page=100" --paginate --jq '.[].name' 2>/dev/null || true)
  for want in "$@"; do
    if grep -qxF "$want" <<<"$have"; then
      out=$(jq -c --arg l "$want" '. + [$l]' <<<"$out")
    fi
  done
  printf '%s' "$out"
}

# gha <gh args...>: gh on the caller-granted workflow token. Every
# Actions API call (runs, jobs, artifacts, dispatch) goes through
# it: the builder App installation holds no `actions` permission, and
# a workflow_dispatch made with GITHUB_TOKEN still starts a run.
gha() { GH_TOKEN="$ACTIONS_TOKEN" gh "$@"; }

# classify_run <run id>: infra classification of a run's failed jobs,
# `infra <signatures>` or `none`. A jobs or annotations API error is
# NOT `none`: it returns non-zero, and the caller stops, so a
# classifier error never falls into the revert path.
classify_run() {
  local evidence
  evidence=$(python3 "$WORK_DIR/proof.py" failed-evidence "$REPO" "${TRUNK:-main}" \
    "${VERIFY_WORKFLOW:-verify.yml}" "$1") || return 1
  printf '%s' "$evidence" | python3 "$WORK_DIR/infra.py"
}

# read_proof <run|sha> <args...>: unavailable is unverified, never
# success or a reason to silence recovery under set -euo pipefail.
read_proof() {
  local verdict
  if verdict=$(python3 "$WORK_DIR/proof.py" "$@" 2>"$WORK_DIR/proof.err"); then
    printf '%s\n' "$verdict"
  else
    say "**Unverified:** the post-main proof could not be read ($(head -c 200 "$WORK_DIR/proof.err" | tr '\n' ' ')); investigation or escalation remains active."
    printf '%s\n' unknown
  fi
}

# require_current_revert [newly opened PR number]: check the live tip and
# authenticated Verify proof on first-parent descendants, not the event's SHA
# alone. A stale owned PR is retired; unknown never authorizes a new mutation.
require_current_revert() {
  local result verdict evidence number="${1:-}" run_id
  local -a scope=("$REPO" "$TRUNK" "$VERIFY_WORKFLOW" "$VERIFY_CHECK_NAME" "$APP_SLUG")
  run_id=$(state_get run-id)
  local -a anchor=(--red "$HEAD_SHA" --run "$run_id")
  if [ -s "$WORK_DIR/target-units.tsv" ]; then anchor+=(--targets "$WORK_DIR/target-units.tsv"); fi
  if [ -n "$number" ]; then anchor+=(--pr "$number"); fi
  if result=$(timeout 120s python3 "$WORK_DIR/freshness.py" check "${scope[@]}" "${anchor[@]}" 2>"$WORK_DIR/freshness.err"); then
    read -r verdict evidence <<<"$result"
    case "$verdict" in
      current) return 0 ;;
      stale)
        say "**No revert:** authenticated Verify evidence at \`$evidence\` supersedes this failure."
        if [ -n "$number" ]; then
          say "Closed stale revert #$number instead of arming or enqueuing it."
          rm -f "$STATE_DIR/revert-pr"
        fi
        exit 0 ;;
    esac
  fi
  state_set incomplete "live trunk revert freshness unavailable"
  say "**Unverified:** live trunk does not prove that the traced failure still needs this revert. No further revert work was authorized."
  if [ -s "$WORK_DIR/freshness.err" ]; then cat "$WORK_DIR/freshness.err" >&2; fi
  exit 1
}

# enc <value>: percent-encode a query parameter value.
enc() { jq -rn --arg v "$1" '$v|@uri'; }

# report_window <fixed outcome> <candidate sha>... (no proven culprit).
window_lanes() {
  # Job names are display data, not markup. Discard URLs and strip characters
  # that can turn job names into mentions, Markdown links or issue references.
  sed -E 's~(https?://|www\.)[^[:space:],]+~(link removed)~gi; s~/pulls?/[^[:space:],]+~(PR link removed)~gi; s/[^[:alnum:] ._(),:/+-]/ /g' <<<"${FAILED_LANES:-unknown}"
}

report_window() {
  local outcome="$1" lanes sha pr run_id ops target body
  shift
  lanes=$(window_lanes)
  run_id=$(state_get run-id)
  body="Red main at \`$HEAD_SHA\`: no single culprit was proven. $outcome"$'\n\n'
  body+="Failed lanes: \`${lanes:-unknown}\`."
  if [[ "$run_id" =~ ^[1-9][0-9]*$ ]]; then
    body+=" [Verify run](https://github.com/$REPO/actions/runs/$run_id)."
  fi
  if [[ "${GITHUB_RUN_ID:-}" =~ ^[1-9][0-9]*$ ]]; then
    body+=" [Handler run](https://github.com/$REPO/actions/runs/$GITHUB_RUN_ID)."
  fi
  body+=$'\n\n'"Candidate commits (not attributed):"
  for sha in "$@"; do
    [[ "$sha" =~ ^[a-f0-9]{40}$ ]] || continue
    body+=$'\n'"- \`$sha\`"
    if ! pr=$(commit_prs "$sha" '.[0].number // empty'); then
      state_set incomplete "candidate PR lookup failed"
      continue
    fi
    if [[ "$pr" =~ ^[1-9][0-9]*$ ]]; then body+=" (\`PR $pr\`)"; fi
  done
  say ""; say "$body"
  # Keep the step summary without mirroring the report into a commit comment.
  state_set range-report yes
  if [ -n "$OPS_ISSUE" ]; then
    ops=${OPS_ISSUE#\#}
    # The issues endpoint also accepts PRs, but ops-issue must name an issue.
    if [[ "$ops" =~ ^[1-9][0-9]*$ ]] \
        && target=$(gh api "repos/$REPO/issues/$ops" --jq 'has("pull_request") | not') \
        && [ "$target" = true ] \
        && gh api --method POST "repos/$REPO/issues/$ops/comments" --field body="$body" >/dev/null; then
      say "The consolidated report was posted to the ops issue."
      return 0
    fi
  elif upsert_window_issue "$body"; then
    say "The consolidated report was recorded in the red-main-window issue."
    return 0
  fi
  state_set incomplete "window report could not be published"
  say "The consolidated report is in the step summary; publishing it requires a readable issue target and issues: write."
}

upsert_window_issue() {
  local body existing label slug="${APP_SLUG:-github-actions}"
  [[ "$slug" =~ ^[a-zA-Z0-9-]+$ ]] || return 1
  body='<!-- red-main-window:v1 -->'$'\n\n'"$1"
  # Match only a marked issue from the handler's App or workflow bot. Reuse
  # it across red runs, including a recurrence after an operator closes it.
  existing=$(gh api --paginate "repos/$REPO/issues?state=all&labels=red-main-window&per_page=100" \
    --jq '.[] | select(has("pull_request") | not) | select(.user.login == "'"$slug"'[bot]" or .user.login == "github-actions[bot]") | select((.body // "") | startswith("<!-- red-main-window:v1 -->\n")) | .number') || return 1
  if [ -n "$existing" ]; then
    [[ "$existing" =~ ^[1-9][0-9]*$ ]] || return 1
    gh api --method PATCH "repos/$REPO/issues/$existing" -f body="$body" -f state=open >/dev/null
  else
    for label in red-main-window owner:ops; do
      gh api --method POST "repos/$REPO/labels" -f name="$label" -f color=b60205 >/dev/null 2>&1 \
        || gh api "repos/$REPO/labels/$label" >/dev/null || return 1
    done
    gh api --method POST "repos/$REPO/issues" -f title="Red main: unisolated verification window" \
      -f body="$body" -f 'labels[]=red-main-window' -f 'labels[]=owner:ops' >/dev/null
  fi
}
