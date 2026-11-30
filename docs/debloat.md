# Minimal macOS for Xcode and iOS CI

## Executive answer

A literal “disable 99% of macOS” build is neither achievable nor desirable. Xcode is not a self-contained Unix compiler: device deployment, Simulator, signing, testing, Metal, keychains, networking, privacy authorization, package resolution, and the GUI session all depend on macOS services. Many launchd jobs are demand-started virtual services, so seeing hundreds of registered labels does **not** mean hundreds of idle processes are consuming material CPU or memory.[^1]

The defensible design is a **dedicated build Mac**, no personal Apple Account, no personal data, only required Xcode platforms, a small and audited denylist, and an immutable reprovisioning process. Keep SIP and the signed system volume enabled. Apple’s signed system volume verifies system content and rejects tampering; weakening it makes the host harder to update, less trustworthy for code signing, and more fragile without producing proportional CI performance gains.[^2][^3]

This guide therefore has two layers:

- **Supported baseline:** preferences, configuration profiles, `mdutil`, runner isolation, controlled updates, and removal of optional Xcode assets.
- **Aggressive launchd layer:** exact `launchctl disable` and `bootout` operations for narrow feature groups, with preflight checks and rollback. Some Apple jobs will reject these operations while SIP is active; that is a safety boundary, not an invitation to disable SIP.

The blunt recommendation is to stop after the supported baseline unless measurement identifies a named process causing real CPU, memory, network, or disk contention.

## Version strategy

macOS Tahoe’s version number is **26**, not 16. Pin macOS, Xcode, SDK, simulator runtime, and Swift as one tested image; “latest Xcode” is not a reproducible CI specification.

| Host | Practical Xcode line | Important limitation |
|---|---|---|
| Sonoma 14 | Xcode 15 and compatible Xcode 16 releases | Sonoma does not support every newer Xcode release; Apple also notes that iOS 15 and watchOS 8 Simulators are unavailable on Sonoma.[^4] |
| Sequoia 15 | Xcode 16; Xcode 26 from macOS 15.6 | Xcode 26 requires Sequoia 15.6 or later.[^5] |
| Tahoe 26 | Xcode 26 and later compatible releases | Prefer it only when the required Xcode/SDK matrix needs it; do not upgrade a stable runner merely to be current. |

Before provisioning, choose an exact combination from Apple’s Xcode system-requirements table rather than relying on the App Store’s current build.[^4]

## Non-negotiable keep list

Do **not** disable, remove, rename, or edit the plists for these classes. Some labels vary by release or are XPC services embedded in frameworks/Xcode rather than ordinary files in `/System/Library/Launch*`.

| Area | Keep | Why |
|---|---|---|
| Xcode CLI | `xcodebuild`, `xcrun`, `devicectl`, `simctl`, `xctrace`, `clang`, `swift`, `git` | `devicectl`, `simctl`, `xcodebuild`, and other tools require the full Xcode app and selected developer directory.[^6][^7] |
| Physical devices | `com.apple.usbmuxd`, MobileDevice framework services, `mobiledeviceupdater`, `lockdownd`-related host support | `usbmuxd` is the host gateway used by Xcode and other Apple tools to communicate with attached iOS devices.[^8] |
| Modern devices | CoreDevice services, `devicectl`, device discovery/pairing services | Required for installing, launching, debugging, collecting diagnostics, and interacting with recent iOS devices. |
| Simulator | CoreSimulatorService, `com.apple.CoreSimulator.*`, SimulatorTrampoline, `testmanagerd`, XCTest services | Required for creating, booting, installing to, and testing simulators. |
| Signing | `securityd`, `secd`, `trustd`, `authd`, keychain services, `codesign`, provisioning-profile services | CI must unlock a keychain and allow `codesign` to access the private key; Apple recommends keeping certificate and key together.[^9] |
| Toolchains | Metal toolchain and `MTLAssetUpgraderD`, `xcrun`, SDK/toolchain support | Needed by projects compiling Metal shaders or consuming Metal assets. |
| OS substrate | `launchd`, `runningboardd`, `configd`, `notifyd`, `distnoted`, `cfprefsd`, `lsd`, `containermanagerd`, `fseventsd`, `logd`, `tccd`, `opendirectoryd`, `mDNSResponder`, `powerd` | These are platform substrate, IPC, preferences, containers, filesystem events, logging, privacy, identity, networking, or power management—not optional “apps.” |
| Updates/assets | `softwareupdated`, MobileAsset/background asset services | Manual OS updates, security content, Xcode components, and simulator runtime acquisition can depend on them. Disable scheduling, not the underlying service. |
| Diagnostics needed by tests | local crash reporting and `.xcresult` collection | Disable **submission**, not creation of local crash reports; CI failures need evidence. |

`DeveloperDiskImage` is an Xcode platform asset, not a daemon. Do not delete device-support content merely because it is not running as a service; doing so can remove the exact support files needed for device debugging.

## Install Xcode cleanly

Use the full Xcode application. Apple’s separate Command Line Tools package includes a macOS SDK and compiler tools, but `xcodebuild` and `xctrace` ship only with Xcode.[^6]

```bash
sudo xcode-select --switch /Applications/Xcode.app/Contents/Developer
sudo xcodebuild -license accept
sudo xcodebuild -runFirstLaunch

xcode-select --print-path
xcodebuild -version
xcrun --find xcodebuild
xcrun --find simctl
xcrun --find devicectl
xcrun --find xctrace
xcrun swift --version
git --version
```

Install only the iOS runtime required by the test matrix:

```bash
# Latest compatible iOS runtime
xcodebuild -downloadPlatform iOS

# Specific runtime when supported by this Xcode release
xcodebuild -downloadPlatform iOS \
  -buildVersion 18.6 \
  -architectureVariant arm64

# Cache an installer artifact for a fleet
mkdir -p /Users/Shared/SimulatorRuntimes
xcodebuild -downloadPlatform iOS \
  -buildVersion 18.6 \
  -architectureVariant arm64 \
  -exportPath /Users/Shared/SimulatorRuntimes

# Import a previously exported runtime
xcodebuild -importPlatform /Users/Shared/SimulatorRuntimes/<runtime>.dmg
```

Apple documents `-downloadPlatform`, `-buildVersion`, `-architectureVariant`, and `-exportPath` for command-line runtime management. On Apple silicon, use `arm64` unless the CI matrix specifically requires a universal runtime.[^10]

Verify before debloating:

```bash
xcrun simctl list runtimes
xcrun simctl list devices available
xcrun devicectl list devices
xcodebuild -showsdks
xcodebuild -project App.xcodeproj -scheme App -showBuildSettings >/tmp/build-settings.txt
```

## Create a baseline snapshot

Run this while logged in as the future CI user. LaunchAgents live in a GUI/user domain, while LaunchDaemons live in the privileged system domain.[^11][^1]

```bash
mkdir -p "$HOME/macos-ci-baseline"
B="$HOME/macos-ci-baseline"

sw_vers >"$B/sw_vers.txt"
uname -a >"$B/uname.txt"
system_profiler SPHardwareDataType >"$B/hardware.txt"
xcodebuild -version >"$B/xcode-version.txt"
xcode-select -p >"$B/xcode-select.txt"
csrutil status >"$B/sip.txt" 2>&1 || true

launchctl print-disabled "gui/$(id -u)" >"$B/disabled-gui.txt"
sudo launchctl print-disabled system >"$B/disabled-system.txt"
launchctl print "gui/$(id -u)" >"$B/gui-domain.txt"
sudo launchctl print system >"$B/system-domain.txt"

find /System/Library/LaunchAgents /System/Library/LaunchDaemons \
     /Library/LaunchAgents /Library/LaunchDaemons \
     -type f -name '*.plist' -print | sort >"$B/launch-plists.txt"

profiles status -type enrollment >"$B/enrollment.txt" 2>&1 || true
pmset -g custom >"$B/pmset.txt"
df -h >"$B/disk.txt"
```

The newer `launchctl print` output is explicitly not a stable machine API, so archive it for human diffing but do not build a brittle parser around its formatting.[^1]

## Understand launchctl

Use service targets, not hard-coded UID 501:

```bash
UID_NUM="$(id -u)"
GUI="gui/$UID_NUM"

# Persistently block future loading, then stop the current instance
launchctl disable "$GUI/com.apple.example"
launchctl bootout "$GUI/com.apple.example" 2>/dev/null || true

sudo launchctl disable "system/com.apple.example"
sudo launchctl bootout "system/com.apple.example" 2>/dev/null || true

# Inspect
launchctl print-disabled "$GUI"
sudo launchctl print-disabled system
launchctl print "$GUI/com.apple.example"

# Restore persistence state; logout/reboot lets the OS load it normally
launchctl enable "$GUI/com.apple.example"
sudo launchctl enable "system/com.apple.example"
```

`disable` persists across boots and prevents loading until `enable` is called; `bootout` removes the currently registered service. `system/abel>` requires root for modification, while `gui/<uid>/abel>` addresses the logged-in user’s GUI domain.[^1]

Do not edit Apple plists. Apple-supplied LaunchAgents and LaunchDaemons are in `/System/Library`, which sits on the protected system volume; administrator-provided jobs belong under `/Library`, and user jobs belong under `~/Library`.[^11][^2]

Use this preflight helper to avoid pretending a label exists on all three operating systems:

```bash
find_plist() {
  local label="$1"
  local p
  for p in \
    "/System/Library/LaunchAgents/$label.plist" \
    "/System/Library/LaunchDaemons/$label.plist" \
    "/Library/LaunchAgents/$label.plist" \
    "/Library/LaunchDaemons/$label.plist"; do
    [[ -e "$p" ]] && printf '%s\n' "$p"
  done
}

for label in com.apple.bird com.apple.ScreenTimeAgent com.apple.usbmuxd; do
  printf '\n[%s]\n' "$label"
  find_plist "$label"
done
```

A missing plist is not proof that a feature is absent: newer services can be embedded XPC jobs or generated dynamically. A command returning “Could not find service” should be logged and skipped, never “fixed” by deleting nearby files.

## Supported restrictions first

For managed dedicated Macs, enforce user-facing restrictions with MDM instead of fighting launchd. Apple supports disabling AirDrop, Siri, iCloud document sync, Game Center, iCloud Photos, iCloud Keychain, and other capabilities through restrictions; availability and supervision requirements vary by OS release.[^12][^13][^14][^15]

Example `com.apple.applicationaccess` payload dictionary:

```xml
<dict>
  <key>PayloadType</key>
  <string>com.apple.applicationaccess</string>
  <key>PayloadVersion</key>
  <integer>1</integer>
  <key>PayloadIdentifier</key>
  <string>dev.example.xcode-ci.restrictions</string>
  <key>PayloadUUID</key>
  <string>REPLACE-WITH-A-REAL-UUID</string>
  <key>PayloadDisplayName</key>
  <string>Xcode CI Restrictions</string>

  <key>allowAssistant</key>
  <false/>
  <key>allowAirDrop</key>
  <false/>
  <key>allowCloudDocumentSync</key>
  <false/>
  <key>allowCloudPhotoLibrary</key>
  <false/>
  <key>allowCloudKeychainSync</key>
  <false/>
  <key>allowCloudBookmarks</key>
  <false/>
  <key>allowCloudMail</key>
  <false/>
  <key>allowCloudCalendar</key>
  <false/>
  <key>allowCloudReminders</key>
  <false/>
  <key>allowCloudAddressBook</key>
  <false/>
  <key>allowGameCenter</key>
  <false/>
  <key>allowDiagnosticSubmission</key>
  <false/>
  <key>allowFingerprintForUnlock</key>
  <false/>
  <key>allowSpotlightInternetResults</key>
  <false/>
  <key>allowAccountModification</key>
  <false/>
</dict>
```

Do not paste only that dictionary into `profiles`; it must be wrapped in a valid configuration-profile envelope with unique UUIDs and deployed through the MDM used by the organization. `allowCloudPhotoLibrary`, `allowCloudKeychainSync`, and the other iCloud controls are documented restriction keys, and macOS 14 changed supervision behavior for several restrictions.[^16][^17][^18]

For an unmanaged CI Mac, the simplest equivalent is more robust: create a local CI account, never sign it into an Apple Account, remove Internet Accounts, and use API keys/provisioning assets supplied only for jobs.

## Conservative defaults

Apply these as the logged-in CI user unless `sudo` is shown. Defaults are implementation details and may move between releases; verify after every OS update.

### Siri and suggestions

```bash
defaults write com.apple.assistant.support 'Assistant Enabled' -bool false
defaults write com.apple.Siri StatusMenuVisible -bool false
defaults write com.apple.Siri LockscreenEnabled -bool false
defaults write com.apple.Siri VoiceTriggerUserEnabled -bool false
defaults write com.apple.Siri TypeToSiriEnabled -bool false
defaults write com.apple.assistant.support 'Siri Data Sharing Opt-In Status' -int 2

killall cfprefsd 2>/dev/null || true
killall SystemUIServer 2>/dev/null || true
```

These preference domains and keys are used by established CIS audit guidance, but Tahoe can require the GUI or a managed Siri payload for parts of “Listen for Siri”; therefore validate the resulting UI rather than assuming every write took effect.[^19][^20]

### Analytics submission

```bash
sudo defaults write "/Library/Application Support/CrashReporter/DiagnosticMessagesHistory.plist" \
  AutoSubmit -bool false
sudo defaults write "/Library/Application Support/CrashReporter/DiagnosticMessagesHistory.plist" \
  ThirdPartyDataSubmit -bool false

defaults write com.apple.assistant.support 'Siri Data Sharing Opt-In Status' -int 2
```

This stops automatic sharing while preserving local reports for debugging. Apple states that analytics sharing is opt-in and can be disabled in Privacy & Security; Console continues to expose local analytics even when automatic submission is off.[^21][^22]

### Spotlight indexing

The supported control is `mdutil`, not unloading `mds`:

```bash
sudo mdutil -i off /
sudo mdutil -d /
mdutil -s /

# Optional: erase the existing index only after confirming it is unnecessary
sudo mdutil -E /
```

`mdutil -i off` controls indexing; `-d` disables Spotlight searches on that volume; `-E` erases and may rebuild a store when appropriate. Expect Finder search, Mail search, metadata queries, and some developer navigation outside Xcode to degrade. Xcode’s own source index is separate and stored in DerivedData, so this does not eliminate Xcode indexing.[^23]

To restore:

```bash
sudo mdutil -i on /
sudo mdutil -E /
```

### Notifications

For a GUI workstation, prefer a permanent Focus and disable notifications per app. For a disposable CI user, the launchd operation is:

```bash
UID_NUM="$(id -u)"
launchctl disable "gui/$UID_NUM/com.apple.notificationcenterui.agent"
launchctl bootout "gui/$UID_NUM/com.apple.notificationcenterui.agent" 2>/dev/null || true
killall NotificationCenter 2>/dev/null || true
```

Some older builds use `com.apple.notificationcenterui` without `.agent`; discover the actual label before changing it. **Do not disable `usernoted`, `notifyd`, `distnoted`, or `donotdisturbd`**: those are broader notification/IPC substrate, and the community debloat source itself warns that removing `donotdisturbd` breaks Notification Center.[^24]

### Automatic updates

A reproducible runner should not update itself in the middle of a job, but permanently disabling security content is reckless. Recommended policy: disable automatic full OS/app updates, retain security/system-data updates, and patch during a scheduled maintenance window.

```bash
sudo softwareupdate --schedule off

sudo defaults write /Library/Preferences/com.apple.SoftwareUpdate \
  AutomaticCheckEnabled -bool false
sudo defaults write /Library/Preferences/com.apple.SoftwareUpdate \
  AutomaticDownload -bool false
sudo defaults write /Library/Preferences/com.apple.SoftwareUpdate \
  AutomaticallyInstallMacOSUpdates -bool false
sudo defaults write /Library/Preferences/com.apple.commerce \
  AutoUpdate -bool false

# Keep security data/signatures unless the runner is fully disposable and rebuilt often
sudo defaults write /Library/Preferences/com.apple.SoftwareUpdate \
  ConfigDataInstall -bool true
sudo defaults write /Library/Preferences/com.apple.SoftwareUpdate \
  CriticalUpdateInstall -bool true
```

`softwareupdate --schedule off` disables scheduled checking while retaining manual `--list` and `--install` operations. `ConfigDataInstall` and `CriticalUpdateInstall` cover security responses/system files and should normally remain enabled.[^25][^26][^27]

For a fully frozen, network-isolated image, set those last two keys to `false` as well, but treat the image as expiring and rebuild it on a fixed cadence. On supervised macOS 14 and later, Apple’s declarative Software Update configuration can enforce download and install behavior; on Tahoe, that is preferable to legacy preference keys.[^28][^29][^30]

Manual maintenance:

```bash
sudo softwareupdate --schedule on
softwareupdate --list
sudo softwareupdate --install --recommended --restart
# Reapply the pinned policy only after the Xcode smoke test passes.
```

Do **not** disable `com.apple.softwareupdated`; it also removes the supported manual control plane and can interfere with assets needed by the toolchain.

## Aggressive feature denylist

The following script is intentionally category-based. Start with one category, reboot, run the validation suite, and only then add another. Labels were observed across Sonoma/Sequoia-era systems and can change or disappear in Tahoe; a public Sequoia debloat list explicitly warns users to adapt it rather than run it unchanged.[^31]

```bash
#!/bin/zsh
set -u

UID_NUM="$(id -u)"
GUI="gui/$UID_NUM"
LOG="$HOME/Library/Logs/xcode-ci-debloat.log"
mkdir -p "${LOG:h}"
exec > >(tee -a "$LOG") 2>&1

KEEP_RE='(CoreSimulator|CoreDevice|usbmuxd|mobiledevice|testmanagerd|securityd|secd|trustd|authd|tccd|xcode|Xcode|Metal|MTLAsset|softwareupdated|mobileassetd|containermanagerd|runningboardd|cfprefsd|distnoted|notifyd|logd|configd|mDNSResponder|powerd)'

disable_gui() {
  local label="$1"
  if [[ "$label" =~ $KEEP_RE ]]; then
    print "REFUSE keep-listed GUI service: $label"
    return 2
  fi
  print "GUI disable: $label"
  launchctl disable "$GUI/$label" || true
  launchctl bootout "$GUI/$label" 2>/dev/null || true
}

disable_system() {
  local label="$1"
  if [[ "$label" =~ $KEEP_RE ]]; then
    print "REFUSE keep-listed system service: $label"
    return 2
  fi
  print "SYSTEM disable: $label"
  sudo launchctl disable "system/$label" || true
  sudo launchctl bootout "system/$label" 2>/dev/null || true
}

# Uncomment exactly the categories accepted for this machine.

SIRI_GUI=(
  com.apple.assistantd
  com.apple.assistant_service
  com.apple.assistant_cdmd
  com.apple.Siri.agent
  com.apple.siriknowledged
  com.apple.siriinferenced
  com.apple.sirittsd
  com.apple.SiriTTSTrainingAgent
  com.apple.siriactionsd
  com.apple.corespeechd
  com.apple.parsecd
  com.apple.parsec-fbf
  com.apple.suggestd
  com.apple.knowledge-agent
)

ICLOUD_GUI=(
  com.apple.bird
  com.apple.cloudd
  com.apple.CloudSettingsSyncAgent
  com.apple.cloudpaird
  com.apple.iCloudNotificationAgent
  com.apple.iCloudUserNotifications
  com.apple.icloudmailagent
  com.apple.biomesyncd
  com.apple.security.cloudkeychainproxy3
  com.apple.protectedcloudstorage.protectedcloudkeysyncing
)
ICLOUD_SYSTEM=(
  com.apple.cloudd
)

PHOTOS_GUI=(
  com.apple.cloudphotod
  com.apple.photolibraryd
  com.apple.photoanalysisd
  com.apple.mediaanalysisd
  com.apple.mediastream.mstreamd
)

SAFARI_SYNC_GUI=(
  com.apple.SafariBookmarksSyncAgent
  com.apple.SafariCloudHistoryPushAgent
  com.apple.Safari.History
  com.apple.SafariHistoryServiceAgent
  com.apple.Safari.PasswordBreachAgent
  com.apple.SafariNotificationAgent
)

GAMECENTER_GUI=(
  com.apple.gamed
  com.apple.GameController.gamecontrolleragentd
)
GAMECENTER_SYSTEM=(
  com.apple.GameController.gamecontrollerd
)

SCREENTIME_GUI=(
  com.apple.ScreenTimeAgent
  com.apple.UsageTrackingAgent
  com.apple.familycontrols.useragent
)
SCREENTIME_SYSTEM=(
  com.apple.familycontrols
)

AIRDROP_GUI=(
  com.apple.sharingd
  com.apple.rapportd
  com.apple.rapportd-user
)
AIRDROP_SYSTEM=(
  com.apple.rapportd
)

TELEMETRY_GUI=(
  com.apple.diagnostics_agent
  com.apple.inputanalyticsd
  com.apple.geoanalyticsd
  com.apple.siri-distributed-evaluation
  com.apple.proactiveeventtrackerd
)
TELEMETRY_SYSTEM=(
  com.apple.analyticsd
  com.apple.audioanalyticsd
  com.apple.ecosystemanalyticsd
  com.apple.SubmitDiagInfo
  com.apple.DiagnosticReportMover
  com.apple.wifianalyticsd
)

# Example selection for a USB-only, no-Apple-Account CI runner:
SELECTED_GUI=(
  ${SIRI_GUI[@]}
  ${ICLOUD_GUI[@]}
  ${PHOTOS_GUI[@]}
  ${SAFARI_SYNC_GUI[@]}
  ${SCREENTIME_GUI[@]}
  ${TELEMETRY_GUI[@]}
)
SELECTED_SYSTEM=(
  ${ICLOUD_SYSTEM[@]}
  ${SCREENTIME_SYSTEM[@]}
  ${TELEMETRY_SYSTEM[@]}
)

for label in ${SELECTED_GUI[@]}; do disable_gui "$label"; done
for label in ${SELECTED_SYSTEM[@]}; do disable_system "$label"; done

print '--- GUI disabled state ---'
launchctl print-disabled "$GUI"
print '--- System disabled state ---'
sudo launchctl print-disabled system
print 'Reboot, then run the Xcode validation suite.'
```

The feature-to-service mapping is not guesswork: `bird` backs Documents in the Cloud; `ScreenTimeAgent` supports Screen Time; `sharingd` enables AirDrop/Handoff-related functions; Photos uses separate `photolibraryd`, `photoanalysisd`, `cloudphotod`, `mstreamd`, and `mediaanalysisd` agents.[^32][^33][^24]

### Feature caveats

| Feature group | Usually acceptable on dedicated CI | Important collateral damage |
|---|---|---|
| Siri | Disable defaults and Siri agents | Voice input, dictation-related paths, Shortcuts actions, suggestions, and some intelligence features disappear. |
| iCloud / `bird` | Disable only when the CI user is not signed into an Apple Account | iCloud Drive, CloudKit-backed user data, cloud keychain, Find My, and some Apple-app state stop working. Do not disable `akd`, `appleaccountd`, `trustd`, or `apsd` merely because their names look cloud-related; provisioning and Apple authentication may need them. |
| Photos | Safe for build/test hosts that never use Photos/media analysis | Photo picker behavior involving a real Photos library, image analysis, and iCloud Photos cease to work. |
| Safari sync | Safe if Safari/iCloud bookmarks/history are irrelevant | Do not remove WebKit, `webinspectord`, networking, trust, or Safari runtime components; iOS web views and web tests can depend on the same platform frameworks. |
| Game Center | Disable `gamed`; disable controller daemon only if no tests use game controllers | `gamecontrollerd` arbitrates physical controller access, so it is not synonymous with Game Center.[^31] |
| Screen Time | Usually safe for an unmanaged CI-only account | Family Controls and Screen Time API tests will no longer represent production behavior. |
| AirDrop/Handoff | Safe for Ethernet/USB-only CI | `sharingd` and `rapportd` also affect Handoff, nearby-device communication, Instant Hotspot, and screen mirroring. Do not disable them when using wireless device discovery/debugging.[^31] |
| Telemetry | Disable upload-oriented jobs and opt-outs | Keep local crash/report generation. Disabling all diagnostics makes flaky CI failures much harder to diagnose. |

### Notification Center separately

Do not place Notification Center in the main script until a logged-in Aqua-session test run has passed. UI tests can trigger permission and notification surfaces even if the product itself does not use notifications.

```bash
UID_NUM="$(id -u)"
for label in \
  com.apple.notificationcenterui.agent \
  com.apple.notificationcenterui; do
  launchctl disable "gui/$UID_NUM/$label" 2>/dev/null || true
  launchctl bootout "gui/$UID_NUM/$label" 2>/dev/null || true
done
```

### Spotlight hard-off tier

Use `mdutil` first. If the host is disposable, SIP permits it, and profiling proves `mds`/`mdworker` materially harmful, this is the narrower hard-off set:

```bash
UID_NUM="$(id -u)"
GUI="gui/$UID_NUM"

for label in \
  com.apple.corespotlightd \
  com.apple.Spotlight \
  com.apple.spotlightknowledged \
  com.apple.corespotlightservice \
  com.apple.mdworker.mail \
  com.apple.mdworker.shared \
  com.apple.mdworker.single.arm64 \
  com.apple.mdworker.single.x86_64 \
  com.apple.mdworker.sizing \
  com.apple.metadata.mdbulkimport \
  com.apple.metadata.mdflagwriter \
  com.apple.metadata.mdwrite; do
  launchctl disable "$GUI/$label" 2>/dev/null || true
  launchctl bootout "$GUI/$label" 2>/dev/null || true
done

for label in \
  com.apple.metadata.mds \
  com.apple.metadata.mds.index \
  com.apple.metadata.mds.scan \
  com.apple.metadata.mdbulkimport \
  com.apple.metadata.mds.spindump; do
  sudo launchctl disable "system/$label" 2>/dev/null || true
  sudo launchctl bootout "system/$label" 2>/dev/null || true
done
```

This label set is derived from a Sonoma/Sequoia community minimization script, not an Apple-supported compatibility contract. Expect some labels to be absent and protected system jobs to reject modification.[^34]

### Biometrics

Do not boot out `authd`, `securityd`, `secd`, LocalAuthentication, or keychain services. On a CI-only Mac, disable Touch ID usage through the supported restriction `allowFingerprintForUnlock=false`, remove stored fingerprints, and use a non-biometric CI keychain. Apple’s macOS restriction can require a password instead of Touch ID for unlock.[^15]

If the machine has no biometric hardware, `com.apple.biometrickitd` is generally not a performance problem. Disabling it to remove an idle, demand-driven endpoint is cosmetic and risks breaking authentication flows, so it is deliberately excluded from the script.

### Apple Account

The cleanest “AppleID sync off” state is **no Apple Account on the CI user** plus `allowAccountModification=false`. Do not launchctl-disable `akd`, `appleaccountd`, `amsaccountsd`, `storeaccountd`, `trustd`, `secd`, or `apsd` on a signing runner: account UI is optional, but authentication, certificate trust, push-mediated service communication, and provisioning are intertwined.

Use App Store Connect API-key authentication where supported. Xcode supports passing `authenticationKeyPath`, `authenticationKeyID`, and `authenticationKeyIssuerID` to `xcodebuild` for headless automatic-signing workflows.[^35]

## Rollback

Rollback only the labels actually recorded in a manifest. Do not delete `/private/var/db/com.apple.xpc.launchd/*`; that wipes unrelated launchd state and is a poor recovery method.

```bash
UID_NUM="$(id -u)"
GUI="gui/$UID_NUM"

restore_gui() {
  local label="$1"
  launchctl enable "$GUI/$label" || true
}

restore_system() {
  local label="$1"
  sudo launchctl enable "system/$label" || true
}

# Example
restore_gui com.apple.bird
restore_gui com.apple.ScreenTimeAgent
restore_system com.apple.analyticsd

# Let normal domain bootstrap occur cleanly.
sudo reboot
```

For immediate restoration when a known plist exists:

```bash
launchctl enable "gui/$(id -u)/com.apple.bird"
launchctl bootstrap "gui/$(id -u)" \
  /System/Library/LaunchAgents/com.apple.bird.plist

sudo launchctl enable system/com.apple.analyticsd
sudo launchctl bootstrap system \
  /System/Library/LaunchDaemons/com.apple.analyticsd.plist
```

`bootstrap`/`bootout` add or remove service definitions, while `enable`/`disable` control persistent eligibility; use both concepts correctly.[^1]

## Headless CI

### User model

Create two local accounts:

- `ciadmin`: administrator, SSH restricted to trusted management hosts, used only for maintenance.
- `runner`: standard user, owns source trees, DerivedData, simulators, and the signing keychain; no Apple Account and no personal data.

Enable Remote Login only for the named accounts, not “all users.” macOS Remote Login provides SSH/SFTP access and supports restricting the allowed users.[^36]

```bash
sudo systemsetup -setremotelogin on
sudo dseditgroup -o create -q com.apple.access_ssh 2>/dev/null || true
sudo dseditgroup -o edit -a ciadmin -t user com.apple.access_ssh
sudo dseditgroup -o edit -a runner  -t user com.apple.access_ssh
```

Protect SSH with keys, disable password authentication after validating keys, bind CI access to a trusted network/VPN, and never expose a signing Mac directly to the public internet.

### Aqua versus true headless

Compiler-only builds, static analysis, archive, and many unit tests can run without a visible desktop. Simulator UI testing is more reliable with a logged-in Aqua session: an SSH login with no active user creates only a command-line session, while a logged-in user creates the GUI/Aqua namespace in which all test types work.[^37]

Use automatic login **only** on a physically secured, encrypted, isolated runner where UI tests require it. Otherwise log the runner user in manually after maintenance or use a CI agent LaunchAgent in its Aqua session.

Example runner LaunchAgent:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
  "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>dev.example.ci.runner</string>
  <key>ProgramArguments</key>
  <array>
    <string>/usr/local/bin/ci-runner-start</string>
  </array>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>LimitLoadToSessionType</key>
  <string>Aqua</string>
  <key>WorkingDirectory</key>
  <string>/Users/runner</string>
  <key>StandardOutPath</key>
  <string>/Users/runner/Library/Logs/ci-runner.out.log</string>
  <key>StandardErrorPath</key>
  <string>/Users/runner/Library/Logs/ci-runner.err.log</string>
</dict>
</plist>
```

Install as `/Users/runner/Library/LaunchAgents/dev.example.ci.runner.plist`, owned by `runner`, then while logged in as that user:

```bash
plutil -lint ~/Library/LaunchAgents/dev.example.ci.runner.plist
launchctl bootstrap "gui/$(id -u)" \
  ~/Library/LaunchAgents/dev.example.ci.runner.plist
launchctl kickstart -kp "gui/$(id -u)/dev.example.ci.runner"
```

Apple’s launchd model uses `Label`, `ProgramArguments`, and optional `KeepAlive`; user LaunchAgents belong in the user’s Library.[^38]

### Power settings

For a mains-powered build Mac:

```bash
sudo pmset -a sleep 0 disksleep 0 displaysleep 10 \
  autorestart 1 powernap 0 tcpkeepalive 1 womp 1
pmset -g custom
pmset -g assertions
```

`pmset` controls sleep, wake-on-network, automatic restart after power loss, and related power policy; root is required to modify it. Wrap individual jobs with `caffeinate` rather than relying only on permanent no-sleep settings:[^39]

```bash
caffeinate -dimsu xcodebuild \
  -workspace App.xcworkspace \
  -scheme App \
  -destination 'platform=iOS Simulator,name=iPhone 16,OS=18.6' \
  test \
  -resultBundlePath "$PWD/TestResults.xcresult"
```

### Signing keychain

Create a dedicated ephemeral or runner keychain; never put CI signing keys in a developer’s login keychain.

```bash
KEYCHAIN="$HOME/Library/Keychains/ci.keychain-db"
security create-keychain -p "$CI_KEYCHAIN_PASSWORD" "$KEYCHAIN"
security set-keychain-settings -lut 21600 "$KEYCHAIN"
security unlock-keychain -p "$CI_KEYCHAIN_PASSWORD" "$KEYCHAIN"
security list-keychains -d user -s "$KEYCHAIN" \
  "$HOME/Library/Keychains/login.keychain-db"
security default-keychain -d user -s "$KEYCHAIN"

security import signing-identity.p12 \
  -k "$KEYCHAIN" \
  -P "$P12_PASSWORD" \
  -T /usr/bin/codesign \
  -T /usr/bin/security

security set-key-partition-list \
  -S apple-tool:,apple:,codesign: \
  -s \
  -k "$CI_KEYCHAIN_PASSWORD" \
  "$KEYCHAIN"

security find-identity -v -p codesigning "$KEYCHAIN"
```

Apple’s code-signing guidance specifically calls out unlocking the keychain over SSH, importing a PKCS#12 identity with `-T /usr/bin/codesign`, and setting the key partition list so headless signing does not block on a GUI authorization dialog.[^9]

Do not print secrets in CI logs. Load passwords from the runner’s secret store, delete temporary `.p12` files, and remove the ephemeral keychain after the job when practical.

### Build hygiene

Use job-specific paths to prevent state collisions:

```bash
ROOT="$RUNNER_TEMP/xcode-$CI_JOB_ID"
mkdir -p "$ROOT"/{DerivedData,SourcePackages,Results,Archives}

xcodebuild \
  -workspace App.xcworkspace \
  -scheme App \
  -derivedDataPath "$ROOT/DerivedData" \
  -clonedSourcePackagesDirPath "$ROOT/SourcePackages" \
  -resultBundlePath "$ROOT/Results/Test.xcresult" \
  -destination 'platform=iOS Simulator,name=iPhone 16,OS=18.6' \
  test
```

Always preserve `.xcresult`, logs, crash reports, and dSYMs before deleting the workspace.

## Minimal disk footprint

The biggest savings come from Xcode assets and generated data, not from deleting macOS apps.

1. Keep one Xcode version unless the build matrix explicitly needs more.
2. Install only iOS support; omit watchOS, tvOS, and visionOS runtimes.
3. Keep only simulator runtime versions present in the test matrix.
4. Put DerivedData and Swift package clones under a job directory and delete it after artifact upload.
5. Retain release `.xcarchive` and dSYM bundles according to crash-symbolication policy; archives are not disposable cache.

Inventory first:

```bash
du -sh /Applications/Xcode*.app 2>/dev/null
du -sh ~/Library/Developer/Xcode/* 2>/dev/null
du -sh ~/Library/Developer/CoreSimulator/* 2>/dev/null
xcrun simctl list runtimes
xcrun simctl list devices unavailable
```

Conservative cleanup:

```bash
xcrun simctl shutdown all
xcrun simctl delete unavailable

# Job-local build products are safe after artifact upload
rm -rf "$RUNNER_TEMP/xcode-$CI_JOB_ID"

# Shared DerivedData: remove only stale entries
find "$HOME/Library/Developer/Xcode/DerivedData" \
  -mindepth 1 -maxdepth 1 -mtime +7 -exec rm -rf {} +

# Old result bundles after retention has expired
find "$HOME/Library/Developer/Xcode" \
  -name '*.xcresult' -mtime +14 -prune -exec rm -rf {} +
```

Apple explicitly documents `xcrun simctl delete unavailable` as the way to remove devices whose runtimes are no longer available. Remove installed runtimes from Xcode Settings → Components/Platforms or with the runtime-management command supported by that Xcode; Xcode shows recoverable storage for runtime deletion.[^40][^41]

Avoid blind commands such as:

```bash
sudo rm -rf /Library/Developer/CoreSimulator
sudo rm -rf /System/Library/AssetsV2
sudo rm -rf /private/var/db/com.apple.xpc.launchd
```

Those bypass ownership and asset-management semantics, can break current runtimes or unrelated service state, and make recovery harder than reprovisioning.

## Validation gate

Every debloat image must pass this gate after a cold reboot and again after an OS/Xcode update.

```bash
set -euo pipefail

xcode-select -p
xcodebuild -version
xcodebuild -showsdks
xcrun --find clang
xcrun --find swift
xcrun --find git
xcrun --find codesign
xcrun --find simctl
xcrun --find devicectl
xcrun --find xctrace

xcrun simctl list runtimes
xcrun simctl list devices available
xcrun simctl boot 'iPhone 16'
xcrun simctl bootstatus 'iPhone 16' -b
xcrun simctl shutdown 'iPhone 16'

security find-identity -v -p codesigning

# Physical-device lane, when applicable
xcrun devicectl list devices

# Project smoke tests
xcodebuild -workspace App.xcworkspace -scheme App \
  -destination 'generic/platform=iOS' CODE_SIGNING_ALLOWED=NO build

xcodebuild -workspace App.xcworkspace -scheme App \
  -destination 'platform=iOS Simulator,name=iPhone 16,OS=18.6' \
  -resultBundlePath /tmp/Smoke.xcresult test
```

Also validate an archive/export, a signed device build, an Instruments/xctrace operation, Swift Package resolution, Metal compilation if used, device pairing/install/launch, and reboot recovery. `xcodebuild` is Apple’s supported CLI for build, test, analyze, and archive workflows.[^42]

## Troubleshooting method

When a workflow breaks, do not randomly re-enable fifty services.

```bash
# Is it persistently disabled?
launchctl print-disabled "gui/$(id -u)" | grep -i '<term>'
sudo launchctl print-disabled system | grep -i '<term>'

# Is it registered, and why/when did it exit?
launchctl print "gui/$(id -u)/abel>"
sudo launchctl print "system/abel>"

# What plist defines it?
find /System/Library/LaunchAgents /System/Library/LaunchDaemons \
     /Library/LaunchAgents /Library/LaunchDaemons \
     -name '*<term>*.plist' -print

# Read, never edit, Apple contracts
plutil -p /System/Library/LaunchAgents/<file>.plist

# Correlate with the failed test
log show --last 10m --style compact \
  --predicate 'process CONTAINS[c] "xcode" OR process CONTAINS[c] "sim" OR process CONTAINS[c] "device"'
```

Re-enable the smallest relevant category, reboot, rerun the exact failing test, and record the result. The goal is a reproducible image with an explainable delta—not the largest possible disabled-service count.

## Recommended final profiles

| Profile | SIP | GUI session | Disabled groups | Best use |
|---|---|---|---|---|
| Build-only | On | Not required | Siri, iCloud user sync, Photos, Safari sync, Screen Time, AirDrop/Handoff, telemetry submission; Spotlight via `mdutil` | Compile, analyze, archive without Simulator UI tests |
| Simulator CI | On | Logged-in Aqua recommended | Same, but keep Notification Center until tests prove independence; keep all CoreSimulator/XCTest/UI substrate | Unit, integration, and UI tests in Simulator |
| Device CI | On | Usually logged in | Keep `usbmuxd`, CoreDevice, MobileDevice, trust, keychain, `apsd`, authentication services; disable only clearly unrelated consumer features | USB device install, launch, debug, Instruments |
| Maximum unsupported | Off or reduced | Any | Broad community denylist and system-daemon bootouts | Not recommended; treat as disposable experiment, not trusted release-signing infrastructure |

The correct optimization target is **zero personal services and deterministic build state**, not “99% fewer Apple labels.” Keep SIP on, deny features through policy, disable only measured offenders, and rebuild the runner image when the service graph drifts.

---

## References

1. [launchctl(1) - GitHub Pages](https://keith.github.io/xcode-man-pages/launchctl.1.html)

2. [Signed system volume security - Apple Support](https://support.apple.com/guide/security/signed-system-volume-security-secd698747c9/web) - SSV not only helps prevent tampering with any Apple software that’s part of the operating system, it...

3. [System Integrity Protection - Apple Support (SG)](https://support.apple.com/en-sg/guide/security/secb7ea06b49/web) - macOS utilises kernel permissions to limit writability of critical system files with a feature calle...

4. [SDK and system requirements - Xcode - Apple Developer](https://developer.apple.com/xcode/system-requirements/) - Learn about using Xcode, Apple’s integrated development environment, to develop software.

5. [Xcode 26 Release Notes | Apple Developer Documentation](https://developer.apple.com/documentation/xcode-release-notes/xcode-26-release-notes) - Update your apps to use new features, and test your apps against API changes.

6. [Installing the command-line tools | Apple Developer Documentation](https://developer.apple.com/documentation/xcode/installing-the-command-line-tools) - Install command-line tools for Xcode using an installer package or the Terminal app.

7. [Xcode command-line tool reference | Apple Developer Documentation](https://developer.apple.com/documentation/xcode/xcode-command-line-tool-reference) - Distribution and continuous integration. Xcode includes a set of command-line tools that only ship w...

8. [Usbmux](https://theapplewiki.com/wiki/Usbmux) - During normal operations, iTunes communicates with the iPhone using something called usbmux – this i...

9. [Code Signing | Apple Developer Forums](https://developer.apple.com/forums/tags/code-signing?page=9) - Connect with fellow developers and Apple experts as you give and receive help on Code Signing

10. [Downloading and installing additional Xcode components](https://developer.apple.com/documentation/xcode/downloading-and-installing-additional-xcode-components) - Add more simulated devices, optional features, and support for additional platforms.

11. [Script management with launchd in Terminal on Mac - Apple Support](https://support.apple.com/guide/terminal/script-management-with-launchd-apdc6c1077b-5d5d-4d35-9c19-60f2397b2369/mac) - In Terminal on your Mac, use launchd to run a shell script as a daemon.

12. [Restrictions | Apple Developer Documentation](https://developer.apple.com/documentation/devicemanagement/restrictions) - The payload that configures restrictions on a device.

13. [Device management restrictions for Mac computers](https://support.apple.com/guide/deployment/restrictions-for-mac-depba790e53/1) - You can set restrictions, including modifying a device and its features, for Mac computers enrolled ...

14. [Device management restrictions for Mac computers](https://support.apple.com/en-ae/guide/deployment/depba790e53/web) - You can set restrictions, including modifying a device and its features, for Mac computers that enro...

15. [Device management restrictions for Mac computers](https://support.apple.com/guide/deployment/restrictions-for-mac-depba790e53/1/web/1.0) - You can set restrictions, including modifying a device and its features, for Mac computers that enro...

16. [macOS settings - Ivanti](https://help.ivanti.com/mi/help/en_US/CORE/11.x/dmgw/DMGfiles/macOS_settings.htm)

17. [Restrictions Profile | apple/device-management | DeepWiki](https://deepwiki.com/apple/device-management/2.2.1-restrictions-profile) - The Restrictions Profile is a configuration profile that allows administrators to control and limit ...

18. [Restrictions Profile Updates](https://simplemdm.com/blog/wwdc-2023-recap/) - SimpleMDM covers the 2023 Apple WWDC announcements for anticipated iOS 17 and macOS 14 Sonoma upgrad...

19. [2.13 Audit Siri Settings](https://www.tenable.com/audits/items/CIS_Apple_macOS_10.14_v2.0.0_L1.audit:eb6d92aa9e919a86a4a96e56c8d84ae1) - Audit item details for 2.13 Audit Siri Settings

20. [2.5.2.2 Ensure Listen for (Siri) Is Disabled](https://www.tenable.com/audits/items/CIS_Apple_macOS_26_Tahoe_v1.0.0_L1.audit:b296afdb46d20b0e13c4cea231357dca) - Audit item details for 2.5.2.2 Ensure Listen for (Siri) Is Disabled

21. [Share analytics information from your Mac with Apple](https://support.apple.com/en-my/guide/mac-help/mh27990/mac) - If you report a problem with your Mac, analytics information may be sent to Apple; you can opt in or...

22. [Share analytics information from your Mac with Apple](https://support.apple.com/guide/mac-help/share-analytics-information-mac-apple-mh27990/mac) - If you report a problem with your Mac, analytics information may be sent to Apple; you can opt in or...

23. [mdutil(1)](https://keith.github.io/xcode-man-pages/mdutil.1.html)

24. [Services](https://theapplewiki.com/wiki/Services) - .

25. [softwareupdate(8)](https://keith.github.io/xcode-man-pages/softwareupdate.8.html)

26. [Enforce Automatic macOS Software Updates on Endpoints](https://www.automox.com/worklets/enable-automatic-updates-macos) - Enforce AutomaticCheckEnabled, AutomaticDownload, ConfigDataInstall, CriticalUpdateInstall, and Auto...

27. [1.6 Ensure Install Security Responses and System Files Is Enabled](https://www.tenable.com/audits/items/CIS_Apple_macOS_14.0_Sonoma_v3.1.0_L1.audit:047f4b816d4705a6d40c725818af1799) - Audit item details for 1.6 Ensure Install Security Responses and System Files Is Enabled

28. [Software Update settings declarative configuration for Apple devices](https://support.apple.com/guide/deployment/software-update-settings-declarative-dep0578d8b8a/web) - Use the Software Update settings configuration declaration to enforce software updates at a certain ...

29. [Installing and enforcing software updates for Apple devices](https://support.apple.com/guide/deployment/installing-and-enforcing-software-updates-depd30715cbb/1/web/1.0) - Using declarative device management, organizations can configure different aspects of the software u...

30. [Software Update - Apple Device Policy Explorer](https://appledevicepolicy.tools/policy-explorer/detail?type=com.apple.SoftwareUpdate&branch=release) - The payload that configures the software update policy.

31. [Disable Sequoia Bloatware](https://gist.github.com/b0gdanw/b349f5f72097955cf18d6e7d8035c665?permalink_comment_id=5439650) - Disable Sequoia Bloatware. GitHub Gist: instantly share code, notes, and snippets.

32. [What Is photolibraryd on Mac? The Photos Library Agent](https://coreguard.app/insights/what-is-photolibraryd-mac/) - photolibraryd is the macOS photo library agent. What it does, how it differs from photoanalysisd and...

33. [macOS man page entries for launchctl services - GitHub Gist](https://gist.github.com/dmattera/883a4457b67534df795cdd0fa1651a26) - macOS man page entries for launchctl services. GitHub Gist: instantly share code, notes, and snippet...

34. [Macos 12/13/14/15 system daemon minimization - Off-Topic](https://forum.renoise.com/t/macos-12-13-14-15-system-daemon-minimization/68972) - UPDATED for Sequoia 15.7 and Sonoma 14.5, see last posts This is not a new trick, but I just realize...

35. [Xcode 13 Release Notes | Apple Developer Documentation](https://developer.apple.com/documentation/xcode-release-notes/xcode-13-release-notes) - Update your apps to use new features, and test your apps against API changes.

36. [Allow a remote computer to access your Mac - Apple Support](https://support.apple.com/en-gb/guide/mac-help/mchlp1066/mac) - Allow remote login on your Mac so you can use SSH or SFTP to access it from another computer.

37. [Accessing Window Server and other GUI services when running tests via SSH vs LaunchAgent](https://developer.apple.com/forums/thread/765060)

38. [Creating Launch Daemons and Agents](https://developer.apple.com/library/archive/documentation/MacOSX/Conceptual/BPSystemStartup/Chapters/CreatingLaunchdJobs.html) - Explains how to write background processes that perform work on behalf of applications or serve cont...

39. [PMSET(1)](https://keith.github.io/xcode-man-pages/pmset.1.html)

40. [Getting the Most Out of Simulator - WWDC19 - Apple Developer](https://developer.apple.com/videos/play/wwdc2019/418/) - Join us for a deep dive into the world of Simulator. Find out how Simulator works, discover features...

41. [Issue with Core Simulator Cache Co… | Apple Developer Forums](https://developer.apple.com/forums/thread/758703)

42. [Building from the Command Line with Xcode FAQ - Apple Developer](https://developer.apple.com/library/archive/technotes/tn2339/_index.html) - xcodebuild is a command-line tool that allows you to perform build, query, analyze, test, and archiv...
