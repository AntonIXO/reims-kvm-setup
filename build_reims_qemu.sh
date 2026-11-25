#!/usr/bin/env bash
# Build the x86-64 QEMU fork and install it alongside this VM. No sudo.
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
vm=$PWD
cd ../reims-vgpu
src=$PWD/vendor/qemu
out=$PWD/build/qemu-macos
export PKG_CONFIG_PATH="$PWD/target/dist-vulkan/lib/pkgconfig${PKG_CONFIG_PATH:+:$PKG_CONFIG_PATH}"
if ! pkgconf --exists reims-vgpu; then
  printf 'Build the Reims Vulkan library first: cargo xtask dist --platform vulkan\n' >&2
  exit 1
fi
helper=$PWD/target/dist-vulkan/bin/reims-vgpu-compile
[[ -x $helper ]]
mkdir -p -- "$out"
cd -- "$out"
"$src/configure" --python=/usr/bin/python3 --target-list=x86_64-softmmu \
  --without-default-features --enable-kvm --enable-reims-vgpu --enable-pixman \
  --enable-slirp --enable-gio --enable-passt --enable-pipewire --enable-libusb \
  --disable-tools --disable-containers --disable-tests --disable-docs --disable-debug-info --disable-werror
ninja -j "${REIMS_BUILD_JOBS:-5}" qemu-system-x86_64
./qemu-system-x86_64 -device reims-graphics-pci,help
install -d -m 700 "$vm/reims/bin"
install -m 755 ./qemu-system-x86_64 "$helper" "$vm/reims/bin/"
