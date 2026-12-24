"""R3 trunk verification policy shared by lint, stack and fleet audit."""
import hashlib
import re

# R3: EpiowAI/epiow verify.yml blob b116dcb65419f059715b7f8d969090bf48ca7660.
# Build-once graph, push-only preemption and required selected producers.
# Bind the entire reviewed plan, commands, permissions and verified fan-in:
# a ci-range step alone proves neither coverage nor absence of side effects.
VERIFY_PATH = '.github/workflows/verify.yml'
CUMULATIVE_VERIFY_SHA256 = '6045a73809f2d57dbff4bb92c867e7d3febd2b0162e86cb64e0ce48bd6cfb247'


def epiow_verify(repository, path):
    return repository == 'EpiowAI/epiow' and path == VERIFY_PATH


def supersedable_verify(repository, path, text):
    if not epiow_verify(repository, path):
        return False
    # Allow updates to the introductory comment only, never script contents.
    source = re.sub(r'\Aname: Verify\n(?:#[^\n]*\n|\n)*', 'name: Verify\n', text)
    return hashlib.sha256(source.encode()).hexdigest() == CUMULATIVE_VERIFY_SHA256


def unsafe_verify_push(repository, path, text, cancel, expression):
    """For the scoped profile, fail closed on indeterminate cancellation."""
    ctx = {"github.event_name": {"push"}, "github.ref": {"refs/heads/main"}, "github.ref_name": {"main"}}
    raw = str(cancel).strip().lower()
    result = expression(cancel, ctx)
    if epiow_verify(repository, path):
        return raw != "false" and result != {False} and not supersedable_verify(repository, path, text)
    return raw == "true" or result == {True}
