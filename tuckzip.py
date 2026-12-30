"""TuckZip engine and command line.

Archives are named .tuck, or .fzip if they were made before version 5.0. Inside they are standard files made of
independent chunks, so every CPU thread can compress or decompress at once. Other programs open them by these names:
  instant, turbo, balanced  .tar.zst (Zstandard, with a "zstd seekable" table at the end)
  maximum                   .tar.xz  (LZMA2, one xz stream per chunk)
It also makes ZIP files, and unpacks ZIP, RAR, 7z, ISO, CAB and other tar, gz, xz, bz2 and zst files.

    python tuckzip.py c photos.tuck C:\\Photos --mode balanced
    python tuckzip.py x photos.tuck -d D:\\Restore
    python tuckzip.py t photos.tuck
"""
import argparse
import array
import bisect
import bz2
import contextlib
import ctypes
import functools
import gzip
import heapq
import itertools
import json
import lzma
import math
import os
import queue
import re
import shutil
import struct
import subprocess
import sys
import tarfile
import threading
import time
import unicodedata
import zipfile
import zlib
from collections import deque
from compression import zstd
from concurrent.futures import Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field

MB = 1024 * 1024
THREADS = os.cpu_count() or 4
CHUNK = 16 * MB                # how much data one thread takes at a time
SAMPLE = 2 * MB                # size of the pieces that an estimate is based on
SAMPLE_FILES = 400             # and how many small files it opens
LONGER = 1.5                   # how much slower LZMA2 is on a whole chunk of text than on a sample
STREAM_THREADS = 8             # more than that only get in each other's way
STREAM_CHUNK = 4 * MB          # the chunks of the Instant mode
STARTING = 0.15                # seconds until the engine runs
SMALL_FILE = 1 * MB            # bigger files are read and written in pieces
IO_THREADS = 8
MAX_FRAME = 1024 * MB          # refuse to trust a seek table with bigger frames
HUGE = 1024 * MB               # ask before unpacking more than this from an archive ...
GROWTH = 250                   # ... that is this many times smaller
SKIP_MAGIC = 0x184D2A5E
SEEK_MAGIC = 0x8F92EAB1
OWN_TYPE = ".tuck"
OWN_TYPES = (OWN_TYPE, ".fzip")          # the second is what they were called before version 5.0
ARCHIVE_TYPES = (*OWN_TYPES, ".tar.zst", ".tzst", ".zip", ".tar", ".tar.gz", ".tgz", ".tar.xz", ".txz",
                 ".tar.bz2", ".tbz2", ".rar", ".7z", ".iso", ".cab")
# RAR, 7z, CAB and ISO, by the bytes they are recognised by. A part of Windows reads those.
VIA_WINDOWS = ((0, b"Rar!\x1a\x07"), (0, b"7z\xbc\xaf\x27\x1c"), (0, b"MSCF"), (32769, b"CD001"))
# Compressed files that may have a tar inside, or just one file.
SINGLE = ((b"\x1f\x8b", gzip.open), (b"BZh", bz2.open), (b"\xfd7zXZ\0", lzma.open),
          (b"\x28\xb5\x2f\xfd", zstd.open))
UNRAR = os.path.join(os.environ.get("ProgramFiles", ""), "WinRAR", "UnRAR.exe")
LOCKED = "This archive has a password. TuckZip can only open those in TUCK, FZIP and ZIP files."
BINARY = getattr(os, "O_BINARY", 0)
P = zstd.CompressionParameter


@dataclass(frozen=True)
class Mode:
    options: dict = field(default_factory=dict)
    xz: bool = False
    stream: bool = False       # pack files while still finding them, in the order they are found

    @property
    def standard_type(self):
        return ".tar.xz" if self.xz else ".tar.zst"


# Also look for repeats far back, up to 16 MB. That finds copies of whole files.
FAR = {P.window_log: 24, P.enable_long_distance_matching: 1}
MODES = {
    "instant": Mode({P.compression_level: -1}, stream=True),
    "turbo": Mode({P.compression_level: 2, **FAR}),
    # Level 6 with search tables that fit in the processor's cache. Its normal ones don't
    # once every thread has a set, and then the threads mostly wait for memory.
    "balanced": Mode({
        P.compression_level: 6, P.strategy: zstd.Strategy.lazy2, P.hash_log: 18, P.chain_log: 17,
        P.search_log: 4, P.min_match: 4, P.target_length: 16, **FAR}),
    "maximum": Mode(xz=True),
}


ZIP_LEVELS = {"instant": 1, "turbo": 3, "balanced": 6, "maximum": 9}


class Cancelled(Exception):
    pass


class ArchiveError(Exception):
    pass


class Unsupported(ArchiveError):
    pass


class Damaged(ArchiveError):
    pass


class Huge(ArchiveError):
    """The archive unpacks to far more than its size suggests, which is a known way to fill a disk."""

    def __init__(self, packed, size):
        super().__init__(f"This archive is only {size_text(packed)}, but unpacks to {size_text(size)} or more. "
                         "That can be a trick to fill up your drive.")


class _Lost(OSError):
    """One file in an archive is damaged. The others may be fine."""

    def __init__(self):
        super().__init__(5, "damaged, so it was left out")


@dataclass
class Result:
    path: str
    files: int = 0
    original: int = 0
    packed: int = 0
    seconds: float = 0.0
    problems: list = field(default_factory=list)
    archives: int = 1
    parts: int = 1             # how many files the archive was split into
    repaired: bool = False     # the archive is damaged, but its recovery data made up for that
    warnings: list = field(default_factory=list)       # files that may not be what they seem
    threats: list = field(default_factory=list)        # what the virus scan found


def _no_progress(done, total, name, part=None, left=None):
    """`done` of `total` bytes. `part` (0 to 1) is how far the work is, as not all bytes take equally long,
    and `left` how many seconds it still takes. Those are None if they aren't known."""


def _long(path):
    """Let Windows handle paths longer than 260 characters."""
    path = os.path.abspath(path)
    if os.name != "nt" or path.startswith("\\\\?\\"):
        return path
    if path.startswith("\\\\"):
        return "\\\\?\\UNC\\" + path[2:]
    return "\\\\?\\" + path


def _free_memory():
    if os.name != "nt":
        return 4096 * MB

    class Status(ctypes.Structure):
        _fields_ = [("size", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [
            (n, ctypes.c_ulonglong) for n in
            ("total", "avail", "tpage", "apage", "tvirt", "avirt", "ext")]

    status = Status(size=ctypes.sizeof(Status))
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
    return status.avail


def _drive(path):
    return os.path.splitdrive(os.path.abspath(path).removeprefix("\\\\?\\"))[0] or "the disk"


def _check_space(folder, need):
    """Stop before writing anything if `need` bytes can't fit in `folder`."""
    try:
        if getattr(os.stat(folder), "st_file_attributes", 0) & 0x800:
            return                               # Windows compresses what is put here, so it may fit
        free = shutil.disk_usage(folder).free
    except OSError:
        return                                   # some network drives don't tell
    if need > free:
        raise ArchiveError(f"There isn't enough space on {_drive(folder)}. This needs {size_text(need)}, "
                           f"and {size_text(free)} is free. Free up some space, or choose another drive.")


# ------------------------------------------------------------- archives in parts
#
# name.tuck.001, name.tuck.002 ... are simply the archive cut into pieces of the same size. 7-Zip does it like
# that too, and "copy /b" can join them.

MOST_PARTS = 999
NUMBERED = re.compile(r"(.+)\.([0-9]{3})", re.S)


class _Parts:
    """Files that together are one. To write, `new` gives the name of a part by its number, from 1."""

    def __init__(self, paths, limit, size=0, new=None):
        self.paths, self.limit, self.size, self.new = paths, limit, size, new
        self.at, self.number, self.file = 0, None, None

    @classmethod
    def writing(cls, target, limit):
        return cls([], limit, new=lambda number: f"{target}.{number:03}.partial")

    def _go(self):
        """Open the part that `at` is in. Returns how much of it comes after that."""
        number, start = divmod(self.at, self.limit)
        if number != self.number:
            self.close()
            if number == len(self.paths):
                if number == MOST_PARTS:
                    raise ArchiveError(f"That would make more than {MOST_PARTS} parts. Choose a bigger size.")
                self.paths.append(self.new(number + 1))
                self.file = open(self.paths[number], "w+b")
            else:
                self.file = open(self.paths[number], "r+b" if self.new else "rb")
            self.number = number
        self.file.seek(start)
        return self.limit - start

    def read(self, n=-1):
        end, data = self.size if n is None or n < 0 else min(self.at + n, self.size), []
        while self.at < end:
            piece = self.file.read(size) if (size := min(self._go(), end - self.at)) else b""
            if not piece:
                break
            data.append(piece)
            self.at += len(piece)
        return b"".join(data)

    def write(self, data):
        view = memoryview(data)
        while view:
            room = self._go()
            self.file.write(view[:room])
            self.at += len(view[:room])
            view = view[room:]
        self.size = max(self.size, self.at)
        return len(data)

    def seek(self, at, whence=0):
        self.at = max(0, at + (0, self.at, self.size)[whence])
        return self.at

    def tell(self):
        return self.at

    def seekable(self):
        return True

    def flush(self):
        if self.file:
            self.file.flush()

    def close(self):
        """It can still be used after this."""
        if self.file:
            self.file.close()
        self.file = self.number = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def finish(self, target):
        """Give the parts their real names. If there is only one, it doesn't get a number."""
        self.close()
        if len(self.paths) == 1:
            os.replace(self.paths[0], target)
            return
        replacing, number = os.path.exists(target + ".001"), len(self.paths) + 1
        for i, path in enumerate(self.paths, 1):
            os.replace(path, f"{target}.{i:03}")
        while replacing and os.path.exists(old := f"{target}.{number:03}"):      # of the archive that was replaced
            os.remove(old)
            number += 1

    def drop(self):
        self.close()
        for path in self.paths:
            with contextlib.suppress(OSError):
                os.remove(path)


def _whole_name(archive):
    """The name without the number, if this is a part."""
    numbered = NUMBERED.fullmatch(archive)
    return numbered[1] if numbered and numbered[1].lower().endswith(ARCHIVE_TYPES) else archive


def _parts_of(archive):
    """All parts of the archive that `archive` is one of, in order. None if it isn't split like that."""
    whole = _whole_name(archive)
    if whole == archive:
        return None
    folder, name = os.path.split(whole)
    found = {}
    for other in os.listdir(folder or "."):
        numbered = NUMBERED.fullmatch(other)
        if numbered and numbered[1].lower() == name.lower() and int(numbered[2]):
            found[int(numbered[2])] = os.path.join(folder, other)
    last = max(found, default=1)
    for number in range(1, last + 1):
        if number not in found:
            raise ArchiveError(f"Part {number} of this archive is missing. All parts need to be in the same folder.")
        if number < last and os.path.getsize(found[number]) != os.path.getsize(found[1]):
            raise ArchiveError(f"Part {number} of this archive isn't complete. Copy or download that one again.")
    return [found[number] for number in range(1, last + 1)]


def _open_archive(path):
    parts = _parts_of(path)
    if not parts:
        return open(path, "rb")
    return _Parts(parts, os.path.getsize(parts[0]) or 1, sum(map(os.path.getsize, parts)))


def _skip(target, leave_out, split):
    """What shouldn't be compressed, as it is what we are making."""
    names = [target, target + ".partial", *map(_long, leave_out)]
    if split:
        for number in range(1, MOST_PARTS + 1):
            names += f"{target}.{number:03}", f"{target}.{number:03}.partial"
    return set(map(os.path.normcase, names))


def _put_in_place(target, partial, parts, result):
    """The archive is complete, so give it its real name."""
    if parts:
        parts.finish(target)
        result.packed, result.parts = parts.size, len(parts.paths)
        if result.parts > 1:
            result.path += ".001"
    else:
        os.replace(partial, target)
        result.packed = os.path.getsize(target)


# ---------------------------------------------------------------- compressing

def _words(text):
    return frozenset("." + word for word in text.split())


OTHER, PROGRAM, MEDIA, PACKED = range(4)
KINDS = {
    PROGRAM: _words("exe dll so dylib sys ocx pyd node a lib obj o bundle"),
    MEDIA: _words("wav aif aiff bmp tga tif tiff psd exr hdr dds raw ico"),      # not compressed yet
    PACKED: _words("7z aac apk avif avi br bz2 cab docx flac gif gz heic jar jpeg jpg jxl lz4 m4a m4v "
                   "mkv mov mp3 mp4 mpeg mpg nupkg ogg ogv opus pdf png pptx rar tgz unitypackage webm "
                   "webp whl wma wmv woff woff2 xlsx xz zip zst"),
}


def _group(file):
    """Files of one group are compressed together, apart from the others."""
    ext = os.path.splitext(file[1])[1].lower()
    kind = next((k for k, words in KINDS.items() if ext in words), OTHER)
    return kind, ext if kind in (MEDIA, PACKED) else ""


def _find(paths, skip, problems, cancel, folder, file):
    """Call folder() and file() with (disk path, name in archive, stat) for all there is."""
    used = set()
    skip_names = {os.path.basename(p).lower() for p in skip}

    def walk(path, name, st):
        if cancel.is_set():
            raise Cancelled
        try:
            entries = list(os.scandir(path))
        except OSError as e:
            problems.append(f"{name}: {e.strerror}")
            return
        folder(path, name, st)
        for e in entries:
            child = f"{name}/{e.name}"
            try:
                child.encode()
                if e.is_symlink() or e.is_junction():
                    problems.append(f"{child}: link skipped")
                elif e.is_dir():
                    walk(e.path, child, e.stat())
                elif e.name.lower() not in skip_names or os.path.normcase(e.path) not in skip:
                    st = e.stat()
                    # A folder listing can be out of date, and big files must not be cut short.
                    file(e.path, child, st if st.st_size <= SMALL_FILE else os.stat(e.path))
            except OSError as err:
                problems.append(f"{child}: {err.strerror}")
            except UnicodeError:
                problems.append(f"{child.encode('utf-8', 'replace').decode()}: name can't be stored")

    for path in paths:
        full = os.path.abspath(path)
        if not os.path.exists(full):
            raise ArchiveError(f"Not found: {path}")
        base = os.path.basename(full) or os.path.splitdrive(full)[0].strip(":\\") or "files"
        name, n = base, 2
        while name.lower() in used:
            name, n = f"{base} ({n})", n + 1
        used.add(name.lower())
        long = _long(full)
        if os.path.isdir(long):
            walk(long, name, os.stat(long))
        elif os.path.normcase(long) not in skip:
            file(long, name, os.stat(long))


def _scan(paths, skip, problems, cancel):
    """Return (folders, files) as sorted lists of what _find finds."""
    folders, files = [], []
    _find(paths, skip, problems, cancel, lambda *f: folders.append(f), lambda *f: files.append(f))
    # Similar files next to each other compress better, and copies usually share a name.
    files.sort(key=lambda f: (_group(f), os.path.splitext(f[1])[1].lower(),
                              os.path.basename(f[1]).lower(), f[1].lower()))
    return folders, files


def _header(name, size, mtime, folder=False):
    """One tar header. Made by hand when it can be, as tarfile takes ten times as long."""
    mtime, raw = max(0, int(mtime)), name.encode() + b"/" * folder
    cut = raw.find(b"/", len(raw) - 101) if len(raw) > 100 else 0
    if not name.isascii() or not 0 <= cut <= 155 or cut == len(raw) - 1 or max(size, mtime) >= 8 ** 11:
        info = tarfile.TarInfo(name)
        info.size, info.mtime, info.mode = size, mtime, 0o755 if folder else 0o644
        if folder:
            info.type = tarfile.DIRTYPE
        return info.tobuf(tarfile.PAX_FORMAT, "utf-8", "strict")
    prefix, leaf = (raw[:cut], raw[cut + 1:]) if cut else (b"", raw)
    head = (leaf.ljust(100, b"\0") + (b"0000755\0" if folder else b"0000644\0") + b"0000000\0" * 2
            + b"%011o\0%011o\0" % (size, mtime) + b" " * 8 + (b"5" if folder else b"0") + bytes(100)
            + b"ustar\x0000" + bytes(80) + prefix.ljust(167, b"\0"))
    return b"%b%06o\0 %b" % (head[:148], sum(head), head[156:])


class _BigFile:
    """A file that several threads each compress a part of."""

    def __init__(self, path, name, size):
        self.path, self.name, self.size = path, name, size
        self.lock, self.file, self.problem = threading.Lock(), None, None

    def read(self, start, length, meter):
        """Return the bytes, or None if the file can't be opened and has to be left out."""
        with self.lock:                          # one at a time, so the disk reads in sequence
            if self.file is None and self.problem is None:
                try:
                    self.file = open(self.path, "rb", buffering=0)
                except OSError as e:
                    self.problem = f"{self.name}: {e.strerror}"
            if self.file is None:
                return None
            parts, left = [], length
            try:
                self.file.seek(start)
                while left and (data := self.file.read(min(left, 4 * MB))):
                    parts.append(data)
                    left -= len(data)
                    meter.tick(len(data) / 2)
            except OSError:
                pass
            if left:
                # The header already promised the full size, so keep the archive valid.
                parts.append(bytes(left))
                self.problem = f"{self.name}: could not be read fully, end filled with zeros"
            return b"".join(parts)

    def close(self):
        if self.file:
            self.file.close()


class _Chunk:
    """A part of the archive that one thread reads and compresses on its own."""

    def __init__(self, kind):
        self.kind, self.size, self.parts = kind, 0, []
        self.work = self.reading = self.worked = self.begun = 0      # in seconds, see _Forecast

    @property
    def effort(self):
        return self.size * (2 if self.kind == MEDIA else 1)      # LZMA2 needs longest for those


def _plan(folders, files, limit):
    """Divide the work into chunks of at most about `limit` bytes. Also return the big files."""
    chunks, big = [], []
    if folders:
        chunks.append(_Chunk(OTHER))
        chunks[0].parts = [_header(name, 0, st.st_mtime, folder=True) for _, name, st in folders]
    for (kind, _), group in itertools.groupby(files, _group):
        group = list(group)
        total = sum(512 + (st.st_size + 511) // 512 * 512 for _, _, st in group)
        left = math.ceil(total / limit)
        goal = math.ceil(total / left)           # equal chunks, so the threads finish together
        chunk = None
        for path, name, st in group:
            source, start = path, 0
            if st.st_size > SMALL_FILE:
                source = _BigFile(path, name, st.st_size)
                big.append(source)
            while True:
                if chunk is None or chunk.size >= goal and left:
                    chunk, left = _Chunk(kind), left - 1
                    chunks.append(chunk)
                length = st.st_size - start
                if source is not path and left:
                    length = min(length, goal - chunk.size)
                chunk.parts.append((source, name, st, start, length))
                chunk.size += 512 + (length + 511) // 512 * 512
                start += length
                if start >= st.st_size:
                    break
    chunks[-1].parts.append(bytes(1024))         # marks the end of a tar file
    return chunks, big


def _read_whole(path, size):
    fd = os.open(path, os.O_RDONLY | BINARY)     # open() costs twice as much per file
    try:
        data = os.read(fd, size + 1)
        if len(data) != size:                    # it changed since we looked
            if os.fstat(fd).st_size > size + 64 * MB:
                raise OSError(0, "is growing too fast, try again later")
            parts = [data]
            while data := os.read(fd, MB):
                parts.append(data)
            data = b"".join(parts)
        return data
    finally:
        os.close(fd)


@dataclass
class _Tally:
    files: int = 0
    original: int = 0
    problems: list = field(default_factory=list)


def _read_chunk(chunk, meter, tally):
    """Yield the tar data piece by piece, and count what is in it."""
    unreported = 0                               # thousands of tiny updates would slow all threads down
    for part in chunk.parts:
        if isinstance(part, bytes):
            yield part
            continue
        source, name, st, start, length = part
        meter.name = name
        if isinstance(source, _BigFile):
            data = source.read(start, length, meter)
            if data is None:
                continue
            size, last = source.size, start + length == source.size
        else:
            try:
                data = _read_whole(source, st.st_size)
            except OSError as e:
                tally.problems.append(f"{name}: {e.strerror}")
                continue
            size, last = len(data), True
            unreported += size / 2
            if unreported > MB / 8:
                meter.tick(unreported)
                unreported = 0
        if start == 0:
            yield _header(name, size, st.st_mtime)
            tally.files += 1
        tally.original += len(data)
        yield data
        if last and size % 512:
            yield bytes(-size % 512)
    meter.tick(unreported)


def _sample(data, count, size):
    view, step = memoryview(data), len(data) // count // 4096 * 4096
    return b"".join(view[i * step:i * step + size] for i in range(count)) if step > size else data


def _looks_packed(data):
    """True when samples (photos, video, zips) barely shrink: don't waste time."""
    sample = _sample(data, 16, 32768)
    return len(zstd.compress(sample, 1)) > 0.98 * len(sample)


def _number(n):
    """A number the way .xz files store it: 7 bits per byte, lowest first."""
    out = bytearray()
    while n > 127:
        out.append(n & 127 | 128)
        n >>= 7
    return bytes(out) + bytes([n])


def _xz_stored(data):
    """An .xz stream that holds the data as it is. LZMA2 itself has no fast way to give up."""
    def signed(part):
        return part + struct.pack("<I", zlib.crc32(part))

    view, flags = memoryview(data), b"\0\1"                       # \1: checked with CRC32
    body = [signed(b"\2\0\x21\1\x08\0\0\0")]                    # one LZMA2 block follows
    for at in range(0, len(data), 65536):
        piece = view[at:at + 65536]
        body += b"\2" if at else b"\1", struct.pack(">H", len(piece) - 1), piece
    body.append(b"\0")
    size = sum(map(len, body))
    index = b"\0\1" + _number(size + 4) + _number(len(data))
    index = signed(index + bytes(-len(index) % 4))
    footer = struct.pack("<I", len(index) // 4 - 1) + flags
    return b"".join((b"\xfd7zXZ\0", signed(flags), *body, bytes(-size % 4),
                     struct.pack("<I", zlib.crc32(data)), index,
                     struct.pack("<I", zlib.crc32(footer)), footer, b"YZ"))


def _xz_filters(data, kind):
    """Pick the LZMA2 settings that suit the data. None if it should just be stored."""
    def lzma2(preset=6, **extra):
        return {"id": lzma.FILTER_LZMA2, "preset": preset, "dict_size": max(4096, len(data)), **extra}

    if _looks_packed(data):
        # Even the lowest setting is slow on this, so only use it if there are files that are
        # in there twice.
        quick = zstd.compress(data, options={P.compression_level: 1, **FAR})
        return [lzma2(0)] if len(quick) < 0.99 * len(data) else None
    if kind == PROGRAM:
        return [{"id": lzma.FILTER_X86}, lzma2()]
    if kind != MEDIA:
        return [lzma2()]
    # Sound and plain images: storing the difference between samples or pixels often helps
    # a lot, but how far apart those are varies. Try each distance on a small part.
    sample = _sample(data, 16, 65536)

    def filters(distance, bits, preset):
        if not distance:
            return [lzma2(preset)]
        return [{"id": lzma.FILTER_DELTA, "dist": distance}, lzma2(preset, lc=0, lp=bits, pb=bits)]

    best = min(((0, 0), (1, 0), (2, 1), (3, 0), (4, 2), (6, 1), (8, 2)),
               key=lambda c: len(lzma.compress(sample, filters=filters(*c, 1))))
    return filters(*best, 6)


def _pack_stream(chunk, mode, reading, packing, tally):
    """Compress in small steps. Those fit in the processor's cache and use the same memory again,
    while asking Windows for new memory would take longer than the compressing."""
    step, size, out, held, waiting = MB // 4, 0, [], [], 0
    c = zstd.ZstdCompressor(options={**mode.options, P.checksum_flag: 1})

    def flush():
        view = memoryview(held[0] if len(held) == 1 else b"".join(held))
        for at in range(0, len(view), step):
            out.append(c.compress(view[at:at + step]))
            packing.tick(len(view[at:at + step]) / 2)
        held.clear()

    for piece in _read_chunk(chunk, reading, tally):
        size += len(piece)
        if held and waiting + len(piece) > step:
            flush()
            waiting = 0
        held.append(piece)
        waiting += len(piece)
    if held:
        flush()
    out.append(c.flush())
    return b"".join(out), size


def _pack(chunk, mode, meter):
    """Read and compress one chunk. Runs in a worker thread."""
    tally = _Tally()
    reading, packing = _ChunkMeter(meter, chunk, chunk.reading), _ChunkMeter(meter, chunk, chunk.work - chunk.reading)
    meter.begin(chunk)
    if mode.stream:
        packed, size = _pack_stream(chunk, mode, reading, packing, tally)
    else:
        data = b"".join(_read_chunk(chunk, reading, tally))
        size = len(data)
        packed = _compress(data, chunk.kind, mode, packing, tally.original / 2 / (size or 1))
    meter.end(chunk)
    return packed, size, tally


def _compress(data, kind, mode, meter, share):
    filters = _xz_filters(data, kind) if mode.xz else None
    if filters:
        c = lzma.LZMACompressor(check=lzma.CHECK_CRC64, filters=filters)
        # LZMA2 is slow, so go in small steps to report progress and notice Cancel.
        view, out = memoryview(data), []
        for at in range(0, len(data), MB // 4):
            out.append(c.compress(view[at:at + MB // 4]))
            meter.tick(len(view[at:at + MB // 4]) * share)
        out.append(c.flush())
        packed = b"".join(out)
    else:
        if mode.xz:
            packed = _xz_stored(data)
        else:
            packed_already = not mode.stream and _looks_packed(data)
            options = {P.compression_level: 1, **FAR} if packed_already else mode.options
            packed = zstd.compress(data, options={**options, P.checksum_flag: 1})
        meter.tick(len(data) * share)
    return packed


class _Meter:
    """Progress and cancelling, shared by the threads of one job."""

    def __init__(self, total, progress, cancel):
        self.total, self.progress, self.cancel = total, progress, cancel
        self.name, self.done, self.failed, self.lock = "", 0, False, threading.Lock()

    def tick(self, amount):
        if self.failed or self.cancel.is_set():
            raise Cancelled
        with self.lock:
            self.done += amount

    def report(self):
        self.progress(min(int(self.done), self.total), self.total, self.name, *self.forecast())

    def forecast(self):
        return None, None


# How long things take before anything is known: seconds to open a small file, seconds to read a byte (all
# threads together), and seconds to compress a byte (one thread) by the type of file or the kind of chunk.
def _guess(mode):
    if mode.xz:
        pack = {OTHER: 0.6, PROGRAM: 0.5, MEDIA: 0.9, PACKED: 0.02}
    else:
        pack = {OTHER: 0.003 if mode.stream else 0.012, PACKED: 0.003}
    return {"file": 0.0002, "read": 0.0005 / MB, "pack": {str(k): v / MB for k, v in pack.items()}}


def _ext(name):
    return os.path.splitext(name)[1].lower()


def _work(chunk, rates, lanes):
    """The seconds that one of `lanes` busy threads needs to read a chunk, and to compress it."""
    pack, files, seconds = rates["pack"], 0, 0.0
    usual = pack.get(str(chunk.kind), pack[str(OTHER)])
    for part in chunk.parts:
        if not isinstance(part, bytes):
            source, name, _, _, length = part
            files += source.__class__ is str
            # Looking up the type of every tiny file would take longer than it is worth.
            seconds += length * (usual if length < 65536 else pack.get(_ext(name), usual))
    return lanes * (files * rates["file"] + chunk.size * rates["read"]), seconds


class _Forecast(_Meter):
    """A _Meter that also knows how long each chunk should take. While the job runs it compares that
    with how long they do take."""

    def __init__(self, total, progress, cancel, workers, rates, known):
        super().__init__(total, progress, cancel)
        self.workers, self.rates = workers, rates
        self.trust = 0.7 * workers if known else 0.0     # how many seconds of evidence the rates count for
        self.waiting, self.active = set(), set()
        self.work = self.part = 0.0
        self.ended = {}                                  # by kind: [seconds taken, seconds expected]
        self.complete = False                            # whether all chunks have been added

    def add(self, chunk, lanes=None):
        chunk.reading, packing = _work(chunk, self.rates, lanes or self.workers)
        chunk.work = chunk.reading + packing + 1e-6
        with self.lock:
            self.waiting.add(chunk)
            self.work += chunk.work

    def begin(self, chunk):
        chunk.begun = time.perf_counter()
        with self.lock:
            self.waiting.discard(chunk)
            self.active.add(chunk)

    def end(self, chunk):
        with self.lock:
            self.active.discard(chunk)
            row = self.ended.setdefault(chunk.kind, [0.0, 0.0])
            row[0] += time.perf_counter() - chunk.begun
            row[1] += chunk.work

    def forecast(self):
        if not self.complete:
            return None, None
        with self.lock:
            now, active, waiting = time.perf_counter(), list(self.active), list(self.waiting)
            seen = {kind: list(row) for kind, row in self.ended.items()}
        for c in active:
            row = seen.setdefault(c.kind, [0.0, 0.0])
            row[0] += now - c.begun
            row[1] += c.worked
        busy, worked = (sum(row[i] for row in seen.values()) for i in (0, 1))
        self.part = max(self.part, min(worked / self.work, 1))
        if not self.trust and (busy < self.workers or worked < 0.02 * self.work):
            return self.part, None

        def pace(taken, expected, usual, trust):
            """How much slower than expected. `usual` is what to assume without evidence."""
            return (taken + usual * trust) / (expected + trust) if expected + trust else usual

        overall = pace(busy, worked, 1, self.trust)
        kinds = {kind: pace(*row, overall, self.workers) for kind, row in seen.items()}
        rests = [(c.work - c.worked) * pace(now - c.begun, c.worked, kinds[c.kind], 1 + c.work / 2) for c in active]
        later = [c.work * kinds.get(c.kind, overall) for c in waiting]
        soonest = min(rests) if len(rests) >= self.workers else 0
        return self.part, max((sum(rests) + sum(later)) / self.workers, *rests, soonest + max(later, default=0), 0)


class _ChunkMeter:
    """Passes on the progress within one chunk, when reading or when compressing it."""

    def __init__(self, meter, chunk, seconds):
        self.meter, self.chunk = meter, chunk
        self.rate = 2 * seconds / (chunk.size or 1)      # both count for half of the bytes

    def tick(self, amount):
        self.meter.tick(amount)
        self.chunk.worked = min(self.chunk.worked + amount * self.rate, self.chunk.work)

    @property
    def name(self):
        return self.meter.name

    @name.setter
    def name(self, value):
        self.meter.name = value


def _in_order(pool, workers, work, chunks, meter):
    """Run `work` on all chunks at once, but yield the results in order."""
    jobs, ahead = {}, 2 * workers
    if len(chunks) <= ahead:                     # slowest first, or the others wait for it at the end
        for i in sorted(range(len(chunks)), key=lambda i: -chunks[i].effort):
            jobs[i] = pool.submit(work, chunks[i])
    for i in range(len(chunks)):
        for j in range(i, min(i + ahead, len(chunks))):
            if j not in jobs:
                jobs[j] = pool.submit(work, chunks[j])
        while not wait([jobs[i]], timeout=0.05).done:
            if meter.cancel.is_set():
                raise Cancelled
            meter.report()
        yield jobs.pop(i).result()


def _share_out(mode):
    """Choose the number of threads and the chunk size, using half of the free memory at most."""
    spare, need = _free_memory() // 2, 14 if mode.xz else 4      # bytes of memory per byte of data
    chunk = max(8 * MB, min(CHUNK, spare // THREADS // need))
    return max(1, min(THREADS, spare // (need * chunk))), chunk


def _pack_found(pool, paths, skip, mode, meter, big, problems):
    """Find files and pack them at the same time. Yields like _in_order."""
    jobs, chunk, total, found = queue.Queue(4 * THREADS), _Chunk(OTHER), 0, deque()

    def send(job):
        while True:
            if meter.failed or meter.cancel.is_set():
                raise Cancelled
            with contextlib.suppress(queue.Full):
                return jobs.put(job, timeout=0.05)

    def full():
        nonlocal chunk
        meter.add(chunk)
        found.append(chunk)
        chunk = _Chunk(OTHER)
        while found and not jobs.full():         # if it is, look further, so that the total is known soon
            send(pool.submit(_pack, found.popleft(), mode, meter))

    def add(part, size):
        chunk.parts.append(part)
        chunk.size += size
        if chunk.size >= STREAM_CHUNK:
            full()

    def file(path, name, st):
        nonlocal total
        source, start = path, 0
        total += st.st_size
        if st.st_size > SMALL_FILE:
            source = _BigFile(path, name, st.st_size)
            big.append(source)
        while True:
            length = st.st_size - start
            if source is not path:
                length = min(length, STREAM_CHUNK - chunk.size)
            add((source, name, st, start, length), length + 512)
            start += length
            if start >= st.st_size:
                break

    def find():
        try:
            _find(paths, skip, problems, meter.cancel,
                  lambda path, name, st: add(_header(name, 0, st.st_mtime, folder=True), 512), file)
            chunk.parts.append(bytes(1024))      # marks the end of a tar file
            full()
            meter.total, meter.complete = total, True        # only now is it known
            while found:
                send(pool.submit(_pack, found.popleft(), mode, meter))
            send(None)
        except Exception as e:
            with contextlib.suppress(Cancelled):
                send(e)

    finder = threading.Thread(target=find, daemon=True)
    finder.start()
    try:
        while True:
            try:
                job = jobs.get(timeout=0.05)
                while isinstance(job, Future) and not wait([job], timeout=0.05).done:
                    if meter.cancel.is_set():
                        raise Cancelled
                    meter.report()
            except queue.Empty:
                if meter.cancel.is_set():
                    raise Cancelled from None
                continue
            if job is None:
                return
            if isinstance(job, Exception):
                raise job
            yield job.result()
    finally:
        meter.failed = True
        finder.join()


def create(paths, archive, mode="balanced", progress=_no_progress, cancel=None, rates=None, leave_out=(),
           recovery=False, password=None, split=None):
    """Compress files and folders into a new archive. `rates` can come from estimate().
    `recovery` adds data that can repair the archive if a small part of it gets damaged later.
    `split` makes files of at most so many bytes, called archive.001, archive.002 ..."""
    mode_name, mode = mode, MODES[mode]
    if archive.lower().endswith(".zip"):
        return _create_zip(paths, archive, mode_name, progress, cancel or threading.Event(), leave_out, password,
                           split)
    if password and not archive.lower().endswith(OWN_TYPES):
        raise ArchiveError(f"Only {OWN_TYPE} and .zip files can have a password.")
    if not archive.lower().endswith((*OWN_TYPES, mode.standard_type)):
        raise ArchiveError(f"The archive name must end with {OWN_TYPE} or .zip, "
                           f"or with {mode.standard_type} in the {mode_name} mode.")
    start = time.perf_counter()
    result = Result(archive)
    target = _long(archive)
    partial = target + ".partial"
    skip = _skip(target, leave_out, split)
    parts = _Parts.writing(target, split) if split else None
    cancel = cancel or threading.Event()
    if mode.stream:
        workers, big = min(THREADS, STREAM_THREADS), []
        meter = _Forecast(0, progress, cancel, workers, rates or _guess(mode), bool(rates))
        pool = ThreadPoolExecutor(workers)
        results = _pack_found(pool, paths, skip, mode, meter, big, result.problems)
    else:
        folders, files = _scan(paths, skip, result.problems, cancel)
        if not folders and not files:
            raise ArchiveError("Nothing to compress.")
        workers, limit = _share_out(mode)
        chunks, big = _plan(folders, files, limit)
        meter = _Forecast(sum(f[2].st_size for f in files), progress, cancel, workers, rates or _guess(mode),
                          bool(rates))
        for chunk in chunks:
            meter.add(chunk, min(workers, len(chunks)))
        meter.complete = True
        pool = ThreadPoolExecutor(workers)
        results = _in_order(pool, workers, lambda chunk: _pack(chunk, mode, meter), chunks, meter)
    table = []
    try:
        with parts or open(partial, "wb") as file:
            out = _Locker(file, password) if password else file
            for packed, size, tally in results:
                out.write(packed)
                table.append((len(packed), size))
                result.files += tally.files
                result.original += tally.original
                result.problems += tally.problems
            result.problems += [file.problem for file in big if file.problem]
            if not mode.xz:                      # xz streams carry their own sizes
                body = b"".join(struct.pack("<II", *row) for row in table)
                body += struct.pack("<IBI", len(table), 0, SEEK_MAGIC)
                out.write(struct.pack("<II", SKIP_MAGIC, len(body)) + body)
            if password:
                out.finish()
        if mode.stream and not result.files and table[0][1] == 1024 and not result.problems:
            raise ArchiveError("Nothing to compress.")
        if recovery:
            with parts or open(partial, "r+b") as file:
                _add_recovery(file, mode.xz and not password, cancel,
                              lambda: progress(meter.total, meter.total, "adding recovery data", 1, None))
        progress(meter.total, meter.total, "", 1, 0)
        _put_in_place(target, partial, parts, result)
    finally:
        meter.failed = True                      # stops threads that are still working
        results.close()
        pool.shutdown(wait=True, cancel_futures=True)
        for file in big:
            file.close()
        if parts:
            parts.drop()                         # nothing is left of them if all went well
        elif os.path.exists(partial):
            os.remove(partial)
    result.seconds = time.perf_counter() - start
    return result


def _multiply(a, b):
    """Two polynomials the way CRC-32 sees them, modulo its own polynomial. `a` can't be 0."""
    bit, product = 1 << 31, 0
    while True:
        if a & bit:
            product ^= b
            if not a & (bit - 1):
                return product
        bit >>= 1
        b = b >> 1 ^ 0xEDB88320 if b & 1 else b >> 1


def _join_crc(first, second, size):
    """The CRC-32 of two pieces of data together. `size` is that of the second one."""
    power, shift = 1 << 23, 1 << 31              # x to the 8th, for each byte, and x to the 0th
    while size:
        if size & 1:
            shift = _multiply(power, shift)
        power = _multiply(power, power)
        size >>= 1
    return _multiply(shift, first) ^ second


def _pack_zip(chunk, level, meter, password):
    """Read and compress the files in a chunk, each on its own. Runs in a worker thread."""
    done, problems = [], []
    reading, packing = _ChunkMeter(meter, chunk, chunk.reading), _ChunkMeter(meter, chunk, chunk.work - chunk.reading)
    meter.begin(chunk)
    for part in chunk.parts:
        if isinstance(part, bytes):              # only a tar needs those
            continue
        source, name, st, start, length = part
        meter.name = name
        if isinstance(source, _BigFile):
            data = source.read(start, length, reading)
            if data is None:
                continue
            last = start + length == source.size
        else:
            try:
                data = _read_whole(source, st.st_size)
            except OSError as e:
                problems.append(f"{name}: {e.strerror}")
                continue
            reading.tick(len(data) / 2)
            last = True
        # The pieces of a big file end at a whole byte, so that they can simply follow each other.
        c = zlib.compressobj(0 if len(data) > 4096 and _looks_packed(data) else level, zlib.DEFLATED, -15)
        view, packed = memoryview(data), []
        for at in range(0, len(data), MB // 4):
            packed.append(c.compress(view[at:at + MB // 4]))
            packing.tick(len(view[at:at + MB // 4]) / 2)
        packed.append(c.flush(zlib.Z_FINISH if last else zlib.Z_SYNC_FLUSH))
        packed, method = b"".join(packed), zipfile.ZIP_DEFLATED
        if start == 0 and last and len(packed) >= len(data):
            packed, method = data, zipfile.ZIP_STORED
        if password and start == 0 and last:     # pieces of a big file have to be encrypted in order
            lock = _ZipLock(password)
            packed = lock.start + lock.add(packed) + lock.finish()
        done.append((name, st, start, last, zlib.crc32(data), len(data), packed, method))
    meter.end(chunk)
    return done, problems


def _create_zip(paths, archive, mode, progress, cancel, leave_out, password=None, split=None):
    """create() for .zip. Python's zipfile module writes the headers, but it can't use several threads."""
    start, result, target, lock = time.perf_counter(), Result(archive), _long(archive), None
    if password and not password.isascii():      # programs don't agree on how to read those
        raise ArchiveError("For a ZIP file, use only English letters, digits and symbols in the password.")
    partial = target + ".partial"
    skip = _skip(target, leave_out, split)
    parts = _Parts.writing(target, split) if split else None
    folders, files = _scan(paths, skip, result.problems, cancel)
    if not folders and not files:
        raise ArchiveError("Nothing to compress.")
    workers, limit = _share_out(MODES["balanced"])
    chunks, big = _plan(folders, files, limit)
    meter = _Forecast(sum(f[2].st_size for f in files), progress, cancel, workers, _guess(MODES["balanced"]), False)
    for chunk in chunks:
        meter.add(chunk, min(workers, len(chunks)))
    meter.complete = True
    pool = ThreadPoolExecutor(workers)
    results = _in_order(pool, workers, lambda chunk: _pack_zip(chunk, ZIP_LEVELS[mode], meter, password), chunks, meter)

    def entry(name, st):
        when = time.localtime(max(0, st.st_mtime))[:6]
        info = zipfile.ZipInfo(name, min(max(when, (1980, 1, 1, 0, 0, 0)), (2107, 12, 31, 23, 59, 58)))
        info.header_offset = out.tell()
        info.CRC = info.file_size = info.compress_size = 0
        return info

    def add(info):
        z.filelist.append(info)
        z.NameToInfo[info.filename] = info

    try:
        with parts or open(partial, "w+b") as out, zipfile.ZipFile(out, "w") as z:
            for _, name, st in folders:
                info = entry(name + "/", st)
                info.external_attr = 0x10        # a folder, in Windows
                out.write(info.FileHeader(False))
                add(info)
            for done, problems in results:
                result.problems += problems
                for name, st, at, last, crc, size, packed, method in done:
                    if at == 0:
                        info, large = entry(name, st), max(st.st_size, size) >= 1 << 31
                        if password:
                            if not last:
                                lock = _ZipLock(password)
                                packed = lock.start + lock.add(packed)
                            # Type 99 means encrypted, and the real one is in here. There is no CRC, as it would
                            # give something away. 0x9901 is the number of this record, 2 the version, 3 AES-256.
                            info.extra = struct.pack("<HHH2sBH", 0x9901, 7, 2, b"AE", 3, method)
                            info.flag_bits |= 1
                            info.extract_version = info.create_version = 51
                            method = 99
                        info.compress_type, info.CRC, info.file_size, info.compress_size = method, crc, size, len(packed)
                        if password:
                            info.CRC = 0
                        out.write(info.FileHeader(large))
                    elif password:
                        packed = lock.add(packed) + (lock.finish() if last else b"")
                        info.file_size += size
                        info.compress_size += len(packed)
                    else:
                        info.CRC = _join_crc(info.CRC, crc, size)
                        info.file_size += size
                        info.compress_size += len(packed)
                    out.write(packed)
                    if last:
                        if at:                   # only now is it known what the header should say
                            end = out.tell()
                            out.seek(info.header_offset)
                            out.write(info.FileHeader(large))
                            out.seek(end)
                        add(info)
                        result.files += 1
                    result.original += size
            z.start_dir, z._didModify = out.tell(), True         # it writes the list of files there
        result.problems += [file.problem for file in big if file.problem]
        progress(meter.total, meter.total, "", 1, 0)
        _put_in_place(target, partial, parts, result)
    finally:
        meter.failed = True                      # stops threads that are still working
        results.close()
        pool.shutdown(wait=True, cancel_futures=True)
        for file in big:
            file.close()
        if parts:
            parts.drop()                         # nothing is left of them if all went well
        elif os.path.exists(partial):
            os.remove(partial)
    result.seconds = time.perf_counter() - start
    return result


def _new_name(folder, path, ending):
    """A name for an archive of `path` that isn't taken yet."""
    full = os.path.abspath(path)
    name = os.path.basename(full) or os.path.splitdrive(full)[0].strip(":\\") or "files"
    if not os.path.isdir(_long(full)):
        name = os.path.splitext(name)[0]
    base = os.path.join(folder, name)
    archive, n = base + ending, 2
    while os.path.exists(_long(archive)) or os.path.exists(_long(archive + ".001")):
        archive, n = f"{base} ({n}){ending}", n + 1
    return archive


def create_each(paths, folder, ending=OWN_TYPE, mode="balanced", progress=_no_progress, cancel=None, rates=None,
                sizes=None, recovery=False, password=None, split=None):
    """Compress each of `paths` into an archive of its own in `folder`. Never overwrites. `sizes` are the
    bytes in each, as far as known, and only used for the progress."""
    start, result, made, own = time.perf_counter(), Result(folder, archives=0, parts=0), [], []
    sizes = [size or 0 for size in sizes or [0] * len(paths)]
    known = sum(sizes) + len(paths) * MB         # even an empty folder takes a moment
    before = 0
    for i, path in enumerate(paths):
        weight = sizes[i] + MB
        later = known - before - weight
        begin, name = time.perf_counter(), os.path.basename(path)

        def report(done, total, file, part=None, left=None):
            part = done / total if part is None and total else part or 0
            if left is not None:                 # the others go at the speed of this one and those before it
                now = time.perf_counter()
                left += later * (now - start + left) / (before + weight)
            progress(result.original + done, result.original + total + sum(sizes[i + 1:]),
                     f"{i + 1} of {len(paths)}  •  {file or name}",
                     min((before + weight * part) / known, 1), left)

        archive = _new_name(folder, path, ending)
        try:
            one = create([path], archive, mode, report, cancel, rates, own, recovery, password, split)
        except (ArchiveError, OSError) as e:
            if isinstance(e, OSError) and e.errno == 28:
                raise ArchiveError(f"There is no space left on {_drive(folder)}. {len(made)} of {len(paths)} "
                                   "archives were finished.") from e
            result.problems.append(f"{name}: {e.strerror if isinstance(e, OSError) and e.strerror else e}")
        else:
            made.append(one.path)
            own += [archive, *(f"{archive}.{number:03}" for number in range(1, one.parts + 1) if one.parts > 1)]
            result.parts += one.parts
            result.files += one.files
            result.original += one.original
            result.packed += one.packed
            result.problems += one.problems
        before += weight
    if not made:
        raise ArchiveError("None of these could be compressed. " + result.problems[0])
    result.path, result.archives, result.seconds = made[0], len(made), time.perf_counter() - start
    return result


def _duration(work, workers):
    """When the last of these chunks is done, if `workers` threads take them on like _in_order does."""
    ahead, free, done, latest = 2 * workers, [0.0] * min(workers, len(work)), [], 0.0
    if len(work) <= ahead:
        work = sorted(work, reverse=True)
    for i, seconds in enumerate(work):
        begin = max(heapq.heappop(free), done[i - ahead] if i >= ahead else 0)
        heapq.heappush(free, begin + seconds)
        latest = max(latest, begin + seconds)
        done.append(latest)
    return latest


def _pick(chunks, count):
    """Choose chunks from all over. Files that are compressed already are quick and all alike, so fewer of
    those than there would be by their size."""
    sums = list(itertools.accumulate(c.size * (0.2 if c.kind == PACKED else 1) for c in chunks))
    if len(chunks) <= count or not sums[-1]:
        return chunks[:count]
    return [chunks[i] for i in sorted({bisect.bisect_left(sums, sums[-1] * (2 * k + 1) / (2 * count))
                                       for k in range(count)})]


def estimate(paths, report, cancel):
    """Read and pack a small sample from all over the files in every mode, and work out from that how
    long each mode takes and what it saves. Calls report(mode, seconds, packed size, percent saved, rates)
    for each."""
    start = time.perf_counter()
    folders, files = _scan(paths, set(), [], cancel)
    if not folders and not files:
        raise ArchiveError("Nothing to compress.")
    scanning = time.perf_counter() - start
    original = sum(f[2].st_size for f in files)
    meter = _Meter(original, _no_progress, cancel)
    total = 1024 + 512 * len(folders) + sum(512 + (f[2].st_size + 511) // 512 * 512 for f in files)
    count = max(8, THREADS)
    chunks, big = _plan(folders, files, SAMPLE if total > count * SAMPLE else CHUNK)      # if small, take it all
    chosen = _pick(chunks, count)
    for chunk in chosen:                         # enough to see how well they compress
        del chunk.parts[SAMPLE_FILES:]

    def timed(work, items):
        def run(item):
            begin = time.perf_counter()
            return work(item), time.perf_counter() - begin
        done = list(pool.map(run, items))
        return [d[0] for d in done], [d[1] for d in done]

    def steady(seconds):
        """The time all threads together take, without the odd hiccup."""
        seconds = sorted(seconds)
        some = seconds[:math.ceil(len(seconds) * 0.95)]
        return sum(some) / (len(some) or 1) * len(seconds) / THREADS

    def open_one(file):
        meter.tick(0)                            # notices Cancel
        with contextlib.suppress(OSError):
            _read_whole(file[0], file[2].st_size)

    pool = ThreadPoolExecutor(THREADS)
    try:
        # Opening is what takes time with small files, mostly because the virus scanner looks at each.
        small = [f for f in files if f[2].st_size <= SMALL_FILE]
        some = small[::len(small) // SAMPLE_FILES + 1]
        opening = steady(timed(open_one, some)[1]) / (len(some) or 1)
        # It looks at all of a big file when that is opened, however little is read then.
        sources = {p[0] for c in chosen for p in c.parts if not isinstance(p, bytes) and isinstance(p[0], _BigFile)}
        scanning_big = steady(timed(lambda source: source.read(0, 0, meter), sources)[1])
        samples, took = timed(lambda c: (b"".join(_read_chunk(c, meter, _Tally())), c.kind), chosen)
        in_big = sum(p[4] for c in chosen for p in c.parts if not isinstance(p, bytes) and p[0] in sources)
        in_small = sum(not isinstance(p, bytes) and p[0] not in sources for c in chosen for p in c.parts)
        reading = scanning_big / sum(source.size for source in sources) if sources else 0
        if in_big:                               # the time for small files is in `opening` already
            reading += max(steady(took) - in_small * opening, 0.1 * steady(took)) / in_big
        plans = {}
        for name, mode in MODES.items():
            packed, packing = timed(lambda s: len(_compress(*s, mode, meter, 0)), samples)
            sums = {}                            # by type of file and kind of chunk: [seconds, packed, size]
            for chunk, (data, kind), after, seconds in zip(chosen, samples, packed, packing):
                if mode.xz and kind in (OTHER, PROGRAM):
                    seconds *= LONGER if len(data) <= 2 * SAMPLE else 1
                keys = {_ext(p[1]) for p in chunk.parts if not isinstance(p, bytes)}
                for key in keys | {str(kind), "all"}:
                    row = sums.setdefault(key, [0, 0, 0])
                    for i, x in enumerate((seconds, after, len(data))):
                        row[i] += x
            rates = {"file": opening, "read": reading,
                     "pack": {key: row[0] / (row[2] or 1) for key, row in sums.items()}}
            rates["pack"].setdefault(str(OTHER), rates["pack"].pop("all"))
            workers, limit = (min(THREADS, STREAM_THREADS), STREAM_CHUNK) if mode.stream else _share_out(mode)
            if limit not in plans:
                plans[limit] = _plan(folders, files, limit)[0]
            lanes = min(workers, len(plans[limit]))
            seconds = STARTING + scanning + _duration([sum(_work(c, rates, lanes)) for c in plans[limit]], workers)
            after = sum(c.size * sums.get(str(c.kind), sums["all"])[1] / (sums.get(str(c.kind), sums["all"])[2] or 1)
                        for c in plans[limit])
            report(name, seconds, int(after), 100 * (1 - after / original) if original else 0, rates)
    finally:
        meter.failed = True
        pool.shutdown(wait=True, cancel_futures=True)
        for file in big:
            file.close()
    return Result("", len(files), original, seconds=time.perf_counter() - start)


# ------------------------------------------------------------- recovery data
#
# It goes behind the finished archive, in a form that other programs skip: "skippable frames" of Zstandard, or
# .xz streams after the end of the tar. The archive is divided into segments, and each of those into ROWS equal
# rows. The recovery data is all rows of a segment XORed. So of the blocks at the same place in each row, any one
# can be rebuilt from the others, and damage can be as long as a row. Checksums tell which blocks are damaged.
#
#     head | XORed rows of each segment | checksums | checksums again | head again

ROWS = 20                                        # 1 / ROWS is how much bigger the archive gets
WIDEST = 32 * MB                                 # of a row
PART = 16 * MB                                   # what goes into one frame or stream
PIECE = 65536                                    # see _xz_stored
HEAD = struct.Struct("<16sQIIII")                # RECOVERY, archive size, block size, rows, widest row, xz or not
RECOVERY = b"FastZip recovery"          # TuckZip's first name; archives have it, so it stays
HEAD_SIZE = HEAD.size + 4


def _segments(length, block, rows, widest):
    """Yield (start, size, width of a row)."""
    for at in range(0, length, rows * widest):
        size = min(length - at, rows * widest)
        yield at, size, math.ceil(size / (rows * block)) * block


def _stored_size(n):
    """The size of _xz_stored(data) if there are n bytes of data."""
    body = 13 + n + 3 * math.ceil(n / PIECE)
    index = 2 + len(_number(body + 4)) + len(_number(n))
    return 12 + body + -body % 4 + 4 + index + -index % 4 + 4 + 12


def _add_recovery(file, xz, cancel, report):
    length, block = file.seek(0, 2), 512
    while block < 65536 and length > 32 * ROWS * block:
        block *= 2
    head = HEAD.pack(RECOVERY, length, block, ROWS, WIDEST, xz)
    head += struct.pack("<I", zlib.crc32(head))
    checks, own_checks = array.array("I"), array.array("I")
    waiting = bytearray()

    def put(data, last=False):
        waiting.extend(data)
        file.seek(0, 2)
        while len(waiting) >= PART or last and waiting:
            part = bytes(waiting[:PART])
            del waiting[:PART]
            file.write(_xz_stored(part) if xz else struct.pack("<II", SKIP_MAGIC, len(part)) + part)

    def add_checks(to, data):
        view = memoryview(data)
        to.extend(zlib.crc32(view[at:at + block]) for at in range(0, len(data), block))

    put(head)
    for start, size, width in _segments(length, block, ROWS, WIDEST):
        total = 0
        file.seek(start)
        for at in range(start, start + size, width):
            if cancel.is_set():
                raise Cancelled
            report()
            data = file.read(min(width, start + size - at))
            add_checks(checks, data)
            total ^= int.from_bytes(data, "little")
        data = total.to_bytes(width, "little")
        add_checks(own_checks, data)
        put(data)
    table = (checks + own_checks).tobytes()
    table += struct.pack("<I", zlib.crc32(table))
    put(table + table + head, last=True)


class _Recovery:
    """Reads an archive that has recovery data, and rebuilds what is damaged."""

    def __init__(self, path, head):
        _, self.length, self.block, self.rows, widest, self.xz = HEAD.unpack(head)
        self.segments = list(_segments(self.length, self.block, self.rows, widest))
        self.starts = [0, *itertools.accumulate(width for _, _, width in self.segments)]     # of the XORed rows
        self.blocks = math.ceil(self.length / self.block)
        self.table_size = 4 * (self.blocks + self.starts[-1] // self.block) + 4
        self.size = 2 * HEAD_SIZE + self.starts[-1] + 2 * self.table_size
        self.path, self.file, self.checks = path, None, None
        self.lock, self.fixed = threading.Lock(), set()

    @classmethod
    def find(cls, path, everywhere=False):
        """None if there is no recovery data. `everywhere` also finds it if the end of the file is damaged."""
        with _open_archive(path) as f:
            size = f.seek(0, 2)
            at = 0 if everywhere else max(size - 4096, 0)
            f.seek(at)
            data = f.read(4 * MB)
            while data:
                i = data.find(RECOVERY)
                while i >= 0:
                    head = data[i:i + HEAD_SIZE]
                    if len(head) == HEAD_SIZE and struct.unpack("<I", head[-4:])[0] == zlib.crc32(head[:-4]):
                        _, length, block, rows, widest, _ = HEAD.unpack(head[:-4])
                        if length and block and rows and widest and not widest % block and length < size:
                            found = cls(path, head[:-4])
                            # Not one that belongs to an archive inside this archive.
                            if at + i == found.place(0) or not everywhere and (
                                    at + i == found.place(found.size - HEAD_SIZE) and found.end() == size):
                                return found
                    i = data.find(RECOVERY, i + 1)
                more = f.read(4 * MB)
                if not more:
                    return None
                keep = data[-HEAD_SIZE:]
                at += len(data) - len(keep)
                data = keep + more
        return None

    def place(self, at):
        """Where in the file a byte of the recovery data is."""
        part, at = divmod(at, PART)
        if self.xz:
            return self.length + part * _stored_size(PART) + 27 + at + 3 * (at // PIECE)
        return self.length + part * (PART + 8) + 8 + at

    def end(self):
        parts, rest = divmod(self.size, PART)
        if self.xz:
            return self.length + parts * _stored_size(PART) + (_stored_size(rest) if rest else 0)
        return self.length + parts * (PART + 8) + (rest + 8 if rest else 0)

    def _raw(self, at, n):
        self.file.seek(at)
        return self.file.read(n)

    def _own(self, at, n):
        """n bytes of the recovery data itself."""
        data, step = [], PIECE if self.xz else PART
        while n:
            size = min(n, step - at % PART % step, PART - at % PART)
            data.append(self._raw(self.place(at), size))
            at, n = at + size, n - size
        return b"".join(data)

    def _open(self):
        self.file, self.checks = _open_archive(self.path), array.array("I")
        for copy in (0, 1):
            table = self._own(HEAD_SIZE + self.starts[-1] + copy * self.table_size, self.table_size)
            if len(table) == self.table_size and struct.unpack("<I", table[-4:])[0] == zlib.crc32(table[:-4]):
                self.checks.frombytes(table[:-4])
                return

    def _good(self, number):
        """A block of the archive, or None if it is damaged."""
        data = self._raw(number * self.block, min(self.block, self.length - number * self.block))
        return data if zlib.crc32(data) == self.checks[number] else None

    def _rebuild(self, number):
        at = number * self.block
        i = bisect.bisect_right([start for start, _, _ in self.segments], at) - 1
        start, size, width = self.segments[i]
        row, column = divmod(at - start, width)
        own = self.starts[i] + column
        data = self._own(HEAD_SIZE + own, self.block)
        if zlib.crc32(data) != self.checks[self.blocks + own // self.block]:
            return None
        total = int.from_bytes(data, "little")
        for other in range(start + column, start + size, width):
            if other != at:
                data = self._good(other // self.block)
                if data is None:
                    return None
                total ^= int.from_bytes(data, "little")
        data = total.to_bytes(self.block, "little")[:self.length - at]
        if zlib.crc32(data) != self.checks[number]:
            return None
        self.fixed.add(number)
        return data

    def read(self, at, n):
        """n bytes of the archive as they were when it was made, or None if there is too much damage."""
        with self.lock:
            if self.file is None:
                self._open()
            if not self.checks or n <= 0 or at + n > self.length:
                return None
            first, blocks = at // self.block, []
            for number in range(first, (at + n - 1) // self.block + 1):
                data = self._good(number)
                if data is None:
                    data = self._rebuild(number)
                if data is None:
                    return None
                blocks.append(data)
        at -= first * self.block
        return b"".join(blocks)[at:at + n]

    def close(self):
        if self.file:
            self.file.close()


class _Mended:
    """The archive as a file, read through its recovery data."""

    def __init__(self, recovery):
        self.recovery, self.at = recovery, 0

    def seek(self, at):
        self.at = at

    def read(self, n):
        data = self.recovery.read(self.at, n)
        if data is None:
            raise Damaged("The archive is damaged.")
        self.at += n
        return data


# ---------------------------------------------------------------- passwords
#
# All encryption is done by Windows (bcrypt.dll). A .tuck file with a password is an ordinary one, encrypted as
# a whole, so the names in it are hidden too:
#
#     head | pieces of 1 MB, each with a 16 byte tag | the same head again
#
# The key comes from the password and a random salt (PBKDF2 with SHA-512), and each piece is encrypted with it by
# AES-256-GCM. Its nonce is the number of the piece, and whether it is the last. No two archives share a key, so
# no nonce is used twice with one. The tags reveal any change, and pieces that were moved or cut off.
# ZIP files use what WinZip came up with, as that is what other programs can open.

LOCK = b"FastZip locked 1"              # as above
LOCK_HEAD = struct.Struct("<16s16s8sIQ")         # LOCK, salt, check, rounds, size of what is inside
LOCK_SIZE = LOCK_HEAD.size + 4
ROUNDS = 600_000                                 # so that trying many passwords takes long
TAG = 16


class Locked(ArchiveError):
    """A password is needed, or the one given is `wrong`."""

    def __init__(self, wrong=False):
        super().__init__("That password isn't right." if wrong else "This archive needs a password.")
        self.wrong = wrong


class _GcmInfo(ctypes.Structure):
    _fields_ = [("size", ctypes.c_ulong), ("version", ctypes.c_ulong),
                ("nonce", ctypes.c_char_p), ("nonce_size", ctypes.c_ulong),
                ("extra", ctypes.c_void_p), ("extra_size", ctypes.c_ulong),
                ("tag", ctypes.c_void_p), ("tag_size", ctypes.c_ulong),
                ("mac", ctypes.c_void_p), ("mac_size", ctypes.c_ulong),
                ("extra_total", ctypes.c_ulong), ("data_total", ctypes.c_ulonglong), ("flags", ctypes.c_ulong)]


@functools.cache
def _bcrypt():
    lib = ctypes.WinDLL("bcrypt")
    pointer, number = ctypes.c_void_p, ctypes.c_ulong
    crypt = (pointer, pointer, number, pointer, pointer, number, pointer, number, pointer, number)
    for name, takes in {
            "OpenAlgorithmProvider": (pointer, ctypes.c_wchar_p, pointer, number),
            "SetProperty": (pointer, ctypes.c_wchar_p, pointer, number, number),
            "GenerateSymmetricKey": (pointer, pointer, pointer, number, pointer, number, number),
            "DestroyKey": (pointer,), "Encrypt": crypt, "Decrypt": crypt,
            "DeriveKeyPBKDF2": (pointer, pointer, number, pointer, number, ctypes.c_ulonglong, pointer, number, number),
            "CreateHash": (pointer, pointer, pointer, number, pointer, number, number),
            "HashData": (pointer, pointer, number, number), "FinishHash": (pointer, pointer, number, number),
            "DestroyHash": (pointer,)}.items():
        function = getattr(lib, "BCrypt" + name)
        function.restype, function.argtypes = number, takes
    return lib


def _crypt(name, *arguments):
    if code := getattr(_bcrypt(), "BCrypt" + name)(*arguments):
        raise ArchiveError(f"Windows couldn't encrypt or decrypt this ({name}, {code:#x}).")


@functools.cache
def _algorithm(name, mode=None):
    """`mode` is how AES blocks are chained. Without one, `name` is a hash that takes a key."""
    handle = ctypes.c_void_p()
    _crypt("OpenAlgorithmProvider", ctypes.byref(handle), name, None, 0 if mode else 8)
    if mode:
        text = ctypes.create_unicode_buffer(mode)
        _crypt("SetProperty", handle, "ChainingMode", text, ctypes.sizeof(text), 0)
    return handle


def _derive(hash_name, password, salt, rounds, size):
    secret, out = unicodedata.normalize("NFC", password).encode("utf-8", "surrogatepass"), ctypes.create_string_buffer(size)
    _crypt("DeriveKeyPBKDF2", _algorithm(hash_name), secret, len(secret), salt, len(salt), rounds, out, size, 0)
    return out.raw


class _Aes:
    """An AES-256 key. Only one thread at a time may use it."""

    def __init__(self, secret, mode):
        self.handle = ctypes.c_void_p()
        _crypt("GenerateSymmetricKey", _algorithm("AES", mode), ctypes.byref(self.handle), None, 0, secret, 32, 0)

    def __del__(self):
        if self.handle:
            _bcrypt().BCryptDestroyKey(self.handle)

    def blocks(self, data):
        """Encrypt every 16 bytes on their own. Only used on counters."""
        out, done = ctypes.create_string_buffer(len(data)), ctypes.c_ulong()
        _crypt("Encrypt", self.handle, data, len(data), None, None, 0, out, len(data), ctypes.byref(done), 0)
        return out.raw

    def seal(self, nonce, data):
        """Returns the encrypted data and its tag."""
        out, tag, done = ctypes.create_string_buffer(len(data) or 1), ctypes.create_string_buffer(TAG), ctypes.c_ulong()
        info = _GcmInfo(ctypes.sizeof(_GcmInfo), 1, nonce, len(nonce), tag=ctypes.addressof(tag), tag_size=TAG)
        _crypt("Encrypt", self.handle, data, len(data), ctypes.byref(info), None, 0, out, len(data),
               ctypes.byref(done), 0)
        return out.raw[:len(data)] + tag.raw

    def unseal(self, nonce, data):
        """The opposite of seal(). None if anything was changed."""
        size = len(data) - TAG
        if size < 0:
            return None
        out, tag = ctypes.create_string_buffer(size or 1), ctypes.create_string_buffer(data[size:], TAG)
        done = ctypes.c_ulong()
        info = _GcmInfo(ctypes.sizeof(_GcmInfo), 1, nonce, len(nonce), tag=ctypes.addressof(tag), tag_size=TAG)
        code = _bcrypt().BCryptDecrypt(self.handle, data[:size], size, ctypes.byref(info), None, 0, out, size,
                                       ctypes.byref(done), 0)
        if code == 0xC000A002:                   # STATUS_AUTH_TAG_MISMATCH
            return None
        if code:
            raise ArchiveError(f"Windows couldn't decrypt this ({code:#x}).")
        return out.raw[:size]


def _nonce(number, last):
    return struct.pack("<QI", number, last)


class _Locker:
    """A file to write an archive to, which encrypts it."""

    def __init__(self, out, password):
        self.out, self.salt, self.size, self.number, self.waiting = out, os.urandom(16), 0, 0, bytearray()
        secret = _derive("SHA512", password, self.salt, ROUNDS, 40)
        self.key, self.check = _Aes(secret[:32], "ChainingModeGCM"), secret[32:]
        out.write(bytes(LOCK_SIZE))              # the size isn't known yet

    def write(self, data):
        self.waiting += data
        self.size += len(data)
        while len(self.waiting) > MB:            # keeps something back for the last piece
            self._piece(bytes(self.waiting[:MB]), False)
            del self.waiting[:MB]

    def _piece(self, data, last):
        self.out.write(self.key.seal(_nonce(self.number, last), data))
        self.number += 1

    def finish(self):
        self._piece(bytes(self.waiting), True)
        head = LOCK_HEAD.pack(LOCK, self.salt, self.check, ROUNDS, self.size)
        head += struct.pack("<I", zlib.crc32(head))
        self.out.write(head)
        self.out.seek(0)
        self.out.write(head)


class _Unlocked:
    """What is inside an archive with a password, as a file. Raises Damaged for parts that were changed."""

    def __init__(self, f, head, password, recovery):
        self.f, self.recovery, self.at, self.number, self.piece = f, recovery, 0, None, b""
        _, salt, check, rounds, self.size = head
        if password is None:
            raise Locked
        secret = _derive("SHA512", password, salt, rounds, 40) if password else b""
        if secret[32:] != check:
            raise Locked(wrong=True)
        self.key = _Aes(secret[:32], "ChainingModeGCM")
        self.last = (self.size - 1) // MB

    @staticmethod
    def head(data):
        """The unpacked head, or None if this isn't one."""
        data = data[:LOCK_SIZE]
        if len(data) == LOCK_SIZE and data.startswith(LOCK) and \
                struct.unpack("<I", data[-4:])[0] == zlib.crc32(data[:-4]):
            head = LOCK_HEAD.unpack(data[:-4])
            if 0 < head[3] <= 20 * ROUNDS and head[4]:
                return head
        return None

    @staticmethod
    def whole(head):
        """How big the archive should be."""
        return 2 * LOCK_SIZE + head[4] + math.ceil(head[4] / MB) * TAG

    def _load(self, number):
        if number != self.number:
            at, size = LOCK_SIZE + number * (MB + TAG), min(MB, self.size - number * MB) + TAG
            self.f.seek(at)
            nonce = _nonce(number, number == self.last)
            piece = self.key.unseal(nonce, self.f.read(size))
            if piece is None and self.recovery and (fixed := self.recovery.read(at, size)):
                piece = self.key.unseal(nonce, fixed)
            if piece is None:
                raise Damaged("The archive is damaged.")
            self.number, self.piece = number, piece
        return self.piece

    def read(self, n=-1):
        end = self.size if n is None or n < 0 else min(self.at + n, self.size)
        parts = []
        while self.at < end:
            number, start = divmod(self.at, MB)
            part = self._load(number)[start:start + end - self.at]
            parts.append(part)
            self.at += len(part)
        return b"".join(parts)

    def seek(self, at, whence=0):
        self.at = max(0, at + (0, self.at, self.size)[whence])
        return self.at

    def tell(self):
        return self.at

    def seekable(self):
        return True


@functools.lru_cache(16)
def _counters(block):
    """What ZIP encryption makes its key stream from, for one MB of a file: 1, 2, 3 ... in 16 bytes each."""
    count = MB // 16
    numbers = array.array("Q", bytes(MB))
    numbers[::2] = array.array("Q", range(block * count + 1, (block + 1) * count + 1))
    return numbers.tobytes()


class _ZipLock:
    """Encrypts one file for a ZIP: AES-256 in counter mode, and then a checksum with a key (HMAC-SHA1)."""

    EXTRA = 16 + 2 + 10                          # bytes that a file gets bigger

    def __init__(self, password):
        salt = os.urandom(16)
        secret = _derive("SHA1", password, salt, 1000, 66)
        self.key, self.start, self.at = _Aes(secret[:32], "ChainingModeECB"), salt + secret[64:], 0
        self.hash = ctypes.c_void_p()
        _crypt("CreateHash", _algorithm("SHA1"), ctypes.byref(self.hash), None, 0, secret[32:64], 32, 0)

    def __del__(self):
        if getattr(self, "hash", None):
            _bcrypt().BCryptDestroyHash(self.hash)

    def add(self, data):
        out, view = [], memoryview(data)
        while view:
            block, skip = divmod(self.at, MB)
            part = view[:MB - skip]
            view = view[len(part):]
            first = skip // 16 * 16
            stream = self.key.blocks(_counters(block)[first:(skip + len(part) + 15) // 16 * 16])[skip - first:]
            mixed = int.from_bytes(part, "little") ^ int.from_bytes(stream[:len(part)], "little")
            mixed = mixed.to_bytes(len(part), "little")
            _crypt("HashData", self.hash, mixed, len(mixed), 0)
            out.append(mixed)
            self.at += len(part)
        return b"".join(out)

    def finish(self):
        out = ctypes.create_string_buffer(20)
        _crypt("FinishHash", self.hash, out, 20, 0)
        return out.raw[:10]


# ----------------------------------------------------------------- extracting

def _read_table(f, end):
    """Return [(offset, packed size, size)], or None if there is no valid table. `end` is the archive's size."""
    if end < 17:
        return None
    f.seek(end - 9)
    count, flags, magic = struct.unpack("<IBI", f.read(9))
    length = count * 8 + 9
    if magic != SEEK_MAGIC or flags or length + 8 > end:
        return None
    f.seek(end - length - 8)
    if struct.unpack("<II", f.read(8)) != (SKIP_MAGIC, length):
        return None
    rows, offset = [], 0
    for packed, size in struct.iter_unpack("<II", f.read(count * 8)):
        if size > MAX_FRAME:
            return None
        rows.append((offset, packed, size))
        offset += packed
    return rows if offset == end - length - 8 else None


def _find_frames(f, end):
    """Like _read_table, for when the table at the end is damaged or missing: finds the chunks one after another,
    up to the first damaged one. None if this doesn't look like one of our archives."""
    rows, at = [], 0
    with contextlib.suppress(Damaged, zstd.ZstdError):
        while at < end:
            f.seek(at)
            if f.read(4) == struct.pack("<I", SKIP_MAGIC):
                return rows or None              # this is where the table begins, so nothing is missing
            f.seek(at)
            d, size, read = zstd.ZstdDecompressor(), 0, 0
            while not d.eof and size <= MAX_FRAME:
                data = f.read(MB) if d.needs_input else b""
                if d.needs_input and not data:
                    raise Damaged
                read += len(data)
                size += len(d.decompress(data, MB))
            if not d.eof:
                return None
            read -= len(d.unused_data)
            rows.append((at, read, size))
            at += read
        if len(rows) == 1:
            return None                          # another program made it
    return rows + [(0, 1, 512)] if rows else None        # that one can't be unpacked


def _varint(data, at):
    value = shift = 0
    while shift < 63:
        byte = data[at]
        value |= (byte & 127) << shift
        at, shift = at + 1, shift + 7
        if byte < 128:
            return value, at
    raise ValueError


def _xz_stream(f, end):
    """(start, size of the contents) of the .xz stream that ends at `end`, or None if there is no valid one."""
    if end < 32:
        return None
    f.seek(end - 12)
    data = f.read(12)
    if len(data) < 12:
        return None
    crc, back, flags, magic = struct.unpack("<II2s2s", data)
    index_size = (back + 1) * 4
    if magic != b"YZ" or crc != zlib.crc32(struct.pack("<I", back) + flags) or index_size > min(end - 24, 64 * MB):
        return None
    f.seek(end - 12 - index_size)
    index = f.read(index_size)
    if index[0] or zlib.crc32(index[:-4]) != struct.unpack("<I", index[-4:])[0]:
        return None
    try:
        count, at = _varint(index, 1)
        packed, size = 24 + index_size, 0
        for _ in range(count):
            block, at = _varint(index, at)
            plain, at = _varint(index, at)
            packed, size = packed + (block + 3) // 4 * 4, size + plain
    except (ValueError, IndexError):
        return None
    return None if packed > end or size > MAX_FRAME else (end - packed, size)


def _read_xz_table(f, end, rescue=False):
    """Like _read_table, for .xz: walk the stream footers from the end backwards. `rescue` skips damaged
    streams. Those become rows that can't be unpacked."""
    rows, found = [], False
    while end:
        stream = None
        with contextlib.suppress(Damaged):
            stream = _xz_stream(f, end)
        if stream:
            rows.append((stream[0], end - stream[0], stream[1]))
            end, found = stream[0], True
        elif not rescue:
            return None
        else:
            rows.append((0, 1, 512))             # nobody knows how big it was
            end = _xz_end_before(f, end)
    return rows[::-1] if found else None


def _xz_end_before(f, end):
    """Where the last undamaged .xz stream before `end` ends, or 0."""
    high = end - 1                               # find one that ends here at most
    while high > 0:
        low = max(0, high - MB)
        with contextlib.suppress(Damaged):
            f.seek(low)
            block = f.read(high - low)
            at = block.rfind(b"YZ")
            while at >= 0:
                if _xz_stream(f, low + at + 2):
                    return low + at + 2
                at = block.rfind(b"YZ", 0, at + 1)
        high = low + 1 if low else 0             # the two letters may be in different blocks
    return 0


def _decompress_chunk(packed, size):
    d = lzma.LZMADecompressor(lzma.FORMAT_XZ) if packed[:6] == b"\xfd7zXZ\0" else zstd.ZstdDecompressor()
    data = d.decompress(packed, size + 1)
    if len(data) != size or not d.eof:
        raise Damaged("The archive is damaged.")
    return data


class _Unpacker:
    """Forward-only file that decompresses the chunks of a .tar.zst or .tar.xz in parallel. A damaged chunk
    is repaired, or else becomes a hole: zeros, of which it remembers where they are. `skip` lets seek() leave out
    chunks, and then nobody checks those."""

    def __init__(self, f, rows, cancel, recovery=None, skip=False):
        self.f, self.rows, self.cancel, self.recovery, self.skip = f, deque(rows), cancel, recovery, skip
        self.holes, self.loaded = [], 0
        self.report, self.total = lambda: None, sum(r[2] for r in rows)
        biggest = max(r[2] for r in rows) or 1
        self.workers = max(1, min(THREADS, _free_memory() // 2 // (2 * biggest)))
        self.pool = ThreadPoolExecutor(self.workers)
        self.ahead = self.workers                # how many chunks to begin with before they are needed
        self.pending = deque()
        self.view, self.at, self.pos = memoryview(b""), 0, 0

    def _unpack(self, offset, data, packed, size):
        """Returns None if the chunk is damaged beyond repair."""
        bad = (Damaged, zstd.ZstdError, lzma.LZMAError, EOFError)
        with contextlib.suppress(*bad):
            return _decompress_chunk(data, size)
        fixed = self.recovery and self.recovery.read(offset, packed)
        with contextlib.suppress(*bad):
            return _decompress_chunk(fixed, size) if fixed else None

    def damaged(self, start, end):
        return any(a < end and b > start for a, b in self.holes)

    def _more(self):
        block = b""
        while not block:
            if self.cancel.is_set():
                raise Cancelled
            self.report()
            while len(self.pending) <= self.ahead and self.rows:
                offset, packed, size = self.rows.popleft()
                self.f.seek(offset)
                try:
                    data = self.f.read(packed)
                except Damaged:                  # from _Unlocked
                    data = b""
                self.pending.append((self.pool.submit(self._unpack, offset, data, packed, size), size))
            self.ahead = min(self.workers, 2 * self.ahead + 1)
            if not self.pending:
                return False
            job, size = self.pending.popleft()
            block = job.result()
            if block is None:
                block = bytes(size)
                self.holes.append((self.loaded, self.loaded + size))
            self.loaded += size
        self.view, self.at = memoryview(block), 0
        return True

    def pieces(self, n):
        while n:
            if self.at == len(self.view) and not self._more():
                return
            piece = self.view[self.at:self.at + n]
            self.at += len(piece)
            self.pos += len(piece)
            n -= len(piece)
            yield piece

    def read(self, n):
        return b"".join(self.pieces(n))

    def peek(self):
        """The next 512 bytes without moving on, or fewer at the end of a chunk."""
        if self.at == len(self.view):
            self._more()
        return bytes(self.view[self.at:self.at + 512])

    def next_header(self):
        """After a hole: move on to the next thing that looks like a tar header. False if there is none."""
        while True:
            while len(self.view) - self.at < 512:            # it may be spread over two chunks
                rest = bytes(self.view[self.at:])
                if not self._more():
                    return False
                if rest:
                    self.view = memoryview(rest + bytes(self.view))
            data, first = self.view.obj, self.loaded - len(self.view)       # where in the tar the view begins
            mark = data.find(b"ustar\0", self.at + 257)
            while mark >= 0:
                at = mark - 257
                if at + 512 <= len(data) and not (first + at) % 512 and _is_header(data[at:at + 512]):
                    self.at, self.pos = at, first + at
                    return True
                mark = data.find(b"ustar\0", mark + 1)
            self.at = len(data) - self.loaded % 512
            self.pos = first + self.at

    def tell(self):
        return self.pos

    def seek(self, pos):
        if pos < self.pos:
            raise Damaged("The archive is damaged.")
        if self.skip and pos > self.loaded:
            while self.pending and self.loaded + self.pending[0][1] <= pos:
                job, size = self.pending.popleft()
                job.cancel()
                self.loaded += size
            while not self.pending and self.rows and self.loaded + self.rows[0][2] <= pos:
                self.loaded += self.rows.popleft()[2]
            self.view, self.at, self.pos = memoryview(b""), 0, self.loaded
            self.ahead = 0                       # the next ones may be skipped as well
        for _ in self.pieces(pos - self.pos):
            pass

    def finish(self):
        for _ in self.pieces(1 << 62):           # check the remaining chunks too
            pass

    def close(self):
        self.pool.shutdown(wait=True, cancel_futures=True)


def _unsafe(part):
    # ":" is checked separately: isreserved() ignores drive prefixes such as "C:".
    return part == ".." or os.name == "nt" and (":" in part or os.path.isreserved(part))


def _safe_path(root, name):
    """Turn an archive name into a path that cannot leave `root`, or None."""
    parts = [p for p in name.replace("\\", "/").split("/") if p not in ("", ".")]
    return None if any(map(_unsafe, parts)) else os.path.join(root, *parts)


if os.name == "nt":
    import msvcrt
    _SetFileTime = ctypes.WinDLL("kernel32").SetFileTime
    _SetFileTime.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                             ctypes.POINTER(ctypes.c_uint64)]

    def _set_date(fd, mtime):
        """Through the open file, because os.utime() would open it a second time."""
        ticks = ctypes.c_uint64(max(0, int((mtime + 11644473600) * 10 ** 7)))
        _SetFileTime(msvcrt.get_osfhandle(fd), None, None, ctypes.byref(ticks))
else:
    def _set_date(fd, mtime):
        os.utime(fd, (mtime, mtime))


class _Mark:
    """Windows' note that a file came from the internet. It asks before opening such files, and Office opens them
    in a protected view. An archive passes it on to everything that is unpacked from it."""

    def __init__(self, zone):
        self.text, self.failed = b"[ZoneTransfer]\r\nZoneId=%d\r\n" % zone, False

    @classmethod
    def of(cls, path):
        try:
            with open(_long(path) + ":Zone.Identifier", "rb") as f:
                zone = re.search(rb"ZoneId\s*=\s*([34])", f.read(4096))
        except OSError:
            return None                          # not marked, or not on a drive that can do this
        return cls(int(zone[1])) if zone else None

    @classmethod
    def of_archive(cls, archive):
        return next(filter(None, map(cls.of, _parts_of(_long(archive)) or [archive])), None)

    def put(self, path):
        try:
            fd = os.open(path + ":Zone.Identifier", os.O_WRONLY | os.O_CREAT | os.O_TRUNC | BINARY)
            try:
                os.write(fd, self.text)
            finally:
                os.close(fd)
        except OSError as e:
            if e.errno != 22:                    # that is a drive which can't keep it, such as most USB sticks
                self.failed = True


RUNS = _words("exe scr pif com bat cmd vbs vbe js jse wsf wsh hta lnk ps1 msi cpl jar")
TRICKS = _words("scr pif vbs vbe jse wsf wsh hta lnk")          # hardly ever sent for a good reason
PAPERS = _words("pdf doc docx xls xlsx ppt pptx")
LOOKS = PAPERS | _words("txt rtf csv htm html jpg jpeg png gif bmp webp heic mp3 wav mp4 avi mkv mov zip rar 7z")
BACKWARDS = re.compile("[\u202d\u202e]")         # they change the direction in which a name is shown


def _suspicious(leaf, downloaded):
    """Why someone should think twice before opening a file with this name, or None."""
    if not leaf.isascii() and BACKWARDS.search(leaf):
        return "its name has hidden characters that disguise what type it is"
    stem, ext = os.path.splitext(leaf.lower())
    if ext not in RUNS:
        return None
    before = os.path.splitext(stem.rstrip())[1]
    if before in (PAPERS if ext == ".js" else LOOKS) or "     " in stem:      # index.html.js is quite normal
        return f"a program or script ({ext}) made to look like another type of file"
    if downloaded and ext in TRICKS:
        return f"this type ({ext}) can run commands, and is often used for viruses"
    return None


def _save(name, path, size, mtime, pieces, mark=None):
    """Create one file. Returns (name, size, error or None)."""
    written, complete = 0, False
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | BINARY)     # never overwrites
        try:
            for piece in pieces:
                view = memoryview(piece)
                while view:
                    n = os.write(fd, view)
                    written += n
                    view = view[n:]
            if size is not None:
                _check_size(written, size)
            if mark:
                mark.put(path)                   # before the date, which this changes
            _set_date(fd, mtime)
            complete = True
        finally:
            os.close(fd)
            if not complete:                     # half a file could be mistaken for a whole one
                with contextlib.suppress(OSError):
                    os.remove(path)
    except OSError as e:
        return name, size, e
    return name, written, None


def _plain(name):
    """A name from an archive, without anything that makes no difference."""
    return "/".join(part for part in name.replace("\\", "/").split("/") if part not in ("", "."))


def _clean(text):
    """Without the odd characters that can't be sent to the window."""
    return str(text).encode("utf-8", "replace").decode()


class _Writer:
    """Creates files. Small ones are handed to other threads in batches. With `only`, a set of names of files and
    folders, everything else is left out. `base` is the folder they are taken from."""

    def __init__(self, root, result, mark=None, huge=False, only=None, base=""):
        self.only, self.base, self.chosen = only, base + "/" if base else "", {}
        self.missing = set(only or ())           # what hasn't come by yet
        self.root, self.result, self.mark, self.huge, self.promised = root, result, mark, huge, 0
        self.pool = ThreadPoolExecutor(IO_THREADS)
        self.batch, self.batch_size, self.pending = [], 0, deque()
        self.folders, self.times = {"": root}, []

    @property
    def everything(self):
        return self.only is None

    def wants(self, name, size, mtime, folder):
        """Asked about each file and folder first. Those it doesn't want are skipped, which is quick."""
        if self.only is None:
            return True
        name = _clean(_plain(name))
        if name in self.only:
            if not folder:
                self.missing.discard(name)
            return True
        parent = name.rpartition("/")[0]
        if parent not in self.chosen:
            path = parent.split("/")
            self.chosen[parent] = any("/".join(path[:n]) in self.only for n in range(1, len(path) + 1))
        return self.chosen[parent]

    def _inside(self, name):
        """The name as seen from the folder that things are taken from."""
        if self.only is None:
            return name
        name = _plain(name)
        return name[len(self.base):] if _clean(name).startswith(self.base) else name

    def lost(self, size):
        """`size` bytes of the archive are damaged beyond repair."""
        if not self.result.files:
            raise Damaged("The archive is damaged, and nothing in it could be rescued.")
        self.problem("Damaged part", f"{size_text(size)} couldn't be read. Files that were in it are missing, "
                                     "even if they aren't listed here")

    def expect(self, size):
        """`size` is what everything together takes at least."""
        if not self.everything:
            return
        self._check_growth(size)
        _check_space(self.root, size)

    def _check_growth(self, size):
        if not self.huge and size > HUGE and size > GROWTH * self.result.packed:
            raise Huge(self.result.packed, size)

    def _grow(self, size):
        self.promised += size
        self._check_growth(self.promised)

    def _counted(self, pieces):
        for piece in pieces:
            self._grow(len(piece))
            yield piece

    def look_at(self, name, leaf):
        if why := _suspicious(leaf, self.mark is not None):
            self.result.warnings.append(f"{BACKWARDS.sub(chr(0xFFFD), name)}: {why}")

    def folder(self, name):
        """The path for a folder, which is created. None if the name isn't safe."""
        if name not in self.folders:
            path = _safe_path(self.root, name)
            if path:
                os.makedirs(path, exist_ok=True)
            self.folders[name] = path
        return self.folders[name]

    def add_folder(self, name, mtime):
        name = self._inside(name)
        try:
            path = self.folder(name.replace("\\", "/").rstrip("/"))
        except OSError as e:
            return self.problem(name, e.strerror)
        if path is None:
            return self.problem(name, "unsafe name skipped")
        self.times.append((path, mtime))

    def add_file(self, name, size, mtime, pieces, later=False):
        """`size` can be None if it isn't known. `later` means that another thread can read
        `pieces`, whenever it gets to it."""
        name = self._inside(name)
        folder, _, leaf = name.replace("\\", "/").rpartition("/")
        try:
            folder = None if leaf in ("", ".") or _unsafe(leaf) else self.folder(folder)
        except OSError as e:
            return self.problem(name, e.strerror)
        if folder is None:
            return self.problem(name, "unsafe name skipped")
        path = os.path.join(folder, leaf)
        self.look_at(name, leaf)
        if size is None:
            pieces = self._counted(pieces)
        else:
            self._grow(size)
        if not later:
            if size is None or size > SMALL_FILE:
                if size and size > 64 * MB:      # for the types that don't say what everything takes
                    _check_space(self.root, size)
                return self._done(*_save(name, path, size, mtime, pieces, self.mark))
            pieces = list(pieces)
            _check_size(sum(map(len, pieces)), size)
        self.batch.append((name, path, size, mtime, pieces, self.mark))
        self.batch_size += size
        if len(self.batch) >= 32 or self.batch_size >= 4 * MB:
            self._flush()

    def add_copy(self, name, original, mtime):
        """A "hard link": the archive says it is the same as a file that came earlier."""
        if not self.wants(original, None, 0, False):
            return self.problem(name, f"skipped, as it is only a copy of {original}. Choose that one too")
        self._finish_files()
        try:
            with open(_safe_path(self.root, self._inside(original)) or "", "rb") as f:
                self.add_file(name, os.fstat(f.fileno()).st_size, mtime, iter(lambda: f.read(MB), b""))
        except OSError:
            self.problem(name, f"skipped, as it is a copy of {original}, which isn't there")

    def _flush(self):
        self.pending.append(self.pool.submit(lambda batch: [_save(*job) for job in batch], self.batch))
        self.batch, self.batch_size = [], 0
        while len(self.pending) > 2 * IO_THREADS:
            self._collect()

    def _collect(self):
        for saved in self.pending.popleft().result():
            self._done(*saved)

    def _done(self, name, size, error):
        if error:
            if error.errno == 28:
                raise ArchiveError(f"There is no space left on {_drive(self.root)}.") from error
            return self.problem(name, error.strerror or str(error))
        self.result.files += 1
        self.result.original += size

    def problem(self, name, why):
        self.result.problems.append(f"{name}: {why}")

    def _finish_files(self, report=lambda: None):
        self._flush()
        while self.pending:
            report()
            self._collect()

    def finish(self, report=lambda: None):
        self._finish_files(report)
        for path, mtime in reversed(self.times):
            try:
                os.utime(path, (mtime, mtime))
            except (OSError, OverflowError, ValueError):
                pass
        if self.mark and self.mark.failed:
            self.result.warnings.append("Some files: Windows' warning for files from the internet couldn't be added")

    def close(self):
        self.pool.shutdown(wait=True, cancel_futures=True)


class _Checker:
    """Stands in for _Writer when only testing: reads everything, writes nothing."""

    everything = True

    def __init__(self, result):
        self.result = result

    def lost(self, size):
        files = self.result.files
        raise Damaged("The archive is damaged." + (
            f" Extracting it can still rescue {files:,} undamaged {'file' if files == 1 else 'files'}." if files else ""))

    def expect(self, size):
        pass

    def wants(self, name, size, mtime, folder):
        return True

    def add_folder(self, name, mtime):
        pass

    def add_file(self, name, size, mtime, pieces, later=False):
        total = sum(len(p) for p in pieces)
        if size is not None:
            _check_size(total, size)
        self.result.files += 1
        self.result.original += total

    def add_copy(self, name, original, mtime):
        self.result.files += 1

    def problem(self, name, why):
        self.result.problems.append(f"{name}: {why}")

    def finish(self, report=None):
        pass

    close = finish


class _Lister:
    """Stands in for _Writer to only see what is in an archive. It wants nothing, so hardly anything is read."""

    everything = False

    def __init__(self, result, mark):
        self.result, self.mark, self.entries, self.missing = result, mark, [], True

    def wants(self, name, size, mtime, folder):
        name = _clean(_plain(name))
        if name:
            leaf = name.rpartition("/")[2]
            kind = 1 if folder else 2 if os.path.splitext(leaf)[1].lower() in RUNS else 0
            why = None if folder else _suspicious(leaf, self.mark is not None)
            self.entries.append((name, size, mtime, kind, why))
            if not folder:
                self.result.files += 1
                self.result.original += size or 0
        return False

    def lost(self, size):
        self.problem("Damaged part", f"{size_text(size)} couldn't be read, so some files may not be shown")

    def problem(self, name, why):
        self.result.problems.append(f"{name}: {why}")

    def expect(self, size):
        pass

    def finish(self, report=None):
        pass

    close = finish


def _check_size(got, expected):
    if got != expected:
        raise Damaged("The archive is damaged or incomplete.")


def _file_pieces(f, cancel, report):
    try:
        while data := f.read(MB):
            if cancel.is_set():
                raise Cancelled
            report(len(data))
            yield data
    except OSError as e:
        if e.errno:
            raise
        raise Damaged("The archive is damaged.") from e      # gzip and bz2 say it this way


def _is_header(block):
    try:
        return int(block[148:154], 8) == sum(block[:148]) + 256 + sum(block[156:])
    except ValueError:
        return False


def _quick_header(block):
    """Read an ordinary tar header. None if it is anything else, which tarfile can sort out."""
    kind = block[156:157]
    if kind not in (b"0", b"5") or block[257:263] != b"ustar\0":
        return None
    try:
        if int(block[148:154], 8) != sum(block[:148]) + 256 + sum(block[156:]):
            return None
        leaf, prefix = (field.split(b"\0", 1)[0] for field in (block[:100], block[345:500]))
        info = tarfile.TarInfo((prefix + b"/" + leaf if prefix else leaf).decode("ascii"))
        info.type, info.size, info.mtime = kind, int(block[124:135], 8), int(block[136:147], 8)
    except ValueError:
        return None
    return None if kind == b"5" and info.size else info


def _members(tar, reader):
    """Go through `tar` like tarfile does, but much faster for ordinary entries, and past damaged parts."""
    m = tar.next() if tar.firstmember else None
    end = tar.offset
    while m or reader.holes:
        if m:
            yield m
            reader.seek(end)
        elif reader.next_header():
            end = reader.pos
        else:
            return
        m = None if tar.pax_headers else _quick_header(reader.peek())
        if m:
            reader.seek(end + 512)
            end += 512 + (m.size + 511) // 512 * 512
        else:
            tar.offset = begin = end
            try:
                m = tar.next()
                if m and reader.damaged(begin, m.offset_data):
                    m = None                     # its name or size may be wrong
            except (tarfile.TarError, ValueError):
                if not reader.holes:
                    raise
            end = tar.offset


def _walk_tar(tar, writer, progress, total, done, cancel, reader=None):
    """`reader` is the _Unpacker that `tar` reads from, if there is one."""
    name = ""

    def report(_=0):
        progress(min(done(), total), total, name)

    def whole(m):
        start = reader.pos
        yield from reader.pieces(m.size)
        if reader.holes and reader.damaged(start, start + m.size):
            raise _Lost

    if reader:
        reader.report = report
    for m in _members(tar, reader) if reader else tar:
        name = m.name
        if cancel.is_set():
            raise Cancelled
        ordinary = m.isdir() or m.islnk() or m.isreg() and not m.issparse()
        if not (writer.wants(name, None if m.islnk() else m.size, m.mtime, m.isdir()) if ordinary
                else writer.everything):
            pass
        elif m.isdir():
            writer.add_folder(m.name, m.mtime)
        elif m.isreg() and not m.issparse():
            pieces = whole(m) if reader else _file_pieces(tar.extractfile(m), cancel, report)
            try:
                writer.add_file(m.name, m.size, m.mtime, pieces)
            except _Lost as e:
                writer.problem(m.name, e.strerror)
        elif m.islnk():
            writer.add_copy(m.name, m.linkname, m.mtime)
        else:
            writer.problem(m.name, "link or special file skipped")
        report()
        if reader and not writer.everything and not writer.missing:
            break                                # everything that was chosen is there
    if reader and writer.everything:
        reader.finish()
    writer.finish(report)
    if reader and reader.holes:
        writer.lost(sum(b - a for a, b in reader.holes))


def _walk_zip(z, writer, progress, cancel):
    items, finished = [], []
    for i in z.infolist():
        try:
            mtime = time.mktime(i.date_time + (0, 0, -1))
        except (ValueError, OverflowError):
            mtime = 0
        if writer.wants(i.filename, i.file_size, mtime, i.is_dir()):
            items.append((i, mtime))
    meter = _Meter(sum(i.file_size for i, _ in items), progress, cancel)
    meter.forecast = lambda: (                   # creating a file takes about as long as writing 64 KB
        (meter.done + len(finished) * 65536) / (meter.total + len(items) * 65536 or 1), None)

    def unzip(item):
        meter.name = item.filename
        try:
            with z.open(item) as f:
                yield from _file_pieces(f, cancel, meter.tick)
        except (zipfile.BadZipFile, zlib.error, lzma.LZMAError, zstd.ZstdError, EOFError, Damaged) as e:
            raise _Lost from e
        finished.append(item)

    writer.expect(meter.total)
    try:
        for i, mtime in items:
            meter.tick(0)                        # notices Cancel
            if i.is_dir():
                writer.add_folder(i.filename, mtime)
            else:
                try:
                    writer.add_file(i.filename, i.file_size, mtime, unzip(i), later=True)
                except _Lost as e:               # only when testing
                    raise Damaged("The archive is damaged. Extracting it may still rescue some files.") from e
            meter.report()
        writer.finish(meter.report)
    finally:
        meter.failed = True                      # stops threads that are still working


def _volumes(archive):
    """All parts of a split RAR archive, or just the archive itself."""
    folder, name = os.path.split(os.path.abspath(archive))
    split = re.fullmatch(r"(.+)\.part\d+\.rar", name, re.I)
    if split:                                    # name.part1.rar, name.part2.rar ...
        pattern = re.compile(re.escape(split[1]) + r"\.part(\d+)\.rar", re.I)
        parts = {int(m[1]): n for n in os.listdir(folder) if (m := pattern.fullmatch(n))}
        for number in range(1, max(parts)):
            if number not in parts:
                raise ArchiveError(f"Part {number} of this split archive is missing. "
                                   "All parts need to be in the same folder.")
        names = [parts[number] for number in sorted(parts)]
    else:                                        # name.rar, name.r00, name.r01 ...
        pattern = re.compile(re.escape(os.path.splitext(name)[0]) + r"\.[r-z]\d\d", re.I)
        names = [name] + sorted(filter(pattern.fullmatch, os.listdir(folder)), key=str.lower)
    return [_long(os.path.join(folder, n)) for n in names]


def _windows_library():
    """libarchive, which is part of Windows 10 and 11.

    Windows' tar.exe is made with it too, but that crashes on names in other alphabets.
    """
    lib = ctypes.CDLL(os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "archiveint.dll"))
    pointer, text, small, big = ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int, ctypes.c_int64
    for name, gives, *takes in (
            ("read_new", pointer),
            ("read_support_format_rar", small, pointer),
            ("read_support_format_rar5", small, pointer),
            ("read_support_format_7zip", small, pointer),
            ("read_support_format_iso9660", small, pointer),
            ("read_support_format_cab", small, pointer),
            ("read_support_format_zip", small, pointer),
            ("read_add_passphrase", small, pointer, ctypes.c_char_p),
            ("read_open_filenames_w", small, pointer, ctypes.POINTER(text), ctypes.c_size_t),
            ("read_next_header", small, pointer, ctypes.POINTER(pointer)),
            ("read_data", big, pointer, pointer, ctypes.c_size_t),
            ("read_free", small, pointer),
            ("filter_bytes", big, pointer, small),
            ("error_string", ctypes.c_char_p, pointer),
            ("entry_pathname_w", text, pointer),
            ("entry_hardlink_w", text, pointer),
            ("entry_filetype", ctypes.c_ushort, pointer),
            ("entry_size", big, pointer),
            ("entry_size_is_set", small, pointer),
            ("entry_mtime", big, pointer),
            ("entry_is_encrypted", small, pointer)):
        function = getattr(lib, "archive_" + name)
        function.restype, function.argtypes = gives, takes
    return lib


def _walk_windows(paths, writer, progress, cancel, password=None):
    """RAR, 7z, ISO and CAB. `paths` are the parts if it is a split archive. With a `password`, it is a ZIP."""
    lib, buffer, entry = _windows_library(), ctypes.create_string_buffer(MB), ctypes.c_void_p()
    a, total, name = lib.archive_read_new(), sum(map(os.path.getsize, paths)), ""

    def check(code):
        if cancel.is_set():
            raise Cancelled
        if code < 0:
            why = (lib.archive_error_string(a) or b"").decode("utf-8", "replace").lower()
            if password and "passphrase" in why:
                raise Locked(wrong=True)
            if "crypt" in why:
                raise ArchiveError(LOCKED)
            if "support" in why:
                raise Unsupported("The archive is damaged, or uses a feature TuckZip can't open.")
            raise ArchiveError("The archive is damaged or incomplete.")
        progress(min(lib.archive_filter_bytes(a, -1), total), total, name)
        return code

    def pieces():
        while size := check(lib.archive_read_data(a, buffer, MB)):
            yield ctypes.string_at(buffer, size)

    try:
        for kind in ("rar", "rar5", "7zip", "iso9660", "cab") if password is None else ("zip",):
            getattr(lib, "archive_read_support_format_" + kind)(a)
        if password is not None and (not password or lib.archive_read_add_passphrase(a, password.encode())):
            raise Locked(wrong=True)
        check(lib.archive_read_open_filenames_w(a, (ctypes.c_wchar_p * (len(paths) + 1))(*paths), MB))
        # 1 is the end. -10 (try again) and -20 (a warning, mostly about names) are no problem.
        while (code := lib.archive_read_next_header(a, ctypes.byref(entry))) != 1:
            if code == -10:
                continue
            check(0 if code == -20 else code)
            name, mtime = lib.archive_entry_pathname_w(entry) or "", lib.archive_entry_mtime(entry)
            kind = lib.archive_entry_filetype(entry)
            if password is None and lib.archive_entry_is_encrypted(entry) and not isinstance(writer, _Lister):
                raise ArchiveError(LOCKED)
            size = lib.archive_entry_size(entry) if lib.archive_entry_size_is_set(entry) else None
            original = lib.archive_entry_hardlink_w(entry)
            if not (writer.wants(name, size, mtime, kind == 0o040000) if original or kind in (0o040000, 0o100000)
                    else writer.everything):
                continue
            if kind == 0o040000:
                writer.add_folder(name, mtime)
            elif original:
                writer.add_copy(name, original, mtime)
            elif kind == 0o100000:
                # Asking for the contents of an empty file would fail in a "solid" RAR.
                data = pieces() if size != 0 else iter(())
                first = next(data, b"")
                if size is None and not first:   # a RAR option to store identical files only once
                    if os.path.exists(UNRAR):
                        raise Unsupported
                    writer.problem(name, "skipped, as it only refers to an identical file")
                else:
                    writer.add_file(name, size, mtime, itertools.chain((first,), data))
            else:
                writer.problem(name, "link or special file skipped")
        writer.finish()
    finally:
        lib.archive_read_free(a)


def _walk_unrar(archive, parts, writer, result, progress, cancel):
    """Leave a RAR to the unpacker of WinRAR. For those that the library in Windows can't read,
    mostly because they were made with a dictionary of more than 64 MB."""
    writing, total = isinstance(writer, _Writer), sum(map(os.path.getsize, parts))
    result.files = result.original = 0
    result.problems.clear()
    result.warnings.clear()
    if writing:                                  # start over in the folder we just made
        writer._finish_files()
        shutil.rmtree(writer.root)
        os.mkdir(writer.root)
    first = os.path.join(os.path.dirname(os.path.abspath(archive)), os.path.basename(parts[0]))
    process = subprocess.Popen(
        [UNRAR, *(("x", "-op" + result.path) if writing else ("t",)), "-cfg-", "-y", "-p-", "-o-", "-idcd",
         "--", first],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW)
    tail = b""
    try:
        while text := process.stdout.read1(65536):
            if cancel.is_set():
                raise Cancelled
            tail = (tail + text)[-100:]
            if percent := re.findall(rb"(\d+)%", tail):
                progress(int(percent[-1]) * total // 100, total, os.path.basename(archive))
        code = process.wait()
    finally:
        stopped = process.poll() is None
        process.kill()
        process.wait()
        process.stdout.close()
        found = [os.path.join(d, f) for d, _, names in os.walk(writer.root) for f in names] if writing else []
        if stopped and found:                    # the newest file is only half there
            os.remove(max(found, key=lambda path: os.stat(path).st_birthtime))
    if code not in (0, 1):
        raise ArchiveError(LOCKED if code == 11 else
                           "The files can't be saved. The disk may be full." if code in (5, 9) else
                           "There isn't enough free memory." if code == 8 else
                           "The archive is damaged or incomplete.")
    if code == 1:
        result.problems.append("WinRAR's unpacker gave a warning, so check that everything is there")
    result.files, result.original = len(found), sum(map(os.path.getsize, found))      # 0 if only testing
    for path in found:
        writer.look_at(os.path.relpath(path, writer.root), os.path.basename(path))
        if writer.mark:
            info = os.stat(path)
            writer.mark.put(path)
            with contextlib.suppress(OSError):
                os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns))


ALL_PARTS = " Check that all parts are in this folder, also the last one."


def _process(archive, writer, result, progress, cancel, password=None):
    """Hand everything in the archive to `writer`. What type it is depends on what's in it."""
    parts, name = _parts_of(_long(archive)), _whole_name(archive)
    modified = os.path.getmtime(parts[0] if parts else _long(archive))
    reader, recovery = None, _Recovery.find(_long(archive))
    mender = recovery                            # stays, even if _Unlocked is the one that uses it

    def table(f, end):
        with contextlib.suppress(Damaged):
            return _read_table(f, end) or _read_xz_table(f, end)

    try:
        with _open_archive(_long(archive)) as f:
            size = result.packed = f.seek(0, 2)
            f.seek(0)
            start = f.read(64 * 1024)
            if recovery:
                start = recovery.read(0, min(len(start), recovery.length)) or start
            writer.expect(size * 0.95)   # few archives are bigger than what is in them
            # Discs of a newer kind (UDF) say so in one of the first sectors. libarchive can't read
            # those, and would only show the older list of files that some have as well.
            if any(start[at:at + 4] == b"NSR0" for at in range(32769, len(start), 2048)):
                raise ArchiveError("TuckZip can't open this kind of disc image. "
                                   "Double-click it, and Windows opens it as a drive.")
            if any(start[at:at + len(magic)] == magic for at, magic in VIA_WINDOWS):
                volumes = parts or _volumes(archive)
                if len(volumes) > 1:
                    result.packed = sum(map(os.path.getsize, volumes))
                    if isinstance(writer, _Writer):
                        writer.mark = next(filter(None, map(_Mark.of, volumes)), None)
                try:
                    return _walk_windows(volumes, writer, progress, cancel)
                except Unsupported:
                    if not start.startswith(b"Rar!") or not os.path.exists(UNRAR):
                        raise
                if parts or not writer.everything:
                    raise ArchiveError("TuckZip can only extract all of this RAR file at once.")
                return _walk_unrar(archive, volumes, writer, result, progress, cancel)
            unpack = next((u for magic, u in SINGLE if start.startswith(magic)), None)
            # is_zipfile() looks at the end, so it also likes a tar that has a zip as its last file.
            if not unpack and start[257:262] != b"ustar" and zipfile.is_zipfile(f):
                f.seek(0)
                with zipfile.ZipFile(f) as z:
                    if isinstance(writer, _Lister) or not any(i.flag_bits & 1 for i in z.infolist()):
                        return _walk_zip(z, writer, progress, cancel)
                    if password is None:
                        raise Locked
                    writer.expect(sum(i.file_size for i in z.infolist()))
                return _walk_windows(parts or [_long(archive)], writer, progress, cancel, password)
            own, end = name.lower().endswith(OWN_TYPES), size
            head = _Unlocked.head(start)
            if not head and own and not unpack:  # only the beginning is damaged, and there is another one
                f.seek(max(0, end - LOCK_SIZE))
                head = _Unlocked.head(f.read(LOCK_SIZE))
            if head:
                if not recovery and end > _Unlocked.whole(head):
                    recovery = mender = _Recovery.find(_long(archive), everywhere=True)
                f, recovery = _Unlocked(f, head, password, recovery), None
                start, end = b"", f.size
                with contextlib.suppress(Damaged):
                    start = f.read(64 * 1024)
                unpack = next((u for magic, u in SINGLE if start.startswith(magic)), None)
            if own and not unpack and start[257:262] != b"ustar":
                unpack = zstd.open               # only the beginning is damaged
            rows = unpack and not recovery and table(f, end)
            if own and unpack and not rows and not recovery and not head:
                recovery = mender = _Recovery.find(_long(archive), everywhere=True)
            if unpack and recovery:
                with contextlib.suppress(Damaged):       # checks the table, and repairs it if needed
                    rows = table(_Mended(recovery), recovery.length)
                rows = rows or table(f, recovery.length)
            if own and unpack and not rows:
                rows = _find_frames(f, end) if start.startswith(b"\x28\xb5\x2f\xfd") else \
                    _read_xz_table(f, end, rescue=True)
            f.seek(0)
            if rows:
                writer.expect(sum(size for _, _, size in rows))
                reader = _Unpacker(f, rows, cancel, recovery, not writer.everything)
            try:
                tar = tarfile.open(fileobj=reader or f, mode="r:" if rows else "r:*")
            except tarfile.ReadError:
                if not unpack or reader and reader.holes:
                    raise
                name = os.path.splitext(os.path.basename(name))[0]
                if not writer.wants(name, None, modified, False):
                    return writer.finish()
                f.seek(0)
                with unpack(f) as data:
                    writer.add_file(name, None, modified, _file_pieces(
                        data, cancel, lambda _: progress(f.tell(), size, name)))
                return writer.finish()
            with tar:
                try:
                    _walk_tar(tar, writer, progress, reader.total if reader else end,
                              (reader or f).tell, cancel, reader)
                except (Damaged, tarfile.TarError, zstd.ZstdError, lzma.LZMAError, zlib.error, EOFError):
                    if reader or isinstance(writer, _Checker):
                        raise
                    writer.finish()              # keep what came before the damage
                    if not result.files:
                        raise
                    writer.problem("Damaged part", "the archive is damaged or cut off, so everything after "
                                                   "this point is missing")
    except (tarfile.TarError, zipfile.BadZipFile, gzip.BadGzipFile, zstd.ZstdError, lzma.LZMAError,
            zlib.error, EOFError, NotImplementedError) as e:
        raise ArchiveError("Can't read this file. It is damaged, or not a type TuckZip opens."
                           + (ALL_PARTS if parts else "")) from e
    except Damaged as e:
        if parts:
            raise Damaged(str(e) + ALL_PARTS) from e
        raise
    finally:
        writer.close()
        if reader:
            reader.close()
        if mender:
            result.repaired = bool(mender.fixed)
            mender.close()


def _new_folder(parent, archive):
    name = os.path.basename(_whole_name(archive))
    for ext in sorted(ARCHIVE_TYPES, key=len, reverse=True):
        if name.lower().endswith(ext):
            name = re.sub(r"\.part\d+$", "", name[:-len(ext)], flags=re.I)
            break
    else:
        name = os.path.splitext(name)[0]
    base = os.path.join(os.path.abspath(parent), name.rstrip(". ") or "extracted")
    os.makedirs(_long(parent), exist_ok=True)
    path, n = base, 2
    while True:
        try:
            os.mkdir(_long(path))
            return path
        except FileExistsError:
            path, n = f"{base} ({n})", n + 1


def extract(archive, parent, progress=_no_progress, cancel=None, huge=False, password=None, only=None, base=""):
    """Unpack into a brand-new folder inside `parent`, so nothing is overwritten.
    Raises Huge if it gets suspiciously big, unless `huge` says that this is fine.
    `only` are the names of files and folders to take out, from the folder `base`. listing() gives those names."""
    start = time.perf_counter()
    if not os.path.isfile(_long(archive)):
        raise ArchiveError(f"Not found: {archive}")
    result = Result(_new_folder(parent, archive))
    try:
        _process(archive, _Writer(_long(result.path), result, _Mark.of_archive(archive), huge,
                                  None if only is None else set(only), base), result, progress,
                 cancel or threading.Event(), password)
        if only and not result.files and not result.problems and not os.listdir(_long(result.path)):
            raise ArchiveError("Those files aren't in the archive any more. Open it again.")
        if result.problems and (parts := _parts_of(_long(archive))) and \
                os.path.getsize(parts[-1]) == os.path.getsize(parts[0]):
            result.problems.append("Maybe there are more parts than the ones in this folder")
    except Huge:
        shutil.rmtree(_long(result.path), ignore_errors=True)       # it is ours, and useless
        raise
    except BaseException:
        for folder, _, _ in os.walk(_long(result.path), topdown=False):
            try:
                os.rmdir(folder)             # only succeeds if nothing was unpacked there
            except OSError:
                pass
        raise
    result.seconds = time.perf_counter() - start
    return result


def listing(archive, progress=_no_progress, cancel=None, password=None):
    """What is in the archive. Returns the result, and for each file and folder its name, size (None if it isn't
    known), date, kind (0 file, 1 folder, 2 program) and why it is suspicious, if it is."""
    start = time.perf_counter()
    result = Result(archive)
    lister = _Lister(result, _Mark.of_archive(archive))
    _process(archive, lister, result, progress, cancel or threading.Event(), password)
    result.seconds = time.perf_counter() - start
    return result, lister.entries


def test(archive, progress=_no_progress, cancel=None, password=None):
    """Read the whole archive and verify its checksums without writing files."""
    start = time.perf_counter()
    result = Result(archive)
    _process(archive, _Checker(result), result, progress, cancel or threading.Event(), password)
    result.seconds = time.perf_counter() - start
    return result


# --------------------------------------------------------------- virus scan

def _defender():
    """The command line tool of Microsoft Defender, the newest one if there are several."""
    platform = os.path.join(os.environ.get("ProgramData", ""), "Microsoft", "Windows Defender", "Platform")
    try:
        versions = [name for name in os.listdir(platform) if name[:1].isdigit()]
    except OSError:
        versions = []
    versions.sort(key=lambda name: [int(n) for n in re.findall(r"\d+", name)], reverse=True)
    for folder in (*(os.path.join(platform, name) for name in versions),
                   os.path.join(os.environ.get("ProgramFiles", ""), "Windows Defender")):
        tool = os.path.join(folder, "MpCmdRun.exe")
        if os.path.exists(tool):
            return tool
    return None


def scan(archive, progress=_no_progress, cancel=None, huge=False, password=None):
    """Let Microsoft Defender look at everything in the archive. It is unpacked into a temporary folder for that,
    because Defender can't look into every type. Only says that nothing was found if Defender does."""
    start, cancel = time.perf_counter(), cancel or threading.Event()
    failed = ("The virus scan didn't work. Microsoft Defender may be turned off, or another antivirus is used. "
              "That one normally checks files by itself when you extract or open them.")
    tool = _defender()
    if not tool:
        raise ArchiveError(failed)
    folder = os.path.join(os.environ.get("TEMP") or os.path.expanduser("~"), "TuckZip-scan-" + os.urandom(8).hex())
    os.mkdir(folder)
    try:
        result = extract(archive, folder, lambda done, total, name, part=None, left=None: progress(
            done, total, name, (done / total if part is None else part) / 2, None), cancel, huge, password)
        process = subprocess.Popen(
            [tool, "-Scan", "-ScanType", "3", "-File", result.path, "-DisableRemediation"],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            creationflags=subprocess.CREATE_NO_WINDOW)
        said = []
        reader = threading.Thread(target=lambda: said.append(process.stdout.read()), daemon=True)
        reader.start()
        began, expected = time.monotonic(), 10 + result.original / (100 * MB)
        try:
            while process.poll() is None:
                if cancel.is_set():
                    raise Cancelled
                passed = time.monotonic() - began                   # it doesn't tell how far it is
                progress(result.original, result.original or 1, "with Microsoft Defender",
                         1 - 0.5 * math.exp(-passed / expected), None)
                time.sleep(0.1)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
            reader.join(5)
            process.stdout.close()
        text = b"".join(said).replace(b"\0", b"").decode("utf-8", "replace")
        threat = None
        for line in text.splitlines():
            key, _, value = (part.strip() for part in line.partition(":"))
            if key == "Threat":
                threat = value
                result.threats.append(threat)
            elif key in ("file", "containerfile") and threat:
                found = f"{value.replace(result.path, '').lstrip(chr(92))}: {threat}"
                if result.threats[-1] == threat:
                    result.threats[-1] = found
                elif found not in result.threats:
                    result.threats.append(found)
        if not result.threats and (count := re.search(r"found ([1-9]\d*) (threat|detection)", text)):
            result.threats.append(f"Microsoft Defender found {count[1]} {count[2]}{'' if count[1] == '1' else 's'}")
        if not result.threats and (process.returncode or "found no threats" not in text):
            raise ArchiveError(failed)
        # An antivirus that is watching may have taken files away before the scan got to them.
        gone = result.files - sum(len(names) for _, _, names in os.walk(_long(result.path)))
        if gone > 0:
            result.threats.append(f"{gone:,} {'file was' if gone == 1 else 'files were'} removed by your antivirus "
                                  "before the scan")
    finally:
        shutil.rmtree(_long(folder), ignore_errors=True)
    result.path, result.seconds = archive, time.perf_counter() - start
    return result


# --------------------------------------------------------------- command line

def size_text(n):
    for unit in ("bytes", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "bytes" else f"{n:.1f} {unit}"
        n /= 1024


class _Countdown:
    """Turns progress into the seconds left, without jumping up and down."""

    def __init__(self):
        self.start = self.last = time.monotonic()
        self.seen, self.shown = deque([(self.start, 0.0)]), None

    def update(self, part, left):
        """`left` is None if the job can't tell, and then it goes by the speed so far."""
        now = time.monotonic()
        if now - self.seen[-1][0] >= 0.5:
            self.seen.append((now, part))
            if len(self.seen) > 20:
                self.seen.popleft()
        if left is None and part > 0.005 and now - self.start > 1:
            since, before = self.seen[0]
            speed = (part / (now - self.start) + max(part - before, 0) / (now - since)) / 2
            left = (1 - part) / speed
        if left is not None:
            passed = now - self.last
            shown = left if self.shown is None else max(self.shown - passed, 0)
            self.shown = shown + (left - shown) * min(passed / 2, 1)
        self.last = now
        return self.shown if now - self.start > 1 else None


def serve():
    """Run one job for the TuckZip window.

    Reads one line of JSON from stdin, then writes JSON lines to stdout. Anything
    more on stdin, or stdin closing because the window is gone, cancels the job.
    """
    request = b""
    while not request.endswith(b"\n"):
        part = os.read(0, 65536)
        if not part:
            return
        request += part
    job, cancel, last, countdown = json.loads(request), threading.Event(), 0.0, _Countdown()

    def watch():
        try:
            os.read(0, 1)
        except OSError:
            pass
        cancel.set()

    def send(**message):
        sys.stdout.write(json.dumps(message) + "\n")
        sys.stdout.flush()

    def progress(done, total, name, part=None, left=None):
        nonlocal last
        now = time.monotonic()
        if now - last >= 0.05 and total:
            last = now
            part = done / total if part is None else part
            send(type="progress", done=done, total=total, name=_clean(name), part=part,
                 left=None if job["action"] == "scan" else countdown.update(part, left))

    threading.Thread(target=watch, daemon=True).start()
    try:
        if job["action"] == "create":
            r = create(job["paths"], job["archive"], job["mode"], progress, cancel, job.get("rates"),
                       recovery=job.get("recovery", False), password=job.get("password"), split=job.get("split"))
        elif job["action"] == "create_each":
            r = create_each(job["paths"], job["folder"], job["ending"], job["mode"], progress, cancel,
                            job.get("rates"), job.get("sizes"), job.get("recovery", False), job.get("password"), job.get("split"))
        elif job["action"] == "estimate":
            r = estimate(job["paths"], lambda mode, seconds, packed, saved, rates: send(
                type="estimate", mode=mode, seconds=seconds, packed=packed, saved=saved, rates=rates), cancel)
        elif job["action"] == "extract":
            r = extract(job["archive"], job["folder"], progress, cancel, job.get("huge", False), job.get("password"),
                        job.get("only"), job.get("base") or "")
        elif job["action"] == "list":
            r, entries = listing(job["archive"], progress, cancel, job.get("password"))
            for at in range(0, len(entries), 2000):
                names, sizes, times, kinds, whys = zip(*entries[at:at + 2000])
                send(type="entries", names=names, sizes=[-1 if size is None else size for size in sizes],
                     times=times, kinds=kinds, whys=whys)
        elif job["action"] == "scan":
            r = scan(job["archive"], progress, cancel, job.get("huge", False), job.get("password"))
        else:
            r = test(job["archive"], progress, cancel, job.get("password"))
        send(type="done", path=_clean(r.path), files=r.files, original=r.original, packed=r.packed,
             seconds=r.seconds, archives=r.archives, repaired=r.repaired,
             problems=[_clean(p) for p in r.problems], warnings=[_clean(w) for w in r.warnings],
             threats=[_clean(t) for t in r.threats], parts=r.parts)
    except Cancelled:
        send(type="cancelled")
    except Locked as e:
        send(type="locked", wrong=e.wrong)
    except Huge as e:
        send(type="huge", message=str(e))
    except MemoryError:
        send(type="error", message="There isn't enough free memory. Close some programs or use Instant.")
    except Exception as e:
        full = isinstance(e, OSError) and e.errno == 28
        send(type="error", message="There is no space left on the disk." if full else _clean(e) or type(e).__name__)


def main():
    if sys.argv[1:] == ["serve"]:
        return serve()
    ap = argparse.ArgumentParser(prog="tuckzip", description="Fast multi-threaded archiver")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("c", help="compress")
    c.add_argument("archive")
    c.add_argument("paths", nargs="+")
    c.add_argument("--mode", choices=MODES, default="balanced")
    c.add_argument("--overwrite", action="store_true")
    c.add_argument("--split", type=float, metavar="MB", help="make parts of at most this size")
    c.add_argument("--recovery", action="store_true", help="add 5%% that can repair small damage later")
    x = sub.add_parser("x", help="extract into a new folder")
    x.add_argument("archive")
    x.add_argument("-d", "--dest", default=".")
    x.add_argument("--only", nargs="+", metavar="NAME", help="take out only these files or folders")
    x.add_argument("--huge", action="store_true", help="allow a small archive to become extremely big")
    s = sub.add_parser("s", help="scan an archive for viruses with Microsoft Defender")
    s.add_argument("archive")
    t = sub.add_parser("t", help="test an archive")
    t.add_argument("archive")
    look = sub.add_parser("l", help="list what is in an archive")
    look.add_argument("archive")
    for command in (c, x, s, t, look):
        command.add_argument("--password", action="store_true", help="ask for a password")
    a = ap.parse_args()
    password = None
    if a.password:
        import getpass
        password = getpass.getpass()
        if a.cmd == "c" and getpass.getpass("Again: ") != password:
            sys.exit("Error: those are not the same.")
        if not password:
            sys.exit("Error: the password is empty.")
    sys.stdout.reconfigure(errors="replace")     # names the console can't show
    try:
        if a.cmd == "c":
            if a.split is not None and a.split < 1:
                raise ArchiveError("Parts need to be at least 1 MB.")
            if (os.path.exists(a.archive) or os.path.exists(a.archive + ".001")) and not a.overwrite:
                raise ArchiveError(f"{a.archive} already exists (use --overwrite).")
            r = create(a.paths, a.archive, a.mode, recovery=a.recovery, password=password,
                       split=a.split and int(a.split * MB))
        elif a.cmd == "x":
            r = extract(a.archive, a.dest, huge=a.huge, password=password,
                        only=a.only and [_plain(name) for name in a.only])
        elif a.cmd == "s":
            r = scan(a.archive, password=password)
        elif a.cmd == "l":
            r, entries = listing(a.archive, password=password)
            for name, size, _, kind, _ in entries:
                print(f"{'' if kind == 1 or size is None else size_text(size):>12}  {name}{'/' if kind == 1 else ''}")
        else:
            r = test(a.archive, password=password)
    except (ArchiveError, OSError) as e:
        sys.exit(f"Error: {e}")
    print(f"{r.files} files, {size_text(r.original)} original, {size_text(r.packed)} packed, "
          f"{r.seconds:.2f}s -> {r.path}" + (f" (first of {r.parts} parts)" if r.parts > 1 else ""))
    if r.repaired:
        print("  The archive is damaged, but could be repaired. Make a new one.")
    for kind in ("problems", "warnings", "threats"):
        for text in getattr(r, kind):
            print(f"  {kind[:-1]}:", text)
    if a.cmd == "s" and not r.threats:
        print("  No threats found.")
    sys.exit(1 if r.problems or r.threats else 0)


if __name__ == "__main__":
    main()
