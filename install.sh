#!/usr/bin/env bash
# Install or update Atom for the Antigravity app (Linux; macOS see README).
#
#   ./install.sh                     from a checkout
#   ./install.sh --separate-launcher Linux: add "Antigravity (Atom)" instead of
#                                    taking over your "Antigravity" menu entry
#   ./install.sh --uninstall
#   curl -fsSL https://raw.githubusercontent.com/Arnav8452/atom/main/install.sh | bash
#
# 1. Links this folder into ~/.gemini/config/plugins/atom, so the app runs
#    atom_hook.py on agent events (thinking / typing / idle / reactions).
# 2. Linux: puts your own "Antigravity" menu entry in ~/.local/share/applications
#    (it takes precedence over the system one, which stays untouched) that starts
#    the app through atom_launch.py, which draws Atom on the prompt bar. With
#    --separate-launcher, or if that entry is already someone else's, it adds a
#    separate "Antigravity (Atom)" entry instead.
# Everything is stdlib Python; nothing else in your Antigravity setup changes.
set -euo pipefail

PLUGINS_DIR="${ANTIGRAVITY_PLUGINS_DIR:-$HOME/.gemini/config/plugins}"
LINK="$PLUGINS_DIR/atom"
APPS_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
MAIN_DESKTOP="$APPS_DIR/antigravity.desktop"       # takes over "Antigravity" for this user
SEPARATE_DESKTOP="$APPS_DIR/antigravity-atom.desktop"
MARK="X-Atom-Mascot=true"

say() { printf '[atom] %s\n' "$*"; }
warn() {
  if [ -t 1 ] && [ -z "${NO_COLOR:-}" ]; then
    printf '\033[33m[atom] %s\033[0m\n' "$*"
  else
    say "$*"
  fi
}
refresh_desktop_db() { command -v update-desktop-database >/dev/null && update-desktop-database -q "$APPS_DIR" || true; }

UNINSTALL=0
SEPARATE_LAUNCHER=0
while [ "$#" -gt 0 ]; do
  case "$1" in
    --uninstall) UNINSTALL=1 ;;
    --separate-launcher) SEPARATE_LAUNCHER=1 ;;
    --replace-launcher) SEPARATE_LAUNCHER=0 ;;  # 1.2.2's opt-in; the default again
    -h|--help)
      say "usage: $0 [--separate-launcher] [--uninstall]"
      exit 0
      ;;
    *)
      say "unknown option: $1" >&2
      exit 1
      ;;
  esac
  shift
done

if [ "$UNINSTALL" -eq 1 ]; then
  if [ -L "$LINK" ]; then rm "$LINK"; say "removed $LINK"; fi
  REMOVED_DESKTOP=0
  for d in "$MAIN_DESKTOP" "$SEPARATE_DESKTOP"; do
    if [ -f "$d" ] && grep -q "$MARK" "$d"; then
      rm "$d"
      REMOVED_DESKTOP=1
      say "removed $d"
    fi
  done
  if [ "$REMOVED_DESKTOP" -eq 1 ]; then refresh_desktop_db; fi
  MAC_CMD="$HOME/Applications/Antigravity (Atom).command"
  if [ -f "$MAC_CMD" ] && grep -q "$MARK" "$MAC_CMD"; then rm "$MAC_CMD"; say "removed $MAC_CMD"; fi
  MAC_APP="$HOME/Applications/Antigravity (Atom).app"
  if [ -f "$MAC_APP/Contents/MacOS/antigravity-atom" ] && grep -q "$MARK" "$MAC_APP/Contents/MacOS/antigravity-atom"; then
    rm -rf "$MAC_APP"; say "removed $MAC_APP"
  fi
  say "restart Antigravity to finish. State in ~/.antigravity-atom can be deleted."
  exit 0
fi

command -v python3 >/dev/null || { say "python3 is required"; exit 1; }

# Locate the code: this checkout, or clone/update one when piped from curl.
# Piped into bash, BASH_SOURCE is empty and $0 is "bash", whose dirname is the
# current folder: never take that folder for Atom's checkout.
SRC=""
if [ -n "${BASH_SOURCE[0]:-}" ] && [ -f "${BASH_SOURCE[0]}" ]; then
  SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd || true)"
fi
if [ -z "$SRC" ] || [ ! -f "$SRC/plugin.json" ] || [ ! -f "$SRC/atom_launch.py" ]; then
  ATOM_REPO="${ATOM_REPO:-https://github.com/Arnav8452/atom.git}"
  SRC="${ATOM_DIR:-$HOME/.local/share/antigravity-atom}"
  if [ -d "$SRC/.git" ]; then
    git -C "$SRC" pull --ff-only --quiet
  else
    git clone --depth 1 "$ATOM_REPO" "$SRC"
  fi
fi
say "code: $SRC"

# 1. Hooks plugin.
mkdir -p "$PLUGINS_DIR"
if [ -e "$LINK" ] && [ ! -L "$LINK" ]; then
  # Installed by `agy plugin install` or the Antigravity Marketplace: those
  # hooks already drive Atom, so keep them and only add the launcher below.
  if grep -qE '"name": *"atom"' "$LINK/plugin.json" 2>/dev/null; then
    say "plugin: $LINK (installed by agy or the Marketplace; keeping it)"
  else
    say "$LINK exists and is not a link; move it away and re-run"; exit 1
  fi
else
  ln -sfn "$SRC" "$LINK"
  say "plugin: $LINK -> $SRC"
fi

# 2. Launcher entry (Linux desktops).
write_desktop_entry() {
  local target="$1"
  local name="$2"
  local mime_line="$3"
  local icon_line=""
  if [ -f "$SRC/assets/logo.png" ]; then
    icon_line="Icon=$SRC/assets/logo.png"
  fi
  mkdir -p "$APPS_DIR"
  {
    printf '[Desktop Entry]\n'
    printf 'Name=%s\n' "$name"
    printf 'Exec=python3 "%s/atom_launch.py" %%U\n' "$SRC"
    printf 'Terminal=false\n'
    printf 'Type=Application\n'
    if [ -n "$icon_line" ]; then printf '%s\n' "$icon_line"; fi
    printf 'StartupWMClass=Antigravity\n'
    printf 'Comment=Antigravity - Agentic Desktop Application (with Atom)\n'
    if [ -n "$mime_line" ]; then printf '%s\n' "$mime_line"; fi
    printf 'Categories=Development;\n'
    printf '%s\n' "$MARK"
  } > "$target"
}

if [ "$(uname)" = "Linux" ]; then
  if [ "$SEPARATE_LAUNCHER" -eq 0 ] && [ -f "$MAIN_DESKTOP" ] && ! grep -q "$MARK" "$MAIN_DESKTOP"; then
    say "$MAIN_DESKTOP exists and isn't ours; not touching it."
    say "adding a separate \"Antigravity (Atom)\" entry instead."
    SEPARATE_LAUNCHER=1
  fi
  if [ "$SEPARATE_LAUNCHER" -eq 1 ]; then
    write_desktop_entry "$SEPARATE_DESKTOP" "Antigravity (Atom)" ""
    if [ -f "$MAIN_DESKTOP" ] && grep -q "$MARK" "$MAIN_DESKTOP"; then
      rm "$MAIN_DESKTOP"
      say "removed $MAIN_DESKTOP (Antigravity's own entry is back)"
    fi
    refresh_desktop_db
    say "launcher: \"Antigravity (Atom)\" ($SEPARATE_DESKTOP)"
  else
    write_desktop_entry "$MAIN_DESKTOP" "Antigravity" "MimeType=x-scheme-handler/antigravity;"
    if [ -f "$SEPARATE_DESKTOP" ] && grep -q "$MARK" "$SEPARATE_DESKTOP"; then rm "$SEPARATE_DESKTOP"; fi
    refresh_desktop_db
    say "launcher: \"Antigravity\" now opens with Atom ($MAIN_DESKTOP)"
    say "want a separate \"Antigravity (Atom)\" entry instead? re-run with --separate-launcher"
  fi
else
  MAC_APP="$HOME/Applications/Antigravity (Atom).app"
  MAC_BIN="$MAC_APP/Contents/MacOS/antigravity-atom"
  MAC_RES="$MAC_APP/Contents/Resources"
  mkdir -p "$MAC_APP/Contents/MacOS" "$MAC_RES"
  cat > "$MAC_BIN" <<EOF
#!/usr/bin/env bash
# $MARK
exec python3 "$SRC/atom_launch.py" "\$@"
EOF
  chmod +x "$MAC_BIN"

  rm -f "$MAC_RES/AppIcon.icns"
  ICON_KEY=""
  if [ -f "$SRC/assets/logo.png" ] && command -v sips >/dev/null && command -v iconutil >/dev/null; then
    ICON_TMP="$(mktemp -d 2>/dev/null || true)"
    if [ -n "$ICON_TMP" ]; then
      ICONSET="$ICON_TMP/Atom.iconset"
      mkdir -p "$ICONSET"
      if sips -z 16 16 "$SRC/assets/logo.png" --out "$ICONSET/icon_16x16.png" >/dev/null 2>&1 \
        && sips -z 32 32 "$SRC/assets/logo.png" --out "$ICONSET/icon_16x16@2x.png" >/dev/null 2>&1 \
        && sips -z 32 32 "$SRC/assets/logo.png" --out "$ICONSET/icon_32x32.png" >/dev/null 2>&1 \
        && sips -z 64 64 "$SRC/assets/logo.png" --out "$ICONSET/icon_32x32@2x.png" >/dev/null 2>&1 \
        && sips -z 128 128 "$SRC/assets/logo.png" --out "$ICONSET/icon_128x128.png" >/dev/null 2>&1 \
        && sips -z 256 256 "$SRC/assets/logo.png" --out "$ICONSET/icon_128x128@2x.png" >/dev/null 2>&1 \
        && sips -z 256 256 "$SRC/assets/logo.png" --out "$ICONSET/icon_256x256.png" >/dev/null 2>&1 \
        && sips -z 512 512 "$SRC/assets/logo.png" --out "$ICONSET/icon_256x256@2x.png" >/dev/null 2>&1 \
        && iconutil -c icns "$ICONSET" -o "$MAC_RES/AppIcon.icns" >/dev/null 2>&1; then
        ICON_KEY="  <key>CFBundleIconFile</key><string>AppIcon</string>"
      fi
      rm -rf "$ICON_TMP"
    fi
  fi

  cat > "$MAC_APP/Contents/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>Antigravity (Atom)</string>
  <key>CFBundleDisplayName</key><string>Antigravity (Atom)</string>
  <key>CFBundleIdentifier</key><string>com.arnav8452.antigravity-atom</string>
  <key>CFBundleVersion</key><string>1.2.3</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleExecutable</key><string>antigravity-atom</string>
$ICON_KEY
</dict>
</plist>
EOF
  say "macOS app bundle: $MAC_APP (Spotlight & Dock ready)"
  say "or start from Terminal: python3 \"$SRC/atom_launch.py\""
fi

if pgrep -f -- '[aA]ntigravity.*--type=' >/dev/null 2>&1; then
  warn "note: Antigravity is running. Fully quit it before launching."
fi
say "done. Open Antigravity from your launcher to meet Atom."
