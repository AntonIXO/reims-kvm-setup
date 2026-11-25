#!/usr/bin/env bash
# Local Ryzen 7840HS build. Leave the running installation alone until verified.
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
vm=$PWD
cd ../reims-vgpu
root=$PWD
out=$root/build/qemu-zen4
export RUSTUP_TOOLCHAIN=nightly-2026-11-03
export CARGO_TARGET_DIR=$root/target-zen4
export CARGO_BUILD_JOBS=${REIMS_BUILD_JOBS:-3}
export CARGO_NET_GIT_FETCH_WITH_CLI=true
export RUSTFLAGS='-C target-cpu=znver4'
export CARGO_PROFILE_DEV_DEBUG=0 CARGO_PROFILE_DEV_INCREMENTAL=false
export CARGO_PROFILE_RELEASE_DEBUG=0 CARGO_PROFILE_RELEASE_INCREMENTAL=false CARGO_PROFILE_RELEASE_STRIP=debuginfo
export CARGO_PROFILE_RELEASE_OPT_LEVEL=3 CARGO_PROFILE_RELEASE_LTO=thin
# Rust dependencies build native code too (notably SDL and jemalloc).
export CFLAGS='-march=znver4 -mtune=znver4'
export CXXFLAGS=$CFLAGS
case ${1:-} in
  '') cargo xtask dist --platform vulkan ;;
  --qemu-only) ;; # Reuse the already-built Ryzen release distribution.
  *) printf 'Usage: %s [--qemu-only]\n' "$0" >&2; exit 2 ;;
esac
export PKG_CONFIG_PATH=$CARGO_TARGET_DIR/dist-vulkan/lib/pkgconfig
pkgconf --exists reims-vgpu
test -x "$CARGO_TARGET_DIR/dist-vulkan/bin/reims-vgpu-compile"
mkdir -p -- "$out"
cd -- "$out"
unset CFLAGS CXXFLAGS
"$root/vendor/qemu/configure" --python=/usr/bin/python3 --target-list=x86_64-softmmu \
  --extra-cflags='-march=znver4 -mtune=znver4' --extra-cxxflags='-march=znver4 -mtune=znver4' \
  --enable-lto -Doptimization=3 \
  --without-default-features --enable-kvm --enable-reims-vgpu --enable-pixman \
  --enable-slirp --enable-gio --enable-passt --enable-pipewire --enable-libusb \
  --disable-tools --disable-containers --disable-tests --disable-docs --disable-debug-info --disable-werror
ninja -j "$CARGO_BUILD_JOBS" qemu-system-x86_64
./qemu-system-x86_64 -device reims-graphics-pci,help
install -d -m 700 "$vm/reims/bin-zen4"
install -m 755 ./qemu-system-x86_64 "$CARGO_TARGET_DIR/dist-vulkan/bin/reims-vgpu-compile" "$vm/reims/bin-zen4/"
