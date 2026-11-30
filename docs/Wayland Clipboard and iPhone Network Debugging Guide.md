# Wayland Clipboard Passthrough & iPhone Network Debugging Guide

## Part 1: Bidirectional Wayland Copy Buffer (Clipboard) Passthrough

### Architecture & Why SPICE vdagent Fails on macOS
Under Linux Wayland compositors (Hyprland, Sway, KDE Plasma Wayland, GNOME Wayland), standard SPICE clipboard passthrough (`spice-vdagent`) requires an active in-guest X11/Wayland agent. Because modern macOS uses Quartz/Aqua (WindowServer) and does not have a maintained SPICE guest agent daemon, the most lightweight, 100% reliable mechanism is an event-driven or polling bridge connecting Linux `wl-clipboard` (`wl-copy` / `wl-paste`) to macOS `pbcopy` / `pbpaste` over the existing localhost SSH port forward (`127.0.0.1:2222`).

### 1. Host Clipboard Bridge Script (`clipboard_bridge.py`)
Use [clipboard_bridge.py](../clipboard_bridge.py). It listens for GTK 3 clipboard `owner-change` notifications through XWayland on the host, including GNOME Wayland where `wl-paste --watch` is unavailable. A Swift/AppKit watcher runs through one persistent SSH connection in macOS and checks `NSPasteboard.changeCount` locally every 0.2 seconds. Clipboard text is read and transferred only when that counter changes. Echo notifications and identical content are ignored.

Requires PyGObject/GTK 3 and XWayland (`DISPLAY`) on the host and Swift command-line tools in the guest. `wl-copy` and `pbcopy` write changes to the destination.

### Running the Bridge:
```bash
python3 clipboard_bridge.py  # from the repository root
```
Text copied in Linux Wayland apps syncs on change; macOS text changes sync back after the next local counter check. Paste with the configured keyboard shortcuts.

---

## Part 2: iPhone Network & Wireless Debugging in Xcode

### Understanding the iOS 17/18 & Xcode 15/16 CoreDevice Architecture
1. **CoreDevice & RemoteXPC:** Modern iOS debugging no longer uses legacy `lockdownd` over open Wi-Fi. Xcode establishes an encrypted TLS tunnel (`remotepairingd`) over an IPv6 link-local interface (`utun`), exposing `debugproxy`.
2. **The QEMU User-Mode NAT Limitation:** QEMU's default `-netdev user` (SLiRP) isolates the macOS guest behind an unrouted NAT (`10.0.2.15`). Inbound multicast DNS (mDNS / Bonjour `_remotepairing._tcp`) and direct IPv6 peer connections from an iPhone on your local Wi-Fi cannot pierce through user-mode NAT.

---

### Step 1: Initial One-Time Pairing via USB Passthrough
To establish trust and generate the encryption keys in `/var/db/lockdown`, the iPhone must initially be paired via cable:

1. **Plug the iPhone into the Linux laptop via USB.**
2. **Find the iPhone's USB Vendor/Product ID on Linux:**
   ```bash
   lsusb | grep -i Apple
   # Example output: Bus 003 Device 005: ID 05ac:12a8 Apple, Inc. iPhone
   ```
3. **Pass the USB device into QEMU dynamically or in `run_vm.sh`:**
   Add to `run_vm.sh`:
   ```bash
   -device qemu-xhci,id=xhci \
   -device usb-host,bus=xhci.0,vendorid=0x05ac,productid=0x12a8
   ```
   *(Or attach it live via QEMU Monitor without restarting the VM: `device_add usb-host,vendorid=0x05ac,productid=0x12a8,id=iphone`)*.
4. **Trust and Enable Developer Mode:**
   - Unlock iPhone and tap **"Trust This Computer"**.
   - In macOS, launch Xcode -> **Window -> Devices and Simulators**.
   - Under Devices, select your iPhone. Wait for Xcode to prepare the device symbols.
   - Verify that **"Connect via Network"** is enabled.

---

### Step 2: Enabling Full Network Debugging

#### Option A: Bridged TAP Networking (Recommended if Host is on Wired LAN or Ethernet Adapter)
If the laptop is connected to your router via Ethernet or a USB-C dock:
1. Create a Linux network bridge (`br0`) attached to your physical interface.
2. Replace `-netdev user` in `run_vm.sh` with:
   ```bash
   -netdev tap,id=net0,ifname=tap0,script=no,downscript=no \
   -device virtio-net-pci,netdev=net0,mac=52:54:00:c9:18:27
   ```
   Now macOS receives an IP directly from your local home/office router on the same L2 subnet as your iPhone. Xcode will discover the iPhone wirelessly via native Bonjour automatically.

#### Option B: Avahi mDNS Reflector + Connect via IP (Best if Host is on Wi-Fi)
Standard 802.11 Wi-Fi client interfaces cannot bridge arbitrary MAC addresses due to 3-address frame limitations. To debug over Wi-Fi without breaking host wireless:
1. Enable the Avahi mDNS reflector on Arch/CachyOS (`/etc/avahi/avahi-daemon.conf`):
   ```ini
   [reflector]
   enable-reflector=yes
   ```
   `sudo systemctl restart avahi-daemon`
2. In Xcode:
   Go to **Window -> Devices and Simulators**, click the **+** (or right-click the paired device) -> **Connect via IP Address**, and enter the iPhone's local Wi-Fi IPv4 address (found in iOS Settings -> Wi-Fi -> (i)).
3. Test connectivity in macOS Terminal:
   ```bash
   xcrun devicectl list devices
   ```

---

### Step 3: Remote `usbmuxd` Fallback (Tethered to Linux Host)
If USB passthrough has issues, you can leave the iPhone plugged into Linux and forward the `usbmuxd` socket into the macOS VM:
1. **On Linux host:**
   ```bash
   sudo socat TCP-LISTEN:5000,bind=127.0.0.1,reuseaddr,fork UNIX-CONNECT:/var/run/usbmuxd
   ```
2. **On macOS guest:**
   Run `usbfluxd` to route the forwarded socket to Xcode:
   ```bash
   sudo usbfluxd -f -m -r 10.0.2.2:5000
   ```
   Xcode will detect the iPhone as if it were directly plugged into the virtual machine's USB port.
