#!/usr/bin/env bash
set -e

REPO_PATH=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
cd "$REPO_PATH"

# Keep both normal entry points on the same tested Reims configuration.
# Stock QEMU/SVGA remains explicitly available for recovery.
if (( $# == 0 )); then set -- --direct; fi
case $1 in
  --tune) shift; exec /usr/bin/python3 "$REPO_PATH/reims_tune.py" "$@" ;;
  --help|-h)
    printf '%s\n' 'Usage: ./run_vm.sh [--direct | --test | --tune-test | --cpu-test | --svga]' '       ./run_vm.sh --tune --help  # isolated performance trials and diagnostics'; exit ;;
  --svga) shift; if (( $# )); then printf 'Usage: %s --svga\n' "$0" >&2; exit 2; fi ;;
  *) exec "$REPO_PATH/run_vm_reims.sh" "$@" ;;
esac
exec 9>"$REPO_PATH/reims/launch.lock"
flock -n 9 || { printf 'A macOS VM is already running.\n' >&2; exit 1; }
source "$REPO_PATH/reims_local.sh"
load_reims_osk "$REPO_PATH/reims"
select_reims_installation "$REPO_PATH"

rm -f "$REPO_PATH/qemu-monitor.sock" "$REPO_PATH/qemu-qmp.sock"
# Preserve UEFI/NVRAM across boots (the old unconditional copy erased saved variables).
if [[ ! -f "$REPO_PATH/OVMF_VARS-current.fd" ]]; then
  cp -f "$REPO_PATH/OVMF_VARS-1920x1080.fd" "$REPO_PATH/OVMF_VARS-current.fd"
fi

MY_OPTIONS="+ssse3,+sse4.2,+popcnt,+avx,+avx2,+fma,+bmi1,+bmi2,+movbe,+aes,+xsave,+xsaveopt,check"
ALLOCATED_RAM="8192"
CPU_SOCKETS="1"
CPU_CORES="6"
CPU_THREADS="12"

args=(
  -enable-kvm
  -m "$ALLOCATED_RAM"
  -cpu Skylake-Client,-hle,-rtm,-pcid,kvm=on,vendor=GenuineIntel,+invtsc,vmware-cpuid-freq=on,tsc-frequency=3800000000,"$MY_OPTIONS"
  -machine q35
  -global kvm-pit.lost_tick_policy=discard
  -device qemu-xhci,id=xhci
  -device usb-tablet,bus=xhci.0
  -device usb-kbd,bus=xhci.0
  -smp cpus="$CPU_THREADS",maxcpus="$CPU_THREADS",sockets="$CPU_SOCKETS",cores="$CPU_CORES",threads=2

  -device usb-ehci,id=ehci
  -device "isa-applesmc,osk=$reims_osk"
  -drive if=pflash,format=raw,readonly=on,file="$REPO_PATH/OVMF_CODE_4M.fd"
  -drive if=pflash,format=raw,file="$REPO_PATH/OVMF_VARS-current.fd"
  -smbios type=2
  -device ich9-intel-hda
  -device hda-duplex
  -device ich9-ahci,id=sata
  -drive id=OpenCoreBoot,if=none,snapshot=on,format=qcow2,file="$REPO_PATH/OpenCore/OpenCore_updated.qcow2"
  -device ide-hd,bus=sata.2,drive=OpenCoreBoot
  -drive id=MacHDD,if=none,file="$primary_disk",format=qcow2,cache=writeback,discard=unmap,aio=threads
  -device nvme,serial=nvme-110g,drive=MacHDD
  -netdev user,id=net0,hostfwd=tcp:127.0.0.1:2222-:22 -device vmxnet3,netdev=net0,id=net0,mac=52:54:00:c9:18:27
  -device vmware-svga,vgamem_mb=256
  -display gtk
  -vnc 127.0.0.1:1
  -serial "file:$REPO_PATH/reims/svga-serial.log"
  -monitor unix:"$REPO_PATH/qemu-monitor.sock",server,nowait
  -qmp unix:"$REPO_PATH/qemu-qmp.sock",server,nowait
)

if [[ -x "$REPO_PATH/../vm_supervisor.sh" ]]; then ("$REPO_PATH/../vm_supervisor.sh") 9>&- & fi
echo "Starting stock QEMU/SVGA recovery mode..."
exec qemu-system-x86_64 "${args[@]}"
