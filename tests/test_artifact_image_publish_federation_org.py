"""Check federation org validation and the GitHub OIDC exchange."""

from unittest import mock

import pytest

from test_artifact_image_publish import issued_key, lane, ready_key


@pytest.mark.parametrize("org", ["orgs/org_fs01abc", " ", "org_abc ", "org_a b", "abc"])
def test_invalid_federation_org_fails_before_oidc(monkeypatch, org):
    monkeypatch.setenv("INPUT_FEDERATION_ORG", org)
    with mock.patch.object(lane, "json_request") as request:
        with pytest.raises(ValueError, match="federation-org must be a raw org ID"):
            lane.Access("declared-publisher")
    request.assert_not_called()


@pytest.mark.parametrize("org", ["", "org_fs01akwecrsjtw3g9t8fa40zc61a98"])
def test_access_exchange_uses_source_job_oidc_audience_and_declared_name(monkeypatch, org):
    monkeypatch.setenv("INPUT_FEDERATION_ORG", org)
    monkeypatch.setenv(
        "ACTIONS_ID_TOKEN_REQUEST_URL",
        "https://github-oidc.example/token?audience=wrong&x=1",
    )
    monkeypatch.setenv("ACTIONS_ID_TOKEN_REQUEST_TOKEN", "request-secret")
    with (
        mock.patch.object(
            lane,
            "json_request",
            side_effect=[
                {"value": "job-oidc"},
                issued_key(),
            ],
        ) as request,
        mock.patch.object(lane.time, "sleep") as sleep,
        mock.patch.object(lane, "read_identity", return_value=ready_key()) as identity,
    ):
        access = lane.Access("declared-publisher")
    assert access.key == "ci-key"
    assert "audience=sylphx-access" in request.call_args_list[0].args[0]
    assert "audience=wrong" not in request.call_args_list[0].args[0]
    exchange = request.call_args_list[1]
    assert exchange.args == (lane.API + "/v1/access/github/token",)
    assert exchange.kwargs["method"] == "POST"
    assert exchange.kwargs["document"] == {
        "name": "declared-publisher",
        "token": "job-oidc",
        **({"org": org} if org else {}),
    }
    sleep.assert_called_once_with(0.5)
    assert identity.call_args.args == (lane.API + "/v1/whoami", "ci-key")
    assert identity.call_args.kwargs["allow_propagation"] is True
