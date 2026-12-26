"""Select the pinned Linux toolchain before checking out the caller. Never build it."""

import hashlib
import os
from pathlib import Path
import shutil
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / '_shared'))
import release_download


TAG = 'silex-e11af0357d139782cd047297438f8c189ef14ee4'
ASSETS = {
    'silexc': (938202569, '4d5ac9751d559f169839b2ad4608f1056c3b198f1b1012656a3b4483994095df'),
    'rust2silex': (938202572, '2a1d599766564724b404e14caf1adf3a34f4e5bc83f003013eb75c1f3088cfbb'),
}


def installed(name):
    binary = shutil.which(name)
    return binary and hashlib.sha256(Path(binary).read_bytes()).hexdigest() == ASSETS[name][1]


def fetch(directory, name):
    asset_id, digest = ASSETS[name]
    path = release_download.download(directory / name, repository='SylphxAI/cargo-index',
                                     tag=TAG, filename=name, asset_id=asset_id, sha256=digest,
                                     token=os.environ['GITHUB_TOKEN'], private=True)
    path.chmod(0o700)


if __name__ == '__main__':
    if sys.argv[1:] == ['--check']:
        ready = all(map(installed, ASSETS))
        print(f'{TAG} runner_preinstalled={ready}')
        with open(os.environ['GITHUB_OUTPUT'], 'a') as output:
            print('ready=' + str(ready).lower(), file=output)
    else:
        directory = Path(tempfile.mkdtemp(dir=os.environ['RUNNER_TEMP'], prefix='silex-'))
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(lambda name: fetch(directory, name), ASSETS))
        with open(os.environ['GITHUB_PATH'], 'a') as path:
            print(directory, file=path)
        print(f'{TAG} verified both release checksums')
