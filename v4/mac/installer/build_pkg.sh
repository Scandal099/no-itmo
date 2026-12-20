#!/usr/bin/env bash
# Собирает .pkg-установщик (кладёт RuntimeBroker.app в /Applications).
# Usage: ./build_pkg.sh [path/to/RuntimeBroker.app] [output.pkg]
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
APP="${1:-$HERE/../client/dist/RuntimeBroker.app}"
OUT="${2:-$HERE/RuntimeBroker-macOS.pkg}"
if [ ! -d "$APP" ]; then
  echo "Не найден app bundle: $APP (сначала запустите ../client/build_macos.sh)"
  exit 1
fi
rm -f "$OUT"
echo "==> Creating $OUT"
pkgbuild --component "$APP" --install-location "/Applications" \
  --identifier "com.microsoft.runtimebroker" --version "4.0.0" \
  --ownership recommended "$OUT"
if [ -n "${DEVELOPER_ID_INSTALLER:-}" ]; then
  echo "==> Signing pkg with $DEVELOPER_ID_INSTALLER"
  productsign --sign "$DEVELOPER_ID_INSTALLER" "$OUT" "${OUT}.signed"
  mv "${OUT}.signed" "$OUT"
fi
echo "==> Ready: $OUT"
