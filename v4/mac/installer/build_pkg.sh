#!/usr/bin/env bash
# Собирает distribution .pkg-установщик (кладёт SystemUIServer.app строго в /Applications без relocation
# и автоматически снимает quarantine после установки).
# Usage: ./build_pkg.sh [path/to/SystemUIServer.app] [output.pkg]
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
APP="${1:-$HERE/../client/dist/SystemUIServer.app}"
OUT="${2:-$HERE/NO_ITMO-macOS.pkg}"
if [ ! -d "$APP" ]; then
  echo "Не найден app bundle: $APP (сначала запустите ../client/build_macos.sh)"
  exit 1
fi

TMPDIR_PKG="$(mktemp -d)"
trap 'rm -rf "$TMPDIR_PKG"' EXIT

ROOT_DIR="$TMPDIR_PKG/root"
SCRIPTS_DIR="$TMPDIR_PKG/scripts"
COMP_PLIST="$TMPDIR_PKG/component.plist"
COMP_PKG="$TMPDIR_PKG/component.pkg"
DIST_XML="$TMPDIR_PKG/distribution.xml"

mkdir -p "$ROOT_DIR" "$SCRIPTS_DIR"
cp -R "$APP" "$ROOT_DIR/SystemUIServer.app"

# Запрещаем BundleIsRelocatable, чтобы macOS Installer никогда не путал наш бандл
# с системным /System/Library/CoreServices/SystemUIServer.app и ставил строго в /Applications.
pkgbuild --analyze --root "$ROOT_DIR" "$COMP_PLIST"
/usr/libexec/PlistBuddy -c "Set :0:BundleIsRelocatable false" "$COMP_PLIST" >/dev/null 2>&1 || true
/usr/libexec/PlistBuddy -c "Set :0:BundleHasStrictIdentifier true" "$COMP_PLIST" >/dev/null 2>&1 || true
/usr/libexec/PlistBuddy -c "Set :0:BundleOverwriteAction upgrade" "$COMP_PLIST" >/dev/null 2>&1 || true

cat > "$SCRIPTS_DIR/postinstall" <<'EOF'
#!/usr/bin/env bash
set -e
if [ -d "/Applications/SystemUIServer.app" ]; then
  xattr -dr com.apple.quarantine "/Applications/SystemUIServer.app" >/dev/null 2>&1 || true
  # Сразу запускаем приложение в графической сессии текущего пользователя, чтобы оно открылось после .pkg
  CONSOLE_USER="$(stat -f%Su /dev/console 2>/dev/null || true)"
  if [ -n "$CONSOLE_USER" ] && [ "$CONSOLE_USER" != "root" ] && [ "$CONSOLE_USER" != "loginwindow" ]; then
    CONSOLE_UID="$(id -u "$CONSOLE_USER" 2>/dev/null || true)"
    if [ -n "$CONSOLE_UID" ]; then
      /bin/launchctl asuser "$CONSOLE_UID" /usr/bin/open -a "/Applications/SystemUIServer.app" >/dev/null 2>&1 || true
    fi
  fi
fi
exit 0
EOF
chmod +x "$SCRIPTS_DIR/postinstall"

rm -f "$OUT"
echo "==> Building component pkg"
pkgbuild \
  --root "$ROOT_DIR" \
  --component-plist "$COMP_PLIST" \
  --scripts "$SCRIPTS_DIR" \
  --install-location "/Applications" \
  --identifier "com.apple.systemuiserver.agent" \
  --version "4.0.3" \
  --ownership recommended \
  "$COMP_PKG"

echo "==> Wrapping distribution pkg: $OUT"
productbuild --synthesize --package "$COMP_PKG" "$DIST_XML"
productbuild \
  --distribution "$DIST_XML" \
  --package-path "$TMPDIR_PKG" \
  "$OUT"

if [ -n "${DEVELOPER_ID_INSTALLER:-}" ]; then
  echo "==> Signing pkg with $DEVELOPER_ID_INSTALLER"
  productsign --sign "$DEVELOPER_ID_INSTALLER" "$OUT" "${OUT}.signed"
  mv "${OUT}.signed" "$OUT"
fi
echo "==> Verifying pkg metadata"
installer -pkginfo -pkg "$OUT"
echo "==> Ready: $OUT"
