"""R3 trunk verification policy shared by lint, stack and fleet audit."""
import hashlib
import re

# R3: EpiowAI/epiow verify.yml.
# Build-once graph, push-only preemption and required selected producers.
# Bind the entire reviewed plan, commands, permissions and verified fan-in:
# a ci-range step alone proves neither coverage nor absence of side effects.
VERIFY_PATH = '.github/workflows/verify.yml'
CUMULATIVE_VERIFY_DIGESTS = frozenset({
    # Current main (5a03ef2affcfc44ce217386f0511354ebb4e3c49) until cutover.
    '8b75865a729ebfb444146d0af62a018add0c9fa2e8db218d767da69370c1e1a2',
    # Only the verdict action changes to ci-ok (ab825aeb7b60b529b674ad4320c0fa07f8804ea7).
    '71c696a4f520f9128efa15706e9d970d633cde05288598cafb2a3824b5e79fde',
    # Node 22 console build, ci-ok on control (bfc1d210c659eec76326f2b2bb4e3c770d9d472f).
    '3fc426467d1ef0850745c2a7b5041fd706d4de14028ff2b2ba4c3cb9ed23d16e',
    # Standard Console build and Playwright shards (8008fe86ad08b3b84227ea2afde9d070bc692256).
    '412282caa9fd2b7e258469fae4f1d2a327a2519f57db1f32c7462be813938d23',
})


def epiow_verify(repository, path):
    return repository == 'EpiowAI/epiow' and path == VERIFY_PATH


def supersedable_verify(repository, path, text):
    if not epiow_verify(repository, path):
        return False
    # Allow updates to the introductory comment only, never script contents.
    source = re.sub(r'\Aname: Verify\n(?:#[^\n]*\n|\n)*', 'name: Verify\n', text)
    return hashlib.sha256(source.encode()).hexdigest() in CUMULATIVE_VERIFY_DIGESTS


def unsafe_verify_push(repository, path, text, cancel, expression):
    """For the scoped profile, fail closed on indeterminate cancellation."""
    ctx = {"github.event_name": {"push"}, "github.ref": {"refs/heads/main"}, "github.ref_name": {"main"}}
    raw = str(cancel).strip().lower()
    result = expression(cancel, ctx)
    if epiow_verify(repository, path):
        return raw != "false" and result != {False} and not supersedable_verify(repository, path, text)
    return raw == "true" or result == {True}
