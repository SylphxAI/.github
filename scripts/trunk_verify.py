"""R3 trunk verification policy shared by lint, stack and fleet audit."""
import hashlib
import re

# R3: EpiowAI/epiow verify.yml blob 6767d22111dfe1a67e412bb07808e731b769a89b
# with only cancel-in-progress changed to ${{ github.event_name == 'push' }}.
# Bind the entire reviewed plan, commands, permissions and verified fan-in:
# a ci-range step alone proves neither coverage nor absence of side effects.
VERIFY_PATH = '.github/workflows/verify.yml'
CUMULATIVE_VERIFY_SHA256 = '6f87d6d0479f722f942177fd42f8ae6b5a84bcdf1d8c48c3d9b3669e34a44f2a'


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
