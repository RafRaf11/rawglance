#!/bin/sh
# Installs Rawglance for the current user; no root needed.
#   ./install.sh              install or update
#   ./install.sh --default    also open ARW files with Rawglance on double-click
#   ./install.sh --uninstall  remove it
set -eu

id=io.github.rafraf11.Rawglance
here=$(cd "$(dirname "$0")" && pwd)
bin=$HOME/.local/bin
data=${XDG_DATA_HOME:-$HOME/.local/share}
apps=$data/applications
icons=$data/icons/hicolor/scalable/apps
type=image/x-sony-arw

refresh() {
    update-desktop-database "$apps" 2>/dev/null || true
    touch "$data/icons/hicolor"
}

case "${1:-}" in
--uninstall)
    rm -f "$bin/rawglance" "$apps/$id.desktop" "$icons/$id.svg"
    refresh
    echo "Rawglance is removed. Your theme choice stays in ~/.config/rawglance."
    exit 0 ;;
--default | "") ;;
*)
    echo "usage: $0 [--default | --uninstall]" >&2
    exit 2 ;;
esac

if ! /usr/bin/python3 -I -c '
import gi
gi.require_version("Gtk", "4.0"); gi.require_version("Adw", "1")
from gi.repository import Adw
Adw.ShortcutsDialog' 2>/dev/null; then
    echo "Rawglance needs GTK 4 and libadwaita 1.8 or newer for Python:" >&2
    echo "  sudo apt install python3-gi gir1.2-gtk-4.0 gir1.2-adw-1" >&2
    exit 1
fi

before=$(xdg-mime query default $type 2>/dev/null || true)
install -Dm755 "$here/rawglance.py" "$bin/rawglance"
install -Dm644 "$here/data/$id.svg" "$icons/$id.svg"
mkdir -p "$apps"
sed "s|^Exec=rawglance|Exec=\"$bin/rawglance\"|" "$here/data/$id.desktop" >"$apps/$id.desktop"
refresh

if [ "${1:-}" = --default ]; then
    xdg-mime default $id.desktop $type
elif [ -n "$before" ] && [ "$(xdg-mime query default $type)" != "$before" ]; then
    # A newly installed app can take over a file type by itself; undo that.
    xdg-mime default "$before" $type
fi
echo "Rawglance is installed. ARW files open with: $(xdg-mime query default $type)"
