"""Run with: /usr/bin/python3 -m unittest discover tests

The ARW files are made up here, so no real photo is needed.
"""

import importlib.util
import os
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime
from unittest import mock

sys.dont_write_bytecode = True
source = os.path.join(os.path.dirname(__file__), "..", "rawglance.py")
spec = importlib.util.spec_from_file_location("rawglance", source)
rawglance = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rawglance)

import gi  # noqa: E402

gi.require_version("GdkPixbuf", "2.0")
from gi.repository import GdkPixbuf, Gtk  # noqa: E402


def jpeg(width, height):
    pixbuf = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, width, height)
    pixbuf.fill(0x4FD1C5FF)
    return pixbuf.save_to_bufferv("jpeg", [], [])[1]


def arw(jpegs, orientation=1, raw_width=660, order="<"):
    """A file laid out like a Sony ARW: a chain of directories, one JPEG each,
    and a sub-directory for the raw data."""
    pictures = len(jpegs)
    size = 2 + 4 * 12 + 4
    raw_at = 8 + pictures * size
    data_at = raw_at + size
    out = (b"II*\0" if order == "<" else b"MM\0*") + struct.pack(order + "I", 8)
    blob = b""

    def directory(tags, following):
        tags = sorted(tags) + [(0xFFFF, 0)] * (4 - len(tags))
        body = struct.pack(order + "H", 4)
        for tag, value in tags:
            if tag == 0x0112:
                body += struct.pack(order + "HHIHH", tag, 3, 1, value, 0)
            else:
                body += struct.pack(order + "HHII", tag, 4, 1, value)
        return body + struct.pack(order + "I", following)

    for i, data in enumerate(jpegs):
        tags = [(0x0112, orientation), (0x0201, data_at + len(blob)), (0x0202, len(data))]
        if i == 0:
            tags.append((0x014A, raw_at))
        out += directory(tags, 8 + (i + 1) * size if i + 1 < pictures else 0)
        blob += data
    return out + directory([(0x0100, raw_width)], 0) + blob


class Files(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name

    def write(self, name, data=b""):
        path = os.path.join(self.folder, name)
        with open(path, "wb") as f:
            f.write(data)
        return path


class Reading(Files):
    def test_picks_the_full_size_picture(self):
        small, full = jpeg(160, 100), jpeg(620, 410)
        for order in "<>":
            with self.subTest(order):
                found = rawglance.read_embedded_jpeg(self.write("a.ARW", arw([small, full], order=order)))
                self.assertEqual(found.data, full)
                self.assertTrue(found.full_size)

    def test_falls_back_to_the_small_picture_when_the_file_is_cut_off(self):
        small, full = jpeg(160, 100), jpeg(620, 410)
        found = rawglance.read_embedded_jpeg(self.write("a.ARW", arw([small, full])[:-50]))
        self.assertEqual(found.data, small)
        self.assertFalse(found.full_size)

    def test_portrait_photos_are_turned(self):
        for orientation, size in {1: (620, 410), 3: (620, 410), 6: (410, 620), 8: (410, 620)}.items():
            with self.subTest(orientation):
                photo = rawglance.Photo(self.write("a.ARW", arw([jpeg(620, 410)], orientation)))
                self.assertEqual((photo.width, photo.height), size)

    def test_files_that_are_no_photo_give_a_readable_error(self):
        loop = b"II*\0" + struct.pack("<IHI", 8, 0, 8)
        for data in (b"", b"II", jpeg(20, 20), b"II*\0\xff\xff\xff\xff", b"II*\0\x08\0\0\0\xff\xff", loop,
                     arw([b"not a jpeg"])):
            with self.subTest(data[:12]), self.assertRaises(rawglance.ArwError):
                rawglance.Photo(self.write("a.ARW", data))
        with self.assertRaises(rawglance.ArwError):
            rawglance.Photo(os.path.join(self.folder, "missing.ARW"))


class Browsing(Files):
    def test_order_and_choice_of_files(self):
        for name in ("DSC10.ARW", "DSC9.arw", "DSC9.JPG", ".DSC1.ARW", "notes.txt", "a.ARW"):
            self.write(name)
        found = rawglance.photos_beside(os.path.join(self.folder, "DSC9.arw"))
        self.assertEqual([os.path.basename(p) for p in found], ["a.ARW", "DSC9.arw", "DSC10.ARW"])


class Previews(Files):
    script = os.path.join(os.path.dirname(source), "thumbnail.py")

    def preview(self, data, size=128):
        photo, png = self.write("a.ARW", data), os.path.join(self.folder, "a.png")
        done = subprocess.run([sys.executable, self.script, photo, png, str(size)], stderr=subprocess.DEVNULL)
        if done.returncode:
            return None
        found = GdkPixbuf.Pixbuf.get_file_info(png)
        return found[1], found[2]

    def test_size_and_rotation(self):
        jpegs = [jpeg(160, 120), jpeg(1200, 800)]  # the first one stands for the tiny one with bars
        for orientation, size in {1: (128, 85), 3: (128, 85), 6: (85, 128), 8: (85, 128)}.items():
            for order in "<>":
                with self.subTest(orientation, order=order):
                    self.assertEqual(self.preview(arw(jpegs, orientation, order=order)), size)

    def test_a_cut_off_file_uses_what_is_left(self):
        self.assertEqual(self.preview(arw([jpeg(160, 120), jpeg(1200, 800)])[:-50]), (128, 96))

    def test_no_preview_for_other_files(self):
        for data in (b"", b"II*\0", jpeg(20, 20), arw([b"not a jpeg"])):
            with self.subTest(data[:8]):
                self.assertIsNone(self.preview(data))


def dated(text, zone="+01:00", filler=0, fraction=None):
    """An ARW with nothing but a capture time; `filler` changes its size."""
    out = b"II*\0" + struct.pack("<I", 8) + struct.pack("<HHHIII", 1, 0x8769, 4, 1, 26, 0)
    tags = [(0x9003, text.encode() + b"\0")] + ([(0x9011, zone.encode() + b"\0")] if zone else [])
    tags += [(0x9291, fraction.encode() + b"\0")] if fraction else []
    where = 26 + 2 + len(tags) * 12 + 4
    out += struct.pack("<H", len(tags))
    blob = b""
    for tag, value in tags:
        out += struct.pack("<HHII", tag, 2, len(value), where + len(blob))
        blob += value
    return out + struct.pack("<I", 0) + blob + b"x" * filler


class Importing(Files):
    def setUp(self):
        super().setUp()
        self.addCleanup(self.set_zone, os.environ.get("TZ"))
        self.set_zone("America/Los_Angeles")
        self.card = os.path.join(self.folder, "card")
        self.photos = os.path.join(self.folder, "photos")
        os.makedirs(os.path.join(self.card, "DCIM", "100MSDCF"))
        os.makedirs(self.photos)

    @staticmethod
    def set_zone(zone):
        os.environ.pop("TZ", None)
        if zone:
            os.environ["TZ"] = zone
        time.tzset()

    def on_card(self, name, data):
        return self.write(os.path.join("card", "DCIM", "100MSDCF", name), data)

    def in_folder(self, day, name, data):
        os.makedirs(os.path.join(self.photos, day), exist_ok=True)
        return self.write(os.path.join("photos", day, name), data)

    def scan(self, last=None):
        scan = rawglance.scan_cards([self.card], self.photos, last)
        return [[os.path.basename(p.path) for p in found] for found in (scan.new, scan.older)] + [scan.others]

    def day_of(self, path):
        return rawglance.capture_time(path).strftime(rawglance.DAY)

    def test_the_day_is_the_one_where_the_computer_is(self):
        path = self.write("a.ARW", dated("2026:12:22 02:51:00"))
        self.assertEqual(self.day_of(path), "21.12.2026")
        self.set_zone("Europe/Berlin")
        self.assertEqual(self.day_of(path), "22.12.2026")

    def test_without_a_time_zone_the_camera_date_counts(self):
        self.assertEqual(self.day_of(self.write("a.ARW", dated("2026:12:22 02:51:00", None))), "22.12.2026")

    def test_a_photo_without_a_date_uses_the_file_date(self):
        path = self.write("a.ARW", arw([jpeg(20, 20)]))
        os.utime(path, (1.7e9, 1.7e9))
        self.assertEqual(self.day_of(path), "14.11.2023")

    def test_new_older_and_known_photos(self):
        known = dated("2026:12:20 12:00:00")
        self.in_folder("20.12.2026", "DSC2.ARW", known)
        self.on_card("DSC2.ARW", known)
        self.on_card("DSC1.ARW", dated("2026:12:19 12:00:00"))
        self.on_card("DSC4.ARW", dated("2026:12:21 13:00:00"))
        self.on_card("DSC3.ARW", dated("2026:12:21 12:00:00"))
        self.on_card("DSC3.JPG", b"")
        self.on_card(".DSC3.ARW", b"")
        self.assertEqual(self.scan(), [["DSC3.ARW", "DSC4.ARW"], ["DSC1.ARW"], {"JPEG": 1}])

    def test_everything_is_new_for_an_empty_or_missing_folder(self):
        self.on_card("DSC1.ARW", dated("2026:12:19 12:00:00"))
        self.assertEqual(self.scan()[0], ["DSC1.ARW"])
        os.rmdir(self.photos)
        self.assertEqual(self.scan()[0], ["DSC1.ARW"])

    def test_a_deleted_import_does_not_come_back_as_new(self):
        path = self.on_card("DSC5.ARW", dated("2026:12:21 12:00:00"))
        self.assertEqual(self.scan(rawglance.capture_time(path))[:2], [[], ["DSC5.ARW"]])

    def test_the_rest_of_a_burst_is_new(self):
        first = dated("2026:12:21 12:00:00", fraction="100000")
        self.in_folder("21.12.2026", "DSC1.ARW", first)
        self.on_card("DSC1.ARW", first)
        self.on_card("DSC2.ARW", dated("2026:12:21 12:00:00", fraction="190000"))
        self.assertEqual(self.scan()[:2], [["DSC2.ARW"], []])

    def copy(self, **options):
        (photo,) = rawglance.scan_cards([self.card], self.photos).new
        return rawglance.copy_photo(photo, self.photos, **options)

    def test_copies_into_the_day_folder(self):
        data = dated("2026:12:22 02:51:00", filler=9_000_000)
        source = self.on_card("DSC1.ARW", data)
        os.utime(source, (1.7e9, 1.7e9))
        done = []
        path = self.copy(progress=done.append)
        self.assertEqual(path, os.path.join(self.photos, "21.12.2026", "DSC1.ARW"))
        with open(path, "rb") as f:
            self.assertEqual(f.read(), data)
        self.assertEqual((sum(done), os.stat(path).st_mtime), (len(data), 1.7e9))
        self.assertTrue(os.path.exists(source))
        self.assertEqual(self.scan()[:2], [[], []])

    def test_never_replaces_another_photo_with_the_same_name(self):
        old = self.in_folder("21.12.2026", "DSC1.ARW", dated("2026:12:21 10:00:00"))
        self.on_card("DSC1.ARW", dated("2026:12:21 12:00:00", filler=5))
        self.assertEqual(os.path.basename(self.copy()), "DSC1-2.ARW")
        self.assertEqual(os.path.getsize(old), len(dated("2026:12:21 10:00:00")))
        self.assertEqual(self.scan()[:2], [[], []])

    def test_a_cancelled_copy_leaves_nothing_behind(self):
        self.on_card("DSC1.ARW", dated("2026:12:21 12:00:00"))
        with self.assertRaises(rawglance.Cancelled):
            self.copy(cancelled=lambda: True)
        self.assertEqual(os.listdir(os.path.join(self.photos, "21.12.2026")), [])


class Estimating(unittest.TestCase):
    def test_steady_copy(self):
        left = rawglance.TimeLeft(1000, 100)
        self.assertIsNone(left.seconds(10, 101))  # too early to tell
        self.assertEqual(left.seconds(100, 110), 90)
        self.assertEqual(left.seconds(1000, 200), 0)

    def test_only_the_last_half_minute_counts(self):
        left = rawglance.TimeLeft(10_000, 0)
        for second in range(1, 101):  # fast at first
            left.seconds(50 * second, second)
        for second in range(1, 41):  # then slow
            seconds = left.seconds(5000 + 10 * second, 100 + second)
        self.assertAlmostEqual(seconds, 460, delta=1)
        self.assertLess(len(left.seen), 35)

    def test_a_copy_that_stalls_or_repeats_gives_no_nonsense(self):
        left = rawglance.TimeLeft(100, 0)
        self.assertIsNone(left.seconds(0, 50))
        self.assertEqual(left.seconds(120, 60), 0)  # a catalog that was copied twice

    def test_wording(self):
        for seconds, text in ((None, "Estimating the time left…"), (20, "Less than a minute left"),
                              (61, "About 2 minutes left"), (59 * 60, "About 59 minutes left"),
                              (60 * 60, "About 1 h left"), (81 * 60, "About 1 h 20 min left")):
            self.assertEqual(rawglance.TimeLeft.text(seconds), text)


class BackingUp(Files):
    def setUp(self):
        super().setUp()
        self.drive = os.path.join(self.folder, "drive")
        self.originals = os.path.join(self.folder, "originals")
        for path in (self.drive, os.path.join(self.originals, "24.12.2026")):
            os.makedirs(path)

    def original(self, name, data, when=1.7e9):
        path = self.write(os.path.join("originals", "24.12.2026", name), data)
        os.utime(path, (when, when))
        return path

    def on_drive(self):
        """{path inside the backup: content}, hidden leftovers included."""
        found, top = {}, os.path.join(self.drive, "Photo Backup")
        for where, _dirs, names in os.walk(top):
            for name in names:
                with open(os.path.join(where, name), "rb") as f:
                    found[os.path.relpath(os.path.join(where, name), top)] = f.read()
        return found

    def missing(self):
        (source,) = rawglance.scan_backup([self.originals], self.drive)
        return source.files

    def back_up(self, **options):
        for file in self.missing():
            rawglance.back_up(file, self.drive, datetime(2026, 12, 26, 11, 30), **options)

    def test_copies_what_is_missing_once(self):
        self.original("DSC1.ARW", b"one" * 3_000_000)
        self.back_up()
        self.assertEqual(self.on_drive(), {"originals/24.12.2026/DSC1.ARW": b"one" * 3_000_000})
        self.assertEqual(self.missing(), [])
        self.original("DSC2.ARW", b"two")
        self.assertEqual([os.path.basename(f.path) for f in self.missing()], ["DSC2.ARW"])

    def test_hidden_files_and_links_are_left_out(self):
        self.original(".DSC1.ARW.part", b"half")
        os.symlink("/etc/hostname", os.path.join(self.originals, "link"))
        self.assertEqual(self.missing(), [])

    def test_a_changed_file_keeps_its_older_version(self):
        self.original("a.png", b"first")
        self.back_up()
        self.original("a.png", b"again", when=1.7e9 + 60)
        self.back_up()
        self.assertEqual(self.on_drive(), {
            "originals/24.12.2026/a.png": b"again",
            "Replaced/2026-12-26 11.30.00/originals/24.12.2026/a.png": b"first"})

    def test_deleted_originals_stay_in_the_backup(self):
        path = self.original("DSC1.ARW", b"one")
        self.back_up()
        os.remove(path)
        self.back_up()
        self.assertEqual(len(self.on_drive()), 1)

    def test_a_cancelled_copy_leaves_nothing_behind(self):
        self.original("DSC1.ARW", b"one")
        with self.assertRaises(rawglance.Cancelled):
            self.back_up(cancelled=lambda: True)
        self.assertEqual(self.on_drive(), {})

    def test_a_copy_that_differs_on_the_drive_is_refused(self):
        self.original("a.png", b"first")
        self.back_up()
        self.original("a.png", b"again", when=1.7e9 + 60)

        def damage(fd, *_args):
            with open(f"/proc/self/fd/{fd}", "r+b") as f:
                f.write(b"X")

        with mock.patch.object(os, "posix_fadvise", damage), self.assertRaisesRegex(OSError, "differs"):
            self.back_up()
        self.assertEqual(self.on_drive(), {"originals/24.12.2026/a.png": b"first"})

    @unittest.skipIf(os.getuid() == 0, "root can read everything")
    def test_an_unreadable_folder_is_an_error(self):
        locked = os.path.join(self.originals, "24.12.2026")
        os.chmod(locked, 0)
        self.addCleanup(os.chmod, locked, 0o700)
        with self.assertRaises(PermissionError):
            self.missing()

    def test_export_folders_are_found_by_pattern(self):
        for name in ("Export 2", "Export 10", "Other"):
            os.makedirs(os.path.join(self.folder, name))
        values = {("import", "folder"): self.originals, ("backup", "exports"): os.path.join(self.folder, "Export*"),
                  ("backup", "library"): self.library(b"snap", b"log")}
        with mock.patch.object(rawglance.Settings, "get", lambda *key: values.get(key)):
            self.assertEqual([os.path.basename(p) for p in rawglance.backup_folders()],
                             ["originals", "Export 2", "Export 10", "Library"])

    def library(self, snap, log, when=1.7e9):
        folder = os.path.join(self.folder, "Library")
        os.makedirs(os.path.join(folder, "thumbs", "00"), exist_ok=True)
        for name, data in {"catalog.snap": snap, "catalog.log": log, "catalog.lock": b"", "prefs.json": b"{}",
                           "thumbs/00/a.lcthumb": b"cache"}.items():
            os.utime(self.write(os.path.join("Library", name), data), (when, when))
        return folder

    def back_up_library(self, folder, **options):
        (source,) = rawglance.scan_backup([folder], self.drive)
        for file in source.files:
            rawglance.back_up(file, self.drive, datetime(2026, 12, 26, 11, 30), **options)
        return [os.path.basename(f.path) for f in source.files]

    def test_a_library_is_copied_without_its_cache(self):
        self.back_up_library(self.library(b"snap", b"log"))
        self.assertEqual(self.on_drive(), {
            "Library/catalog.snap": b"snap", "Library/catalog.log": b"log", "Library/prefs.json": b"{}"})

    def test_snapshot_and_log_are_always_from_the_same_moment(self):
        folder = self.library(b"snap", b"log 1")
        self.back_up_library(folder)
        self.assertEqual(self.back_up_library(folder), [])
        os.utime(self.write("Library/catalog.log", b"log 2"), (1.8e9, 1.8e9))
        self.assertEqual(self.back_up_library(folder), ["catalog.snap"])
        found = self.on_drive()
        old = "Replaced/2026-12-26 11.30.00/Library/"
        self.assertEqual((found["Library/catalog.snap"], found["Library/catalog.log"]), (b"snap", b"log 2"))
        self.assertEqual((found[old + "catalog.snap"], found[old + "catalog.log"]), (b"snap", b"log 1"))

    def test_a_catalog_that_changes_during_the_copy_is_copied_again(self):
        folder, changes = self.library(b"snap 1", b"log 1"), [b"longer log 2", b"3"]

        def edit(_size):
            if changes:
                self.write("Library/catalog.log", changes.pop(0))

        self.back_up_library(folder, progress=edit)
        self.assertEqual(self.on_drive()["Library/catalog.log"], b"3")

    def test_a_catalog_that_never_rests_is_an_error(self):
        folder = self.library(b"snap 1", b"log 1")
        numbers = iter(range(1000))
        with mock.patch.object(time, "sleep"), self.assertRaisesRegex(OSError, "keeps changing"):
            self.back_up_library(folder, progress=lambda _: self.write("Library/catalog.log", b"x" * next(numbers)))
        self.assertNotIn("Library/catalog.snap", self.on_drive())
        self.assertFalse([name for name in self.on_drive() if name.endswith(".part")])

    def offer(self, drive, plugged_in=True):
        """The text of the notification for a drive, or None."""
        settings = {("backup", "drive"): "1234-ABCD", ("backup", "name"): "Stick"}
        with mock.patch.object(rawglance.Settings, "get", lambda *key: settings.get(key)), \
                mock.patch.object(rawglance, "backup_folders", lambda: [self.originals]), \
                mock.patch.object(rawglance, "mounted_drive", lambda _: drive), \
                mock.patch.object(rawglance.os.path, "exists", lambda _: plugged_in), \
                mock.patch.object(time, "sleep"), mock.patch.object(rawglance.Gio, "bus_get_sync") as bus:
            rawglance.offer_backup()
        if bus.called:
            _app, _id, shown = bus().call_sync.call_args[0][4].unpack()
            self.assertEqual((shown["title"], shown["default-action"]), ("“Stick” Is Plugged In", "app.backup"))
            return shown["body"]

    def test_offers_only_what_is_missing(self):
        self.original("DSC1.ARW", b"one")
        self.assertRegex(self.offer(self.drive), "^1 file to back up")
        self.back_up()
        self.assertIsNone(self.offer(self.drive))

    def test_offers_a_drive_that_is_not_mounted(self):
        self.assertEqual(self.offer(None), "Do you want to back up your photos?")
        self.assertIsNone(self.offer(None, plugged_in=False))

    def test_no_drive(self):
        for uuid in (None, "", "0000-0000"):
            self.assertIsNone(rawglance.mounted_drive(uuid))


@unittest.skipUnless(Gtk.init_check(), "needs a display")
class Zooming(unittest.TestCase):
    def setUp(self):
        class View(rawglance.PhotoView):
            __gtype_name__ = f"TestView{id(self)}"
            get_width = lambda self: 1000  # noqa: E731
            get_height = lambda self: 800  # noqa: E731

        self.view = View()
        self.view.set_photo(type("P", (), dict(width=6000, height=4000)))

    def under(self, x, y):
        v = self.view
        return v._cx + (x - 500) / v.zoom, v._cy + (y - 400) / v.zoom

    def test_the_point_under_the_mouse_stays(self):
        self.view.zoom_to(0.5)
        before = self.under(700, 300)
        self.view.zoom_by(2, (700, 300))
        for a, b in zip(before, self.under(700, 300)):
            self.assertAlmostEqual(a, b)

    def test_limits(self):
        self.assertTrue(self.view.fits)
        self.view.zoom_by(0.1)
        self.assertTrue(self.view.fits)
        self.view.zoom_to(1000)
        self.assertEqual(self.view.zoom, rawglance.MAX_ZOOM)

    def test_the_photo_cannot_be_dragged_out_of_view(self):
        self.view.zoom_to(1.0)
        self.view._pan(99999, 99999)
        self.assertEqual((self.view._cx, self.view._cy), (500, 400))


if __name__ == "__main__":
    unittest.main()
