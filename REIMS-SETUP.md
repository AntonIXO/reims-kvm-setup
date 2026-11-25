# Reims macOS KVM setup notes

Source, launcher templates and experiment notes for an existing macOS Tahoe guest on a Ryzen 7 7840HS / Radeon 780M Linux host. This is not a macOS installer or a disk backup. The working profile uses KVM and Reims/RADV without passing the GPU through.

## Start here

- [REIMS.md](REIMS.md): launcher, overrides, recovery, build flags and guest checks.
- [Performance plan and results](plans/2026-11-25-reims-performance-plan.md): tested changes, caveats and raw-log locations on the original workstation. The two source notes in `plans/` preserve the original proposals.
- [Default settings](configs/reims.env.example): shell example; optional to source, not required to start.
- `checks/`: Metal and Zen 4 guest probes, plus local launcher regression tests.

The default run is `./run_vm.sh`: Zen 4 build, 12 vCPUs, 5 GiB on demand, VirtIO Block/network/audio playback, `passt`, 1080p/60 Hz with host VRR where supported. The launcher requests 4 ms KVM halt polling for the session and restores the previous value at exit if it changed it. Without sudo it logs a warning and runs with the existing value. GPU DPM is unchanged by default. The VM process runs as the desktop user, not as root.

## Reproduce with your own VM inputs

1. Use an existing working macOS KVM installation. Shut it down before changing its launcher. Keep backups of the guest disk, existing OpenCore and OVMF variables. Either add these source files to that installation directory or provision a separate working directory from this repo. Never attach the same writable disk to two VM instances or share one mutable NVRAM file between them.
2. The builder and launcher expect a sibling `reims-vgpu` checkout. Reproducibility references:
   - [kholia/OSX-KVM](https://github.com/kholia/OSX-KVM), base revision `4c378a4`.
   - [steelbrain/reims-vgpu](https://github.com/steelbrain/reims-vgpu), revision `f1c518d312f75715c73dbc2a4ca1f6ebca1b12f9`; QEMU submodule `0c0ac356981eb48c514006ffb4b14b6fb6b6b339`. Initialize submodules for the selected revision. Install the host build dependencies from upstream; this profile needs Rustup, C/C++ build tools, Ninja/pkgconf, GIO, PipeWire, Vulkan/RADV and libusb development packages.
3. In the VM directory, supply `mac_hdd_ng.img` (existing QCOW2 guest disk), `OVMF_CODE_4M.fd`, local OVMF variables and `OpenCore/OpenCore_updated.qcow2` (your compatible OpenCore). Provision `OVMF_VARS-current.fd` from your working variables or a fresh template compatible with the firmware. Run `python3 prepare_reims_opencore.py` to generate `reims/opencore-macintosh.qcow2` and `reims/OVMF_VARS.fd` without rewriting the source OpenCore image. This requires `qemu-img`, `sfdisk` and `mtools`. Do not use another person's SMBIOS or NVRAM.
4. Run `./build_reims_zen4.sh` on a Zen 4 host (Rust nightly `2026-11-03`). See `./build_reims_qemu.sh` for the generic QEMU install and its prebuilt Reims dependency. Install a host `passt` package, or provide a trusted `reims/bin/passt`. The desktop user needs read/write access to `/dev/kvm` and `/dev/udmabuf`. For another GPU, select a compatible ICD with `REIMS_VK_DRIVER_FILES` and revisit the AMD device selection and pinning in the launcher. PipeWire and GNOME/Mutter with PyGObject are expected for the default audio/display path; use `REIMS_VM_AUDIO_DEVICE=none` or `REIMS_VM_DISPLAY_MODE=unchanged` if needed.
5. Supply the 64-byte AppleSMC OSK from your own authorized setup in `reims/apple-smc-osk` (permissions `0600`), or use `REIMS_VM_APPLE_SMC_OSK_FILE=/local/private/path`. It is not shipped. Set `REIMS_VM_SSH_USER` if the guest login differs from the host username. Install your key in the guest and verify its SSH host identity before trusting it. There is no password or SSH-key bypass in the scripts.
6. Verify without writing the original disk first:

   ```sh
   ./run_vm.sh --tune smc-check          # no guest disk
   ./run_vm.sh --tune 1080p60-vrr         # named disposable overlay
   ./run_vm.sh --tune storage-check       # in another terminal, while that trial runs
   ./run_vm.sh --tune status
   ```

   Shut down from the Apple menu, then use `./run_vm.sh` for the normal guest. Closing the UI window is not a graceful macOS shutdown. Do not run two launchers against the same base in parallel. To retain the current host KVM polling value, run `REIMS_VM_HALT_POLL_NS=off ./run_vm.sh`.

## What is not included

No proprietary macOS images, live EFI/NVRAM, disk snapshots, OSK, keys, credentials, compiled binaries, shader cache, or raw machine logs. The source only documents behavior and patches the user's existing OpenCore rather than redistributing personal firmware state. Guest AVX-512 is intentionally hidden after a reproducible register-state failure; audio input is opt-in and was not verified. The 4 ms setting was accepted by Linux, not shown to improve this VM's performance.
