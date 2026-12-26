<p align="center">
  <img src="data/io.github.rafraf11.Rawglance.svg" width="112" alt="Rawglance icon: a teal tone curve with an amber magnifying glass">
</p>

<h1 align="center">Rawglance</h1>

<p align="center">
  <b>A quick look at Sony ARW photos on Linux.</b><br>
  Double-click a raw file, zoom in, go to the next one. Nothing to import, nothing to develop.
</p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-GPL--3.0-blue" alt="License: GPL-3.0"></a>
  <img src="https://img.shields.io/badge/GTK%204-libadwaita-4A86CF" alt="GTK 4 and libadwaita">
  <img src="https://img.shields.io/badge/Python-3-3776AB?logo=python&logoColor=white" alt="Python 3">
</p>

<p align="center">
  <img src="docs/screenshots/fit.jpg" width="49%" alt="A photo fitted to the window">
  <img src="docs/screenshots/zoomed.jpg" width="49%" alt="The same photo zoomed in on the bird">
</p>

## What it does

- **Opens fast**: about 0.1 s for a 26-megapixel photo from a Sony a6700.
- **Zooms at the mouse pointer** up to 1600 %; at 100 %, one photo pixel is one screen pixel.
- **Browses the folder** with the arrow keys, in name order.
- **Turns portrait photos** upright.
- **Previews in the Files app** instead of the generic picture icon.
- **Follows the system's light or dark setting**, or stays on the one you pick in the menu.
- **Imports new photos from an SD card** into one folder per day.
- **Backs up originals, exports and LightCraft edits** to an external drive, and offers it when you plug the drive in.
- **Never changes a photo**, never writes to the card, and never deletes from the backup.

## How it works

An ARW file contains a JPEG that the camera developed itself. On the a6700 it has the full
6192 × 4128 pixels. Rawglance finds the largest one and shows it, so no raw decoder is needed and
the colours match the camera's screen.

This also sets the limits: you see the camera's version of the photo, not the extra highlight and
shadow detail in the raw data. Cameras that store only a small JPEG show just that, and the title
bar then says "Small preview".

## Importing from an SD card

Plug in the card and press the card button (`Ctrl+I`). Rawglance lists the ARW photos you don't
have yet, one line per day, and copies them into folders like `24.12.2026` inside the folder you
choose. Photos you already have are skipped, wherever they are in that folder.

- **New** means taken after the newest photo you have. Older ones that are missing are listed
  separately and switched off, because you may have deleted them on purpose.
- **The day is the one where your computer is.** A camera that stays on Munich time stamps an
  evening in Los Angeles with the next day; the photo still lands in the right folder, as long as
  the computer uses the local time zone when you import.
- A photo appears in the folder only once it is complete, and never replaces another file.
- JPEG, HEIF and video files are counted but **not copied**. Look at that line before you format
  the card.

## Backing up to an external drive

Choose **Back Up Photos…** in the menu (`Ctrl+B`) and pick a drive once. From then on, a notification
offers the backup whenever you plug that drive in.

Ubuntu does not mount ext4 drives by itself. Rawglance leaves it at that and mounts the drive when you
click the notification. If the desktop does mount the drive, you only get a notification when something
is missing from the backup.

- **What:** your photo folder, every folder that matches `LightCraft Export*` in your Pictures
  folder, and `LightCraft Library` with your edits. For other places, set them in
  `~/.config/rawglance/settings.ini`:

      [backup]
      exports=~/Pictures/My Exports*
      library=~/Pictures/My Library

- **Where:** the folder `Photo Backup` on the drive, with the same folder names. To restore, copy
  them back.
- **Only new and changed files are copied**, and each copy is read back from the drive and compared.
  The window shows about how long the rest takes.
- **Nothing is deleted.** Photos you delete on the computer stay in the backup, and when a file has
  changed, its older version moves to `Photo Backup/Replaced`.
- **LightCraft can stay open.** If it saves during the copy, Rawglance copies the catalog again. Its
  preview cache (`thumbs`) is left out, because LightCraft can rebuild it.

Nothing runs in the background to wait for the drive: systemd starts Rawglance's check when the drive
is plugged in (`rawglance-backup.service`).

## Install

Needs GTK 4, libadwaita 1.8 or newer, and Python's GObject bindings. Developed and tested on
Ubuntu 26.10.

    sudo apt install python3-gi gir1.2-gtk-4.0 gir1.2-adw-1 python3-pil
    ./install.sh

Then restart the Files app once with `nautilus -q`, so it shows the previews (`python3-pil` is only
needed for these). It installs for your user only. The app that opens ARW files on double-click stays the same; to
make it Rawglance, run `./install.sh --default`. `./install.sh --uninstall` removes it.

## Controls

| | |
| --- | --- |
| Zoom | mouse wheel, pinch, `Ctrl` + two-finger scroll, `+` / `-` |
| Switch between fit and 100 % | double-click, or click the percentage |
| Fit to window / 100 % | `0` / `1` |
| Move around | drag, or two-finger scroll |
| Previous / next photo | `←` / `→` |
| First / last photo | `Home` / `End` |
| Fullscreen | `F11` or `F`, `Esc` to leave |
| Import from SD card | `Ctrl+I` |
| Back up photos | `Ctrl+B` |
| Open / close | `Ctrl+O` / `Ctrl+W`, or drop files on the window |

## Tests

    /usr/bin/python3 -m unittest discover tests

The tests build their own ARW files, so no real photo is needed. The zoom tests are skipped
without a display.

## License

[GPL-3.0](LICENSE)
