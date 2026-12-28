# FastZip

A fast archiver for Windows with a dark, simple window and right-click menu entries.

## Install

Download and run [FastZip-Setup.exe](FastZip-Setup.exe) (64-bit Windows 10 or 11). It includes everything it
needs, installs for your account only, and needs no administrator rights. The file isn't signed, so Windows may
warn about it: click **More info**, then **Run anyway**.

## Compress

| Mode | Makes | Good for |
|---|---|---|
| Instant | `.tar.zst` | The quickest result, light compression |
| Turbo | `.tar.zst` | Fast, smaller file |
| Balanced | `.tar.zst` | Most things |
| Maximum | `.tar.xz` | The smallest file, slower |

Each mode shows about how long it will take and how much space it will save for the files you added.

## Extract

ZIP, RAR (also split), 7Z, ISO, CAB, TAR, GZ, XZ, BZ2 and ZST. Password-protected archives aren't supported.
Some RAR files made with a very large dictionary also need WinRAR to be installed.

## Files

- `fastzip.py`: the engine, also usable from the command line (Python 3.14 or newer)
- `ui/`: the window (C#, WPF, .NET 10)
- `setup/`, `make_setup.py`: the installer and the script that builds `FastZip-Setup.exe`
- `menu.py`: adds or removes the right-click entries when running from source
- `test_fastzip.py`: engine tests
- `FastZip.exe`: the window on its own; needs `fastzip.py` next to it, .NET 10 and Python 3.14

```
python fastzip.py c photos.tar.zst C:\Photos --mode balanced
python fastzip.py x photos.tar.zst -d D:\Restore
```
