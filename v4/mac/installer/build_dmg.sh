#!/usr/bin/env bash
# Собирает DMG-установщик (перетащить RuntimeBroker.app в Applications).
# Usage: ./build_dmg.sh [path/to/RuntimeBroker.app] [output.dmg] [volume name]
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
APP="${1:-$HERE/../client/dist/RuntimeBroker.app}"
OUT="${2:-$HERE/RuntimeBroker-macOS.dmg}"
VOL="${3:-RuntimeBroker}"
if [ ! -d "$APP" ]; then
  echo "Не найден app bundle: $APP (сначала запустите ../client/build_macos.sh)"
  exit 1
fi
STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT
cp -R "$APP" "$STAGE/RuntimeBroker.app"
ln -s /Applications "$STAGE/Applications"
echo "==> Creating $OUT"
rm -f "$OUT"
hdiutil create -volname "$VOL" -srcfolder "$STAGE" -ov -format UDZO "$OUT" >/dev/null
echo "==> Ready: $OUT"
