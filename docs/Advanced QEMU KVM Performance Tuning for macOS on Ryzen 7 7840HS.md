# Advanced QEMU/KVM Performance Tuning for macOS on Ryzen 7 7840HS

## Executive answer

For a Ryzen 7 7840HS with only 16 GB of RAM, the highest-value configuration is **6 physical Zen 4 cores / 12 vCPUs pinned as complete SMT sibling pairs, 8 GB of preallocated 2 MB HugeTLB memory, one separate host core for QEMU I/O/emulation, raw or preallocated storage through `virtio-blk` with an IOThread, and TAP networking with `vhost=on`**. The 7840HS is a single-die 8-core/16-thread Zen 4 processor with 16 MB L3, so elaborate virtual NUMA is counterproductive; the real constraint is leaving enough CPU and RAM for Linux, QEMU, I/O threads, and the host page cache.[^1]

The hard truth is that most internet “performance flags” are cargo cult. Static huge pages, correct SMT-aware pinning, a non-overcommitted RAM allocation, a fast storage path, and adequate laptop cooling matter; random `sysctl` values, fake TSC frequencies, excessive queues, and disabling every power-saving mechanism often make performance or stability worse.

## Recommended baseline

Use this as the initial target, then change one subsystem at a time:

| Resource | Throughput-oriented baseline | Why |
|---|---:|---|
| Guest CPU | 12 vCPUs: 1 socket, 6 cores, 2 threads | Leaves two complete physical cores for Linux/QEMU while preserving SMT topology |
| CPU placement | Six complete SMT sibling pairs for vCPUs; one pair for host housekeeping; one pair for emulator/IOThread/vhost | Avoids host work stealing execution time from guest cores |
| Guest RAM | 8 GB | A practical ceiling on a 16 GB host when static huge pages are used; 10 GB is possible only on a stripped-down host |
| Huge pages | 2 MB HugeTLB, preallocated | Most of the TLB benefit without the inflexibility and internal waste of 1 GB pages |
| Storage | Dedicated NVMe VFIO passthrough if available; otherwise raw block/LVM or preallocated raw file via `virtio-blk` | Hardware passthrough is closest to bare metal; QEMU recommends virtio-blk for performance-critical virtual storage.[^2][^3] |
| Network | TAP/bridge + `virtio-net-pci` + `vhost=on`; initially 1–2 queues | Avoids slow user-mode networking; queue scaling only helps if the macOS driver supports it.[^4][^5] |
| CPU frequency policy | `amd_pstate=active`, EPP `performance`, AC power and adequate cooling | EPP 0/`performance` biases CPPC toward performance.[^6] |
| QEMU CPU | Known-working AMD-macOS CPU line first; then test host passthrough with `migratable=off`, `invtsc`, KVM/hypervisor frequency exposure | Maximum feature exposure is useful only if XNU and the OpenCore patches remain stable |

Do not begin with 14–16 vCPUs or 12 GB RAM. On this machine that starves the host, forces emulator/I/O/vhost work onto guest execution resources, increases memory pressure, and can make a nominally “larger” VM slower during builds.

## Inspect the host first

CPU numbering is not guaranteed. The common layout is CPUs `0-7` as first SMT threads and `8-15` as their siblings, but pinning from that assumption without checking is reckless.

```bash
lscpu -e=CPU,CORE,SOCKET,NODE,ONLINE,MAXMHZ
for c in /sys/devices/system/cpu/cpu[0-9]*/topology/thread_siblings_list; do
  printf '%-70s ' "$c"; cat "$c"
done
numactl --hardware
cat /sys/devices/system/cpu/amd_pstate/status 2>/dev/null
cat /sys/devices/system/cpu/cpu0/cpufreq/energy_performance_preference 2>/dev/null
```

Also inspect whether the laptop exposes one NUMA node, as expected for this single-die mobile processor. `numactl --physcpubind` restricts execution to CPU IDs, while `--membind` restricts allocation to selected NUMA nodes and fails if they lack memory. On a one-node 7840HS, `numactl --membind=0` provides no locality advantage; its value is documentation and preventing an unexpected firmware/kernel topology from going unnoticed.[^7]

## CPU topology

Expose one socket with real SMT:

```bash
-smp cpus=12,maxcpus=12,sockets=1,cores=6,threads=2
```

QEMU requires the topology product to match `maxcpus`, and modern QEMU treats `sockets`, `cores`, and `threads` as an actual hierarchy rather than decorative labels. Avoid `sockets=12,cores=1,threads=1`: it misrepresents cache/package relationships and may make guest scheduling and macOS CPU patching less coherent.[^8][^9]

For AMD macOS kernel patches, set the OpenCore/AMD Vanilla “cores per package” patch to the **guest-visible physical core count**, which is `6` for the recommended `6 cores × 2 threads` topology, not to 12 logical processors. The AMD OpenCore guide explicitly ties the patch replacement value to physical core count.[^10]

### Suggested physical layout

Assume inspection confirms sibling pairs `(0,8) … (7,15)`:

| Role | Host logical CPUs | Physical cores |
|---|---|---|
| Linux housekeeping, desktop, IRQs | `0,8` | Core 0 |
| QEMU emulator, IOThread, vhost threads | `1,9` | Core 1 |
| macOS vCPUs | `2-7,10-15` | Cores 2–7 |

Map adjacent guest SMT threads onto the same physical core:

| Guest vCPU | Host CPU | Guest vCPU | Host CPU |
|---:|---:|---:|---:|
| 0 | 2 | 1 | 10 |
| 2 | 3 | 3 | 11 |
| 4 | 4 | 5 | 12 |
| 6 | 5 | 7 | 13 |
| 8 | 6 | 9 | 14 |
| 10 | 7 | 11 | 15 |

This mapping matches QEMU’s topology order in which thread IDs are the finest-grained topology level. If the actual sibling list differs, regenerate the table from sysfs rather than copying it.

## Pinning methods

### Raw `taskset`

`taskset` applies a scheduler affinity mask, and Linux will not run the selected task outside that mask. It is useful for coarse confinement but **launching all of QEMU with `taskset -c 1-7,9-15` is not precise vCPU pinning**: vCPU, emulator, IOThread, and vhost threads may still compete anywhere inside that set.[^11]

Launch QEMU paused, identify thread IDs, then pin each thread:

```bash
# Coarse outer boundary only
exec taskset -c 1-7,9-15 qemu-system-x86_64 ... -S -qmp unix:/run/qemu-macos.qmp,server=on,wait=off

# Inspect after launch
ps -T -p "$QEMU_PID" -o pid,spid,psr,comm:32
# Pin a specific Linux thread ID, not merely the QEMU process leader
taskset -pc 2  "$VCPU0_TID"
taskset -pc 10 "$VCPU1_TID"
```

Use QMP `query-cpus-fast` to obtain each vCPU’s Linux `thread-id`; names from `ps` are useful for checking but are a brittle automation interface. Pin the main/emulator thread and the IOThread to `1,9`. Recheck after hot-plug or a QEMU restart.

### `numactl`

For the expected one-node topology, this is mainly a readable process boundary:

```bash
numactl --physcpubind=1-7,9-15 --membind=0 -- \
  qemu-system-x86_64 ...
```

It does not map individual vCPUs. Use it with per-thread pinning, not instead of per-thread pinning.

### cgroup v2/systemd

A cgroup cpuset is the cleanest outer boundary because every subsequently created QEMU thread inherits it:

```bash
sudo systemd-run --scope \
  -p AllowedCPUs=1-7,9-15 \
  -p AllowedMemoryNodes=0 \
  -- qemu-system-x86_64 ...
```

`AllowedCPUs` creates a cgroup CPU-set restriction; it is not a substitute for one-vCPU-to-one-host-CPU mapping. A robust arrangement is therefore:[^12]

1. cgroup/systemd confines the whole VM to guest plus I/O CPUs.
2. QMP-based `taskset`, or libvirt, pins individual vCPU threads.
3. The emulator, IOThread, and vhost threads are pinned to the I/O pair.
4. Host services and interrupts are kept on the housekeeping pair.

### libvirt

Libvirt natively distinguishes vCPU, emulator, and IOThread affinity.[^13]

```xml
<vcpu placement='static'>12</vcpu>
<iothreads>1</iothreads>
putune>
  <vcpupin vcpu='0' cpuset='2'/>
  <vcpupin vcpu='1' cpuset='10'/>
  <vcpupin vcpu='2' cpuset='3'/>
  <vcpupin vcpu='3' cpuset='11'/>
  <vcpupin vcpu='4' cpuset='4'/>
  <vcpupin vcpu='5' cpuset='12'/>
  <vcpupin vcpu='6' cpuset='5'/>
  <vcpupin vcpu='7' cpuset='13'/>
  <vcpupin vcpu='8' cpuset='6'/>
  <vcpupin vcpu='9' cpuset='14'/>
  <vcpupin vcpu='10' cpuset='7'/>
  <vcpupin vcpu='11' cpuset='15'/>
  <emulatorpin cpuset='1,9'/>
  <iothreadpin iothread='1' cpuset='1,9'/>
</cputune>
```

For this machine, libvirt is safer than a home-grown `ps | grep CPU` script because it applies the correct affinity as QEMU threads are created.

## Host CPU isolation

### Flexible throughput profile

For compile throughput, begin **without** `isolcpus` and use cgroup cpusets plus IRQ affinity. This retains scheduler flexibility while preventing ordinary host services from entering the guest CPU set.

Disable or reconfigure `irqbalance`, or give it an explicit banned CPU list, then verify that NVMe, network, USB, audio, and GPU interrupts are not landing on guest CPUs:

```bash
watch -n1 'cat /proc/interrupts'
for f in /proc/irq/*/effective_affinity_list; do
  printf '%s: ' "$f"; cat "$f" 2>/dev/null
done
```

The kernel CPU-isolation documentation explicitly recommends moving IRQs off isolated CPUs and provides `/proc/irq/*/smp_affinity` and `irqaffinity=` as control interfaces.[^14]

### Deterministic-latency profile

After the flexible profile is stable, a dedicated-host GRUB line can isolate the six guest cores:

```text
amd_pstate=active \
isolcpus=domain,managed_irq,2-7,10-15 \
nohz_full=2-7,10-15 \
rcu_nocbs=2-7,10-15 \
irqaffinity=0-1,8-9
```

`nohz_full` reduces scheduler tick activity and `rcu_nocbs` offloads RCU callbacks, but these primarily target OS jitter; kernel-heavy, many-process compile workloads do not automatically become faster. Treat this as a latency-variance experiment, not a guaranteed throughput optimization. `isolcpus=domain` is awkward to change at runtime, so cpusets should remain the first choice.[^15]

Do not add `idle=poll`, disable deep C-states globally, or force `processor.max_cstate=1` on this 35–54 W mobile CPU before measuring. Extra heat can reduce sustained boost and make a long build slower even if a microbenchmark’s wake-up latency improves.

## Huge pages

HugeTLB pages are statically reserved, unswappable guest backing. Linux supports explicit hugetlbfs mounts, and QEMU memory backends support preallocation and NUMA binding.[^16][^17]

### Best default: 2 MB HugeTLB

For an 8 GB guest:

```text
4096 pages × 2 MB = 8 GB
```

Reserve at boot for the best chance of obtaining contiguous pages:

```text
hugepagesz=2M hugepages=4096
```

Or allocate at runtime for testing:

```bash
sudo sysctl -w vm.nr_hugepages=4096
grep -E 'Huge|AnonHuge' /proc/meminfo
```

Boot-time reservation is more reliable because memory has not fragmented. Use QEMU’s memfd backend without a hugetlbfs mount:[^18]

```bash
-object memory-backend-memfd,id=ram0,size=8G,share=on,prealloc=on,\
hugetlb=on,hugetlbsize=2M \
-machine q35,accel=kvm,memory-backend=ram0
```

QEMU documents `memory-backend-memfd` as supporting `hugetlb`, `hugetlbsize`, preallocation, sharing, and host-node policy. On a single NUMA node, `host-nodes=0,policy=bind` is optional but explicit:[^19]

```bash
-object memory-backend-memfd,id=ram0,size=8G,share=on,prealloc=on,\
hugetlb=on,hugetlbsize=2M,host-nodes=0,policy=bind
```

### 1 GB HugeTLB

For exactly 8 GB, reserve eight 1 GB pages at boot:

```text
hugepagesz=1G hugepages=8
```

Then use:

```bash
-object memory-backend-memfd,id=ram0,size=8G,share=on,prealloc=on,\
hugetlb=on,hugetlbsize=1G
```

1 GB pages minimize second-level translation/TLB pressure further, but this workload and machine do not guarantee a visible win over 2 MB pages. The trade-offs are severe on a 16 GB laptop: allocation granularity is 1 GB, all eight pages are unavailable to Linux, resizing becomes clumsy, and a failed reservation can prevent VM startup. Use 1 GB pages only after an A/B build benchmark shows a real gain.

### hugetlbfs alternative

```bash
sudo mkdir -p /dev/hugepages-2M
sudo mount -t hugetlbfs -o pagesize=2M,mode=1770,gid=kvm none /dev/hugepages-2M
```

```bash
-object memory-backend-file,id=ram0,size=8G,mem-path=/dev/hugepages-2M,\
share=on,prealloc=on,host-nodes=0,policy=bind \
-machine q35,accel=kvm,memory-backend=ram0
```

The kernel’s documented hugetlbfs mount options include page size, ownership, mode, and size limits.[^17]

### Transparent huge pages

If static HugeTLB backs guest RAM, THP settings do not control that RAM. Leave host THP at `madvise` to reduce surprise compaction:

```bash
echo madvise | sudo tee /sys/kernel/mm/transparent_hugepage/enabled
echo madvise | sudo tee /sys/kernel/mm/transparent_hugepage/defrag
```

THP can be `always`, `madvise`, or `never`, and `madvise` limits promotion to mappings that request it. A non-hugetlb memfd backend can interact with shmem THP policy, but it is less deterministic than explicit HugeTLB. Do not combine every mechanism and assume the benefits add together.[^20]

## TSC and guest time

### Correct policy

Use invariant TSC and let KVM/QEMU expose the real host-derived frequency unless there is a demonstrated boot or timekeeping defect:

```bash
-cpu <known-working-model>,kvm=on,+hypervisor,+invtsc,migratable=off
```

On x86, `constant_tsc` means TSC rate does not change across P-states and `nonstop_tsc` means it does not stop in C-states. For modern macOS KVM configurations, community OpenCore work notes that `invtsc`, the hypervisor/KVM CPUID exposure, and the hypervisor frequency leaf are needed for macOS to determine timebase frequency; modern QEMU enables the VMware CPUID frequency behavior by default in those configurations.[^21][^22][^23]

Check the host:

```bash
lscpu | grep -iE 'constant_tsc|nonstop_tsc|tsc'
dmesg | grep -i tsc
```

Check the guest:

```bash
sysctl -a | grep -iE 'tsc|busfrequency|cpu.frequency'
sysctl machdep.cpu.features machdep.cpu.leaf7_features 2>/dev/null
```

### `tsc-frequency`

Do **not** set `tsc-frequency=3800000000` merely because AMD lists a 3.8 GHz base clock. Boost frequency, marketing base frequency, and invariant TSC frequency are different concepts. An explicit QEMU TSC value is in hertz and becomes guest ABI; libvirt translates `<timer name='tsc' frequency='…'/>` into QEMU’s `tsc-frequency=` option.[^24]

Only set it when all of the following are true:

- The value was obtained from KVM/QEMU or reliably measured, not copied from a product page.
- Guest time is verified against wall clock under idle, load, suspend/resume, and reboot.
- The VM must preserve an exact TSC rate across restarts or migration.
- KVM on the host supports setting/scaling that rate.

For a fixed host with no migration, automatic frequency plus `invtsc` is normally the least fragile choice.

### PIT lost ticks

The current replacement for the removed `-no-kvm-pit-reinjection` option is:

```bash
-global kvm-pit.lost_tick_policy=discard
```

QEMU documents `discard` as the replacement for disabling PIT reinjection. It can avoid bursts of catch-up legacy timer interrupts, but it is not a universal performance flag. Enable it only after confirming that macOS time remains stable; remove it first when diagnosing drift, animation pacing, audio timing, or sleep/resume issues.[^25][^26]

## CPU model and hypervisor flags

Start from the CPU line already proven to boot the exact OpenCore and macOS build. Then test a more direct model. QEMU identifies `-cpu host` as host passthrough and allows feature customization.[^27]

### Performance-first candidate

```bash
-cpu host,migratable=off,vendor=GenuineIntel,kvm=on,+hypervisor,+invtsc
```

This exposes Zen 4 instructions with minimal emulation/model masking, but it can reveal CPUID combinations XNU does not expect from an Intel-branded CPU. It therefore requires current AMD kernel patches and testing on every major macOS update.

### Compatibility-first candidate

Many AMD macOS setups use an Intel model such as Penryn or a newer server model, then explicitly add required features including AVX, AVX2, FMA, BMI1/2, AES, XSAVE, RDTSCP, and `invtsc`. The exact accepted feature set varies by QEMU and macOS release, so copy it from a maintained macOS-KVM/OpenCore configuration rather than using an unverified flag dump. Recent macOS requires key instruction features, and community KVM guidance specifically calls out `invtsc`, AVX, FMA, AVX2, and BMI features.[^22]

Avoid these mistakes:

- Do not hide the hypervisor bit while relying on the hypervisor CPUID TSC-frequency leaf.
- Do not enable a CPU feature QEMU reports as unsupported.
- Do not add Intel-only transactional-memory or AVX-512 flags to Zen 4.
- Do not leave `migratable=on` if QEMU masks `invtsc`; host passthrough is already unsuitable for migration to dissimilar hardware.[^28]
- Do not treat `kvm.ignore_msrs=1` as a performance optimization. It is a compatibility escape hatch for unhandled guest MSRs and can hide a real configuration error.

If macOS requires ignored MSRs to boot, use a scoped module configuration and inspect the log before silencing reports:

```text
# /etc/modprobe.d/kvm.conf
options kvm ignore_msrs=1 report_ignored_msrs=0
```

## Storage strategy

### Device choice

| Path | Performance | macOS practicality | Recommendation |
|---|---|---|---|
| Dedicated physical NVMe via VFIO | Closest to bare metal; avoids QEMU block emulation | Requires a spare controller in a safe IOMMU group; guest owns the entire device | Best absolute build performance |
| `virtio-blk-pci` over raw block/LVM | Very good and CPU-efficient | Must verify the exact macOS/OpenCore driver path | Best virtual path |
| `virtio-blk-pci` over preallocated raw file | Slightly more host-filesystem overhead | Easy backup and management | Best practical default |
| QEMU-emulated NVMe | Native macOS NVMe stack, but controller is still emulated | Often easy for macOS | Compatibility choice, not automatically fastest |
| qcow2 | Snapshots and sparse allocation | Extra metadata/COW overhead | Use only when its features matter |
| SATA/AHCI | Broad compatibility | More exits and emulation overhead | Installer/fallback path |

QEMU recommends virtio-blk for performance-critical cases. Research comparing virtualized storage finds hardware NVMe passthrough closest to bare metal, while virtio-blk consumes host CPU for emulation and loses ground at high concurrency. QEMU’s NVMe device is an emulated controller; “NVMe” in the guest name does not imply passthrough speed.[^2][^3]

Modern community macOS-KVM projects report virtio storage support, and older OSX-KVM notes show `virtio-blk-pci` working on Mojave and later, but this is not a guarantee for every Sonoma, Sequoia, or Tahoe build. Keep a bootable AHCI/NVMe recovery path while changing the primary disk controller.[^29][^30]

### Raw virtio-blk baseline

```bash
-object iothread,id=io0 \
-drive if=none,id=macdisk,file=/vm/macos.raw,format=raw,\
cache=none,aio=io_uring,discard=unmap,detect-zeroes=unmap \
-device virtio-blk-pci,drive=macdisk,iothread=io0,num-queues=1
```

Pin `io0` to the I/O core pair, not to a guest vCPU core. An IOThread is a dedicated QEMU event loop; it is distinct from the `aio=threads` backend.[^31][^32]

### `aio=native` versus `io_uring`

Use these as benchmark candidates:

```text
cache=none,aio=native
cache=none,aio=io_uring
```

QEMU supports `threads`, Linux `native`, and `io_uring` AIO backends; `cache=none` enables direct I/O and bypasses the host page cache. On a current kernel and NVMe host, `io_uring` is a sensible first choice. `aio=native` remains a strong baseline for raw block devices and direct I/O. Actual results depend on kernel, filesystem, QEMU, image type, and the SSD, so no universal winner can be declared.[^33][^32]

### Cache modes

| Mode | Host page cache | Flush safety | Use |
|---|---|---|---|
| `cache=none` | Bypassed | Guest flushes honored | Recommended baseline; avoids double caching and gives steadier latency |
| `cache=writeback` | Used | Guest flushes honored | Benchmark for compile throughput if the host has spare RAM |
| `cache=writethrough` | Used | Each completed write is durable | Safer but often slower |
| `cache=unsafe` | Used | Flushes ignored | Benchmark-only disposable VM; corruption risk |

QEMU defines `cache=none` as writeback enabled with direct I/O and flushes preserved, while `unsafe` suppresses flushes and can render an image unusable after failure. With only 16 GB, guest caching plus host writeback caching can waste RAM and create long dirty-page flushes; `cache=none` is the rational starting point.[^32]

### Queues and IOThreads

More queues are not automatically better. For one 6-core macOS VM and one SSD:

1. Start with `num-queues=1` for driver compatibility.
2. Test `num-queues=2` and `4` only if the macOS virtio block driver exposes and uses them.
3. Keep one IOThread initially.
4. On QEMU 9+, consider per-virtqueue IOThread mapping only after one IOThread becomes CPU-bound; the feature was designed around `cache=none,io=native` and improves SMP scalability.[^31]

Compilation is a mixed metadata, small-file, sequential-read, and burst-write workload. Queue-depth-64 `fio` numbers alone do not predict Xcode/Clang build time.

### Discard

`discard=unmap` passes TRIM/unmap requests through rather than ignoring them. It is useful for thin/raw sparse storage and SSD space reclamation, but synchronous discard can add latency. Enable it, confirm the backing filesystem/device supports discard with `lsblk --discard`, and compare build tail latency. Periodic discard on the host can be preferable to continuous discard for some SSD/filesystem combinations.[^33]

## VirtIO networking

The fast host path is TAP/bridge plus in-kernel vhost:

```bash
-netdev tap,id=net0,ifname=tap-macos,script=no,downscript=no,\
vhost=on,queues=2 \
-device virtio-net-pci,netdev=net0,mq=on,vectors=6
```

For `N` queue pairs, use `queues=N` and `vectors=2N+2`; multiqueue requires support in both host and guest. For four queues, use `queues=4,mq=on,vectors=10`.[^34][^5]

Critical macOS caveat: the widely cited open-source `virtio-net-osx` KEXT was validated on very old OS X releases, not Sonoma/Sequoia/Tahoe. Recent macOS-KVM projects report newer virtio networking configurations, but driver provenance, code signing, System Integrity Protection, and multiqueue support must be verified for the exact guest build. Therefore:[^35][^30]

- First establish stable networking with one queue.
- Verify that the driver negotiates multiqueue before adding queues.
- Use two queues before four; extra queues create extra vhost threads and interrupts.
- Pin vhost threads to `1,9` or distribute them onto the I/O/housekeeping cores.
- Do not use `-netdev user`/SLIRP for performance; KVM guidance describes user networking as slow and recommends TAP/bridge.[^4]

If virtio-net is unstable on the selected macOS release, a supported emulated NIC or PCIe NIC passthrough is preferable to an obsolete unsigned KEXT. A benchmark-fast network device that occasionally panics XNU is not a performance improvement.

## Power and thermals

Enable AMD P-State active mode at boot:

```text
amd_pstate=active
```

Then, while on AC power:

```bash
cat /sys/devices/system/cpu/amd_pstate/status
for p in /sys/devices/system/cpu/cpufreq/policy*; do
  echo performance | sudo tee "$p/energy_performance_preference" >/dev/null
done
```

The kernel documents active mode as CPPC/EPP control, with `performance`/EPP 0 biasing hardware toward performance. On a laptop, sustained compile speed is often power- and temperature-limited. Monitor frequency, package power, and throttling during the entire build, not for ten seconds:[^6]

```bash
watch -n1 'grep -m1 "cpu MHz" /proc/cpuinfo; sensors'
sudo turbostat --Summary --interval 1
```

A raised rear, clean cooling system, aggressive fan profile, and adequate power adapter may produce a larger sustained-build gain than another QEMU flag.

## Kernel parameters

### Sensible baseline

```text
amd_pstate=active transparent_hugepage=madvise
```

Add only when required:

```text
amd_iommu=on iommu=pt
```

The IOMMU parameters matter for VFIO device passthrough; they are not a free CPU-performance switch. If using the deterministic isolation profile, append the previously shown CPU-isolation and IRQ-affinity parameters.

### Security-versus-speed option

`mitigations=off` can reduce the cost of some CPU vulnerability mitigations, but it removes security protections from the Linux host. It is defensible only for a trusted, single-user, non-hostile, preferably offline benchmark appliance. It should not be part of a general recommended command line.

## Sysctl policy

Avoid giant “gaming sysctl” dumps. Most network socket-buffer settings do not accelerate a local virtio/TAP path, and scheduler knobs copied from a different kernel can regress this workload.

A conservative dedicated-host profile is:

```text
# /etc/sysctl.d/90-macos-kvm.conf
vm.swappiness = 10
vm.dirty_background_bytes = 268435456
vm.dirty_bytes = 1073741824
```

The kernel defines swappiness as the relative I/O cost of swapping versus filesystem paging, and lower values make swapping anonymous memory less attractive. `dirty_background_bytes` starts background writeback and `dirty_bytes` is the point where the writing process participates in writeback. These byte limits aim to avoid multi-gigabyte dirty bursts on a 16 GB host, but they mainly affect host-cached I/O; with `cache=none`, their effect on the guest disk path is limited.[^36][^37]

Do not use `vm.swappiness=0` as a substitute for enough RAM. Static 8 GB huge pages already remove half the machine from normal memory management; host OOM or reclaim storms will destroy latency. Keep swap enabled as an emergency buffer, preferably zram, but size the VM so normal operation never swaps.

If Linux AIO reports exhaustion, raise only then:

```text
fs.aio-max-nr = 1048576
```

Do not change it merely because a tuning guide contains the number.

## QEMU command skeleton

This intentionally omits the OpenCore disks, OVMF code/variables, SMBIOS, audio, USB, GPU/display, and macOS-specific boot devices. Insert these performance blocks into an already booting configuration:

```bash
qemu-system-x86_64 \
  -name macOS \
  -machine q35,accel=kvm,memory-backend=ram0 \
  -cpu host,migratable=off,vendor=GenuineIntel,kvm=on,+hypervisor,+invtsc \
  -smp cpus=12,maxcpus=12,sockets=1,cores=6,threads=2 \
  -object memory-backend-memfd,id=ram0,size=8G,share=on,prealloc=on,\
hugetlb=on,hugetlbsize=2M,host-nodes=0,policy=bind \
  -object iothread,id=io0 \
  -drive if=none,id=macdisk,file=/vm/macos.raw,format=raw,\
cache=none,aio=io_uring,discard=unmap,detect-zeroes=unmap \
  -device virtio-blk-pci,drive=macdisk,iothread=io0,num-queues=1 \
  -netdev tap,id=net0,ifname=tap-macos,script=no,downscript=no,\
vhost=on,queues=2 \
  -device virtio-net-pci,netdev=net0,mq=on,vectors=6 \
  -global kvm-pit.lost_tick_policy=discard \
  ...
```

If the CPU line does not boot, restore the known-working project CPU model and feature list; do not debug CPU compatibility, storage, huge pages, and multiqueue simultaneously. If the macOS virtio drivers do not support multiqueue, change both storage and network to one queue or use the proven device models.

## Throughput and latency profiles

### Maximum compile throughput

- 12 vCPUs as six pinned SMT pairs.
- 8 GB HugeTLB RAM.
- Guest cores `2-7,10-15`; I/O core `1,9`; housekeeping `0,8`.
- EPP `performance`, AC power, maximum sustainable cooling.
- Raw block/LVM or preallocated raw image.
- Test `cache=none,aio=io_uring` against `cache=none,aio=native`.
- One IOThread; 1, 2, then 4 block queues only if supported.
- Keep `nohz_full` optional; optimize total build time, not interrupt-count aesthetics.

### Lowest interactive latency

- Consider 10 vCPUs as five SMT pairs, leaving more host/I/O headroom.
- Keep the display/GPU, audio, USB, NVMe, and network IRQs off guest cores.
- Use static huge pages and `cache=none`.
- Test `nohz_full`/`rcu_nocbs` on guest cores.
- Use one or two network queues, not the maximum.
- Avoid host background indexing, updates, browser workloads, and thermal oscillation.

### Balanced laptop profile

- 8 vCPUs as four complete SMT pairs.
- 8 GB guest RAM without static huge pages, or 6–8 GB with 2 MB HugeTLB.
- EPP `balance_performance` outside builds and `performance` during builds.
- No permanent `isolcpus`; use a systemd scope/cpuset when starting the VM.

## Measurement plan

Make each change earn its place. Use the same source tree, clean/warm-cache state, power mode, ambient conditions, and three or more repetitions.

### Guest workload

```bash
# Examples; use the project's real build
/usr/bin/time -l ninja -C build -j12
/usr/bin/time -l xcodebuild -scheme YourScheme -configuration Release build
```

Record:

- Wall-clock build time.
- User and system CPU time.
- Peak resident memory.
- Thermal/power behavior.
- UI/audio latency during a build.
- Build-to-build variance, not only the best run.

### Host observation

```bash
mpstat -P ALL 1
pidstat -t -p "$QEMU_PID" 1
iostat -x 1
sudo perf kvm stat live
numastat -p "$QEMU_PID"
grep -E 'HugePages|Hugepagesize|Hugetlb|AnonHugePages' /proc/meminfo
```

A correct pinned run should show guest vCPU threads staying on their assigned CPUs, the IOThread/vhost threads on the I/O pair, minimal IRQ activity on guest cores, no swap-in/out, no SSD saturation anomalies, and no thermal collapse late in the build.

### Test order

1. Establish a stable boot with the current CPU, disk, and NIC models.
2. Apply CPU topology and precise pinning.
3. Set EPP/performance and control thermals.
4. Add 2 MB HugeTLB preallocation.
5. Move storage to raw/virtio-blk and add one IOThread.
6. Compare `io_uring` and native AIO.
7. Test block queue counts.
8. Move networking to TAP/vhost and test queue counts.
9. Test CPU isolation and `nohz_full` last.
10. Test 1 GB pages only if 2 MB pages are already demonstrably beneficial.

## Failure diagnosis

| Symptom | Likely cause | First rollback |
|---|---|---|
| VM fails before firmware | Huge-page reservation/permissions or unsupported CPU flag | Remove HugeTLB backend; restore known-working CPU line |
| XNU panic or early reboot | CPUID/model mismatch, wrong AMD core-count patch, TSC issue | Use compatibility CPU; set patch to six physical cores; remove explicit TSC frequency |
| Clock drift or audio pacing errors | Incorrect `tsc-frequency`, hidden hypervisor leaf, PIT discard interaction | Remove explicit TSC; expose KVM/hypervisor/invtsc; remove PIT discard |
| Build slower with more vCPUs | Host/I/O starvation, SMT contention, thermal throttling | Return to 12 or 10 vCPUs and reserve full host cores |
| Random stalls during writes | Host writeback bursts, qcow2 metadata, SSD garbage collection, swap | Use raw + `cache=none`; inspect `iostat`; reduce guest RAM if host reclaims |
| Network slower with multiqueue | Guest driver lacks MQ/RSS, queue overhead, bad IRQ placement | Return to one queue and verify negotiated features |
| `prealloc` fails | Insufficient reserved HugeTLB pages or fragmented runtime allocation | Reserve at boot; verify `/proc/meminfo`; use 2 MB pages |
| Host becomes unusable | Too much guest RAM, incorrect IRQ/housekeeping isolation | Use 8 GB; restore at least one complete housekeeping core |

## Final configuration priority

The optimization order for this exact 7840HS/16 GB machine is:

1. **Keep two physical cores and roughly half the RAM available to the host/QEMU.**
2. **Pin six complete SMT pairs and separate emulator/I/O work.**
3. **Use raw, fast storage with one pinned IOThread.**
4. **Use 2 MB static huge pages and preallocation.**
5. **Expose correct invariant TSC behavior; never invent a frequency.**
6. **Use TAP/vhost; add queues only when the macOS driver proves it can use them.**
7. **Control laptop power and thermals.**
8. **Apply isolation, 1 GB pages, queue multiplication, and sysctl changes only after measured A/B wins.**

The biggest likely mistake is attempting to give macOS all 16 threads and 12 GB RAM. That configuration looks powerful in a VM settings panel but is structurally wrong for a 16 GB host: it leaves nowhere for QEMU’s non-vCPU work, Linux, storage/network queues, and the host’s working set to run.

---

## References

1. [AMD Ryzen™ 7 7840HS](https://www.amd.com/en/products/processors/laptop/ryzen/7000-series/amd-ryzen-7-7840hs.html) - AMD Ryzen™ processor for premium laptops

2. [Configuring virtio-blk and virtio-scsi Devices - QEMU](https://www.qemu.org/2021/01/19/virtio-blk-scsi-configuration/)

3. [NVMe Virtualization for Cloud Virtual Machines](https://research.spec.org/icpe_proceedings/2022/proceedings/p37.pdf)

4. [Tuning KVM](https://www.linux-kvm.org/page/Tuning_KVM)

5. [Multiqueue](https://www.linux-kvm.org/page/Multiqueue) - This page provides information about the design of multi-queue virtio-net, an approach enables packe...

6. [amd-pstate CPU Performance Scaling Driver](https://docs.kernel.org/admin-guide/pm/amd-pstate.html)

7. [numactl(8) - Arch Linux manual pages](https://man.archlinux.org/man/numactl.8.en)

8. [Topology Matters: Modeling EPYC Genoa topology with QEMU | linux](https://blogs.oracle.com/linux/topology-matters-genoa-qemu) - Why being able to specify the topology of your CPU to QEMU is vital to ensuring you get the most out...

9. [Removed features — QEMU documentation](https://www.qemu.org/docs/master/about/removed-features.html)

10. [Ryzen and Threadripper(17h and 19h) | OpenCore Install Guide](https://dortania.github.io/OpenCore-Install-Guide/AMD/zen.html)

11. [Taskset](https://www.man7.org/linux/man-pages/man1/taskset.1.html)

12. [Limiting Container Resources with Cgroups - Apptainer](https://apptainer.org/docs/user/1.0/cgroups.html)

13. [Domain XML format - libvirt](https://libvirt.org/formatdomain.html) - libvirt, virtualization, virtualization API

14. [CPU Isolation](https://www.kernel.org/doc/html/latest//admin-guide/cpu-isolation.html)

15. [Reducing OS jitter due to per-cpu kthreads](https://docs.kernel.org/admin-guide/kernel-per-CPU-kthreads.html)

16. [Invocation — QEMU documentation](https://www.qemu.org/docs/master/system/invocation.html)

17. [HugeTLB Pages - The Linux Kernel documentation](https://docs.kernel.org/admin-guide/mm/hugetlbpage.html)

18. [Chapter 40. Configuring huge pages | Red Hat Enterprise Linux | 9](https://docs.redhat.com/en/documentation/red_hat_enterprise_linux/9/html/monitoring_and_managing_system_status_and_performance/configuring-huge-pages_monitoring-and-managing-system-status-and-performance) - Chapter 40. Configuring huge pages | Monitoring and managing system status and performance | Red Hat...

19. [QEMU User Documentation](https://www.qemu.org/docs/master/system/qemu-manpage.html) - The prealloc boolean option enables memory preallocation. The host-nodes option binds the memory ran...

20. [Transparent Hugepage Support - The Linux Kernel documentation](https://docs.kernel.org/admin-guide/mm/transhuge.html)

21. [Timekeeping Virtualization for X86-Based Architectures](https://docs.kernel.org/virt/kvm/x86/timekeeping.html)

22. [thenickdude_KVM-Opencore/README.md at ...](https://code.garrettmills.dev/Archives/thenickdude_KVM-Opencore/src/commit/ef920c96b25795fcabebfed1954b98f0a190a49c/README.md) - thenickdude_KVM-Opencore

23. [** Hackintosh ** Tips to make a bare metal MacOS](https://forums.unraid.net/topic/84430-hackintosh-tips-to-make-a-bare-metal-macos/) - MacOS/opencore will read "0x40000010" to get TSC/FSB frequency only if the hypervisor flag is expose...

24. [[libvirt] [PATCH 2/4] qemu: Add support for setting TSC ...](https://lists.libvirt.org/archives/list/devel@lists.libvirt.org/message/RYPSPHBDRIB63HJQGD2IJJ4DHEMQ7EHH/)

25. [qemu/docs/about/removed-features.rst at master · qemu/qemu](https://github.com/qemu/qemu/blob/master/docs/about/removed-features.rst) - Official QEMU mirror. Please see https://www.qemu.org/contribute/ for how to submit changes to QEMU....

26. [ChangeLog/3.0](https://wiki.qemu.org/ChangeLog/3.0)

27. [Recommendations for KVM CPU model configuration on ...](https://www.qemu.org/docs/master/system/i386/cpu.html) - Two ways to configure CPU models with QEMU / KVM . Host passthrough. This passes the host CPU model ...

28. [Virtualization Best Practices | SLES 15 SP7 - SUSE Documentation](https://documentation.suse.com/sles/15-SP7/html/SLES-all/article-virtualization-best-practices.html) - Make the best virtualization choice for your setup

29. [MacOS-KVM-GPU-Passthrough/notes.md at master - GitHub](https://github.com/BigAnteater/MacOS-KVM-GPU-Passthrough/blob/master/notes.md) - Run macOS on QEMU/KVM. With OpenCore + Big Sur + Monterey support now! Only commercial (paid) suppor...

30. [Coopydood/ultimate-macOS-KVM: Helping noobs and pros alike build the ultimate macOS virtual machine with easy automation, powered by KVM. Now with macOS Tahoe support!](https://github.com/Coopydood/ultimate-macOS-KVM) - Helping noobs and pros alike build the ultimate macOS virtual machine with easy automation, powered ...

31. [IOThread Virtqueue Mapping](https://kvm-forum.qemu.org/2024/IOThread_Virtqueue_Mapping_EGsYiZC.pdf)

32. [qemu(1) - Arch Linux manual pages](https://man.archlinux.org/man/qemu.1.en)

33. [QEMU Disk Network Block Device Server](https://www.qemu.org/docs/master/tools/qemu-nbd.html)

34. [Setting Up a KVM VM Host Server | Virtualization Guide](https://documentation.suse.com/sles/12-SP5/html/SLES-all/cha-qemu-host.html) - Learn all about virtualization and VM management

35. [GitHub - pmj/virtio-net-osx: Mac OS X driver for a (virtualised) "virtio" network device. Virtio network devices are supported by KVM and VirtualBox. Fastest virtual network device for VirtualBox OSX Guests, allows kernel debugging of guests via gdb.](https://github.com/pmj/virtio-net-osx) - Mac OS X driver for a (virtualised) "virtio" network device. Virtio network devices are supported by...

36. [Documentation/admin-guide/sysctl/vm.rst](https://www.kernel.org/doc/Documentation/admin-guide/sysctl/vm.rst)

37. [Documentation for /proc/sys/vm/](https://www.kernel.org/doc/html/latest/admin-guide/sysctl/vm.html?highlight=swappiness)
