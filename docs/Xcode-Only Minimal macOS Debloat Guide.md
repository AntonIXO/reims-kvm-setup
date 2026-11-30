# Xcode-Only Minimal macOS Debloat Guide (Sonoma / Sequoia / Tahoe)

## Executive Strategy

For a dedicated Xcode, `xcodebuild`, and iOS development / CI machine, **do not attempt literal 99% daemon deletion via destructive `/System/Library` file removal**. In modern macOS (Sonoma, Sequoia, Tahoe), the root filesystem is a cryptographically sealed Signed System Volume (SSV) protected by System Integrity Protection (SIP). Breaking SSV or removing system plists causes boot failures, breaks software updates, and invalidates trust caches.

Most macOS background launchd jobs are demand-driven via XPC activations; they sit idle without consuming memory or CPU until an IPC message arrives. The high-impact, reliable debloat strategy is:
1. **Never sign into consumer iCloud / Apple ID services** on the development/CI user account.
2. **Disable heavyweight indexing, diagnostic telemetry, and graphical bloat** at the user and system level.
3. **Leave macOS security and device subsystems intact** so codesign, keychain, `usbmuxd`, `CoreDevice`, and simulator runtimes function seamlessly.

---

## 1. Services Safe to Disable

The following non-essential consumer services can be safely disabled or unloaded without breaking compilation, simulators, or iOS device debugging:

| Service / Domain | Purpose | Safe Action |
|---|---|---|
| **Spotlight Indexing** | Continuous background metadata indexing of builds | `sudo mdutil -a -i off`<br>Exclude build artifacts & `DerivedData` |
| **Siri & Dictation** | Voice recognition and assistant daemons | Disable in System Settings<br>`defaults write com.apple.assistant.support "Assistant Enabled" -bool false` |
| **Game Center** | Social gaming daemon (`gamed`) | `launchctl disable gui/$UID/com.apple.gamed` |
| **Screen Time** | Usage tracking and parental control daemon | `launchctl disable gui/$UID/com.apple.ScreenTimeAgent`<br>`sudo defaults write /Library/Preferences/com.apple.ScreenTimeAgent ScreenTimeEnabled -bool false` |
| **Photos Analysis** | Machine learning photo tagging (`mediaanalysisd`, `photoanalysisd`) | Keep Photos unconfigured; disable per-user agents if running |
| **Diagnostic Reports & Telemetry** | Automated Apple telemetry uploads | `defaults write com.apple.CrashReporter DialogType -string "none"`<br>`defaults write -g AutoSubmit -bool false` |
| **AirDrop & Sharing UI** | Bonjour file sharing discovery UI | Disable AirDrop discovery in Finder preferences |
| **Automatic Updates** | Background macOS download & install | `sudo defaults write /Library/Preferences/com.apple.SoftwareUpdate AutomaticDownload -bool false`<br>`sudo defaults write com.apple.SoftwareUpdate AutomaticCheckEnabled -bool false` |

---

## 2. Hard "NO-TOUCH" Boundary: What Must Remain Active

Disabling any of the following services will break Xcode compilation, signing, or debugging:

| Component | Essential Services / Daemons | Why It Must Not Be Touched |
|---|---|---|
| **Code Signing & Keychain** | `securityd`, `secd`, `trustd`, `authd` | Required by `/usr/bin/codesign` to read certificates and private keys from the keychain. |
| **USB & Mobile Multiplexing** | `usbmuxd`, `com.apple.usbmuxd` | Multiplexes USB and network connections to physical iOS devices. Without it, physical iPhone debugging fails. |
| **CoreDevice Subsystem** | `com.apple.CoreDevice.*`, `remoted` | Modern iOS 17+ device communication layer (used by `xcrun devicectl`). |
| **CoreSimulator Subsystem** | `com.apple.CoreSimulator.*`, `com.apple.CoreSimulator.CoreSimulatorService` | Manages booted iOS simulator runtimes and IPC channels. |
| **Metal Compiler & Shaders** | `com.apple.cvmsCompAgent*`, Metal toolchain | Compiles Metal shaders and graphics pipelines during app builds. |
| **Developer Tools Daemon** | `com.apple.dt.*`, `taskgated` | Controls process debugging, entitlement checking, and Instruments profiling. |
| **POSIX IPC / Launchd** | System launchd, `launchproxy` | Core XPC message routing between developer tools and system frameworks. |

---

## 3. Automated Debloat Script (`xcode_debloat.sh`)

Run this script inside the macOS guest as the developer user:

```bash
#!/bin/bash
set -euo pipefail

UID_CI=$(id -u)
echo "=== Applying Safe Xcode CI / Dev Debloat for User $UID_CI ==="

# 1. Turn off Siri
defaults write com.apple.assistant.support "Assistant Enabled" -bool false
defaults write com.apple.assistant.backedup "Use-retries-only" -bool true
defaults write com.apple.Siri StatusMenuVisible -bool false

# 2. Turn off Game Center and Screen Time agents
for AGENT in \
  "com.apple.gamed" \
  "com.apple.ScreenTimeAgent" \
  "com.apple.telephonyutilities.callservicesd"; do
  echo "Disabling $AGENT..."
  launchctl disable "gui/$UID_CI/$AGENT" 2>/dev/null || true
  launchctl bootout "gui/$UID_CI/$AGENT" 2>/dev/null || true
done

# 3. Disable Spotlight Indexing on all volumes
sudo mdutil -a -i off

# 4. Suppress crash dialogs & telemetry
defaults write com.apple.CrashReporter DialogType -string "none"
defaults write -g AutoSubmit -bool false
sudo defaults write /Library/Preferences/com.apple.SubmitDiagInfo AutoSubmit -bool false

# 5. Disable sleep and screensaver
sudo pmset -a sleep 0 displaysleep 0 disksleep 0
defaults -currentHost write com.apple.screensaver idleTime 0

# 6. Disable automatic software updates
sudo defaults write /Library/Preferences/com.apple.SoftwareUpdate AutomaticDownload -bool false
sudo defaults write com.apple.SoftwareUpdate AutomaticCheckEnabled -bool false
sudo defaults write com.apple.commerce AutoUpdate -bool false
sudo defaults write com.apple.commerce AutoUpdateRestartRequired -bool false

echo "=== Xcode Environment Debloat Applied Successfully ==="
```

### Rollback Procedure
To re-enable any disabled agent:
```bash
launchctl enable "gui/$UID_CI/com.apple.gamed"
launchctl bootstrap "gui/$UID_CI" /System/Library/LaunchAgents/com.apple.gamed.plist
sudo mdutil -a -i on
```

---

## 4. Headless CI Runner & Signing Configuration

When running Xcode via SSH or headless CI:
1. **Xcode First Launch & License:**
   ```bash
   sudo xcode-select -s /Applications/Xcode.app/Contents/Developer
   sudo xcodebuild -runFirstLaunch
   sudo xcodebuild -license accept
   ```
2. **Simulator Runtimes:**
   Download only the required target platforms:
   ```bash
   xcodebuild -downloadPlatform iOS
   ```
3. **Keychain Unlocking over SSH:**
   SSH sessions do not automatically unlock the macOS login keychain. Always unlock the signing keychain explicitly before building:
   ```bash
   security unlock-keychain -p "$KEYCHAIN_PASSWORD" ~/Library/Keychains/login.keychain-db
   security set-keychain-settings -lut 21600 ~/Library/Keychains/login.keychain-db
   ```

---

## 5. Disk Footprint Housekeeping

Reclaim space by deleting build caches and stale simulator runtimes:

```bash
# 1. Prune Xcode DerivedData
rm -rf ~/Library/Developer/Xcode/DerivedData/*

# 2. Delete unavailable / stale simulators
xcrun simctl delete unavailable

# 3. Prune old iOS DeviceSupport symbols
rm -rf ~/Library/Developer/Xcode/iOS\ DeviceSupport/*

# 4. Clear user caches
rm -rf ~/Library/Caches/com.apple.dt.XCode/*
```
