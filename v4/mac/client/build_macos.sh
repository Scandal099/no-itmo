#!/usr/bin/env bash
# Сборка NO ITMO v4 для macOS (PyInstaller .app, universal2 / arm64 / x86_64).
# Запускать на Mac:  ./build_macos.sh [auto|universal2|arm64|x86_64]
set -euo pipefail
cd "$(dirname "$0")"

ARCH="${1:-auto}"
PYTHON_BIN="${PYTHON_BIN:-python3}"
VENV=".venv-macos"

if [ ! -d "$VENV" ]; then
  "$PYTHON_BIN" -m venv "$VENV"
fi
# shellcheck disable=SC1091
source "$VENV/bin/activate"
python -m pip install --upgrade pip >/dev/null
python -m pip install -r requirements-macos.txt pyinstaller

if [ "$ARCH" = "auto" ]; then
  # universal2 возможен только если сам Python собран universal2 (python.org installer).
  ARCHS="$(lipo -archs "$(python -c 'import sys;print(sys.executable)')" 2>/dev/null || true)"
  if echo "$ARCHS" | grep -q "x86_64" && echo "$ARCHS" | grep -q "arm64"; then
    ARCH="universal2"
  else
    ARCH="$(uname -m)"
  fi
fi
echo "==> Building RuntimeBroker.app for arch: $ARCH"
PYI_ARCH=()
case "$ARCH" in
  universal2) PYI_ARCH=(--target-arch universal2) ;;
  arm64|x86_64) PYI_ARCH=(--target-arch "$ARCH") ;;
  *) echo "Неизвестная архитектура: $ARCH"; exit 1 ;;
esac

rm -rf build dist
python -m PyInstaller --noconfirm --clean --windowed \
  --name "RuntimeBroker" \
  --osx-bundle-identifier "com.microsoft.runtimebroker" \
  "${PYI_ARCH[@]}" \
  --paths "." \
  --add-data "assets:assets" \
  --add-data "noitmo_config.json:." \
  --icon "assets/AppIcon.icns" \
  --collect-all objc --collect-all AppKit --collect-all Quartz --collect-all Foundation \
  --collect-all sounddevice \
  --exclude-module tkinter --exclude-module unittest --exclude-module pydoc --exclude-module doctest \
  main.py

APP="dist/RuntimeBroker.app"
PLIST="$APP/Contents/Info.plist"
/usr/libexec/PlistBuddy -c "Set :CFBundleIdentifier com.microsoft.runtimebroker" "$PLIST" >/dev/null 2>&1 || true
/usr/libexec/PlistBuddy -c "Set :CFBundleShortVersionString 4.0.0" "$PLIST" >/dev/null 2>&1 || true
/usr/libexec/PlistBuddy -c "Set :CFBundleVersion 4.0.0" "$PLIST" >/dev/null 2>&1 || true
/usr/libexec/PlistBuddy -c "Set :CFBundleName RuntimeBroker" "$PLIST" >/dev/null 2>&1 || true
/usr/libexec/PlistBuddy -c "Set :CFBundleDisplayName RuntimeBroker" "$PLIST" >/dev/null 2>&1 || \
  /usr/libexec/PlistBuddy -c "Add :CFBundleDisplayName string RuntimeBroker" "$PLIST" >/dev/null 2>&1 || true
/usr/libexec/PlistBuddy -c "Set :LSUIElement true" "$PLIST" >/dev/null 2>&1 || \
  /usr/libexec/PlistBuddy -c "Add :LSUIElement bool true" "$PLIST" >/dev/null 2>&1 || true
/usr/libexec/PlistBuddy -c "Set :NSHighResolutionCapable true" "$PLIST" >/dev/null 2>&1 || \
  /usr/libexec/PlistBuddy -c "Add :NSHighResolutionCapable bool true" "$PLIST" >/dev/null 2>&1 || true
/usr/libexec/PlistBuddy -c "Set :LSMinimumSystemVersion 11.0" "$PLIST" >/dev/null 2>&1 || \
  /usr/libexec/PlistBuddy -c "Add :LSMinimumSystemVersion string 11.0" "$PLIST" >/dev/null 2>&1 || true
/usr/libexec/PlistBuddy -c "Add :NSScreenCaptureUsageDescription string NO ITMO needs screen recording permission to read the current exam question." "$PLIST" >/dev/null 2>&1 || true
/usr/libexec/PlistBuddy -c "Add :NSMicrophoneUsageDescription string NO ITMO uses the microphone to transcribe spoken questions." "$PLIST" >/dev/null 2>&1 || true

# Ad-hoc подпись (arm64 требует хотя бы её). Для распространения без предупреждений
# Gatekeeper подпишите Developer ID и notarize (см. README).
if command -v codesign >/dev/null 2>&1; then
  codesign --force --deep --sign - "$APP" >/dev/null 2>&1 || true
fi

echo "==> Готово: $(pwd)/$APP"
echo "    Архитектура: $(lipo -archs "$APP/Contents/MacOS/RuntimeBroker" 2>/dev/null || echo "?")"
