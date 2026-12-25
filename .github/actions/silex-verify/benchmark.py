"""Differential probe of a fixed, trusted function; never build a caller's Cargo tree."""

import os
import subprocess
import time
from pathlib import Path


def run(*args):
    start = time.perf_counter_ns()
    subprocess.run(args, check=True)
    return (time.perf_counter_ns() - start) / 1e6


# The ephemeral rustup home need not have a default. Run the runner's
# immutable compiler directly; never install a toolchain or use job proxies.
if 'CI_RUST_TOOLCHAIN' in os.environ:
    toolchain = os.environ['CI_RUST_TOOLCHAIN'] + '-x86_64-unknown-linux-gnu'
    binaries = Path('/opt/rustup/toolchains') / toolchain / 'bin'
    os.environ['PATH'] = str(binaries.resolve(strict=True)) + os.pathsep + os.environ['PATH']
os.environ.update(CARGO_HOME=os.path.abspath('cargo'), CARGO_TARGET_DIR=os.path.abspath('target'),
                  RUSTC_WRAPPER='', RUSTFLAGS='')
Path('src').mkdir()
Path('Cargo.toml').write_text('[package]\nname="baseline"\nversion="0.1.0"\nedition="2024"\n')
Path('charge.rs').write_text('pub fn charge(bytes: u64) -> u64 { bytes & 65535 }\n')
Path('src/main.rs').write_text('''#![forbid(unsafe_code)]
include!("../charge.rs");
fn main() {
    for i in 0..=65535 {
        assert_eq!(charge(i | 0x1234_0000), i);
    }
}
''')
run('rustc', '-vV')
cold = run('cargo', 'build', '--offline')
warm = run('cargo', 'build', '--offline')
run('target/debug/baseline')
print(f'cargo_llvm_clean_ms={cold:.2f} cargo_llvm_unchanged_ms={warm:.2f}', flush=True)
run('rust2silex', 'charge.rs', '-o', 'charge.sx')
Path('charge.sx').write_text('#[total]\n#[export_c]\n' + Path('charge.sx').read_text().replace(
    '{', 'ensures { result == (bytes & 65535) } {', 1))
with open('shim.rs', 'w') as shim:
    subprocess.run(['silexc', 'emit-rust-shim', 'charge.sx', 'charge'], stdout=shim, check=True)
cmd = ['silexc', 'build', 'charge.sx', '--target', 'x86_64-linux', '--prove', '--tv',
       '--emit', 'staticlib', '--cas-dir', 'charge-cas', '-o', 'libcharge.a']
cold = run(*cmd)
warm = run(*cmd)
run('rustc', '--edition=2024', '--crate-type=rlib', 'shim.rs', '-L', '.')
Path('probe.rs').write_text(Path('src/main.rs').read_text().replace(
    'include!("../charge.rs");', 'use shim::charge;'))
link = run('rustc', '--edition=2024', 'probe.rs', '--extern', 'shim=libshim.rlib', '-L', '.')
run('./probe')
print(f'silex_clean_ms={cold:.2f} silex_unchanged_ms={warm:.2f} rust_shim_link_ms={link:.2f} parity=65536')
