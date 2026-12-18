#!/bin/sh
# Fast linker wrapper from SylphxAI/sylphx-forge (mold -> ld.lld -> cc).
# Handles rustc 1.99+'s default self-contained `-B.../gcc-ld -fuse-ld=lld` pairing
# and caps MOLD_JOBS at min(nproc, 8) to prevent OOM spikes under parallel cargo jobs.
# Setting CARGO_TARGET_X86_64_UNKNOWN_LINUX_GNU_LINKER avoids touching RUSTFLAGS,
# preserving 100% of existing sccache .rlib cache keys across the fleet.
set -eu

cc_bin="${CC_FAST_LINKER_CC:-gcc}"
if ! command -v "$cc_bin" >/dev/null 2>&1; then
  cc_bin="cc"
fi

saw_rust_gcc_ld=0
fuse_ld_count=0
last_fuse_ld=""

for arg in "$@"; do
  case "$arg" in
    -B*/gcc-ld) saw_rust_gcc_ld=1 ;;
    -fuse-ld=*)
      fuse_ld_count=$((fuse_ld_count + 1))
      last_fuse_ld="$arg"
      ;;
  esac
done

max_jobs="${FORGE_MAX_LINKER_JOBS:-8}"
if [ -z "${MOLD_JOBS:-}" ]; then
  cpus="$(nproc 2>/dev/null || echo 8)"
  case "$cpus" in ''|*[!0-9]*) cpus=8 ;; esac
  if [ "$cpus" -gt "$max_jobs" ]; then cpus="$max_jobs"; fi
  MOLD_JOBS="$cpus"
  export MOLD_JOBS
fi

if [ "${FORGE_DISABLE_MOLD:-0}" != "1" ] && command -v mold >/dev/null 2>&1; then
  if [ "$fuse_ld_count" -eq 0 ] || { [ "$saw_rust_gcc_ld" -eq 1 ] && [ "$fuse_ld_count" -eq 1 ] && [ "$last_fuse_ld" = "-fuse-ld=lld" ]; }; then
    exec "$cc_bin" "$@" -fuse-ld=mold
  fi
elif command -v ld.lld >/dev/null 2>&1; then
  if [ "$fuse_ld_count" -eq 0 ]; then
    exec "$cc_bin" "$@" -fuse-ld=lld
  fi
fi

exec "$cc_bin" "$@"
