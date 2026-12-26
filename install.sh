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
previews=$data/thumbnailers
services=$data/dbus-1/services
type=image/x-sony-arw

refresh() {
    update-desktop-database "$apps" 2>/dev/null || true
    touch "$data/icons/hicolor"
    gdbus call --session -d org.freedesktop.DBus -o /org/freedesktop/DBus \
        -m org.freedesktop.DBus.ReloadConfig >/dev/null 2>&1 || true
}

case "${1:-}" in
--uninstall)
    rm -f "$bin/rawglance" "$apps/$id.desktop" "$icons/$id.svg" "$previews/$id.thumbnailer" "$services/$id.service"
    systemctl --user disable rawglance-backup.service 2>/dev/null || true
    rm -f "${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/rawglance-backup.service"
    refresh
    echo "Rawglance is removed. Your settings stay in ~/.config/rawglance."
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
mkdir -p "$apps" "$services"
# Lets a click on the backup notification start the app.
printf '[D-BUS Service]\nName=%s\nExec="%s" --gapplication-service\n' "$id" "$bin/rawglance" >"$services/$id.service"
sed "s|^Exec=rawglance|Exec=\"$bin/rawglance\"|" "$here/data/$id.desktop" >"$apps/$id.desktop"
refresh

# Previews in the Files app; see thumbnail.py for why the script goes inside.
if /usr/bin/python3 -I -c 'import PIL' 2>/dev/null; then
    mkdir -p "$previews"
    /usr/bin/python3 -I - "$here/thumbnail.py" "$previews/$id.thumbnailer" $type <<'EOF'
import ast, sys
from gi.repository import GLib
source, target, mime = sys.argv[1:]
code = ast.unparse(ast.parse(open(source, encoding="utf-8").read())).replace("%", "%%")
entry = GLib.KeyFile()
entry.set_string("Thumbnailer Entry", "TryExec", "/usr/bin/python3")
entry.set_string("Thumbnailer Entry", "Exec", f"/usr/bin/python3 -I -c {GLib.shell_quote(code)} %i %o %s")
entry.set_string("Thumbnailer Entry", "MimeType", mime + ";")
entry.save_to_file(target)
EOF
else
    echo "No previews in the Files app: they need  sudo apt install python3-pil" >&2
fi

if [ "${1:-}" = --default ]; then
    xdg-mime default $id.desktop $type
elif [ -n "$before" ] && [ "$(xdg-mime query default $type)" != "$before" ]; then
    # A newly installed app can take over a file type by itself; undo that.
    xdg-mime default "$before" $type
fi
echo "Rawglance is installed. ARW files open with: $(xdg-mime query default $type)"
