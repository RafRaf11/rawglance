#!/usr/bin/python3 -I
"""Rawglance: a quick look at Sony ARW photos.

An ARW file carries a JPEG that the camera developed itself, on current bodies
at full resolution. Rawglance shows that JPEG, so a photo opens in a moment and
looks the way it did on the camera. It can also copy new photos from an SD card
into one folder per day. It never changes a photo and never writes to the card.
"""

import errno
import math
import os
import re
import struct
import sys
import threading
import time
from collections import Counter, namedtuple
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import gi

gi.require_version("Gdk", "4.0")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, GObject, Graphene, Gsk, Gtk  # noqa: E402

APP_ID = "io.github.rafraf11.Rawglance"
SETTINGS = os.path.join(GLib.get_user_config_dir(), "rawglance", "settings.ini")

MAX_ZOOM = 16.0  # screen pixels per photo pixel
STEP = 1.25  # one press of a zoom button or key, one notch of the wheel


class Settings:
    """A small text file; every read is fresh, so windows stay in step."""

    @staticmethod
    def _load():
        file = GLib.KeyFile()
        try:
            file.load_from_file(SETTINGS, GLib.KeyFileFlags.KEEP_COMMENTS)
        except GLib.Error:
            pass  # not written yet
        return file

    @classmethod
    def get(cls, group, key):
        try:
            return cls._load().get_string(group, key)
        except GLib.Error:
            return None

    @classmethod
    def set(cls, group, key, value):
        file = cls._load()
        file.set_string(group, key, value)
        try:
            os.makedirs(os.path.dirname(SETTINGS), exist_ok=True)
            file.save_to_file(SETTINGS)
        except (OSError, GLib.Error) as e:
            print(f"rawglance: setting not saved: {e}", file=sys.stderr)


# ---------------------------------------------------------------- ARW files

Embedded = namedtuple("Embedded", "data orientation full_size")


class ArwError(Exception):
    """The file can't be shown; the text is meant for the person reading it."""


class Tiff:
    """The directory structure that ARW files share with TIFF."""

    FORMATS = {2: ("s", 1), 3: ("H", 2), 4: ("I", 4), 13: ("I", 4)}

    def __init__(self, f):
        self.file = f
        self.size = f.seek(0, os.SEEK_END)
        if self.size < 8:
            raise ArwError("The file is empty or incomplete")
        head = self.read(0, 8)
        self.order = {b"II*\0": "<", b"MM\0*": ">"}.get(head[:4])
        if self.order is None:
            raise ArwError("This is not an ARW file")
        (self.first,) = struct.unpack(self.order + "I", head[4:])

    def read(self, offset, length):
        if offset < 0 or offset + length > self.size:
            raise ArwError("The file is damaged or incomplete")
        self.file.seek(offset)
        return self.file.read(length)

    def directory(self, offset):
        """Return {tag: values} and where the next directory starts."""
        (count,) = struct.unpack(self.order + "H", self.read(offset, 2))
        table = self.read(offset + 2, count * 12 + 4)
        tags = {}
        for i in range(count):
            tag, kind, n = struct.unpack_from(self.order + "HHI", table, i * 12)
            fmt, width = self.FORMATS.get(kind, (None, 0))
            if fmt is None or n == 0 or n > 64:
                continue
            if n * width <= 4:
                values = table[i * 12 + 8 : i * 12 + 8 + n * width]
            else:
                (where,) = struct.unpack_from(self.order + "I", table, i * 12 + 8)
                try:
                    values = self.read(where, n * width)
                except ArwError:
                    continue
            tags[tag] = struct.unpack(f"{self.order}{n}{fmt}", values)
        return tags, struct.unpack_from(self.order + "I", table, count * 12)[0]


def read_embedded_jpeg(path):
    """Return the largest JPEG inside an ARW file, with the photo's rotation."""
    try:
        with open(path, "rb") as f:
            return _read_embedded_jpeg(Tiff(f))
    except OSError as e:
        raise ArwError(e.strerror or str(e)) from e


def _read_embedded_jpeg(tiff):
    jpegs = []
    orientation = None
    raw_width = 0
    seen = set()
    queue = [tiff.first]
    while queue and len(seen) < 32:
        offset = queue.pop(0)
        if offset == 0 or offset in seen:
            continue
        seen.add(offset)
        try:
            tags, following = tiff.directory(offset)
        except ArwError:
            continue  # one broken directory must not hide the others
        queue += tags.get(0x014A, ())  # sub-directories, one holds the raw data
        queue.append(following)
        if orientation is None and 0x0112 in tags:
            orientation = tags[0x0112][0]
        if 0x0201 in tags and 0x0202 in tags:
            jpegs.append((tags[0x0202][0], tags[0x0201][0]))
        else:
            raw_width = max(raw_width, tags.get(0x0100, (0,))[0])

    for length, offset in sorted(jpegs, reverse=True):
        try:
            data = tiff.read(offset, length)
        except ArwError:
            continue
        if data[:2] == b"\xff\xd8":
            # The raw area is slightly wider than the finished photo.
            full = jpeg_width(data) >= raw_width * 0.85
            return Embedded(data, orientation or 1, full)
    raise ArwError("There is no viewable picture in this file")


def capture_time(path):
    """When the photo was taken, in this computer's time zone.

    A camera that travels usually stays on its home time. The photo says which
    time zone that was, so the day comes out right for the place you are in.
    """
    try:
        with open(path, "rb") as f:
            tiff = Tiff(f)
            exif = tiff.directory(tiff.directory(tiff.first)[0][0x8769][0])[0]
        text = exif[0x9003][0].rstrip(b"\0 ").decode("ascii")
        fraction = exif.get(0x9291, (b"",))[0].rstrip(b"\0 ").decode("ascii")  # tells a burst apart
        zone = exif.get(0x9011, (b"",))[0].rstrip(b"\0 ").decode("ascii")
        taken = datetime.strptime(text, "%Y:%m:%d %H:%M:%S")
        if fraction.isdecimal():
            taken = taken.replace(microsecond=int(fraction[:6].ljust(6, "0")))
        if re.fullmatch(r"[+-]\d\d:\d\d", zone):
            taken = taken.replace(tzinfo=datetime.strptime(zone, "%z").tzinfo)
        return taken.astimezone()
    except (ArwError, KeyError, ValueError):
        return datetime.fromtimestamp(os.stat(path).st_mtime).astimezone()


def jpeg_width(data):
    i = 2
    while i + 9 < len(data) and data[i] == 0xFF:
        marker = data[i + 1]
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            return struct.unpack_from(">H", data, i + 7)[0]
        i += 2 + struct.unpack_from(">H", data, i + 2)[0]
    return 0


def is_arw(name):
    return name.lower().endswith(".arw") and not name.startswith(".")


def natural_key(path):
    name = os.path.basename(path).casefold()
    return [int(p) if p.isdecimal() else p for p in re.split(r"(\d+)", name)], path


def photos_beside(path):
    """All ARW files in the same folder, in name order."""
    folder = os.path.dirname(path)
    try:
        found = [os.path.join(folder, n) for n in os.listdir(folder) if is_arw(n)]
    except OSError:
        found = []
    if path not in found:
        found.append(path)
    return sorted(found, key=natural_key)


# ---------------------------------------------------------------- SD cards

CardPhoto = namedtuple("CardPhoto", "path size taken card")
Scan = namedtuple("Scan", "new older others")
DAY = "%d.%m.%Y"
OTHER_FILES = {".jpg": "JPEG", ".jpeg": "JPEG", ".hif": "HEIF", ".heif": "HEIF", ".mp4": "video", ".mts": "video"}


def mounted_cards():
    """Where camera cards are mounted: every drive with a DCIM folder."""
    paths = (m.get_root().get_path() for m in Gio.VolumeMonitor.get().get_mounts() if not m.is_shadowed())
    return [p for p in paths if p and os.path.isdir(os.path.join(p, "DCIM"))]


def identity(name, size):
    """Tells photos apart without reading them; the camera reuses names after 9999."""
    stem, ext = os.path.splitext(name.lower())
    return re.sub(r"-\d$", "", stem) + ext, size


def day_folders(folder):
    """The folders named like 24.12.2026, newest first."""
    found = []
    for entry in os.scandir(folder):
        try:
            found.append((datetime.strptime(entry.name, DAY), entry.path))
        except ValueError:
            continue
    return [path for _day, path in sorted(found, reverse=True)]


def newest_photo_time(folder):
    for day in day_folders(folder):
        times = [capture_time(os.path.join(day, n)) for n in os.listdir(day) if is_arw(n)]
        if times:
            return max(times)
    return None


def scan_cards(cards, folder, last_copied=None):
    """Compare cards with the photo folder.

    `new` photos were taken after the newest one in the folder. `older` ones are
    missing there too, but were skipped or deleted before, so they are kept apart.
    """
    time.tzset()  # notice when the computer has moved to another time zone
    have = set()
    newest = last_copied
    if os.path.isdir(folder):
        for where, _dirs, names in os.walk(folder):
            for name in filter(is_arw, names):
                have.add(identity(name, os.stat(os.path.join(where, name)).st_size))
        in_folder = newest_photo_time(folder)
        newest = max(filter(None, (newest, in_folder)), default=None)

    new, older, others = [], [], Counter()
    for card in cards:
        for top in ("DCIM", os.path.join("PRIVATE", "M4ROOT", "CLIP")):
            for where, _dirs, names in os.walk(os.path.join(card, top)):
                for name in names:
                    path = os.path.join(where, name)
                    if not is_arw(name):
                        kind = OTHER_FILES.get(os.path.splitext(name)[1].lower())
                        if kind and not name.startswith("."):
                            others[kind] += 1
                        continue
                    size = os.stat(path).st_size
                    if identity(name, size) not in have:
                        photo = CardPhoto(path, size, capture_time(path), card)
                        (new if newest is None or photo.taken > newest else older).append(photo)
    order = lambda p: (p.taken, natural_key(p.path))  # noqa: E731
    return Scan(sorted(new, key=order), sorted(older, key=order), others)


class Cancelled(Exception):
    pass


def copy_photo(photo, folder, progress=lambda _bytes: None, cancelled=lambda: False):
    """Copy one photo into its day folder and return the new path.

    The photo appears under its name only once it is complete, and never
    replaces another file.
    """
    day = os.path.join(folder, photo.taken.strftime(DAY))
    os.makedirs(day, exist_ok=True)
    name = os.path.basename(photo.path)
    part = os.path.join(day, f".{name}.part")
    try:
        with open(photo.path, "rb") as source, open(part, "wb") as target:
            while chunk := source.read(4 << 20):
                if cancelled():
                    raise Cancelled
                target.write(chunk)
                progress(len(chunk))
            target.flush()
            os.fsync(target.fileno())
            if target.tell() != photo.size:
                raise OSError(errno.EIO, "The copy is incomplete")
        info = os.stat(photo.path)
        os.utime(part, ns=(info.st_atime_ns, info.st_mtime_ns))
        final, number = os.path.join(day, name), 2
        while os.path.lexists(final):
            stem, ext = os.path.splitext(name)
            final, number = os.path.join(day, f"{stem}-{number}{ext}"), number + 1
        os.rename(part, final)
        return final
    except BaseException:
        if os.path.exists(part):
            os.remove(part)
        raise


def count(n, word="photo"):
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


# ---------------------------------------------------------------- the picture


class Photo:
    """A decoded picture and how it has to be turned."""

    # EXIF orientation -> (mirrored, clockwise quarter turns)
    TURNS = {1: (0, 0), 2: (1, 0), 3: (0, 2), 4: (1, 2), 5: (1, 3), 6: (0, 1), 7: (1, 1), 8: (0, 3)}

    def __init__(self, path):
        embedded = read_embedded_jpeg(path)
        try:
            self.texture = Gdk.Texture.new_from_bytes(GLib.Bytes.new(embedded.data))
        except GLib.Error as e:
            raise ArwError("The picture in this file is damaged") from e
        self.full_size = embedded.full_size
        self.mirrored, self.turns = self.TURNS.get(embedded.orientation, (0, 0))
        w, h = self.texture.get_width(), self.texture.get_height()
        self.width, self.height = (h, w) if self.turns % 2 else (w, h)


class PhotoView(Gtk.Widget):
    """Shows one photo. Zoom counts screen pixels per photo pixel, so 1.0 is
    really 100 %, on scaled displays too."""

    __gtype_name__ = "RawglancePhotoView"
    __gsignals__ = {"zoom-changed": (GObject.SignalFlags.RUN_FIRST, None, ())}

    def __init__(self):
        super().__init__(hexpand=True, vexpand=True, focusable=True)
        self.set_overflow(Gtk.Overflow.HIDDEN)
        self.photo = None
        self._zoom = None  # None: fit to window
        self._cx = self._cy = 0.0  # photo point in the middle of the view
        self._pointer = None

        motion = Gtk.EventControllerMotion()
        motion.connect("enter", self._on_motion)
        motion.connect("motion", self._on_motion)
        motion.connect("leave", lambda *_: setattr(self, "_pointer", None))
        self.add_controller(motion)

        scroll = Gtk.EventControllerScroll.new(Gtk.EventControllerScrollFlags.BOTH_AXES)
        scroll.connect("scroll", self._on_scroll)
        self.add_controller(scroll)

        drag = Gtk.GestureDrag()
        drag.connect("drag-begin", self._on_drag_begin)
        drag.connect("drag-update", self._on_drag_update)
        drag.connect("drag-end", lambda *_: self._update_cursor())
        self.add_controller(drag)

        click = Gtk.GestureClick()
        click.connect("pressed", self._on_click)
        self.add_controller(click)

        pinch = Gtk.GestureZoom()
        pinch.connect("begin", self._on_pinch_begin)
        pinch.connect("scale-changed", self._on_pinch)
        self.add_controller(pinch)

    # state

    def set_photo(self, photo):
        self.photo = photo
        self.zoom_fit()

    @property
    def device_scale(self):
        native = self.get_native()
        surface = native.get_surface() if native else None
        return surface.get_scale() if surface else 1.0

    @property
    def fit_zoom(self):
        if not self.photo or not self.get_width() or not self.get_height():
            return 1.0
        s = self.device_scale
        return min(self.get_width() * s / self.photo.width, self.get_height() * s / self.photo.height, 1.0)

    @property
    def zoom(self):
        return self.fit_zoom if self._zoom is None else self._zoom

    @property
    def fits(self):
        return self._zoom is None

    def zoom_fit(self):
        self._zoom = None
        if self.photo:
            self._cx, self._cy = self.photo.width / 2, self.photo.height / 2
        self._changed()

    def zoom_to(self, zoom, anchor=None):
        """Zoom while the photo point under `anchor` (view coordinates) stays put."""
        if not self.photo:
            return
        if zoom <= self.fit_zoom * 1.001:
            self.zoom_fit()
            return
        ax, ay = anchor or (self.get_width() / 2, self.get_height() / 2)
        dx, dy = ax - self.get_width() / 2, ay - self.get_height() / 2
        s = self.device_scale
        old, new = self.zoom / s, min(zoom, MAX_ZOOM) / s
        self._cx += dx / old - dx / new
        self._cy += dy / old - dy / new
        self._zoom = new * s
        self._changed()

    def zoom_by(self, factor, anchor=None):
        self.zoom_to(self.zoom * factor, anchor)

    def toggle_actual_size(self, anchor=None):
        if self.fits and self.fit_zoom < 1.0:
            self.zoom_to(1.0, anchor)
        else:
            self.zoom_fit()

    def _clamp(self):
        """Keep the photo in view; centre it along a side that fits entirely."""
        z = self.zoom / self.device_scale
        for axis, view, full in (("_cx", self.get_width(), self.photo.width),
                                 ("_cy", self.get_height(), self.photo.height)):
            half = view / z / 2
            value = full / 2 if half * 2 >= full else min(max(getattr(self, axis), half), full - half)
            setattr(self, axis, value)

    def _changed(self):
        self._update_cursor()
        self.queue_draw()
        self.emit("zoom-changed")

    def _update_cursor(self):
        self.set_cursor_from_name(None if self.fits else "grab")

    # drawing

    def do_size_allocate(self, _width, _height, _baseline):
        if self.photo and self._zoom is not None and self._zoom <= self.fit_zoom:
            self._zoom = None
        GLib.idle_add(self.emit, "zoom-changed")

    def do_snapshot(self, snapshot):
        if not self.photo or not self.get_width() or not self.get_height():
            return
        self._clamp()
        photo, scale = self.photo, self.device_scale
        z = self.zoom / scale
        w, h = photo.width * z, photo.height * z
        # Start on a whole screen pixel, otherwise 100 % is slightly blurred.
        x = round((self.get_width() / 2 - self._cx * z) * scale) / scale
        y = round((self.get_height() / 2 - self._cy * z) * scale) / scale

        snapshot.save()
        snapshot.translate(Graphene.Point().init(x + w / 2, y + h / 2))
        if photo.turns:
            snapshot.rotate(90 * photo.turns)
        if photo.mirrored:
            snapshot.scale(-1, 1)
        if photo.turns % 2:
            w, h = h, w
        if self.zoom < 1:
            smoothing = Gsk.ScalingFilter.TRILINEAR
        elif self.zoom < 4:
            smoothing = Gsk.ScalingFilter.LINEAR
        else:
            smoothing = Gsk.ScalingFilter.NEAREST  # show the actual pixels
        snapshot.append_scaled_texture(photo.texture, smoothing, Graphene.Rect().init(-w / 2, -h / 2, w, h))
        snapshot.restore()

    # mouse and touchpad

    def _on_motion(self, _controller, x, y):
        self._pointer = (x, y)

    def _on_scroll(self, controller, dx, dy):
        ctrl = controller.get_current_event_state() & Gdk.ModifierType.CONTROL_MASK
        touchpad = controller.get_unit() == Gdk.ScrollUnit.SURFACE
        if not touchpad:
            self.zoom_by(STEP ** -dy, self._pointer)
        elif ctrl:
            self.zoom_by(math.exp(-dy * 0.01), self._pointer)
        else:
            self._pan(-dx, -dy)
        return True

    def _pan(self, dx, dy):
        if self.photo and not self.fits:
            z = self.zoom / self.device_scale
            self._cx -= dx / z
            self._cy -= dy / z
            self._clamp()
            self.queue_draw()

    def _on_drag_begin(self, _gesture, _x, _y):
        self._dragged = (0.0, 0.0)
        if not self.fits:
            self.set_cursor_from_name("grabbing")

    def _on_drag_update(self, _gesture, x, y):
        self._pan(x - self._dragged[0], y - self._dragged[1])
        self._dragged = (x, y)

    def _on_click(self, _gesture, presses, x, y):
        self.grab_focus()
        if presses == 2:
            self.toggle_actual_size((x, y))

    def _on_pinch_begin(self, _gesture, _sequence):
        self._pinch_start = self.zoom

    def _on_pinch(self, gesture, scale):
        ok, x, y = gesture.get_bounding_box_center()
        self.zoom_to(self._pinch_start * scale, (x, y) if ok else self._pointer)


# ---------------------------------------------------------------- the window


class Window(Adw.ApplicationWindow):
    __gtype_name__ = "RawglanceWindow"

    def __init__(self, app):
        super().__init__(application=app, title="Rawglance", default_width=1100, default_height=780)
        self.set_size_request(360, 300)
        self.files = []
        self.index = 0
        self.cache = {}  # path -> Photo or ArwError
        self.loading = set()
        self.workers = ThreadPoolExecutor(max_workers=2)
        self.spinner_timer = self.hide_timer = 0

        self._add_actions()
        self._build()
        self.connect("notify::fullscreened", self._on_fullscreened)
        # Not close-request: with a dialog open that only closes the dialog.
        self.connect("destroy", self._on_destroy)
        self._refresh()

    # layout

    def _build(self):
        self.title = Adw.WindowTitle(title="Rawglance")
        header = Adw.HeaderBar(title_widget=self.title)
        open_button = Gtk.Button(icon_name="document-open-symbolic", tooltip_text="Open (Ctrl+O)",
                                 action_name="win.open")
        header.pack_start(open_button)
        header.pack_start(Gtk.Button(icon_name="media-flash-symbolic", tooltip_text="Import from SD Card (Ctrl+I)",
                                     action_name="win.import"))

        theme = Gio.Menu()
        for label, name in (("Follow System", "system"), ("Light", "light"), ("Dark", "dark")):
            theme.append(label, f"app.theme::{name}")
        extra = Gio.Menu()
        extra.append("Keyboard Shortcuts", "win.shortcuts")
        menu = Gio.Menu()
        menu.append_section("Appearance", theme)
        menu.append_section(None, extra)
        header.pack_end(Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu, primary=True,
                                       tooltip_text="Menu"))
        header.pack_end(Gtk.Button(icon_name="view-fullscreen-symbolic", tooltip_text="Fullscreen (F11)",
                                   action_name="win.fullscreen"))

        self.view = PhotoView()
        self.view.connect("zoom-changed", lambda *_: self._refresh_zoom())

        self.empty = Adw.StatusPage(icon_name=APP_ID, title="Open an ARW Photo",
                                    description="Drop a file here, or choose one")
        choose = Gtk.Button(label="Open…", halign=Gtk.Align.CENTER, action_name="win.open")
        choose.add_css_class("pill")
        choose.add_css_class("suggested-action")
        self.empty.set_child(choose)
        self.error = Adw.StatusPage(icon_name="image-missing-symbolic", title="Can’t Show This Photo")

        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.NONE)
        for name, child in (("empty", self.empty), ("photo", self.view), ("error", self.error)):
            self.stack.add_named(child, name)

        overlay = Gtk.Overlay(child=self.stack)
        self.spinner = Adw.Spinner(halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER, visible=False,
                                   width_request=48, height_request=48, can_target=False)
        overlay.add_overlay(self.spinner)

        self.browse_box = self._button_row(Gtk.Align.START, (
            ("go-previous-symbolic", "Previous Photo (←)", "win.previous"),
            ("go-next-symbolic", "Next Photo (→)", "win.next")))
        overlay.add_overlay(self.browse_box)

        self.zoom_box = self._button_row(Gtk.Align.END, (
            ("zoom-out-symbolic", "Zoom Out (−)", "win.zoom-out"),
            ("zoom-in-symbolic", "Zoom In (+)", "win.zoom-in")))
        self.zoom_label = Gtk.Button(action_name="win.zoom-toggle", tooltip_text="Switch Between 100 % and Fit")
        for css in ("osd", "pill-label", "numeric"):
            self.zoom_label.add_css_class(css)
        self.zoom_box.insert_child_after(self.zoom_label, self.zoom_box.get_first_child())
        overlay.add_overlay(self.zoom_box)

        self.toasts = Adw.ToastOverlay(child=overlay)
        self.toolbars = Adw.ToolbarView(content=self.toasts)
        self.toolbars.add_top_bar(header)
        self.banner = Adw.Banner(button_label="Import…", action_name="win.import")
        self.toolbars.add_top_bar(self.banner)
        self.set_content(self.toolbars)

        self.monitor = Gio.VolumeMonitor.get()
        self.handlers = [self.monitor.connect(s, lambda *_: self._check_card())
                         for s in ("mount-added", "mount-removed")]
        self._check_card()

        drop = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY)
        drop.connect("drop", self._on_drop)
        self.add_controller(drop)
        motion = Gtk.EventControllerMotion()
        motion.connect("motion", self._on_motion)
        self.add_controller(motion)
        self.last_motion = None

    @staticmethod
    def _button_row(side, buttons):
        box = Gtk.Box(spacing=8, halign=side, valign=Gtk.Align.END,
                      margin_start=18, margin_end=18, margin_bottom=18)
        for icon, tooltip, action in buttons:
            button = Gtk.Button(icon_name=icon, tooltip_text=tooltip, action_name=action)
            button.add_css_class("osd")
            button.add_css_class("circular")
            button.set_focus_on_click(False)
            box.append(button)
        return box

    def _add_actions(self):
        view = lambda method, *args: lambda *_: getattr(self.view, method)(*args)  # noqa: E731
        self.actions = {}
        for name, callback in {
            "open": self._on_open,
            "import": self._on_import,
            "close": lambda *_: self.close(),
            "previous": lambda *_: self.go(self.index - 1),
            "next": lambda *_: self.go(self.index + 1),
            "first": lambda *_: self.go(0),
            "last": lambda *_: self.go(len(self.files) - 1),
            "zoom-in": view("zoom_by", STEP),
            "zoom-out": view("zoom_by", 1 / STEP),
            "zoom-fit": view("zoom_fit"),
            "zoom-100": view("zoom_to", 1.0),
            "zoom-toggle": view("toggle_actual_size"),
            "fullscreen": lambda *_: self.unfullscreen() if self.is_fullscreen() else self.fullscreen(),
            "leave-fullscreen": lambda *_: self.unfullscreen(),
            "shortcuts": self._on_shortcuts,
        }.items():
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", callback)
            self.add_action(action)
            self.actions[name] = action

    # which photo

    def open_paths(self, paths):
        paths = [os.path.abspath(p) for p in paths]
        if len(paths) == 1:
            self.files = photos_beside(paths[0])
            self.index = self.files.index(paths[0])
        else:
            self.files = sorted(dict.fromkeys(paths), key=natural_key)
            self.index = 0
        self.cache.clear()
        self._show_current()

    def go(self, index):
        if self.files and 0 <= index < len(self.files) and index != self.index:
            self.index = index
            self._show_current()

    def _show_current(self):
        path = self.files[self.index]
        near = {self.files[i] for i in range(self.index - 1, self.index + 2) if 0 <= i < len(self.files)}
        self.cache = {p: photo for p, photo in self.cache.items() if p in near}
        if self.spinner_timer:
            GLib.source_remove(self.spinner_timer)
            self.spinner_timer = 0
        result = self.cache.get(path)
        if result is None:
            # The previous photo stays until the new one is ready.
            self.spinner_timer = GLib.timeout_add(250, self._show_spinner)
            self._load(path)
        else:
            self.spinner.set_visible(False)
            if isinstance(result, Photo):
                self.view.set_photo(result)
                self.stack.set_visible_child_name("photo")
            else:
                self.view.set_photo(None)
                self.error.set_description(GLib.markup_escape_text(str(result)))
                self.stack.set_visible_child_name("error")
            for p in near:
                self._load(p)
        self._refresh()

    def _show_spinner(self):
        self.spinner_timer = 0
        self.spinner.set_visible(True)
        return GLib.SOURCE_REMOVE

    def _load(self, path):
        if path in self.cache or path in self.loading:
            return
        self.loading.add(path)

        def work():
            try:
                result = Photo(path) if self._wanted(path) else None
            except ArwError as e:
                result = e
            except Exception as e:  # a strange file must not leave the spinner on
                result = ArwError(f"Unexpected problem: {e}")
            GLib.idle_add(done, result)

        def done(result):
            self.loading.discard(path)
            if self._wanted(path):
                if result is None:
                    self._load(path)
                else:
                    self.cache[path] = result
                    if path == self.files[self.index]:
                        self._show_current()
            return GLib.SOURCE_REMOVE

        self.workers.submit(work)

    def _wanted(self, path):
        return path in self.files[max(self.index - 1, 0) : self.index + 2]

    # what the window says

    def _refresh(self):
        count = len(self.files)
        if count:
            name = os.path.basename(self.files[self.index])
            photo = self.cache.get(self.files[self.index])
            subtitle = f"{self.index + 1} of {count}" if count > 1 else ""
            if isinstance(photo, Photo) and not photo.full_size:
                small = f"Small preview, {photo.width} × {photo.height}"
                subtitle = f"{subtitle} · {small}" if subtitle else small
            self.title.set_title(name)
            self.title.set_subtitle(subtitle)
            self.set_title(name)
        for name, on in (("previous", self.index > 0), ("first", self.index > 0),
                         ("next", self.index < count - 1), ("last", self.index < count - 1)):
            self.actions[name].set_enabled(on)
        self.browse_box.set_visible(count > 1)
        self._refresh_zoom()

    def _refresh_zoom(self):
        view, shown = self.view, self.view.photo is not None
        self.zoom_box.set_visible(shown)
        self.actions["zoom-in"].set_enabled(shown and view.zoom < MAX_ZOOM)
        self.actions["zoom-out"].set_enabled(shown and not view.fits)
        self.zoom_label.set_label(f"{view.zoom * 100:.0f} %")

    # fullscreen: the controls disappear until the mouse moves

    def _on_fullscreened(self, *_):
        self.toolbars.set_reveal_top_bars(not self.is_fullscreen())
        self._show_controls()

    def _on_motion(self, _controller, x, y):
        if (x, y) != self.last_motion:
            self.last_motion = (x, y)
            self._show_controls()

    def _show_controls(self):
        if self.hide_timer:
            GLib.source_remove(self.hide_timer)
            self.hide_timer = 0
        self._set_controls_shown(True)
        if self.is_fullscreen():
            self.hide_timer = GLib.timeout_add(2000, self._hide_controls)

    def _hide_controls(self):
        self.hide_timer = 0
        self._set_controls_shown(False)
        return GLib.SOURCE_REMOVE

    def _set_controls_shown(self, shown):
        for box in (self.browse_box, self.zoom_box):
            box.set_opacity(1.0 if shown else 0.0)
            box.set_can_target(shown)
        if shown:
            self.view._update_cursor()
        else:
            self.view.set_cursor_from_name("none")

    # opening

    def _on_open(self, *_):
        arw = Gtk.FileFilter(name="ARW photos")
        arw.add_suffix("arw")
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(arw)
        dialog = Gtk.FileDialog(title="Open Photos", filters=filters, default_filter=arw)
        if self.files:
            dialog.set_initial_folder(Gio.File.new_for_path(os.path.dirname(self.files[self.index])))

        def chosen(_dialog, result):
            try:
                files = dialog.open_multiple_finish(result)
            except GLib.Error:
                return  # cancelled
            self._open_files(list(files))

        dialog.open_multiple(self, None, chosen)

    def _on_drop(self, _target, value, _x, _y):
        return self._open_files(value.get_files())

    def _open_files(self, files):
        paths = [f.get_path() for f in files if f.get_path()]
        if paths:
            self.open_paths(paths)
        return bool(paths)

    # SD card

    def _check_card(self):
        self.banner.set_revealed(False)
        folder, cards = Settings.get("import", "folder"), mounted_cards()
        if folder and cards:
            in_background(lambda: scan_cards(cards, folder, last_copied()), self._on_card_checked, cards)

    def _on_card_checked(self, result, cards):
        if self.get_visible_dialog() or cards != mounted_cards():
            return
        if isinstance(result, Scan) and result.new:
            self.banner.set_title(f"SD card with {count(len(result.new), 'new photo')}")
            self.banner.set_revealed(True)

    def _on_import(self, *_):
        self.banner.set_revealed(False)
        if not self.get_visible_dialog():
            ImportDialog(self).present(self)

    def toast(self, text):
        self.toasts.add_toast(Adw.Toast(title=text))

    def _on_shortcuts(self, *_):
        dialog = Adw.ShortcutsDialog()
        for title, items in (
            ("Photos", (("Previous / next photo", "Left Right"), ("First / last photo", "Home End"),
                        ("Open", "<Control>o"), ("Import from SD card", "<Control>i"))),
            ("Zoom", (("Zoom in", "plus"), ("Zoom out", "minus"), ("Fit to window", "0"), ("100 %", "1"))),
            ("Window", (("Fullscreen", "F11"), ("Close", "<Control>w"))),
        ):
            section = Adw.ShortcutsSection.new(title)
            for label, keys in items:
                section.add(Adw.ShortcutsItem.new(label, keys))
            dialog.add(section)
        dialog.present(self)

    def _on_destroy(self, *_):
        for handler in self.handlers:
            self.monitor.disconnect(handler)
        self.handlers = []
        for timer in (self.spinner_timer, self.hide_timer):
            if timer:
                GLib.source_remove(timer)
        self.spinner_timer = self.hide_timer = 0
        self.files = []
        self.workers.shutdown(wait=False, cancel_futures=True)


# ---------------------------------------------------------------- the import


class ImportDialog(Adw.Dialog):
    __gtype_name__ = "RawglanceImportDialog"

    def __init__(self, window):
        super().__init__(title="Import from SD Card", content_width=500, content_height=600)
        self.window = window
        self.folder = Settings.get("import", "folder") or os.path.join(
            GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_PICTURES) or GLib.get_home_dir(), "Rawglance")
        self.choices = []  # (check button, photos)
        self.scan_number = 0
        self.copying = self.cancelled = self.is_closed = False

        self.stack = Gtk.Stack()
        busy = Adw.StatusPage(title="Looking for New Photos…")
        busy.set_child(Adw.Spinner(width_request=48, height_request=48))
        self.stack.add_named(busy, "busy")
        self.message = Adw.StatusPage(icon_name="media-flash-symbolic")
        self.stack.add_named(self.message, "message")
        self.choose = Adw.Bin()
        self.stack.add_named(self.choose, "choose")

        self.progress = Gtk.ProgressBar(show_text=True)
        self.progress_page = Adw.StatusPage(title="Copying…")
        cancel = Gtk.Button(label="Cancel", halign=Gtk.Align.CENTER)
        cancel.add_css_class("pill")
        cancel.connect("clicked", lambda *_: setattr(self, "cancelled", True))
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24)
        box.append(self.progress)
        box.append(cancel)
        self.progress_page.set_child(box)
        self.stack.add_named(self.progress_page, "copying")

        self.copy_button = Gtk.Button(halign=Gtk.Align.CENTER, margin_top=12, margin_bottom=12)
        self.copy_button.add_css_class("pill")
        self.copy_button.add_css_class("suggested-action")
        self.copy_button.connect("clicked", self._on_copy)
        self.toolbars = Adw.ToolbarView(content=self.stack)
        self.header = Adw.HeaderBar()
        self.toolbars.add_top_bar(self.header)
        self.toolbars.add_bottom_bar(self.copy_button)
        self.set_child(self.toolbars)

        self.monitor = Gio.VolumeMonitor.get()
        self.handlers = [self.monitor.connect(s, lambda *_: self.look()) for s in ("mount-added", "mount-removed")]
        self.connect("closed", self._on_closed)
        self.look()

    def _on_closed(self, *_):
        self.is_closed = True
        for handler in self.handlers:
            self.monitor.disconnect(handler)

    def _show(self, page):
        self.stack.set_visible_child_name(page)
        self.toolbars.set_reveal_bottom_bars(page == "choose")
        self.set_can_close(page != "copying")
        self.header.set_show_end_title_buttons(page != "copying")

    def _say(self, title, text, icon="media-flash-symbolic"):
        self.message.set_title(title)
        self.message.set_description(GLib.markup_escape_text(text))
        self.message.set_icon_name(icon)
        self._show("message")

    # looking

    def look(self):
        if self.copying:
            return
        self.scan_number += 1
        cards = mounted_cards()
        if not cards:
            self._say("No SD Card Found", "Plug in the card from your camera. It appears here by itself.")
            return
        self._show("busy")
        in_background(lambda: scan_cards(cards, self.folder, last_copied()), self._on_scanned, self.scan_number)

    def _on_scanned(self, result, number):
        if self.is_closed or number != self.scan_number:
            return
        if isinstance(result, Exception):
            self._say("Can’t Read the Card", str(result), "dialog-warning-symbolic")
            return
        self.choices = []
        page = Adw.PreferencesPage()
        target = Adw.PreferencesGroup()
        row = Adw.ActionRow(title="Copy to", subtitle=GLib.markup_escape_text(tilde(self.folder)))
        change = Gtk.Button(label="Change…", valign=Gtk.Align.CENTER)
        change.connect("clicked", self._on_change_folder)
        row.add_suffix(change)
        target.add(row)
        page.add(target)
        page.add(self._day_group("New Photos", "" if result.new else "Everything on the card is already copied"
                                 if not result.older else "Nothing newer than your last photo", result.new, True))
        if result.older:
            page.add(self._day_group("Older, Not in Your Folder", "You may have skipped or deleted these on purpose",
                                     result.older, False))
        if result.others:
            kinds = ", ".join(count(n, kind if kind == "video" else f"{kind} file") for kind, n in
                              sorted(result.others.items()))
            page.add(Adw.PreferencesGroup(description=f"Also on the card, not copied by Rawglance: {kinds}"))
        self.choose.set_child(page)
        self._update_copy_button()
        self._show("choose")

    def _day_group(self, title, description, photos, selected):
        group = Adw.PreferencesGroup(title=title, description=description)
        days = {}
        for photo in photos:
            days.setdefault(photo.taken.strftime(DAY), []).append(photo)
        for day, found in reversed(days.items()):
            names = [os.path.splitext(os.path.basename(p.path))[0] for p in found]
            names = names[0] if len(names) == 1 else f"{names[0]} to {names[-1]}"
            row = Adw.ActionRow(title=day, subtitle=GLib.markup_escape_text(
                f"{count(len(found))}, {GLib.format_size(sum(p.size for p in found))} · {names}"))
            check = Gtk.CheckButton(active=selected, valign=Gtk.Align.CENTER)
            check.connect("toggled", lambda *_: self._update_copy_button())
            row.add_prefix(check)
            row.set_activatable_widget(check)
            group.add(row)
            self.choices.append((check, found))
        return group

    def _chosen(self):
        photos = [p for check, found in self.choices if check.get_active() for p in found]
        return sorted(photos, key=lambda p: p.taken)

    def _update_copy_button(self):
        n = len(self._chosen())
        self.copy_button.set_sensitive(n > 0)
        self.copy_button.set_label(f"Copy {count(n, 'Photo')}" if n else "Copy")

    def _on_change_folder(self, *_):
        dialog = Gtk.FileDialog(title="Folder for Your Photos")
        existing = self.folder if os.path.isdir(self.folder) else os.path.dirname(self.folder)
        dialog.set_initial_folder(Gio.File.new_for_path(existing))

        def chosen(_dialog, result):
            try:
                path = dialog.select_folder_finish(result).get_path()
            except GLib.Error:
                return  # cancelled
            if path and path != self.folder:
                self.folder = path
                Settings.set("import", "folder", path)
                Settings.set("import", "last-copied", "")  # it was about the other folder
                self.look()

        dialog.select_folder(self.window, None, chosen)

    # copying

    def _on_copy(self, *_):
        photos = self._chosen()
        total = sum(p.size for p in photos)
        self.copying, self.cancelled = True, False
        self.progress.set_fraction(0)
        self.progress.set_text("")
        self.progress_page.set_description(f"{count(len(photos))} to {GLib.markup_escape_text(tilde(self.folder))}")
        self._show("copying")
        state = {"bytes": 0, "drawn": 0.0}

        def advance(size):
            state["bytes"] += size
            now = time.monotonic()
            if now - state["drawn"] > 0.1:
                state["drawn"] = now
                GLib.idle_add(self._on_progress, state["bytes"], total)

        def work():
            copied, failed = [], []
            os.makedirs(self.folder, exist_ok=True)
            free = os.statvfs(self.folder)
            free = free.f_bavail * free.f_frsize
            if free < total:
                raise OSError(errno.ENOSPC, f"The photos need {GLib.format_size(total)}, "
                                            f"but only {GLib.format_size(free)} is free")
            for photo in photos:
                try:
                    copied.append(copy_photo(photo, self.folder, advance, lambda: self.cancelled))
                except Cancelled:
                    break
                except OSError as e:
                    removed = not os.path.isdir(os.path.join(photo.card, "DCIM"))
                    reason = "The SD card was removed" if removed else e.strerror or str(e)
                    failed.append((os.path.basename(photo.path), reason))
                    if removed or e.errno == errno.ENOSPC:
                        break  # the other photos would fail as well
                else:
                    before = last_copied()
                    if before is None or photo.taken > before:
                        Settings.set("import", "last-copied", photo.taken.isoformat())
            return copied, failed

        in_background(work, self._on_copied, len(photos))

    def _on_progress(self, done, total):
        if self.copying:
            self.progress.set_fraction(min(done / total, 1.0))
            self.progress.set_text(f"{GLib.format_size(done)} of {GLib.format_size(total)}")
        return GLib.SOURCE_REMOVE

    def _on_copied(self, result, wanted):
        self.copying = False
        if isinstance(result, Exception):
            self._say("Nothing Was Copied", getattr(result, "strerror", None) or str(result),
                      "dialog-warning-symbolic")
            return
        copied, failed = result
        if copied:
            self.window.open_paths(copied)
        if len(copied) == wanted:
            self._show("message")  # makes the dialog closable again
            self.close()
            self.window.toast(f"{count(len(copied))} copied")
        elif failed:
            name, reason = failed[0]
            more = f" and {len(failed) - 1} more" if len(failed) > 1 else ""
            self._say(f"{len(copied)} of {wanted} Photos Copied", f"Problem with {name}{more}: {reason}",
                      "dialog-warning-symbolic")
        else:
            self._say(f"{len(copied)} of {wanted} Photos Copied", "You cancelled the rest.")


def last_copied():
    """The newest photo ever imported. Without it, photos you delete right
    after an import would count as new the next time."""
    try:
        return datetime.fromisoformat(Settings.get("import", "last-copied") or "")
    except ValueError:
        return None


def tilde(path):
    home = GLib.get_home_dir()
    return "~" + path[len(home):] if path.startswith(home + "/") else path


def in_background(work, done, *args):
    """Run `work` in a thread, then `done(result or exception, *args)` in the window."""

    def run():
        try:
            result = work()
        except Exception as e:
            result = e
        GLib.idle_add(lambda: done(result, *args) and False)

    threading.Thread(target=run, daemon=True).start()


# ---------------------------------------------------------------- the app

# Nightline colours; the light ones are darker shades of the same teal.
CSS = """
:root {{
  --accent-bg-color: {accent_bg}; --accent-fg-color: {accent_fg}; --accent-color: {accent};
  --window-bg-color: {window}; --window-fg-color: {ink};
  --headerbar-bg-color: {header}; --headerbar-fg-color: {ink}; --headerbar-backdrop-color: {window};
  --popover-bg-color: {raised}; --popover-fg-color: {ink};
  --dialog-bg-color: {raised}; --dialog-fg-color: {ink};
}}
button.osd {{ background-color: rgba(11, 22, 38, 0.78); color: #EEF3FA; }}
button.osd:hover {{ background-color: rgba(27, 51, 88, 0.92); }}
button.osd:disabled {{ color: rgba(238, 243, 250, 0.4); }}
button.pill-label {{ border-radius: 99px; padding: 0 12px; min-width: 44px; color: #4FD1C5; }}
"""
COLOURS = {
    True: dict(window="#0B1626", header="#0F1D33", raised="#1B3358", ink="#EEF3FA",
               accent="#4FD1C5", accent_bg="#4FD1C5", accent_fg="#0B1626"),
    False: dict(window="#EEF3FA", header="#FFFFFF", raised="#FFFFFF", ink="#0B1626",
                accent="#0F766E", accent_bg="#0F766E", accent_fg="#FFFFFF"),
}
THEMES = {
    "system": Adw.ColorScheme.DEFAULT,
    "light": Adw.ColorScheme.FORCE_LIGHT,
    "dark": Adw.ColorScheme.FORCE_DARK,
}
KEYS = {
    "win.open": ["<Control>o"],
    "win.import": ["<Control>i"],
    "win.close": ["<Control>w", "<Control>q"],
    "win.previous": ["Left", "Page_Up"],
    "win.next": ["Right", "Page_Down"],
    "win.first": ["Home"],
    "win.last": ["End"],
    "win.zoom-in": ["plus", "equal", "KP_Add", "<Control>plus", "<Control>equal", "<Control>KP_Add"],
    "win.zoom-out": ["minus", "KP_Subtract", "<Control>minus", "<Control>KP_Subtract"],
    "win.zoom-fit": ["0", "KP_0", "<Control>0", "<Control>KP_0"],
    "win.zoom-100": ["1", "KP_1", "<Control>1", "<Control>KP_1"],
    "win.fullscreen": ["F11", "f"],
    "win.leave-fullscreen": ["Escape"],
    "win.shortcuts": ["<Control>question"],
}


class App(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.HANDLES_OPEN)

    def do_startup(self):
        Adw.Application.do_startup(self)
        GLib.set_application_name("Rawglance")
        Gtk.Window.set_default_icon_name(APP_ID)
        for action, keys in KEYS.items():
            self.set_accels_for_action(action, keys)

        self.css = Gtk.CssProvider()
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), self.css,
                                                  Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self.style = Adw.StyleManager.get_default()
        self.style.connect("notify::dark", self._apply_colours)

        theme = Settings.get("window", "theme")
        theme = theme if theme in THEMES else "system"
        self.style.set_color_scheme(THEMES[theme])
        self._apply_colours()
        action = Gio.SimpleAction.new_stateful("theme", GLib.VariantType.new("s"), GLib.Variant("s", theme))
        action.connect("change-state", self._on_theme)
        self.add_action(action)

    def _apply_colours(self, *_):
        self.css.load_from_string(CSS.format(**COLOURS[self.style.get_dark()]))

    def _on_theme(self, action, value):
        theme = value.get_string()
        if theme in THEMES:
            action.set_state(value)
            self.style.set_color_scheme(THEMES[theme])
            Settings.set("window", "theme", theme)

    def do_activate(self):
        Window(self).present()

    def do_open(self, files, _count, _hint):
        window = Window(self)
        window._open_files(files)
        window.present()


if __name__ == "__main__":
    sys.exit(App().run(sys.argv))
