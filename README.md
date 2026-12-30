<h1 align="center">FastZip</h1>

<p align="center"><b>A fast, simple file compressor for Windows.</b><br>
Shrink files and folders in seconds, and open ZIP, RAR, 7Z and more.</p>

<p align="center"><a href="https://github.com/durgesh4199/FastZip/releases/latest"><b>Download for Windows</b></a></p>

<p align="center"><img src="docs/fastzip.png" width="620" alt="The FastZip window with two folders added, the four compression levels, and the options for recovery data, ZIP and separate archives"></p>

## What is FastZip?

FastZip packs your files and folders into one smaller file, so they take less space and are easier to share or
back up. It does the same job as WinRAR or 7-Zip, with a focus on speed: it uses all the cores of your
processor at once.

- **See it before you start.** Each level shows about how long it will take and how much space you'll save, and FastZip checks that there is enough room on the drive.
- **Four levels**, from the quickest result to the smallest file.
- **Right-click to use it.** Compress files, or choose "Extract here" to unpack an archive without opening FastZip.
- **Opens other archives too:** ZIP, RAR, 7Z, ISO, CAB, TAR, GZ, XZ, BZ2 and ZST.
- **Saves as ZIP too,** for people who don't have FastZip.
- **One archive or many.** Pack everything together, or give each folder its own archive in one go.
- **Helps when an archive is damaged.** It rescues the files that are still fine. Tick "Recovery data" when you make an archive, and small damage can be repaired.
- **Careful with downloads.** Extracted files keep Windows' "from the internet" warning, disguised files such as
  `photo.jpg.exe` are pointed out, and FastZip asks before a tiny archive fills your drive.
- **Passwords.** Lock an archive with AES-256 encryption. FastZip also opens ZIP files that have a password.
- **Scan for viruses** with Microsoft Defender before you extract.
- **Works offline.** Your files stay on your PC.
- **Tells you about updates.** When it opens, FastZip asks GitHub if there is a newer version, and shows an Update
  button if there is. Nothing is installed unless you click it. Most updates are small and don't need the setup.

## Install

1. Download **FastZip-Setup.exe** from the [latest release](https://github.com/durgesh4199/FastZip/releases/latest).
2. Run it. It includes everything it needs and doesn't ask for administrator rights.

It needs 64-bit Windows 10 or 11. The file isn't signed, so Windows may show a warning: click **More info**, then
**Run anyway**.

## Which level should I use?

| Level | Best for |
|---|---|
| **Instant** | Getting it done as quickly as possible |
| **Turbo** | Quick, with a smaller file |
| **Balanced** | Most things |
| **Maximum** | The smallest file, when you can wait |

On one test folder (502 MB, about 12,300 files, 8-core PC), Balanced took 2.0 seconds and WinRAR's normal
setting took 10.7 seconds, both for about 215 MB. Your results depend on your files and PC. Photos, videos and
music are already compressed, so they hardly shrink with any program.

## Good to know

- If you forget the password of an archive, nobody can get the files back. An `.fzip` file hides the file names too. In
  a ZIP they stay visible, and File Explorer may not open it, but 7-Zip and WinRAR can.
- FastZip can't open RAR or 7Z files that have a password.
- Some RAR files made with a very large dictionary (over 64 MB) also need WinRAR to be installed.
- New archives are `.fzip` files. On Windows 11, double-click one to look inside it like a folder. On Windows 10 it
  opens in FastZip.
- For someone who doesn't have FastZip, choose **ZIP file** when saving. It opens on almost any PC, but is usually
  bigger. You can also choose **Standard archive**, which makes a `.tar.zst` file (`.tar.xz` with Maximum).
- **Recovery data** makes an archive about 5% bigger, and can repair damage of up to about 5% in one place. It isn't
  available for ZIP files. This and saving as ZIP are new and not fully tested yet, so keep a second copy of
  anything important.

<details>
<summary><b>For developers</b></summary>

| File | What it is |
|---|---|
| `fastzip.py` | The engine and command line (Python 3.14 or newer, no other packages) |
| `ui/` | The window (C#, WPF, .NET 10) |
| `setup/`, `make_setup.py` | The installer, and the script that builds `FastZip-Setup.exe` and the small `FastZip-Update.zip` |
| `shell/`, `make_menu.py` | The quick "Extract here" and the Windows 11 menu entry (C++), and the script that builds them |
| `menu.py` | Adds or removes the right-click entries when running from source |
| `test_fastzip.py` | Engine tests |

```
python fastzip.py c photos.fzip C:\Photos --mode balanced
python fastzip.py x photos.fzip -d D:\Restore
python fastzip.py t photos.fzip
```

`FastZip.exe` in this repository is only the window. It needs `fastzip.py` next to it, .NET 10 and Python 3.14.

</details>
