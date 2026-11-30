#!/bin/bash
set -e

echo "=== Applying macOS Tahoe Performance & Speed Optimizations ==="

echo "1. Reducing Transparency and Motion (WindowServer compositor relief)..."
defaults write com.apple.universalaccess reduceTransparency -bool true
defaults write com.apple.universalaccess reduceMotion -bool true
defaults write com.apple.Accessibility ReduceMotionEnabled -int 1
defaults write com.apple.Accessibility DifferentiateWithoutColor -int 1

echo "2. Disabling Window and AppKit animations..."
defaults write NSGlobalDomain NSAutomaticWindowAnimationsEnabled -bool false
defaults write NSGlobalDomain NSWindowResizeTime -float 0.001
defaults write -g NSScrollAnimationEnabled -bool false
defaults write -g NSScrollViewRubberbanding -bool false
defaults write -g QLPanelAnimationDuration -float 0
defaults write -g NSToolbarFullScreenAnimationDuration -float 0

echo "3. Disabling Dock animations, bouncing, and magnification..."
defaults write com.apple.dock launchanim -bool false
defaults write com.apple.dock mineffect -string "scale"
defaults write com.apple.dock expose-animation-duration -float 0
defaults write com.apple.dock autohide-delay -float 0
defaults write com.apple.dock autohide-time-modifier -float 0
defaults write com.apple.dock no-bouncing -bool true
defaults write com.apple.dock magnification -bool false
defaults write com.apple.dock mru-spaces -bool false
defaults write com.apple.dock show-recents -bool false

echo "4. Disabling Finder animations..."
defaults write com.apple.finder DisableAllAnimations -bool true
defaults write com.apple.finder FXEnableExtensionChangeWarning -bool false

echo "5. Disabling Stage Manager thumbnails and window compositor layers..."
defaults write com.apple.WindowManager GloballyEnabled -bool false
defaults write com.apple.WindowManager EnableStandardClickToShowDesktop -bool false

echo "6. Disabling Screensaver idle timeout..."
defaults -currentHost write com.apple.screensaver idleTime 0

echo "7. Disabling background App Nap / App Sleep..."
defaults write NSGlobalDomain NSAppSleepDisabled -bool YES

echo "8. Disabling crash reporter dialog delays..."
defaults write com.apple.CrashReporter DialogType -string "none"

echo "9. Restarting UI services (Dock, Finder, SystemUIServer)..."
killall Dock Finder SystemUIServer 2>/dev/null || true

echo "=== All user-level speed tweaks applied successfully! ==="
