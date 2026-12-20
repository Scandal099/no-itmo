#!/usr/bin/env bash
# Собирает DMG-установщик (перетащить SystemUIServer.app в Applications).
# Usage: ./build_dmg.sh [path/to/SystemUIServer.app] [output.dmg] [volume name]
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
APP="${1:-$HERE/../client/dist/SystemUIServer.app}"
OUT="${2:-$HERE/NO_ITMO-macOS.dmg}"
VOL="${3:-NO ITMO}"
if [ ! -d "$APP" ]; then
  echo "Не найден app bundle: $APP (сначала запустите ../client/build_macos.sh)"
  exit 1
fi
STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT
cp -R "$APP" "$STAGE/SystemUIServer.app"
ln -s /Applications "$STAGE/Applications"
echo "==> Creating $OUT"
rm -f "$OUT"
hdiutil create -volname "$VOL" -srcfolder "$STAGE" -ov -format UDZO "$OUT" >/dev/null
echo "==> Ready: $OUT"
