#!/usr/bin/env bash
# Boot the existing macOS installation with Reims on AMD RADV.
set -euo pipefail
umask 077
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
vm=$PWD
state=$vm/reims
build=$vm/../reims-vgpu
if [[ $# == 1 && $1 == --direct && -z ${REIMS_VM_LOCK_FD:-} ]]; then
  case ${REIMS_VM_DISPLAY_MODE:-1080p60-vrr} in
    1080p60-vrr|unchanged) exec /usr/bin/python3 "$vm/reims_tune.py" --launch-direct ;;
    *) printf 'Use REIMS_VM_DISPLAY_MODE=1080p60-vrr or unchanged.\n' >&2; exit 2 ;;
  esac
fi
bin_dir=$state/bin
case ${REIMS_VM_BUILD:-zen4} in
  generic) ;;
  zen4) bin_dir=$state/bin-zen4 ;;
  *) printf 'Use REIMS_VM_BUILD=generic or zen4.\n' >&2; exit 2 ;;
esac
qemu=$bin_dir/qemu-system-x86_64
base=$vm/mac_hdd_ng.img
ram=${REIMS_VM_RAM_MIB:-5120}
cpus=${REIMS_VM_CPUS:-12}
cpu_mode=${REIMS_VM_CPU:-zen4}
ram_prealloc=${REIMS_VM_RAM_PREALLOC:-off}
storage=${REIMS_VM_STORAGE:-virtio}
network=${REIMS_VM_NETWORK:-passt}
nic=${REIMS_VM_NIC:-virtio}
audio_device=${REIMS_VM_AUDIO_DEVICE:-virtio}
audio_input=${REIMS_VM_AUDIO_INPUT:-off}
res=${REIMS_VM_RESOLUTION:-1440x900}
ssh_port=${REIMS_VM_SSH_PORT:-2222}
mode=${1:---test}
case "$mode" in
  --test|--tune-test|--cpu-test|--direct) ;;
  --help|-h) printf 'Usage: %s [--test | --tune-test | --cpu-test | --direct]\n--test boots the existing installation in a separate persistent overlay (default for this script).\n--tune-test and --cpu-test use different persistent overlays for trials.\n--direct boots the configured default macOS disk writable; shut down other modes first.\n' "$0"; exit ;;
  *) printf 'Unknown option: %s\n' "$mode" >&2; exit 2 ;;
esac
if (( $# > 1 )); then printf 'Expected at most one option\n' >&2; exit 2; fi
trial=${REIMS_VM_TRIAL_ID:-}
if [[ -n $trial && ( $mode != --tune-test || ! $trial =~ ^[a-zA-Z0-9][a-zA-Z0-9_-]{0,47}$ ) ]]; then
  printf 'A trial ID is only allowed with --tune-test (letters, numbers, hyphens and underscores).\n' >&2; exit 2
fi
case $nic in
  vmxnet3) ;;
  virtio) nic=virtio-net-pci ;;
  *) printf 'Use REIMS_VM_NIC=vmxnet3 or virtio.\n' >&2; exit 2 ;;
esac
audio_args=()
[[ $audio_input == on || $audio_input == off ]] || { printf 'Use REIMS_VM_AUDIO_INPUT=on or off.\n' >&2; exit 2; }
case $audio_device in
  none) ;;
  hda) audio_args=(-audiodev "${REIMS_VM_AUDIO:-none},id=hostaudio" -device ich9-intel-hda -device hda-duplex,audiodev=hostaudio) ;;
  virtio)
    audio_args=(-audiodev "${REIMS_VM_AUDIO:-pipewire},id=hostaudio" -device virtio-sound-pci,id=audio,addr=0x7,audiodev=hostaudio,streams=1)
    if [[ $audio_input == on ]]; then audio_args+=(-device virtio-sound-pci,id=audioin,addr=0x8,audiodev=hostaudio,streams=1,input-streams=1); fi ;;
  virtio-sandbox)
    sink=${REIMS_VM_AUDIO_TEST_SINK:-}
    [[ $mode == --tune-test && -n $trial && $sink =~ ^reims_audio_test_[a-f0-9]{12}$ ]] || { printf 'Use run_vm.sh --tune virtio-audio-sandbox.\n' >&2; exit 2; }
    pactl list short sinks | cut -f2 | grep -Fx "$sink" >/dev/null || { printf 'The private audio test sink is missing.\n' >&2; exit 1; }
    audio_args=(-audiodev "pipewire,id=hostaudio,out.name=$sink" -device virtio-sound-pci,id=audio,addr=0x7,audiodev=hostaudio,streams=1) ;;
  *) printf 'Use REIMS_VM_AUDIO_DEVICE=hda, none or virtio (or the isolated audio sandbox profile).\n' >&2; exit 2 ;;
esac
if [[ ! $ram =~ ^[1-9][0-9]+$ || ! $cpus =~ ^[1-9][0-9]*$ || ! $res =~ ^[1-9][0-9]*x[1-9][0-9]*$ || ! $ssh_port =~ ^[1-9][0-9]{0,4}$ ]] || (( ssh_port > 65535 )); then
  printf 'Invalid REIMS_VM_RAM_MIB, REIMS_VM_CPUS, REIMS_VM_RESOLUTION, or REIMS_VM_SSH_PORT\n' >&2
  exit 2
fi
case $cpus in
  6) guest_cores=6; guest_threads=1 ;;
  8) guest_cores=4; guest_threads=2 ;;
  12) guest_cores=6; guest_threads=2 ;;
  *) printf 'Use 6, 8 or 12 vCPUs.\n' >&2; exit 2 ;;
esac
if [[ $cpu_mode == amd-vanilla && $guest_cores != 6 ]]; then
  printf 'The experimental AMD Vanilla EFI has a six-core patch; use 6 or 12 vCPUs.\n' >&2
  exit 2
fi
ram_backend="memory-backend-memfd,id=ram,size=${ram}M,share=on"
case $ram_prealloc in
  off) ;;
  auto|on)
    available=$(awk '/^MemAvailable:/{print $2; exit}' /proc/meminfo)
    required=$(( ram + 2048 ))
    if (( available >= required * 1024 )); then
      ram_backend+=",prealloc=on,prealloc-threads=$cpus"
    elif [[ $ram_prealloc == on ]]; then
      printf 'RAM preallocation needs %s MiB available; only %s MiB available. Not starting.\n' "$required" "$(( available / 1024 ))" >&2
      exit 1
    else
      printf 'Skipping RAM preallocation: %s MiB available, %s MiB needed.\n' "$(( available / 1024 ))" "$required" >&2
    fi
    ;;
  *) printf 'Use REIMS_VM_RAM_PREALLOC=auto, on or off.\n' >&2; exit 2 ;;
esac
for f in "$qemu" "$bin_dir/reims-vgpu-compile" "$state/opencore-macintosh.qcow2" "$state/OVMF_VARS.fd" "$base" "$build/firmware/prebuilt/ReimsGraphics.rom"; do
  if [[ ! -f $f ]]; then printf 'Missing required file: %s\n' "$f" >&2; exit 1; fi
done
for d in /dev/kvm /dev/udmabuf; do
  if [[ ! -r $d || ! -w $d ]]; then printf 'Read/write permission required: %s\n' "$d" >&2; exit 1; fi
done
if [[ -z ${DISPLAY:-}${WAYLAND_DISPLAY:-} ]]; then printf 'Launch from your graphical desktop session.\n' >&2; exit 1; fi
inherited_lock=${REIMS_VM_LOCK_FD:-}
unset REIMS_VM_LOCK_FD
if [[ -n $inherited_lock ]]; then
  if [[ ! $inherited_lock =~ ^[0-9]+$ || ! /proc/$$/fd/$inherited_lock -ef $state/launch.lock ]]; then
    printf 'Invalid inherited VM lock.\n' >&2; exit 1
  fi
  if [[ $inherited_lock != 9 ]]; then
    exec 9<&"$inherited_lock"
    exec {inherited_lock}<&-
  fi
else
  exec 9>"$state/launch.lock"
fi
if ! flock -n 9; then printf 'This Reims VM is already running.\n' >&2; exit 1; fi
source "$vm/reims_local.sh"
load_reims_osk "$state"
select_reims_installation "$vm"
# Fail if the original is open for writing by the stock QEMU; QEMU takes its own locks again on start.
qemu-img info -f qcow2 "$base" >/dev/null
vars=$primary_vars
disk=$primary_disk
if [[ $mode != --direct ]]; then
  label=test
  [[ $mode != --tune-test ]] || label=tuned-test
  [[ $mode != --cpu-test ]] || label=cpu-test
  if [[ -n $trial ]]; then
    label=trial-$trial
    free_kib=$(df -Pk -- "$state" | awk 'END{print $4}')
    if (( free_kib < 5 * 1024 * 1024 )); then
      printf 'Not starting a trial: less than 5 GiB available for overlay growth.\n' >&2; exit 1
    fi
  fi
  disk=$state/$label-disk.qcow2
  vars=$state/$label-vars.fd
  if [[ $disk -ef $primary_disk ]]; then
    printf 'This disk is the default macOS installation. Use ./run_vm.sh or pick another trial ID.\n' >&2
    exit 1
  fi
  stamp=$state/$label-base-stat
  [[ $label != test ]] || stamp=$state/base-stat-at-setup
  base_stamp=$(stat -c '%y|%s|%i' -- "$base")
  if [[ ! -e $disk ]]; then
    qemu-img create -f qcow2 -F qcow2 -b "$base" "$disk"
    printf '%s\n' "$base_stamp" > "$stamp"
  fi
  if [[ ! -f $stamp || $(<"$stamp") != "$base_stamp" ]]; then
    printf 'The base disk changed after the test overlay was created. Refusing to open the stale overlay.\n' >&2
    exit 1
  fi
  if [[ ! -e $vars ]]; then cp -- "$state/OVMF_VARS.fd" "$vars"; fi
fi
log_prefix=$state/
[[ -z $trial ]] || log_prefix=$state/trial-$trial-
rm -f -- "$state/qmp.sock"
unset REIMS_VGPU_WINDOW
export TMPDIR=${TMPDIR:-$HOME/.hermes/cache/scratch}
mkdir -p -- "$TMPDIR"
export VK_DRIVER_FILES=${REIMS_VK_DRIVER_FILES:-/usr/share/vulkan/icd.d/radeon_icd.x86_64.json}
export MESA_VK_DEVICE_SELECT=1002:15bf
export REIMS_VGPU_LOG=${REIMS_VGPU_LOG:-info}
export REIMS_VGPU_WINDOW_CAPTURE=${REIMS_VGPU_WINDOW_CAPTURE:-0}
opencore=$state/opencore-macintosh.qcow2
case ${REIMS_VM_BOOT_PICKER:-apfs} in
  apfs) ;;
  full) opencore=$state/opencore.qcow2 ;;
  *) printf 'Use REIMS_VM_BOOT_PICKER=apfs or full.\n' >&2; exit 2 ;;
esac
skylake='Skylake-Client-noTSX-IBRS,-pcid,vendor=GenuineIntel,kvm=on,+invtsc,vmware-cpuid-freq=on'
zen4_extra='clflushopt=on,clwb=on,sha-ni=on,gfni=on,vaes=on,vpclmulqdq=on,rdpid=on,umip=on,pdpe1gb=on,pku=on'
avx512_extra='avx512f=on,avx512dq=on,avx512cd=on,avx512bw=on,avx512vl=on,avx512ifma=on,avx512vbmi=on,avx512vbmi2=on,avx512vnni=on,avx512bitalg=on,avx512-vpopcntdq=on,avx512-bf16=on'
xstate=off
case $cpu_mode in
  host)
    [[ $mode == --cpu-test || $mode == --tune-test ]] || { printf 'Host CPU is limited to a tuning overlay.\n' >&2; exit 2; }
    cpu='host,vendor=GenuineIntel,family=6,model=94,stepping=3,pmu=off,topoext=off,svm=off,kvm=on,+invtsc,vmware-cpuid-freq=on,-avx512f'
    ;;
  amd-vanilla)
    [[ ( $mode == --cpu-test || $mode == --tune-test ) && -f $state/amd-vanilla.qcow2 ]] || { printf 'AMD Vanilla is experimental and requires a tuning overlay.\n' >&2; exit 2; }
    opencore=$state/amd-vanilla.qcow2
    cpu='host,vendor=AuthenticAMD,pmu=off,svm=off,kvm=on,+invtsc,vmware-cpuid-freq=on,-avx512f'
    ;;
  skylake) cpu=$skylake; xstate=on ;;
  zen4) cpu="$skylake,$zen4_extra,enforce=on"; xstate=on ;;
  zen4-avx512)
    [[ $mode == --cpu-test && ${REIMS_VM_XSTATE:-on} == on ]] || { printf 'Advertised AVX-512 requires --cpu-test and Reims XSAVE.\n' >&2; exit 2; }
    cpu="$skylake,$zen4_extra,$avx512_extra,enforce=on"; xstate=on
    ;;
  *) printf 'Use REIMS_VM_CPU=zen4, skylake, host, amd-vanilla, or zen4-avx512.\n' >&2; exit 2 ;;
esac
if [[ ${REIMS_VM_XSTATE:-$xstate} == on ]]; then cpu+=',x-avx512-xstate=on'; fi
if [[ ${REIMS_VM_NO_REIMS_KEXTS:-off} == on ]]; then
  [[ $cpu_mode == amd-vanilla && $mode == --cpu-test && -f $state/amd-vanilla-no-reims.qcow2 ]] || { printf 'Kext isolation requires the AMD Vanilla CPU overlay.\n' >&2; exit 2; }
  opencore=$state/amd-vanilla-no-reims.qcow2
fi
cpu_diag=()
if [[ ${REIMS_VM_CPU_TRACE:-off} == on ]]; then
  [[ $mode == --cpu-test ]] || { printf 'CPU tracing requires --cpu-test.\n' >&2; exit 2; }
  cpu_diag=(-no-reboot -d cpu_reset,guest_errors -D "$state/cpu-trace.log")
fi
disk_args=(-drive "id=MacHDD,if=none,file=$disk,format=qcow2,cache=writeback,aio=threads")
case $storage in
  virtio) disk_args+=(-object iothread,id=io0 -device virtio-blk-pci,id=macdisk,drive=MacHDD,addr=0x6,iothread=io0,num-queues=1,discard=off) ;;
  nvme) disk_args+=(-device nvme,serial=nvme-110g,drive=MacHDD,addr=0xa) ;;
  *) printf 'Use REIMS_VM_STORAGE=virtio or nvme.\n' >&2; exit 2 ;;
esac
case $network in
  passt)
    passt_path=$state/bin/passt
    [[ -x $passt_path ]] || passt_path=$(command -v passt) || { printf 'Install passt or use REIMS_VM_NETWORK=slirp.\n' >&2; exit 1; }
    net_args=(-netdev "$(python3 -c 'import json,sys; print(json.dumps({"type":"passt","id":"net0","path":sys.argv[1],"tcp-ports":[{"str":f"127.0.0.1/{sys.argv[2]}:22"}],"udp-ports":[{"str":"none"}]}))' "$passt_path" "$ssh_port")") ;;
  slirp) net_args=(-netdev "user,id=net0,hostfwd=tcp:127.0.0.1:$ssh_port-:22") ;;
  *) printf 'Use REIMS_VM_NETWORK=passt or slirp.\n' >&2; exit 2 ;;
esac
overcommit=()
oc_settings=()
for flag in MEM_LOCK CPU_PM; do
  var=REIMS_VM_$flag
  [[ ${!var:-off} = off || ${!var} = on ]] || { printf 'Use %s=on or off.\n' "$var" >&2; exit 2; }
done
if [[ ${REIMS_VM_MEM_LOCK:-off} == on ]]; then
  available=$(awk '/^MemAvailable:/{print $2}' /proc/meminfo)
  limit=$(ulimit -l)
  if (( available < (ram + 2048) * 1024 )) || [[ $limit != unlimited ]]; then
    printf 'mem-lock needs unlimited RLIMIT_MEMLOCK and at least %s MiB available RAM; not starting.\n' "$(( ram + 2048 ))" >&2
    exit 1
  fi
  oc_settings+=(mem-lock=on)
fi
if [[ ${REIMS_VM_CPU_PM:-off} == on ]]; then oc_settings+=(cpu-pm=on); fi
if (( ${#oc_settings[@]} )); then overcommit=(-overcommit "$(IFS=,; printf '%s' "${oc_settings[*]}")"); fi
args=(
  -name macOS-Reims
  -L /usr/share/qemu
  -machine q35,memory-backend=ram,dump-guest-core=off,max-ram-below-4g=1G
  -accel kvm -m "${ram}M" -object "$ram_backend"
  -cpu "$cpu"
  "${cpu_diag[@]}"
  -smp "cpus=$cpus,maxcpus=$cpus,sockets=1,cores=$guest_cores,threads=$guest_threads"
  "${overcommit[@]}"
  -global kvm-pit.lost_tick_policy=discard
  -global ICH9-LPC.acpi-pci-hotplug-with-bridge-support=off
  -global ICH9-LPC.disable_s3=1
  -device "isa-applesmc,osk=$reims_osk"
  -drive "if=pflash,format=raw,readonly=on,file=$vm/OVMF_CODE_4M.fd"
  -drive "if=pflash,format=raw,file=$vars"
  -smbios type=2
  -device ich9-ahci,id=sata,addr=0x2
  -drive "id=OpenCoreBoot,if=none,snapshot=on,format=qcow2,file=$opencore"
  -device ide-hd,bus=sata.2,drive=OpenCoreBoot,bootindex=1
  "${disk_args[@]}"
  "${net_args[@]}"
  -device "$nic,netdev=net0,id=net0,mac=52:54:00:c9:18:27,addr=0x3"
  -vga none -display none
  -device "reims-graphics-pci,id=gfx,bus=pcie.0,addr=0x4,romfile=$build/firmware/prebuilt/ReimsGraphics.rom,resolution=$res"
  -device qemu-xhci,id=xhci,addr=0x5,conditional-intr-mapping=on,p2=7,p3=7
  -device usb-tablet,bus=xhci.0 -device usb-kbd,bus=xhci.0
  "${audio_args[@]}"
  -serial "file:${log_prefix}serial.log"
  -qmp "unix:$state/qmp.sock,server=on,wait=off"
)
# Added only by the managed launcher after reserving the selected device's USB path.
if [[ -n $inherited_lock && -n ${_REIMS_IOS_USB_DEVICE:-} ]]; then
  args+=(-device "$_REIMS_IOS_USB_DEVICE")
fi
unset _REIMS_IOS_USB_DEVICE
printf 'Launching existing macOS (%s) with Reims on Radeon; log: %sqemu.log\n' "$mode" "$log_prefix"
if [[ ${REIMS_VM_PIN:-on} == on ]]; then
  python3 "$vm/pin_reims.py" "$$" "$state/qmp.sock" 9>&- >"${log_prefix}pinning.log" 2>&1 &
fi
if [[ ${REIMS_VM_CLIPBOARD:-on} == on ]]; then
  /usr/bin/python3 "$vm/clipboard_bridge.py" --vm-pid "$$" --ssh-port "$ssh_port" 9>&- >"${log_prefix}clipboard.log" 2>&1 &
fi
exec "$qemu" "${args[@]}" >"${log_prefix}qemu.log" 2>&1
