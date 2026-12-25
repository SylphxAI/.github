"""Complete GitHub snapshots for packs that cannot cross the sealed HTTP gateway."""
import base64
import concurrent.futures
import hashlib
import http.client
import json
from pathlib import Path
import re
import subprocess
import time
from urllib.parse import urlsplit


def require(ok):
    if not ok:
        raise ValueError('snapshot validation failed')


def oid(kind, data):
    return hashlib.sha1(kind.encode() + b' ' + str(len(data)).encode() + bytes(1) + data).hexdigest()


class Github:
    def __init__(self, prefix, repo):
        self.up = urlsplit(prefix)
        self.path = 'https://api.github.com/repos/' + repo

    def request(self, route, payload=None, method='GET', raw=False):
        conn = http.client.HTTPSConnection if self.up.scheme == 'https' else http.client.HTTPConnection
        for attempt in range(3):
            c = conn(self.up.hostname, self.up.port, timeout=90)
            try:
                headers = {'User-Agent': 'git-relay', 'Accept': 'application/vnd.github.raw+json' if raw else 'application/vnd.github+json'}
                body = None
                if payload is not None:
                    body = json.dumps(payload).encode()
                    headers['Content-Type'] = 'application/json'
                c.request(method, self.up.path + self.path + route, body, headers)
                r = c.getresponse()
                if r.status in (200, 201):
                    data = r.read()
                    if raw and r.getheader('Content-Type', '').startswith('application/json'):
                        return base64.b64decode(json.loads(data)['content'])
                    return data if raw else json.loads(data)
                if r.status not in (502, 503, 504):
                    raise ValueError('GitHub API status %d' % r.status)
            except (OSError, http.client.HTTPException):
                pass
            finally:
                c.close()
            if method != 'GET' or attempt == 2:
                raise ValueError('snapshot transport failed; check ref before retrying')
            time.sleep(2 ** attempt)


def git(root, *args, data=None):
    return subprocess.check_output(['git', *args], cwd=root, input=data, stderr=subprocess.DEVNULL).strip().decode()


def read_blobs(root, oids):
    ordered = list(dict.fromkeys(oids))
    if not ordered:
        return {}
    out = subprocess.check_output(
        ['git', 'cat-file', '--batch'], cwd=root,
        input=''.join(sha + '\n' for sha in ordered).encode('ascii'),
        stderr=subprocess.DEVNULL,
    )
    pos = 0
    blobs = {}
    for sha in ordered:
        nl = out.find(b'\n', pos)
        require(nl >= 0)
        header = out[pos:nl].split(b' ')
        pos = nl + 1
        require(len(header) == 3 and header[0].decode('ascii') == sha and header[1] == b'blob' and header[2].isdigit())
        size = int(header[2])
        end = pos + size
        require(end < len(out) and out[end:end + 1] == b'\n')
        blobs[sha] = out[pos:end]
        pos = end + 1
    require(pos == len(out))
    return blobs


def snapshot(api, target):
    target = Path(target).absolute()
    head = api.request('/git/ref/heads/main')['object']['sha']
    require(re.fullmatch('[a-f0-9]{40}', head))
    commit = api.request('/git/commits/' + head)
    require(commit['sha'] == head)
    tree = commit['tree']['sha']
    require(re.fullmatch('[a-f0-9]{40}', tree))
    listing = api.request('/git/trees/' + tree + '?recursive=1')
    require(not listing['truncated'] and listing['sha'] == tree)
    rows = [r for r in listing['tree'] if r['type'] != 'tree']
    for r in rows:
        require(r['mode'] in ('100644', '100755', '120000', '160000') and re.fullmatch('[a-f0-9]{40}', r['sha']))
        require(all(p.lower() not in ('', '.', '..', '.git') for p in r['path'].split('/')) and chr(0) not in r['path'])
    stage = target.with_name(target.name + '.snapshot-in-progress')
    require(not target.exists() and not target.is_symlink() and not stage.is_symlink())
    if not stage.exists():
        stage.mkdir(mode=0o700)
        git(stage, 'init', '-q', '-b', 'snapshot')
        (stage / '.git/snapshot-base').write_text(head)
    require((stage / '.git/snapshot-base').read_text() == head)
    known = set(git(stage, 'cat-file', '--batch-all-objects', '--batch-check=%(objectname)').splitlines())

    def fetch(sha):
        data = api.request('/git/blobs/' + sha, raw=True)
        require(oid('blob', data) == sha)
        require(git(stage, 'hash-object', '-w', '--stdin', data=data) == sha)

    missing = {r['sha'] for r in rows if r['mode'] != '160000'} - known
    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        for _ in pool.map(fetch, sorted(missing)):
            pass
    index = ''.join(r['mode'] + ' ' + r['sha'] + chr(9) + r['path'] + chr(0) for r in rows)
    git(stage, 'read-tree', '--empty')
    git(stage, 'update-index', '-z', '--index-info', data=index.encode())
    require(git(stage, 'write-tree') == tree)
    git(stage, '-c', 'user.name=Snapshot', '-c', 'user.email=snapshot@example.invalid',
        'commit', '-q', '--allow-empty', '-m', 'Verified snapshot of ' + head)
    git(stage, 'checkout-index', '-a', '-f')
    git(stage, 'fsck', '--full')
    stage.rename(target)
    print('Snapshot of', head, 'verified; local root is synthetic, no remote. Use snapshot-push only.')


def publish(api, root):
    # Publish exactly one local child, never the synthetic snapshot commit.
    base = (root / '.git/snapshot-base').read_text()
    require(re.fullmatch('[a-f0-9]{40}', base))
    require(api.request('/git/ref/heads/main')['object']['sha'] == base)
    require(git(root, 'rev-list', '--count', 'HEAD') == '2')
    tree = api.request('/git/commits/' + base)['tree']['sha']
    require(git(root, 'rev-parse', 'HEAD~1^{tree}') == tree)
    require(not git(root, 'status', '--porcelain'))
    entries = []
    diff = subprocess.check_output(['git', 'diff-tree', '--no-renames', '--no-abbrev', '-r', '-z', 'HEAD^', 'HEAD'], cwd=root)
    parts = diff.decode().split(chr(0))[:-1]
    rows = []
    for meta, path in zip(parts[::2], parts[1::2], strict=True):
        old, mode, _, sha, status = meta.split()
        require(status in ('A', 'M', 'D') and mode in ('000000', '100644', '100755', '120000'))
        rows.append((old, mode, sha, status, path))
    blobs = read_blobs(root, [sha for _, _, sha, status, _ in rows if status != 'D'])
    for old, mode, sha, status, path in rows:
        if status != 'D':
            result = api.request('/git/blobs', {'content': base64.b64encode(blobs[sha]).decode(), 'encoding': 'base64'}, 'POST')
            require(result['sha'] == sha)
        entries.append(dict(path=path, mode=mode if status != 'D' else old[1:], type='blob',
                            sha=sha if status != 'D' else None))
    require(entries)
    updated = api.request('/git/trees', dict(base_tree=tree, tree=entries), 'POST')['sha']
    require(updated == git(root, 'rev-parse', 'HEAD^{tree}'))
    message = git(root, 'log', '-1', '--format=%B')
    commit = api.request('/git/commits', dict(message=message, tree=updated, parents=[base]), 'POST')
    require(commit['tree']['sha'] == updated and [p['sha'] for p in commit['parents']] == [base])
    sha = commit['sha']
    require(re.fullmatch('[a-f0-9]{40}', sha))
    require(api.request('/git/ref/heads/main')['object']['sha'] == base)
    api.request('/git/refs/heads/main', dict(sha=sha, force=False), 'PATCH')
    require(api.request('/git/ref/heads/main')['object']['sha'] == sha)
    print('Published', sha)
