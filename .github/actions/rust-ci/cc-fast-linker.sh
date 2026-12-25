#!/bin/sh
# Fast linker wrapper (wild -> mold -> ld.lld -> cc) for dynamic x86_64-unknown-linux-gnu.
# Handles rustc's default self-contained `-B.../gcc-ld -fuse-ld=lld` pairing and caps
# MOLD_JOBS at min(nproc, FORGE_MAX_LINKER_JOBS=8) to avoid OOM spikes under parallel builds.
# Static x86_64-unknown-linux-musl is intentionally bypassed (wild 0.11.0 SIGSEGVs on static
# musl binaries). Wiring via CARGO_TARGET_X86_64_UNKNOWN_LINUX_GNU_LINKER avoids touching
# global RUSTFLAGS, preserving 100% of fleet sccache .rlib cache keys.
set -eu

cc_bin="${CC_FAST_LINKER_CC:-gcc}"
if ! command -v "$cc_bin" >/dev/null 2>&1; then
  cc_bin="cc"
fi

use_wild=1
saw_rust_gcc_ld=0
fuse_ld_count=0
last_fuse_ld=""

for arg in "$@"; do
  case "$arg" in
    --ld-path=*) exec "$cc_bin" "$@" ;;
    -B*/gcc-ld) saw_rust_gcc_ld=1 ;;
    -fuse-ld=*)
      fuse_ld_count=$((fuse_ld_count + 1))
      last_fuse_ld="$arg"
      ;;
    -static|-static-pie|-r|-Wl,-r|-T|-Wl,-T*|--target=*musl*)
      use_wild=0
      ;;
  esac
done

case "$cc_bin" in
  *musl*) use_wild=0 ;;
esac

wild_dir="${CC_FAST_LINKER_WILD_DIR:-}"
if [ -z "$wild_dir" ] || [ ! -x "$wild_dir/ld" ]; then
  if [ -x /usr/local/lib/wild-ld/ld ]; then
    wild_dir="/usr/local/lib/wild-ld"
  elif [ -n "${CARGO_HOME:-}" ] && [ -x "$CARGO_HOME/lib/wild-ld/ld" ]; then
    wild_dir="$CARGO_HOME/lib/wild-ld"
  else
    wild_dir=""
  fi
fi

max_jobs="${FORGE_MAX_LINKER_JOBS:-8}"
if [ -z "${MOLD_JOBS:-}" ]; then
  cpus="$(nproc 2>/dev/null || echo 8)"
  case "$cpus" in ''|*[!0-9]*) cpus=8 ;; esac
  if [ "$cpus" -gt "$max_jobs" ]; then cpus="$max_jobs"; fi
  MOLD_JOBS="$cpus"
  export MOLD_JOBS
fi

# Prefer wild on dynamic x86_64-linux-gnu when no caller-selected linker conflicts.
if [ "$use_wild" -eq 1 ] && [ -n "$wild_dir" ] && [ "${CC_FAST_LINKER_DISABLE_WILD:-0}" != "1" ]; then
  if [ "$fuse_ld_count" -eq 0 ] || { [ "$saw_rust_gcc_ld" -eq 1 ] && [ "$fuse_ld_count" -eq 1 ] && [ "$last_fuse_ld" = "-fuse-ld=lld" ]; }; then
    argc=$#
    i=0
    while [ "$i" -lt "$argc" ]; do
      arg="$1"
      shift
      i=$((i + 1))
      case "$arg" in
        -B*/gcc-ld|-fuse-ld=lld) continue ;;
        *) set -- "$@" "$arg" ;;
      esac
    done
    exec "$cc_bin" "-B$wild_dir" "$@" "-Wl,--thread-count=$MOLD_JOBS"
  fi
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
