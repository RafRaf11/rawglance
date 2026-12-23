"""Makes the small previews that the Files app shows for ARW photos.

    python3 thumbnail.py photo.ARW preview.png 256

Files runs preview programs locked in, with nothing but /usr to read. That is
why this is separate from rawglance.py, and why install.sh writes the whole
script into the launcher entry instead of a path in the home folder.
"""

import io
import struct
import sys

from PIL import Image

TURN = {2: 0, 3: 3, 4: 1, 5: 5, 6: 4, 7: 6, 8: 2}  # EXIF orientation to Pillow transpose


def pictures(f):
    """Yield the orientation and data of each JPEG that the camera stored."""
    order = {b"II": "<", b"MM": ">"}[f.read(2)]
    f.seek(4)
    (where,) = struct.unpack(order + "I", f.read(4))
    turn = 1
    for _ in range(8):
        if not where:
            break
        f.seek(where)
        (count,) = struct.unpack(order + "H", f.read(2))
        table = f.read(count * 12 + 4)
        tags = {}
        for i in range(count):
            tag, kind = struct.unpack_from(order + "HH", table, i * 12)
            tags[tag] = struct.unpack_from(order + ("H" if kind == 3 else "I"), table, i * 12 + 8)[0]
        turn = tags.get(0x0112, turn)
        if 0x0201 in tags and 0x0202 in tags:
            f.seek(tags[0x0201])
            data = f.read(tags[0x0202])
            if len(data) == tags[0x0202]:
                yield turn, data
        (where,) = struct.unpack_from(order + "I", table, count * 12)


def main(source, target, size):
    found = []
    with open(source, "rb") as f:
        try:
            for turn, data in pictures(f):
                image = Image.open(io.BytesIO(data))
                found.append((max(image.size), turn, image))
        except (struct.error, OSError):
            pass  # use what was found before the damage
    # The smallest that is sharp enough; the tiny one has black bars.
    enough = [p for p in found if p[0] >= max(size, 1000)]
    _, turn, image = min(enough, key=lambda p: p[0]) if enough else max(found, key=lambda p: p[0])
    image.thumbnail((size, size), Image.Resampling.LANCZOS)
    if turn in TURN:
        image = image.transpose(TURN[turn])
    image.save(target, "PNG")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2], int(sys.argv[3]))
