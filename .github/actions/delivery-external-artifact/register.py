"""Submit an existing CI build, never compile one in the delivery step."""
import json
import os
import sys
import tempfile
import urllib.parse as url
from pathlib import Path
from uuid import UUID

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'artifact-image-publish'))
import publish


def sign(assertion):
    # Release canonical_digest: sorted keys, compact UTF-8, no trailing LF.
    binding = publish.sha256(json.dumps(
        assertion, sort_keys=True, ensure_ascii=False, separators=(',', ':')
    ).encode())
    endpoint = url.urlsplit(os.environ['ACTIONS_ID_TOKEN_REQUEST_URL'])
    if endpoint.scheme != 'https' or not endpoint.hostname or endpoint.username or endpoint.fragment:
        raise ValueError('invalid OIDC endpoint')
    query = [(k, v) for k, v in url.parse_qsl(endpoint.query, keep_blank_values=True) if k != 'audience']
    query.append(('audience', 'sylphx:release:external-oci:v1:' + binding))
    oidc = publish.json_request(
        endpoint._replace(query=url.urlencode(query)).geturl(), step='github-oidc',
        headers={'Authorization': 'Bearer ' + os.environ['ACTIONS_ID_TOKEN_REQUEST_TOKEN']},
    )
    result = publish.json_request(
        publish.API + '/v1/delivery/external-artifacts', method='POST',
        document={'assertion': assertion}, headers={'Authorization': 'Bearer ' + oidc['value']},
    )
    expected = dict(ok=True, binding_digest=binding, commit_sha=assertion['source']['commit_sha'],
                    environment_id=assertion['scope']['environment_id'], service_id=assertion['service_id'],
                    managed_image=assertion['managed_image'], artifact_digest=assertion['artifact_digest'])
    if any(result.get(key) != value for key, value in expected.items()):
        raise ValueError('delivery receipt mismatch')
    print(json.dumps(dict(expected, registration_id=str(UUID(result['registration_id'])))))


def main():
    if os.environ['GITHUB_EVENT_NAME'] != 'push' or not os.environ['GITHUB_REF'].startswith('refs/heads/'):
        raise ValueError('a branch push is required')
    target = json.loads(os.environ['DELIVERY_TARGET'])
    parent = target['project']
    image = publish.expected_image(parent)
    os.environ['INPUT_FEDERATION_ORG'] = parent.split('/')[1]
    scope = {k: str(UUID(target['scope'][k])) for k in ('organization_id', 'project_id', 'environment_id')}
    assertion = dict(scope=scope, service_id=str(UUID(target['service_id'])),
                     policy_revision=str(UUID(target['policy_revision'])), run_id=int(os.environ['GITHUB_RUN_ID']),
                     source=dict(provider='github', repository_id=os.environ['GITHUB_REPOSITORY_ID'],
                                 commit_sha=os.environ['GITHUB_SHA']))
    layout = Path(os.environ['OCI_LAYOUT']).resolve(strict=True)
    runtime = publish.local_manifest(layout)
    access = publish.Access(target['ci_name'])
    ref, token, auth = access.prepare(parent)
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        publish.write_auth(root, token, auth)
        publish.push(layout, ref, root / 'skopeo-auth.json')
        descriptor = publish.readback(image, ref.rsplit(':', 1)[1], token, *runtime, root / 'manifest.json')
    name = publish.register(access, parent, image, descriptor)
    record = access.call('/v1/' + name, step='artifact-readback')
    digest = descriptor[0]
    if record.get('reference') != image + '@' + digest or record.get('name') != name:
        raise ValueError('managed image changed')
    sign(dict(assertion, artifact_uid=record['uid'], managed_image=record['reference'], artifact_digest=digest))


if __name__ == '__main__':
    main()
