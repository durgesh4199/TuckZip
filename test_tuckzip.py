"""Run with: python -m unittest -v test_tuckzip"""
import io
import json
import os
import random
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unittest
import unittest.mock
import zipfile

import tuckzip as fz


def tree(root):
    found = {}
    root = fz._long(root)
    for folder, dirs, files in os.walk(root):
        for d in dirs:
            found[os.path.relpath(os.path.join(folder, d), root)] = None
        for name in files:
            path = os.path.join(folder, name)
            with open(path, "rb") as f:
                found[os.path.relpath(path, root)] = f.read()
    return found


class TuckZipTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = self._tmp.name
        self.src = os.path.join(self.dir, "src")
        os.mkdir(self.src)
        self.zst = os.path.join(self.dir, "a" + fz.OWN_TYPE)

    def put(self, name, data):
        path = fz._long(os.path.join(self.src, *name.split("/")))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)
        return path

    def sample(self):
        rng = random.Random(1)
        self.put("empty.txt", b"")
        self.put("हिन्दी/फ़ाइल 😀.txt", "नमस्ते".encode())
        self.put("deep/" + "/".join(["folder_with_long_name"] * 14) + "/x.txt", b"long path")
        for size in (511, 512, 513, fz.SMALL_FILE, fz.SMALL_FILE + 1):
            self.put(f"edge/{size}.bin", rng.randbytes(size))
        self.put("big.mp4", rng.randbytes(20 * fz.MB))
        self.put("text.log", b"the same line again\n" * 1_000_000)
        os.mkdir(os.path.join(self.src, "empty folder"))

    def test_round_trip_every_mode(self):
        self.sample()
        for mode in fz.MODES:
            with self.subTest(mode):
                archive = os.path.join(self.dir, mode + fz.OWN_TYPE)
                made = fz.create([self.src], archive, mode)
                with open(archive, "rb") as f:       # the parallel path must be the one used
                    self.assertTrue(fz._read_table(f, os.path.getsize(archive)) or fz._read_xz_table(f, os.path.getsize(archive)))
                out = fz.extract(archive, os.path.join(self.dir, "out"))
                self.assertEqual(made.problems + out.problems, [])
                self.assertEqual(tree(os.path.join(out.path, "src")), tree(self.src))

    def test_standard_names(self):
        self.put("a.txt", b"hello")
        for mode, name, other in (("balanced", "s.tar.zst", "s.tar.xz"), ("maximum", "s.tar.xz", "s.tar.zst")):
            path = os.path.join(self.dir, name)
            fz.create([self.src], path, mode)
            self.assertEqual(tree(os.path.join(fz.extract(path, self.dir).path, "src")), {"a.txt": b"hello"})
            with self.assertRaises(fz.ArchiveError):
                fz.create([self.src], os.path.join(self.dir, "x" + other), mode)

    def test_dates_are_kept(self):
        path = self.put("a.txt", b"a")
        os.utime(path, (1_600_000_000, 1_600_000_000))
        fz.create([path], self.zst)
        out = fz.extract(self.zst, self.dir)
        self.assertEqual(os.path.getmtime(os.path.join(out.path, "a.txt")), 1_600_000_000)

    def test_never_overwrites(self):
        self.put("a.txt", b"a")
        fz.create([self.src], self.zst)
        first, second = (fz.extract(self.zst, self.dir).path for _ in range(2))
        self.assertNotEqual(first, second)

    def test_damage_is_detected(self):
        self.put("a.bin", random.Random(2).randbytes(3 * fz.MB))
        for mode in ("turbo", "maximum"):
            archive = os.path.join(self.dir, "a" + fz.OWN_TYPE)
            fz.create([self.src], archive, mode)
            with open(archive, "rb") as f:
                good = f.read()
            flipped = bytearray(good)
            flipped[len(good) // 2] ^= 1
            for bad in (bytes(flipped), good[:len(good) // 2], b"not an archive"):
                with open(archive, "wb") as f:
                    f.write(bad)
                with self.subTest(mode), self.assertRaises(fz.ArchiveError):
                    fz.test(archive)

    def test_hostile_names_stay_inside(self):
        names = ["../up.txt", "a/../../up.txt", "..\\up.txt", "C:\\evil.txt", "a.txt:stream", "CON"]
        tar_path = os.path.join(self.dir, "bad.tar")
        with tarfile.open(tar_path, "w") as t:
            for n in names + ["/abs.txt"]:
                info = tarfile.TarInfo(n)
                info.size = 1
                t.addfile(info, io.BytesIO(b"x"))
            link = tarfile.TarInfo("link")
            link.type, link.linkname = tarfile.SYMTYPE, "C:\\Windows"
            t.addfile(link)
        out = fz.extract(tar_path, os.path.join(self.dir, "out"))
        self.assertEqual(len(out.problems), len(names) + 1)
        self.assertEqual(tree(os.path.join(self.dir, "out")), {"bad": None, "bad\\abs.txt": b"x"})

    def test_opens_ordinary_tar_xz(self):
        path = os.path.join(self.dir, "plain.tar.xz")
        self.put("a.txt", b"hello")
        with tarfile.open(path, "w:xz") as t:
            t.add(self.src, "s")
        out = fz.extract(path, self.dir)
        self.assertEqual(tree(out.path), {"s": None, "s\\a.txt": b"hello"})

    def test_opens_zip(self):
        path = os.path.join(self.dir, "z.zip")
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("d/a.txt", b"hello")
            z.writestr("../up.txt", b"bad")
        out = fz.extract(path, self.dir)
        self.assertEqual(tree(out.path), {"d": None, "d\\a.txt": b"hello"})
        self.assertEqual(len(out.problems), 1)

    def test_needs_enough_space(self):
        self.put("a.txt", b"0123456789" * 500_000)
        fz.create([self.src], self.zst)
        zipped, out = os.path.join(self.dir, "z.zip"), os.path.join(self.dir, "out")
        with zipfile.ZipFile(zipped, "w", zipfile.ZIP_DEFLATED) as z:
            z.write(os.path.join(self.src, "a.txt"), "a.txt")
        for free, fits in ((4_999_999, False), (6_000_000, True)):
            with unittest.mock.patch("shutil.disk_usage", return_value=shutil._ntuple_diskusage(0, 0, free)):
                for archive in (self.zst, zipped):
                    with self.subTest(archive, free=free):
                        if fits:
                            self.assertEqual(fz.extract(archive, out).problems, [])
                        else:
                            with self.assertRaisesRegex(fz.ArchiveError, "enough space on .:"):
                                fz.extract(archive, out)
                            self.assertEqual(os.listdir(out), [])

    def test_estimate_and_time_left(self):
        self.sample()
        lines = self.serve({"action": "estimate", "paths": [self.src]})
        self.assertEqual([x["mode"] for x in lines[:-1]], list(fz.MODES))
        for x in lines[:-1]:
            self.assertGreater(x["seconds"], 0)
            made = fz.create([self.src], self.zst, x["mode"], rates=x["rates"])
            self.assertAlmostEqual(x["packed"] / made.original, made.packed / made.original, delta=0.1)
            job = {"action": "create", "paths": [self.src], "archive": self.zst, "mode": x["mode"], "rates": x["rates"]}
            steps = [y for y in self.serve(job) if y["type"] == "progress"]
            parts = [y["part"] for y in steps]
            self.assertEqual(parts, sorted(parts))
            self.assertTrue(all(0 <= y["part"] <= 1 and (y["left"] or 0) >= 0 for y in steps))

    def test_countdown_is_calm(self):
        with unittest.mock.patch("time.monotonic") as now:
            now.return_value = 0
            countdown, shown = fz._Countdown(), []
            for tick in range(1, 1000):          # 100 seconds, at a speed that keeps changing
                now.return_value = tick / 10
                shown.append(countdown.update(tick / 1000 + 0.004 * (tick % 7 < 3), None))
        self.assertEqual(shown[0], None)
        self.assertAlmostEqual(shown[499], 50, delta=5)
        self.assertLess(max(abs(a - b) for a, b in zip(shown[100:], shown[101:])), 1)

    def test_each_gets_its_own_archive(self):
        self.put("one/a.txt", b"1" * 5000)
        self.put("v1.2/b.txt", b"2" * 5000)          # a folder, so ".2" is no file type
        self.put("other/one/c.txt", b"3")
        self.put("photo.txt", b"4")
        self.put("one.fzip", b"already here")
        paths = [os.path.join(self.src, *n.split("/")) for n in ("one", "v1.2", "other/one", "photo.txt", "missing")]
        lines = self.serve({"action": "create_each", "paths": paths, "folder": self.src, "ending": ".fzip",
                            "mode": "balanced", "sizes": [5000, 5000, 1, 1, 0]})
        done = lines[-1]
        self.assertEqual((done["type"], done["archives"], done["files"], len(done["problems"])), ("done", 4, 4, 1))
        self.assertIn("missing", done["problems"][0])
        parts = [x["part"] for x in lines if x["type"] == "progress"]
        self.assertEqual(parts, sorted(parts))
        with open(os.path.join(self.src, "one.fzip"), "rb") as f:
            self.assertEqual(f.read(), b"already here")
        for name, inside in (("one (2)", "one\\a.txt"), ("v1.2", "v1.2\\b.txt"), ("one (3)", "one\\c.txt"), ("photo", "photo.txt")):
            out = fz.extract(os.path.join(self.src, name + ".fzip"), os.path.join(self.dir, "out"))
            self.assertIn(inside, tree(out.path))
        # Saved inside a folder that is packed later: that one leaves the earlier archives out.
        out = fz.create_each([paths[0], self.src], self.src, ".tar.zst", "instant")
        with self.assertRaises(fz.ArchiveError):
            fz.create_each([paths[-1]], self.src)
        self.assertEqual(out.archives, 2)
        packed = tree(fz.extract(os.path.join(self.src, "src.tar.zst"), os.path.join(self.dir, "out")).path)
        self.assertFalse([n for n in packed if n.endswith(".tar.zst")])

    def damage(self, archive, start, size):
        with open(archive, "r+b") as f:
            f.seek(start)
            old = f.read(size)
            f.seek(start)
            f.write(bytes(b ^ 0x55 for b in old))

    def test_recovery_data_repairs(self):
        self.sample()
        for mode in fz.MODES:
            plain = fz.create([self.src], self.zst, mode).packed
            for start, size in ((0, 100), (plain // 2, plain // 25), (plain - 30, 30), (-300, 300)):
                with self.subTest(mode, start=start):
                    made = fz.create([self.src], self.zst, mode, recovery=True)
                    self.assertLess(made.packed, plain * 1.06 + 5000)
                    self.assertFalse(fz.test(self.zst).repaired)
                    self.damage(self.zst, start % made.packed, size)
                    out = fz.extract(self.zst, os.path.join(self.dir, "out"))
                    self.assertEqual((out.problems, out.repaired), ([], start >= 0))
                    self.assertEqual(tree(os.path.join(out.path, "src")), tree(self.src))

    def test_rescues_undamaged_files(self):
        self.sample()
        whole = tree(self.src)
        for mode in fz.MODES:
            packed = fz.create([self.src], self.zst, mode).packed
            for start in (0, packed // 3, packed * 2 // 3):
                with self.subTest(mode, start=start):
                    fz.create([self.src], self.zst, mode)
                    self.damage(self.zst, start, 1000)
                    out = fz.extract(self.zst, os.path.join(self.dir, "out"))
                    self.assertTrue(out.files and out.problems)
                    found = tree(os.path.join(out.path, "src"))
                    self.assertEqual(found, {name: whole[name] for name in found})
                    with self.assertRaises(fz.Damaged):
                        fz.test(self.zst)

    def test_rescues_from_a_cut_off_archive(self):
        rng = random.Random(3)
        for i in range(9):
            self.put(f"{i}.mp4", rng.randbytes(7 * fz.MB))
        whole = tree(self.src)
        for mode in fz.MODES:
            for password in (None, "p"):
                fz.create([self.src], self.zst, mode, password=password)
                size = os.path.getsize(self.zst)
                for left, least in ((size // 2, 2), (size - 10, 6), (size - 100, 6)):
                    os.truncate(self.zst, left)
                    with self.subTest(mode, password=password, left=left):
                        out = fz.extract(self.zst, os.path.join(self.dir, "out"), password=password)
                        found = tree(os.path.join(out.path, "src"))
                        self.assertGreaterEqual(len(found), least)
                        self.assertEqual(found, {name: whole[name] for name in found})
                        if len(found) < len(whole):
                            self.assertTrue(out.problems)
                        shutil.rmtree(out.path)
                    if left == size // 2:
                        fz.create([self.src], self.zst, mode, password=password)
                        size = os.path.getsize(self.zst)

    def test_makes_zip(self):
        self.sample()
        path = os.path.join(self.dir, "z.zip")
        for mode in fz.MODES:
            with self.subTest(mode):
                made = fz.create([self.src], path, mode)
                with zipfile.ZipFile(path) as z:         # someone else's opinion
                    self.assertIsNone(z.testzip())
                    self.assertIn("src/empty folder/", z.namelist())
                out = fz.extract(path, os.path.join(self.dir, "out"))
                self.assertEqual(made.problems + out.problems, [])
                self.assertEqual(tree(os.path.join(out.path, "src")), tree(self.src))

    def test_passes_on_the_internet_mark(self):
        self.sample()
        fz.create([self.src], self.zst)
        with open(self.zst + ":Zone.Identifier", "w") as f:
            f.write("[ZoneTransfer]\nZoneId=3\nHostUrl=https://example.com/secret\n")
        out = fz.extract(self.zst, self.dir)
        self.assertEqual(out.problems + out.warnings, [])
        for name, data in tree(os.path.join(out.path, "src")).items():
            if data is not None:
                path = fz._long(os.path.join(out.path, "src", name))
                with open(path + ":Zone.Identifier") as f:
                    self.assertEqual(f.read(), "[ZoneTransfer]\nZoneId=3\n")
                self.assertAlmostEqual(os.path.getmtime(path), os.path.getmtime(fz._long(os.path.join(self.src, name))), delta=1)

    def test_suspicious_names(self):
        for name in ("photo.jpg.exe", "bill.pdf      .scr", "a.PDF.lnk", "x\u202egpj.exe", "invoice.pdf.js"):
            self.assertTrue(fz._suspicious(name, False), name)
        for name in ("setup.exe", "app.v1.2.exe", "index.html.js", "report.pdf", "עברית.txt", "a.lnk"):
            self.assertFalse(fz._suspicious(name, False), name)
        self.assertTrue(fz._suspicious("a.lnk", True))

    def test_asks_before_a_huge_archive(self):
        self.put("zeros.bin", bytes(8 * fz.MB))
        for name in ("a.fzip", "a.zip", "a.tar.gz", "zeros.bin.gz"):
            path = os.path.join(self.dir, name)
            if name == "zeros.bin.gz":
                with fz.gzip.open(path, "wb") as f:
                    f.write(b"ab" * 4 * fz.MB)
            elif name.endswith("gz"):
                with tarfile.open(path, "w:gz") as t:
                    t.add(self.src, "src")
            else:
                fz.create([self.src], path)
            before = os.listdir(self.dir)
            with self.subTest(name), unittest.mock.patch.object(fz, "HUGE", 4 * fz.MB):
                with self.assertRaises(fz.Huge):
                    fz.extract(path, self.dir)
                self.assertEqual(os.listdir(self.dir), before)
                self.assertEqual(fz.extract(path, self.dir, huge=True).original, 8 * fz.MB)

    def test_password_round_trip(self):
        self.sample()
        secret = "correct horse पासवर्ड"
        for mode in fz.MODES:
            for recovery in (False, True):
                with self.subTest(mode, recovery=recovery):
                    fz.create([self.src], self.zst, mode, recovery=recovery, password=secret)
                    with open(self.zst, "rb") as f:
                        self.assertNotIn(b"text.log", f.read())
                    for wrong, given in ((None, False), ("", True), ("Correct horse", True)):
                        with self.assertRaises(fz.Locked) as e:
                            fz.extract(self.zst, self.dir, password=wrong)
                        self.assertEqual(e.exception.wrong, given)
                    self.assertGreater(fz.test(self.zst, password=secret).files, 0)
                    out = fz.extract(self.zst, os.path.join(self.dir, "out"), password=secret)
                    self.assertEqual(out.problems, [])
                    self.assertEqual(tree(os.path.join(out.path, "src")), tree(self.src))

    def test_password_archive_notices_changes(self):
        self.sample()
        fz.create([self.src], self.zst, password="p")
        with open(self.zst, "rb") as f:
            good = f.read()
        for at in (3, 20, 60, len(good) // 2, len(good) - 100):
            self.damage(self.zst, at, 1)
            with self.subTest(at=at):
                if at < fz.LOCK_SIZE:            # the second head takes over
                    self.assertEqual(fz.test(self.zst, password="p").problems, [])
                else:
                    with self.assertRaises(fz.Damaged):
                        fz.test(self.zst, password="p")
            with open(self.zst, "wb") as f:
                f.write(good)
        fz.create([self.src], self.zst, recovery=True, password="p")
        self.damage(self.zst, os.path.getsize(self.zst) // 2, 5000)
        self.assertTrue(fz.test(self.zst, password="p").repaired)

    def test_password_zip(self):
        self.sample()
        path = os.path.join(self.dir, "z.zip")
        for mode in fz.MODES:
            with self.subTest(mode):
                fz.create([self.src], path, mode, password="Correct-horse 1")
                with self.assertRaises(fz.Locked):
                    fz.extract(path, self.dir)
                with self.assertRaises(fz.Locked):
                    fz.extract(path, self.dir, password="wrong")
                # Reading is done by libarchive, so this also shows that others can open it.
                out = fz.extract(path, os.path.join(self.dir, "out"), password="Correct-horse 1")
                self.assertEqual(out.problems, [])
                self.assertEqual(tree(os.path.join(out.path, "src")), tree(self.src))

    def test_join_crc(self):
        data = random.Random(4).randbytes(100_000)
        for cut in (0, 1, 777, 99_999, 100_000):
            a, b = data[:cut], data[cut:]
            self.assertEqual(fz._join_crc(fz.zlib.crc32(a), fz.zlib.crc32(b), len(b)), fz.zlib.crc32(data))

    def test_cancel_keeps_existing_archive(self):
        self.put("a.bin", bytes(5 * fz.MB))
        with open(self.zst, "wb") as f:
            f.write(b"old")
        stop = threading.Event()
        stop.set()
        with self.assertRaises(fz.Cancelled):
            fz.create([self.src], self.zst, cancel=stop)
        with open(self.zst, "rb") as f:
            self.assertEqual(f.read(), b"old")
        self.assertFalse(os.path.exists(self.zst + ".partial"))

    def serve(self, job, after=None):
        p = subprocess.Popen([sys.executable, "-I", fz.__file__, "serve"],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        p.stdin.write(json.dumps(job).encode() + b"\n")
        p.stdin.flush()
        if after is not None:
            time.sleep(after)
            p.stdin.close()             # what happens when the window disappears
        lines = [json.loads(x) for x in p.stdout]
        p.wait(20)
        p.stdout.close()
        p.stdin.close()
        return lines

    def test_window_protocol(self):
        self.put("फ़ाइल.bin", random.Random(3).randbytes(30 * fz.MB))
        job = {"action": "create", "paths": [self.src], "archive": self.zst, "mode": "balanced"}
        lines = self.serve(job)
        self.assertEqual(lines[-1]["type"], "done")
        steps = [x["done"] for x in lines if x["type"] == "progress"]
        self.assertEqual(steps, sorted(steps))
        out = self.serve({"action": "extract", "archive": self.zst, "folder": self.dir})[-1]
        self.assertEqual(tree(os.path.join(out["path"], "src")), tree(self.src))
        self.assertEqual(self.serve({"action": "test", "archive": self.src})[-1]["type"], "error")

    def test_window_gone_stops_job_quickly(self):
        words = [b"%d,%d\n" % (i, i * i % 9973) for i in range(3_000_000)]
        self.put("slow.csv", b"".join(words))
        archive = os.path.join(self.dir, "a.fzip")
        start = time.monotonic()
        lines = self.serve({"action": "create", "paths": [self.src], "archive": archive,
                            "mode": "maximum"}, after=1.5)
        self.assertEqual(lines[-1]["type"], "cancelled")
        self.assertLess(time.monotonic() - start, 5)
        self.assertEqual([n for n in os.listdir(self.dir) if n.startswith("a.fzip")], [])

    def parts(self, archive):
        return sorted(os.path.join(self.dir, n) for n in os.listdir(self.dir)
                      if n.startswith(os.path.basename(archive)))

    def test_split_and_join(self):
        self.sample()
        limit = 3 * fz.MB + 1
        for name, options in (("a.fzip", {}), ("m.fzip", {"mode": "maximum"}), ("i.fzip", {"mode": "instant"}),
                              ("r.fzip", {"recovery": True}), ("p.fzip", {"password": "x", "recovery": True}),
                              ("z.zip", {}), ("l.zip", {"password": "x"})):
            with self.subTest(name):
                archive, password = os.path.join(self.dir, name), options.get("password")
                made = fz.create([self.src], archive, split=limit, **options)
                parts = self.parts(archive)
                self.assertEqual((made.path, made.parts), (parts[0], len(parts)))
                self.assertEqual(parts, [f"{archive}.{n:03}" for n in range(1, len(parts) + 1)])
                sizes = list(map(os.path.getsize, parts))
                self.assertEqual(set(sizes[:-1]), {limit})
                self.assertEqual(sum(sizes), made.packed)
                for part in parts[0], parts[-1]:
                    out = fz.extract(part, os.path.join(self.dir, "out"), password=password)
                    self.assertEqual(out.problems + made.problems, [])
                    self.assertTrue(os.path.basename(out.path).startswith(name.split(".")[0]))
                    self.assertEqual(tree(os.path.join(out.path, "src")), tree(self.src))
                joined = os.path.join(self.dir, "joined-" + name)       # other programs only put them together
                with open(joined, "wb") as f:
                    for part in parts:
                        with open(part, "rb") as p:
                            f.write(p.read())
                self.assertEqual(fz.test(joined, password=password).problems, [])
                shutil.rmtree(os.path.join(self.dir, "out"))

    def test_split_repairs_and_misses_parts(self):
        self.put("a.bin", random.Random(1).randbytes(10 * fz.MB))
        fz.create([self.src], self.zst, split=fz.MB, recovery=True)
        parts = self.parts(self.zst)
        with open(parts[2], "r+b") as f:
            f.write(bytes(100_000))
        out = fz.extract(parts[0], os.path.join(self.dir, "out"))
        self.assertTrue(out.repaired)
        self.assertEqual(tree(os.path.join(out.path, "src")), tree(self.src))
        with open(parts[4], "r+b") as f:
            f.truncate(1000)
        with self.assertRaisesRegex(fz.ArchiveError, "Part 5 .* isn't complete"):
            fz.extract(parts[0], self.dir)
        os.remove(parts[4])
        with self.assertRaisesRegex(fz.ArchiveError, "Part 5 .* is missing"):
            fz.extract(parts[0], self.dir)

    def test_split_without_the_last_part(self):
        self.put("a.bin", random.Random(1).randbytes(10 * fz.MB))
        for name in "a.fzip", "a.zip":
            fz.create([self.src], os.path.join(self.dir, name), split=fz.MB)
            parts = self.parts(name)
            os.remove(parts[-1])
            try:
                said = fz.extract(parts[0], self.dir).problems
            except fz.ArchiveError as e:
                said = [str(e)]
            self.assertIn("parts", " ".join(said))

    def test_split_names(self):
        self.put("a.bin", random.Random(1).randbytes(3 * fz.MB))
        fz.create([self.src], self.zst, split=fz.MB)
        self.assertEqual(len(self.parts(self.zst)), 4)
        fz.create([self.src], self.zst, split=2 * fz.MB)         # doesn't leave parts of the old one
        self.assertEqual(len(self.parts(self.zst)), 2)
        small = os.path.join(self.dir, "small.fzip")
        self.assertEqual(fz.create([self.src], small, split=9 * fz.MB).path, small)
        self.assertEqual(self.parts(small), [small])
        with unittest.mock.patch.object(fz, "MOST_PARTS", 2), self.assertRaisesRegex(fz.ArchiveError, "bigger"):
            fz.create([self.src], os.path.join(self.dir, "many.fzip"), split=fz.MB)
        self.assertEqual(self.parts("many"), [])
        each = fz.create_each([self.src], self.dir, split=fz.MB)
        self.assertEqual((each.archives, each.parts), (1, 4))
        self.assertTrue(os.path.exists(os.path.join(self.dir, "src" + fz.OWN_TYPE + ".004")))

    def test_look_inside(self):
        self.sample()
        want = {n.replace("\\", "/"): data for n, data in tree(self.dir).items() if n.startswith("src")}
        for name, options in (("a.fzip", {}), ("m.fzip", {"mode": "maximum"}), ("p.fzip", {"password": "x"}),
                              ("z.zip", {}), ("s.fzip", {"split": 5 * fz.MB})):
            with self.subTest(name):
                made = fz.create([self.src], os.path.join(self.dir, name), **options)
                password = options.get("password")
                result, entries = fz.listing(made.path, password=password)
                self.assertEqual({e[0]: None if e[3] == 1 else e[1] for e in entries},
                                 {n: None if data is None else len(data) for n, data in want.items()})
                self.assertEqual((result.files, result.problems), (made.files, []))
                only = ["src/edge/512.bin", "src/हिन्दी", "src/empty folder", "src/text.log"]
                out = fz.extract(made.path, os.path.join(self.dir, "out"), password=password, only=only, base="src")
                got = tree(out.path)
                self.assertEqual(out.problems, [])
                self.assertEqual(set(got), {"edge", "edge\\512.bin", "हिन्दी", "हिन्दी\\फ़ाइल 😀.txt",
                                            "empty folder", "text.log"})
                self.assertEqual(got["text.log"], want["src/text.log"])
                self.assertEqual(got["edge\\512.bin"], want["src/edge/512.bin"])
                with self.assertRaises(fz.ArchiveError):
                    fz.extract(made.path, self.dir, password=password, only=["src/no"])

    def test_pick_a_copy(self):
        path = os.path.join(self.dir, "a.tar")
        with tarfile.open(path, "w") as t:
            for name, data in (("b/x", b"right"), ("a/b/x", b"wrong")):
                info = tarfile.TarInfo(name)
                info.size = len(data)
                t.addfile(info, io.BytesIO(data))
            info = tarfile.TarInfo("a/copy")
            info.type, info.linkname = tarfile.LNKTYPE, "b/x"
            t.addfile(info)
        out = fz.extract(path, self.dir, only=["a"], base="a")
        self.assertEqual(tree(out.path), {"b": None, "b\\x": b"wrong"})
        self.assertIn("Choose that one too", out.problems[0])
        out = fz.extract(path, self.dir, only=["a", "b"])
        self.assertEqual(tree(out.path)["a\\copy"], b"right")

    def test_window_looks_inside(self):
        self.put("a/b.txt", b"hello")
        self.put("a/run.exe", b"MZ")
        fz.create([self.src], self.zst)
        lines = self.serve({"action": "list", "archive": self.zst})
        found = next(x for x in lines if x["type"] == "entries")
        self.assertEqual(dict(zip(found["names"], zip(found["sizes"], found["kinds"])))["src/a/run.exe"], (2, 2))
        out = self.serve({"action": "extract", "archive": self.zst, "folder": self.dir,
                          "only": ["src/a/b.txt"], "base": "src/a"})[-1]
        self.assertEqual(tree(out["path"]), {"b.txt": b"hello"})

    def test_archive_inside_source_and_same_names(self):
        self.put("one/x/1.txt", b"1")
        self.put("two/x/2.txt", b"2")
        inside = os.path.join(self.src, "one", "x", "self.fzip")
        r = fz.create([os.path.join(self.src, "one", "x"), os.path.join(self.src, "two", "x")], inside)
        self.assertEqual(r.files, 2)
        out = fz.extract(inside, os.path.join(self.dir, "out"))
        self.assertEqual(set(tree(out.path)), {"x", "x\\1.txt", "x (2)", "x (2)\\2.txt"})

    def test_archives_from_before_5(self):
        """They were called .fzip then, and must keep working like .tuck."""
        for options in ({}, {"password": "x"}, {"split": fz.MB}):
            archive = os.path.join(self.dir, "old.fzip")
            result = fz.create([self.src], archive, **options)
            made = archive + ".001" if result.parts > 1 else archive
            out = fz.extract(made, os.path.join(self.dir, "out"), password=options.get("password"))
            self.assertEqual(os.path.basename(out.path).split()[0], "old")
            self.assertEqual(len(out.problems), 0)


if __name__ == "__main__":
    unittest.main()
