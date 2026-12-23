"""Run with: /usr/bin/python3 -m unittest discover tests

The ARW files are made up here, so no real photo is needed.
"""

import importlib.util
import os
import struct
import sys
import tempfile
import unittest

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
