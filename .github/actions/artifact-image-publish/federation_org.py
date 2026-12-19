"""Validate the optional federation org before OIDC and build the exchange payload."""

import os
import re


class InvalidFederationOrg(ValueError):
    def __init__(self):
        super().__init__("federation-org must be a raw org ID (org_...) without slashes or whitespace")


def read_federation_org():
    federation_org = os.environ.get("INPUT_FEDERATION_ORG", "")
    if federation_org and not re.fullmatch(r"org_[a-z0-9]+", federation_org):
        raise InvalidFederationOrg()
    return federation_org


def exchange_document(ci_name, oidc, federation_org):
    token = oidc.get("value")
    if not isinstance(token, str) or not token:
        raise ValueError("GitHub OIDC response has no token")
    document = {"name": ci_name, "token": token}
    if federation_org:
        document["org"] = federation_org
    return document
