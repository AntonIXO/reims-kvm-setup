# Reims vGPU for the existing macOS Tahoe VM

The main launchers use Radeon 780M (`1002:15bf`) acceleration via Mesa RADV/Vulkan. The graphics device stays attached to Linux; there is no VFIO GPU or disk passthrough, no change to system QEMU, and no macOS reinstall.

For a new checkout, see [source-only setup instructions](REIMS-SETUP.md). In particular, the AppleSMC input belongs in a private local `reims/apple-smc-osk` file, or at `REIMS_VM_APPLE_SMC_OSK_FILE`. No OSK or disk images are shipped with the setup snapshot.

## Start or recover

```sh
cd ~/osx-workspace/osx-kvm
./run_vm.sh                  # Reims, writes to the existing macOS disk
./run_vm_reims.sh --direct   # same Reims launch path
./run_vm_reims.sh --test     # copy-on-write overlay, leaves the original disk read-only
./run_vm_reims.sh --tune-test # separate persistent overlay for tuning trials
./run_vm_reims.sh --cpu-test  # separate overlay for CPU/XSAVE diagnostics
./run_vm.sh --svga           # stock QEMU / VMware SVGA recovery, uses the same macOS disk
```

Run only one VM at a time. Shut down from the Apple menu before changing modes; closing the Reims window is equivalent to cutting power. Direct or recovery boots can invalidate older overlays; the launcher refuses a changed backing disk. Overlays are not merged automatically. Do not discard an overlay that contains work you need.

If `reims/default-installation` names an existing local trial ID, normal Reims boots use that installation's disk and NVRAM instead of opening `mac_hdd_ng.img` for writing. The named disk is no longer available for tuning trials. `--svga` also uses the selected disk, with its own firmware settings. Do not use legacy boot scripts that write to `mac_hdd_ng.img` while it backs the selected installation.

OpenCore's default Reims image, `reims/opencore-macintosh.qcow2`, scans APFS only, hides auxiliary entries and does not force the picker. The EFI entry on the bootloader disk is not offered before Macintosh HD. The original EFI and firmware files are unchanged. For maintenance involving non-APFS boot entries, use `REIMS_VM_BOOT_PICKER=full` with the original Reims EFI or start the stock SVGA recovery launcher.

## Defaults and overrides

| Setting | Default | Overrides and caveats |
| --- | --- | --- |
| CPU | `zen4`: Skylake-compatible CPUID under KVM, 6 cores / 12 threads, with VAES, VPCLMULQDQ, GFNI, SHA-NI, CLFLUSHOPT, CLWB, RDPID, UMIP, PKU and 1 GiB page support. No forced TSC frequency. | `REIMS_VM_CPU=skylake` restores the original mask. `REIMS_VM_CPUS=8` tests 4 cores / 8 threads pinned to host CPUs 4–11; `REIMS_VM_CPUS=6` disables guest SMT. `host` and `amd-vanilla` did not reach the desktop and are limited to overlays; the AMD Vanilla EFI requires six guest cores. |
| XSAVE | Reims `x-avx512-xstate=on`; apps still see no AVX-512. | `REIMS_VM_XSTATE=off` for unsupported kernels or troubleshooting. |
| Pinning | Guest vCPUs on host CPUs 4–15; QEMU main and disk IOThread on 2–3. | Verified via QMP plus Linux affinity. `REIMS_VM_PIN=off` disables it. GPU workers are not pinned to the IO core. |
| System disk | `virtio-blk-pci` with `iothread=io0`; OpenCore stays on SATA. | `REIMS_VM_STORAGE=nvme` restores the previous controller. |
| Network | VirtIO NIC with `passt`, retaining MAC `52:54:00:c9:18:27`. SSH only on `127.0.0.1:2222`. | `REIMS_VM_NIC=vmxnet3 ./run_vm.sh` restores the old NIC on the next boot. `REIMS_VM_NETWORK=slirp` and `REIMS_VM_SSH_PORT` are also available. Reims ships a local, signature-verified Arch `passt` binary in `reims/bin`; no bridge or host firewall change. |
| Memory | 5 GiB; unlocked; shared memfd allocated on demand. | `REIMS_VM_RAM_MIB` sets memory size; `REIMS_VM_MEM_LOCK` and `REIMS_VM_CPU_PM` remain off by default. Preallocation is off by default and only runs when explicitly requested with `REIMS_VM_RAM_PREALLOC=on` or `auto`. |
| Display | Direct launch targets 1920×1080 at 60 Hz with host VRR; unmanaged launch starts at 1440×900 logical units. No keyboard/mouse capture by default. | `REIMS_VM_RESOLUTION` uses host logical pixels. With VRR the fixed guest refresh field may be blank; CoreVideo reports the nominal refresh. |
| Audio | VirtIO Sound playback through PipeWire. The host microphone is not exposed by default. | `REIMS_VM_AUDIO_INPUT=on` adds the separate capture device; microphone capture is unverified. `REIMS_VM_AUDIO_DEVICE=none` mutes the guest or `hda` selects the old controller. |
| KVM halt polling | Normal direct launch requests `4000000` ns (4 ms) and restores the previous host value after QEMU exits. This tuning is host-wide while active. | Linux sudo authorization is needed if the value differs. If authorization is unavailable, the launcher warns and boots with the current value. Use `REIMS_VM_HALT_POLL_NS=off` to leave the host untouched. |
| Shared clipboard | Bidirectional text between Linux and macOS after graphical login, including the `halt-poll` and other named tuning profiles. | `REIMS_VM_CLIPBOARD=off` disables it, including for automated trials. The audio sandbox defaults to `off`. Logs: `reims/clipboard.log` or `reims/trial-<id>-clipboard.log`. Requires GNOME/XWayland, GTK 3/PyGObject, and the VM's trusted SSH host key. |

The experimental AMD EFI uses upstream AMD Vanilla at `eaf52ef292abf4ebec899df6d48626569ba50cc6`: `ProvideCurrentCpuInfo=true`, installed Zen 4 IOPCIFamily patch, six physical cores encoded for each kernel range, and only upstream's default PAT patch. It is separate from the normal EFI; Shaneee PAT and GPU/USB-controller passthrough were not enabled.

The [performance plan](plans/2026-11-25-reims-performance-plan.md) preserves both source notes, records measured host constraints, and orders the remaining A/B trials.

## Performance trials — one entry point

`./run_vm.sh` boots the normal macOS disk and targets 1920×1080 at 60 Hz. On the built-in GNOME/Mutter monitor it temporarily switches the host to its **60 Hz VRR** mode at the original host resolution, then restores the previous host mode when QEMU exits. Other VM settings are preserved. `REIMS_VM_DISPLAY_MODE=unchanged ./run_vm.sh` bypasses monitor management (use it for other desktops or multiple monitors). The host may blink briefly when its refresh switches; normal launch never runs a frame probe.

Use the same launcher for experiments, one at a time. The launcher never writes trial changes to the original macOS disk, and never reuses a stale overlay. `--id NAME` creates a separately named overlay and local logs/NVRAM without deleting old trials. Shut down each trial from macOS before launching the next.

```sh
./run_vm.sh --tune status                 # host headroom, power, and live VM state
./run_vm.sh --tune status --sample-io 6    # read-only: cgroup I/O stalls and backing-device activity
./run_vm.sh --tune --help
./run_vm.sh --tune baseline               # 12 vCPUs, VirtIO/passt, baseline display
./run_vm.sh --tune cpu8                   # changes only the vCPU count/topology
./run_vm.sh --tune 1080p60                # target 1080p, temporary fixed host refresh
./run_vm.sh --tune measure                # in a second terminal: guest mode + three small-window frame probes
./run_vm.sh --tune measure --cpu          # also run a small, fixed CPU throughput workload
./run_vm.sh --tune cpu-check --runs 3     # in a second terminal: CPU only, no graphics probe
./run_vm.sh --tune storage-check          # in a second terminal: 32 MiB write/fsync/SHA-256, no display change
./run_vm.sh --tune virtio-audio-sandbox   # separate overlay, private PipeWire null sink, no guest audio input
./run_vm.sh --tune audio-check            # in a second terminal: verify playback into that sink
./run_vm.sh --tune smc-check              # diskless: AppleSMC key enumeration and compiler/cache paths
```

- Display comparisons: `1080p120`, `1080p60` (fixed refresh), `1080p60-vrr` (same display policy as the normal launch), `1200p60`, `large120`, `large60`, `native120`. The large target is 2560×1600; native targets 3200×2000. Display trials require a single built-in GNOME/Mutter monitor. A refresh switch is reverted when the launcher exits cleanly. Do not kill the launcher with `SIGKILL`; if interrupted externally, reselect the previous mode in GNOME Displays. Verify actual guest pixels and refresh rather than assuming the window target was met.
- `1080p60-vrr-cpu8` matches the `1080p60-vrr` tuning profile except for using eight vCPUs instead of twelve. The default `measure` probe uses a small guest window with muted color variation; `measure --fullscreen` opts in to the original changing-color probe. Keep the VM visible to avoid occluded-window samples. Windowed and full-screen probe numbers are not directly comparable.
- Independent trials: `scope` (separate user scope, `CPUWeight=100`), `prealloc`, `virtio-net`, `vmxnet3-net`, `no-audio`, `virtio-audio`, `nvme` (no discard). VirtIO networking and VirtIO playback are now the defaults; the named `virtio-audio` trial additionally exposes the host's sound input.
- `storage-check` requires a running named trial and working SSH. It writes a temporary file inside the guest, flushes and verifies it, and removes it on exit. It is an integrity smoke test, not a disk speed measurement.
- `cpu-check` requires a running named trial and working SSH. It warms up, then hashes the same number of in-memory zero streams under each vCPU configuration. It does not draw windows or write guest files. Compare `baseline` and `cpu8` one at a time with the same RAM setting. This is a throughput check for one workload, not an application benchmark.
- The audio sandbox uses `pactl`, `pw-dump` and `parecord` with PipeWire. `audio-check` verifies the live QEMU route with digital silence before sending a test tone to a private virtual sink, then checks that sink's monitor. It does not record the physical microphone or target physical speakers. Shut down the trial normally to remove the sink. This tests the VirtIO playback path, not guest microphone input.
- `smc-check` exercises the selected QEMU's emulated AppleSMC device without booting macOS. It checks enumeration, past-the-end handling, and recovery; it also checks whether the adjacent compiler helper is executable and whether the cache directory exists. `REIMS_VM_BUILD=generic` checks the fallback build. This does not benchmark pipeline compilation.
- Host-wide trials: `./run_vm.sh --tune gpu-high` and `./run_vm.sh --tune halt-poll` (4 ms). The trial profiles require AC and Linux sudo authorization. Run them from your local terminal for the standard hidden sudo prompt; a headless launch requires noninteractive authorization. QEMU stays unprivileged and the original setting is restored when the trial closes. GPU DPM high is still opt-in; only the normal direct launch requests 4 ms halt polling by default. Other named trial profiles do not override the host's polling value.
- Trial memory defaults to 5120 MiB. With limited headroom, set `REIMS_VM_RAM_MIB=3072` consistently for both sides of an A/B run. The preallocation trial is skipped by request; explicit preallocation still requires guest RAM plus 2 GiB of available host memory. New trials reserve 5 GiB of disk headroom at startup. High host I/O pressure makes timings unsuitable for choosing a default.

## Physical iPhone or iPad for Xcode

To enable automatic passthrough, connect the device and run `python3 ios_usb.py remember` (add `--port` if several are connected). Regular `./run_vm.sh` and named `--tune` launches then use QEMU's native USB hotplug and reconnect on the remembered port, even if the phone is unplugged at VM startup. Raw test launches, the isolated audio sandbox and `--svga` do not take the phone. The local selection stores only the Linux port and Apple USB product ID, not a serial number: use the same physical port and don't put another device with the same USB product ID there. To change ports, run `remember` again and restart the VM; to opt out, use `REIMS_VM_IOS_USB=off ./run_vm.sh` or `python3 ios_usb.py forget` for future launches.

When automatic passthrough is enabled, the launcher temporarily stops and runtime-masks the Linux `usbmuxd` service, if present, to prevent it from claiming iOS devices. This temporarily disables Linux iOS syncing for the entire VM session. It restores the service on exit if it changed it and does not touch an existing inactive mask. Authorize sudo in the launch terminal if needed; if authorization fails, macOS still boots without the phone. QEMU itself runs unprivileged and needs USB access through the host's existing seat/udev permissions.

To attach manually to a VM already running, unlock the phone and unmount its file/photo mounts on Linux if they opened. If Linux is using it, release it first:

```sh
sudo systemctl mask --runtime --now usbmuxd.service
python3 ios_usb.py attach        # or add --port 1-1 if several Apple devices are connected
python3 ios_usb.py status
```

In macOS, open Xcode's Devices and Simulators and accept **Trust This Computer** on the phone if prompted. Enable Developer Mode if Xcode requests it. To return the phone to Linux, shut down the managed VM. If you set a mask manually, detach it first (if the VM is still running), then unmask and start `usbmuxd`, and replug if it does not reappear:

```sh
python3 ios_usb.py detach
sudo systemctl unmask --runtime usbmuxd.service
sudo systemctl start usbmuxd.service
```

## Build and verify

Reims revision: `f1c518d312f75715c73dbc2a4ca1f6ebca1b12f9`; QEMU submodule: `0c0ac356981eb48c514006ffb4b14b6fb6b6b339`. `cargo xtask dist --platform vulkan` builds the library. `./build_reims_qemu.sh` builds the x86-64 KVM application with `passt` support. `python3 prepare_reims_opencore.py` builds the APFS-only EFI from the existing OpenCore image and checks all three injected driver bundles. It refuses to replace an existing generated image. Pre-tuning files are in `reims/backup-pre-tuning.tPqGIM/`.

Both launchers use the build in `reims/bin-zen4/` by default. `./build_reims_zen4.sh` builds QEMU with `-march=znver4 -mtune=znver4 -O3` and LTO, and Rust/Metal-to-Vulkan with `-C target-cpu=znver4`, release opt-level 3 and ThinLTO. The same Rust flags apply to `reims-vgpu-compile`. The previous build is available with `REIMS_VM_BUILD=generic`.

The Zen 4 CPUID additions were verified with `checks/verify_zen4_guest.c`. The upstream `xstate_sigproof` also passed. Advertising AVX-512 in guest CPUID caused a **reproducible register-state failure**: RgfxGate deliberately skips the route when it sees AVX512F, and XNU then uses Intel's XSAVE offsets on an AMD layout. The test booted but lost `k3` across a signal and returned incorrect ZMM/opmask state. Leave `zen4-avx512` confined to `--cpu-test`. Linux host binaries can use native AVX-512 without this XNU restriction.

The `host` trial reached XNU and early userspace but not the desktop. The separate AMD Vanilla isolation EFI still stalled after handoff to XNU with Graft, ReimsGraphics and RgfxGate all disabled. These are boot compatibility failures, not evidence of a Reims kext crash; the exact AMD Vanilla failure point was not captured. Working-mode tests and failed traces are in `reims/`.

Logs: `reims/qemu.log`, `reims/serial.log`, `reims/pinning.log`. QMP: `reims/qmp.sock`. The verification launch uses the user service `macos-reims.service` and can be shut down from the Apple menu.

```sh
ssh -p 2222 -l "${REIMS_VM_SSH_USER:-$USER}" 127.0.0.1 'xcrun swift -' < checks/verify_metal.swift
python3 checks/test_launcher.py
```

Verified on macOS 26.7 (25G229): OpenCore booted Macintosh HD without input on a cold start and after a guest-initiated reboot (different boot session UUID, Finder running). KVM, the active Apple VirtIO block driver, a 32 MiB filesystem write/read, registered `io0`, all vCPU/IOThread affinities, Reims XSAVE promotions, Metal 3, and all 16 GPU output values passed. `passt` passed loopback SSH and outbound IPv4 HTTPS. No performance gain is claimed without a controlled benchmark. The original disk stayed read-only during all tuning trials.
