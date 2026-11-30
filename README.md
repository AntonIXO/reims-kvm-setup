# Reims macOS on KVM — Ryzen 7840HS / Radeon 780M

A source-only snapshot of the tested setup for an existing macOS Tahoe guest. The main entry point is `./run_vm.sh`. No VM images, firmware state, OSK, credentials, build products, or machine logs are included.

- [Reproduction guide](REIMS-SETUP.md) — prerequisites, upstream revisions, local VM assets, and first safe boot.
- [Launcher and recovery](REIMS.md) — defaults, configuration switches, diagnostics, and rollback.
- [Example configuration](configs/reims.env.example) — 12 vCPUs, Zen 4 build, 1080p/60 Hz VRR, VirtIO with PipeWire playback and `passt`, and session-scoped 4 ms halt polling.
- [Performance plan and results](plans/2026-11-25-reims-performance-plan.md) — what worked, what was skipped, and what remains unmeasured.
- `checks/` — regression tests and reproducible guest probes.
- `docs/` — reference notes on earlier QEMU tuning, Wayland clipboard and iPhone debugging, and macOS/Xcode debloating. Use [REIMS.md](REIMS.md) for the current launcher defaults.
- [`guest/apply_optimizations.sh`](guest/apply_optimizations.sh) — optional user-level macOS desktop tweaks. Review before running in the guest; it disables the idle screensaver and restarts desktop services.

Run `python3 checks/test_launcher.py` for checks that do not open a guest disk or change privileged host state. Use the reproduction guide before running a VM from this checkout.
