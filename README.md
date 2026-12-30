<h1 align="center">TuckZip</h1>

<p align="center"><b>A fast, simple file compressor for Windows.</b><br>
Shrink files and folders in seconds, and open ZIP, RAR, 7Z and more.</p>

<p align="center"><a href="https://github.com/durgesh4199/TuckZip/releases/latest"><b>Download for Windows</b></a></p>

<p align="center"><img src="docs/tuckzip.png" width="620" alt="The TuckZip window with two folders added, the four compression levels, and the options for a password, recovery data, ZIP and separate archives"></p>

## What is TuckZip?

TuckZip packs your files and folders into one smaller file, so they take less space and are easier to share or
back up. It does the same job as WinRAR or 7-Zip, with a focus on speed: it uses all the cores of your
processor at once.

### Fast and simple

- **See it before you start.** Each level shows about how long it will take and how much space you'll save, and
  TuckZip checks that there is enough room on the drive.
- **Four levels,** from the quickest result to the smallest file.
- **Right-click to use it.** Compress files, or choose "Extract here" to unpack an archive without opening TuckZip.
- **One archive or many.** Pack everything together, or give each folder its own archive in one go.
- **Look inside.** See and search the files in an archive, tick the ones you want, and extract only those.
- **Split big archives** into parts for email or USB sticks. TuckZip puts them together again when you extract.

### Opens almost everything

- **Opens** TUCK, ZIP, RAR, 7Z, ISO, CAB, TAR, GZ, XZ, BZ2 and ZST.
- **Saves** as TUCK, or as ZIP for people who don't have TuckZip.

### Safe and private

- **Passwords.** Lock an archive with AES-256 encryption. TuckZip also opens ZIP files that have a password.
- **Scan for viruses** with Microsoft Defender before you extract.
- **Careful with downloads.** Extracted files keep Windows' "from the internet" warning, disguised files such as
  `photo.jpg.exe` are pointed out, and TuckZip asks before a tiny archive fills your drive.
- **Works offline.** Your files stay on your PC.

### Helps when something goes wrong

- **Rescue.** If an archive is damaged or cut off, TuckZip saves the files that are still fine and tells you what is
  missing.
- **Recovery data.** Tick it when you make an archive, and small damage can be repaired later.

<p align="center"><img src="docs/inside.png" width="620" alt="The Extract tab showing the files in an archive. Two photos are ticked, and the button says Extract 2 Files"></p>

## Install

1. Download **TuckZip-Setup.exe** from the [latest release](https://github.com/durgesh4199/TuckZip/releases/latest).
2. Run it. It includes everything it needs and doesn't ask for administrator rights.

TuckZip was called **FastZip** before version 5.0. If you have FastZip, the setup replaces it, and your `.fzip` files open as
before. New archives end in `.tuck`, which FastZip can't open.

It needs 64-bit Windows 10 or 11. The file isn't signed, so Windows may show a warning: click **More info**, then
**Run anyway**.

**Updates:** when it opens, TuckZip asks GitHub if there is a newer version, and shows an **Update** button if there is.
Nothing is installed unless you click it. Most updates are small and don't need the setup.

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

## TUCK or ZIP?

| | `.tuck` | `.zip` |
|---|---|---|
| Best for | Your own files and backups | Sending to someone else |
| Opens without TuckZip | Only in some programs | On almost any PC |
| Size | Usually smaller | Usually bigger |
| Password | Yes, and it hides the file names | Yes, but the file names stay visible |
| Recovery data | Yes | No |

## Good to know

- **If you forget a password, nobody can get the files back.**
- File Explorer may not open a ZIP with a password. Programs such as 7-Zip and WinRAR can.
- TuckZip can't open RAR or 7Z files that have a password.
- Some RAR files made with a very large dictionary (over 64 MB) also need WinRAR to be installed.
- On Windows 11, double-click a `.tuck` file to look inside it like a folder, unless it has a password. On Windows 10
  it opens in TuckZip.
- You can also save as a **Standard archive**: a `.tar.zst` file, or `.tar.xz` with Maximum.
- An archive in parts is called `name.tuck.001`, `name.tuck.002` and so on. Keep all parts in one folder, then open the
  first one with TuckZip.
- Recovery data makes an archive about 5% bigger, and can repair damage of up to about 5% in one place. It doesn't
  replace a second copy of anything important.
- The virus scan needs Microsoft Defender to be on. No scan can find everything, so only open files you trust.

<details>
<summary><b>For developers</b></summary>

| File | What it is |
|---|---|
| `tuckzip.py` | The engine and command line (Python 3.14 or newer, no other packages) |
| `ui/` | The window (C#, WPF, .NET 10) |
| `setup/`, `make_setup.py` | The installer, and the script that builds `TuckZip-Setup.exe` and the small `TuckZip-Update.zip` |
| `shell/`, `make_menu.py` | The quick "Extract here" and the Windows 11 menu entry (C++), and the script that builds them |
| `menu.py` | Adds or removes the right-click entries when running from source |
| `test_tuckzip.py` | Engine tests |
| `.github/workflows/release.yml` | Builds the setup and the small update on GitHub, and publishes them when a version tag is pushed |

```
python tuckzip.py c photos.tuck C:\Photos --mode balanced    compress (add --password or --recovery)
python tuckzip.py c photos.tuck C:\Photos --split 100        compress into parts of 100 MB
python tuckzip.py l photos.tuck                              list what is inside
python tuckzip.py x photos.tuck -d D:\Restore                extract (add --only NAME for some files)
python tuckzip.py t photos.tuck                              check for damage
python tuckzip.py s photos.tuck                              scan for viruses
```

`TuckZip.exe` in this repository is only the window. It needs `tuckzip.py` next to it, .NET 10 and Python 3.14.

</details>

## Code signing policy

TuckZip isn't signed yet. The plan is to apply for free signing for open source projects from
[SignPath Foundation](https://signpath.org/).

- **Builds:** every release is built on GitHub from the source code in this repository.
- **Who does what:** [durgesh4199](https://github.com/durgesh4199) writes and reviews the code, and approves every
  release.
- **Privacy:** TuckZip doesn't collect anything about you or your files. It connects to the internet only to ask GitHub
  for a newer version when it opens, and to download an update when you click **Update**.
- **Removing it:** uninstall TuckZip from Windows Settings, under **Apps**.

## License

TuckZip is open source under the [MIT License](LICENSE): anyone can use, change and share it for free, as long as the
copyright notice stays with it. The setup also includes .NET and Python, which have their own licenses.
