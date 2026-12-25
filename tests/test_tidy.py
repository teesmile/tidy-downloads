"""Runs tidy.py on made-up home folders and checks what it did.

    python3 -m unittest discover -s tests

Standard library only. Nothing outside a temporary folder is touched.
"""

import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "tidy.py"
WINDOWS, MAC = os.name == "nt", sys.platform == "darwin"
OLD = time.time() - 60 * 86400
MONTH = time.strftime("%Y-%m", time.localtime(OLD))
VIDEOS = "Movies" if MAC else "Videos"


class TidyTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="tidy-test-")).resolve()
        self.addCleanup(shutil.rmtree, self.home, ignore_errors=True)
        for name in ("Downloads", "Desktop", "Documents", "Pictures", VIDEOS, "Music"):
            (self.home / name).mkdir()
        shutil.copy(SCRIPT, self.home / "Downloads/tidy.py")
        # These files are all "new on this disk", like after a restore. With a crowd of them the script goes by
        # the date inside each file instead, which is what the tests set.
        for n in range(60):
            self.put(f"Documents/shortcut {n}.url", "[InternetShortcut]")

    # ------------------------------------------------------------- helpers

    def put(self, path, data="x", when=OLD):
        p = self.home / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data if isinstance(data, bytes) else data.encode())
        os.utime(p, (when, when))
        for folder in p.parents:
            if folder == self.home:
                break
            os.utime(folder, (when, when))
        return p

    def tidy(self, *args, script=None, home=True):
        env = {**os.environ, "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1"}
        if home:
            env["TIDY_HOME"] = str(self.home)
        r = subprocess.run([sys.executable, str(script or self.home / "Downloads/tidy.py"), *args], env=env,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, timeout=300)
        out = r.stdout.decode("utf-8", "replace").replace("\r\n", "\n")
        self.assertNotIn("Traceback", out)
        return r.returncode, out

    @property
    def plan_path(self):
        return self.home / "Downloads/tidy-plan.txt"

    def planned(self, *args):
        """Runs plan and gives back {from: to}, both without the ~/"""
        code, out = self.tidy("plan", *args)
        self.assertEqual(code, 0, out)
        moves = {}
        for line in self.plan_path.read_text(encoding="utf-8", errors="surrogateescape").splitlines():
            if " => " in line and not line.startswith("#"):
                a, b = line.split("  =>  ")
                moves[a[2:]] = b[2:]
        return moves

    def goes(self, expected):
        """Checks where each of these would go. None means it stays."""
        moves = self.planned()
        for path, to in expected.items():
            to = to and to.replace("Videos/", VIDEOS + "/", 1) if (to or "").startswith("Videos/") else to
            self.assertEqual(moves.get(path), to, path)
        return moves

    def snapshot(self):
        """Every folder, and every file with what's in it."""
        seen = {}
        for here, folders, files in os.walk(self.home):
            if ".tidy" in here or "/.local" in here.replace("\\", "/"):
                continue
            for f in folders:
                if f not in (".tidy", ".local", ".cache"):
                    seen[os.path.join(here, f)] = "folder"
            for f in files:
                if not f.startswith("tidy-plan"):
                    p = Path(here, f)
                    seen[str(p)] = p.read_bytes()
        return seen

    def rules(self, text, name="rules.txt"):
        folder = self.home / (".tidy" if WINDOWS or MAC else ".config/tidy")
        folder.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(text, encoding="utf-8")

    def messy(self):
        for path in ("Downloads/report.pdf", "Downloads/notes.txt", "Downloads/budget.xlsx", "Downloads/song.mp3",
                     "Downloads/photo.jpg", "Downloads/clip.mp4", "Downloads/clip.srt", "Downloads/setup.exe",
                     "Downloads/bundle.zip", "Downloads/script.py", "Downloads/old stuff/a.txt", "Desktop/draft.docx",
                     "Documents/loose.pdf", "Pictures/scan.png", "Downloads/what is this.xyz"):
            self.put(path, path)

    def changed(self, code, home=True):
        """Runs some lines of Python that have tidy.py loaded, to put something in its way."""
        lines = f"import os, sys\nsys.path.insert(0, {str(SCRIPT.parent)!r})\nimport tidy\nsys.argv = ['tidy.py']\n{code}"
        with tempfile.TemporaryDirectory() as folder:
            script = Path(folder, "changed.py")
            script.write_text(lines, encoding="utf-8")
            return self.tidy(script=script, home=home)

    # --------------------------------------------------------- the promises

    def test_plan_moves_nothing(self):
        self.messy()
        before = self.snapshot()
        self.assertGreater(len(self.planned()), 10)
        self.assertEqual(before, self.snapshot())

    def test_apply_then_undo_is_exact(self):
        self.messy()
        before = self.snapshot()
        moves = self.planned()
        code, out = self.tidy("apply")
        self.assertIn(f"Moved {len(moves)} things.", out)
        after = self.snapshot()
        for a, b in moves.items():
            self.assertNotIn(str(self.home / a), after)
            self.assertIn(str(self.home / b), after)
        self.assertEqual(sorted(v for v in before.values() if v != "folder"),
                         sorted(v for v in after.values() if v != "folder"))
        self.assertIn(f"Put {len(moves)} things back", self.tidy("undo")[1])
        self.assertEqual(before, self.snapshot())
        self.assertIn("nothing to undo", self.tidy("undo")[1])

    def test_second_run_finds_nothing(self):
        self.messy()
        self.planned()
        self.tidy("apply")
        self.assertEqual(self.planned(), {})

    def test_two_runs_come_back_one_at_a_time(self):
        self.messy()
        start = self.snapshot()
        self.planned()
        self.tidy("apply")
        self.put("Downloads/later.pdf", "later")
        middle = self.snapshot()
        self.planned()
        self.tidy("apply")
        self.assertIn("earlier run", self.tidy("undo")[1])
        self.assertEqual(middle, self.snapshot())
        (self.home / "Downloads/later.pdf").unlink()
        self.tidy("undo")
        self.assertEqual(start, self.snapshot())

    def test_never_overwrites(self):
        self.put("Documents/PDFs/report.pdf", "already there")
        self.put("Downloads/report.pdf", "from downloads")
        self.put("Desktop/Report.pdf", "from desktop")
        self.planned()
        self.put("Documents/PDFs/report (2).pdf", "turned up after the plan")
        self.tidy("apply")
        found = {p.read_bytes() for p in (self.home / "Documents/PDFs").rglob("*.pdf")}
        self.assertEqual(found, {b"already there", b"from downloads", b"from desktop", b"turned up after the plan"})
        self.assertEqual((self.home / "Documents/PDFs/report.pdf").read_bytes(), b"already there")

    def test_undo_after_a_crash(self):
        for when in ("before", "after"):
            with self.subTest(when):
                self.messy()
                before = self.snapshot()
                self.planned()
                code, out = self.changed(f"""
real, count = tidy.move, [0]
def move(a, b):
    count[0] += 1
    if count[0] == 5 and {when!r} == 'before': os._exit(9)
    real(a, b)
    if count[0] == 5: os._exit(9)
tidy.move = move
tidy.apply()
""")
                self.assertEqual(code, 9, out)
                self.assertNotEqual(before, self.snapshot())
                self.tidy("undo")
                self.assertEqual(before, self.snapshot())

    # ------------------------------------------------------ what stays put

    def test_new_things_stay(self):
        self.put("Downloads/today.pdf", when=time.time())
        self.put("Downloads/busy folder/a.txt", when=time.time())
        self.put("Downloads/last week.pdf", when=time.time() - 8 * 86400)
        moves = self.goes({"Downloads/today.pdf": None, "Downloads/busy folder": None,
                           "Downloads/last week.pdf": "Documents/PDFs/last week.pdf"})
        self.assertEqual(len(moves), 1)

    def test_leaves_these_alone(self):
        names = ["server.pem", "credentials.json", "github-recovery-codes.txt", "movie.mp4.crdownload", "site.lnk",
                 "app.desktop", "~$letter.docx", "desktop.ini"]
        for name in names:
            self.put(f"Downloads/{name}")
        for path in ("my-app/.git/HEAD", "tool/CLAUDE.md", "Telegram Desktop/photo.jpg"):
            self.put(f"Downloads/{path}")
        self.put("Documents/company.qbw")       # a kind it doesn't know, where a program may look for it
        self.put("Documents/Taxes/2025.pdf")
        self.assertEqual(self.planned(), {})

    def test_a_file_that_is_open_stays(self):
        self.put("Downloads/open.pdf")
        self.put("Downloads/closed.pdf")
        with open(self.home / "Downloads/open.pdf", "rb"):
            moves = self.planned()
            if not WINDOWS:                     # there it's found out by apply
                self.assertNotIn("Downloads/open.pdf", moves)
            self.tidy("apply")
            self.assertTrue((self.home / "Downloads/open.pdf").exists())
        self.assertTrue((self.home / "Documents/PDFs/closed.pdf").exists())

    def test_what_a_launcher_starts_stays(self):
        self.put("Downloads/bot.py")
        self.put("Downloads/My Tool 2/run.exe")
        self.put("Downloads/other.py")
        downloads = self.home / "Downloads"
        if WINDOWS:
            menu = "AppData/Roaming/Microsoft/Windows/Start Menu/Programs"
            self.put(f"{menu}/Bot.lnk", b"L\0\0\0" + str(downloads / "bot.py").encode("utf-16-le") + b"\0\0")
            self.put(f"{menu}/Tool.lnk", b"L\0\0\0?" + str(downloads / "My Tool 2/run.exe").encode() + b"\0")
        elif MAC:
            self.put("Library/LaunchAgents/bot.plist", plistlib.dumps({"ProgramArguments": ["python3", f"{downloads}/bot.py"]}))
            self.put(".zshrc", 'alias tool="~/Downloads/My Tool 2/run.exe"\n')
        else:
            self.put(".config/autostart/bot.desktop", f"Exec=python3 {downloads}/bot.py\n")
            self.put(".bashrc", 'alias tool="$HOME/Downloads/My\\ Tool\\ 2/run.exe"\n')
        self.goes({"Downloads/bot.py": None, "Downloads/My Tool 2": None,
                   "Downloads/other.py": "Downloads/Scripts and code/other.py"})

    def test_clips_in_a_video_project_stay(self):
        clip = self.put("Downloads/sea.mp4").as_posix()
        self.put("Downloads/hills.mp4")
        project = f'<mlt root="{self.home.as_posix()}"><property name="resource">{clip}</property></mlt>'
        self.put(f"{VIDEOS}/edit.kdenlive", project, when=time.time() - 10 * 86400)
        self.goes({"Downloads/sea.mp4": None, "Downloads/hills.mp4": "Videos/Other videos/hills.mp4",
                   f"{VIDEOS}/edit.kdenlive": None})

    @unittest.skipIf(WINDOWS, "Windows doesn't allow these names")
    def test_names_that_dont_fit_on_a_line(self):
        self.put("Downloads/two\nlines.pdf")
        self.put("Downloads/ space first.pdf")
        self.put("Downloads/a => b.pdf")
        self.assertEqual(self.planned(), {})

    def test_a_folder_on_another_drive(self):
        self.put("Downloads/clip.mp4")
        self.put("Downloads/report.pdf")
        code, out = self.changed(f"tidy.drive = lambda p: {VIDEOS!r} in p.parts\ntidy.plan(7)\ntidy.apply()")
        self.assertEqual(code, 0, out)
        self.assertTrue((self.home / "Downloads/Videos/Other videos/clip.mp4").exists())
        self.assertTrue((self.home / "Documents/PDFs/report.pdf").exists())
        self.assertEqual(self.planned(), {})

    def test_this_computer(self):
        """The parts that ask the real system something, which the made-up home folders skip."""
        code, out = self.changed("""
dirs = tidy.user_dirs()
assert sorted(dirs) == ['Desktop', 'Documents', 'Downloads', 'Music', 'Pictures', 'Videos'], dirs
assert all(p.is_absolute() for p in dirs.values()), dirs
assert all(isinstance(text, str) for text in tidy.other_references())
assert isinstance(tidy.running_paths(), set)
assert isinstance(tidy.account_name(), str)
assert tidy.time.time() - tidy.born(tidy.Path(__file__), os.stat(__file__)) < 3600
print('fine')
""", home=False)
        self.assertEqual((code, out.strip()), (0, "fine"))

    # ---------------------------------------------------- where things go

    def test_by_type(self):
        self.messy()
        self.goes({
            "Downloads/report.pdf": "Documents/PDFs/report.pdf",
            "Downloads/budget.xlsx": "Documents/Spreadsheets/budget.xlsx",
            "Downloads/song.mp3": "Music/Other audio/song.mp3",
            "Downloads/photo.jpg": "Pictures/Other pictures/photo.jpg",
            "Downloads/clip.mp4": "Videos/Other videos/clip.mp4",
            "Downloads/clip.srt": "Videos/Other videos/clip.srt",       # goes with its video
            "Downloads/setup.exe": "Downloads/Installers/setup.exe",
            "Downloads/bundle.zip": "Downloads/Zip files/bundle.zip",
            "Downloads/old stuff": "Downloads/Older folders/old stuff",
            "Desktop/draft.docx": "Documents/Notes and text/draft.docx",
            "Downloads/what is this.xyz": "Downloads/Everything else/what is this.xyz",
        })

    def test_by_where_it_came_from(self):
        self.goes_in = {
            "Screenshot 2026-05-04 101112.png": "Pictures/Screenshots",
            "Screen Shot 2026-05-04 at 10.11.12.png": "Pictures/Screenshots",
            "Screen Recording 2026-05-04 at 10.11.12.mov": "Videos/Screencasts",
            "WhatsApp Image 2026-05-04 at 10.11.12.jpeg": "Pictures/WhatsApp",
            "IMG_20260504_101112.jpg": "Pictures/Camera",
            "ChatGPT Image May 4, 2026, 10_11_12 AM.png": "Pictures/AI images",
            "invoice-0042.pdf": "Documents/Money and forms",
            "2501.01234v2.pdf": f"Documents/Papers/{MONTH}",
        }
        for name in self.goes_in:
            self.put(f"Downloads/{name}")
        self.goes({f"Downloads/{name}": f"{to}/{name}" for name, to in self.goes_in.items()})

    def test_a_big_group_gets_months(self):
        for n in range(25):
            self.put(f"Downloads/{chr(97 + n)}{chr(97 + n)}.pdf", when=OLD - n * 86400 * 30)
        months = {to.split("/")[2] for to in self.planned().values()}
        self.assertGreater(len(months), 20)
        self.assertIn(MONTH, months)

    def test_things_that_belong_together(self):
        self.put("Downloads/Garden plan/a.txt")
        self.put("Downloads/garden-plan-final.pdf")
        for n, ext in enumerate(("pdf", "docx", "xlsx", "txt")):
            self.put(f"Downloads/market survey {'abcd'[n]}.{ext}")
        self.put("Downloads/Recipe.html")
        self.put("Downloads/Recipe_files/style.css")
        self.goes({
            "Downloads/Garden plan": "Documents/Garden plan",
            "Downloads/garden-plan-final.pdf": "Documents/Garden plan/garden-plan-final.pdf",
            "Downloads/market survey a.pdf": "Documents/Market survey/market survey a.pdf",
            "Downloads/market survey d.txt": "Documents/Market survey/market survey d.txt",
            "Downloads/Recipe.html": "Downloads/Saved web pages/Recipe/Recipe.html",
            "Downloads/Recipe_files": "Downloads/Saved web pages/Recipe/Recipe_files",
        })

    def test_copies_are_set_aside(self):
        self.put("Downloads/book.pdf", "same" * 1000)
        self.put("Downloads/book (1).pdf", "same" * 1000)
        self.put("Downloads/essay.pdf", "one!" * 1000)
        self.put("Downloads/essay (1).pdf", "two!" * 1000)
        self.goes({"Downloads/book.pdf": "Documents/PDFs/book.pdf",
                   "Downloads/book (1).pdf": "Downloads/Exact copies/book (1).pdf",
                   "Downloads/essay (1).pdf": "Documents/PDFs/essay (1).pdf"})

    def test_cvs_projects_and_fonts(self):
        self.rules("me  Jane\n")
        for name in ("Jane_Doe_CV.pdf", "Sam_Okoro_CV.pdf", "sam okoro resume 2.docx", "Project_Orion_Guide.pdf",
                     "Project Plan.docx"):
            self.put(f"Downloads/{name}")
        with zipfile.ZipFile(self.home / "Downloads/lato.zip", "w") as z:
            z.writestr("Lato-Regular.ttf", "x")
        os.utime(self.home / "Downloads/lato.zip", (OLD, OLD))
        cvs = "Documents/CV and applications"
        self.goes({
            "Downloads/Jane_Doe_CV.pdf": f"{cvs}/Jane_Doe_CV.pdf",
            "Downloads/Sam_Okoro_CV.pdf": f"{cvs}/Other people/Sam Okoro/Sam_Okoro_CV.pdf",
            "Downloads/sam okoro resume 2.docx": f"{cvs}/Other people/Sam Okoro/sam okoro resume 2.docx",
            "Downloads/Project_Orion_Guide.pdf": "Documents/Project Orion/Project_Orion_Guide.pdf",
            "Downloads/Project Plan.docx": "Documents/Notes and text/Project Plan.docx",
            "Downloads/lato.zip": "Downloads/Fonts/lato.zip",
        })

    def test_odd_names(self):
        names = ["caf\u00e9 menu.pdf", "\U0001f377 list.pdf", "\u65e5\u672c\u8a9e.pdf", "100% done.pdf", "it's (final) [1].pdf"]
        for name in names:
            self.put(f"Downloads/{name}", name)
        before = self.snapshot()
        self.assertEqual(len(self.planned()), len(names))
        self.assertIn(f"Moved {len(names)} things.", self.tidy("apply")[1])
        self.tidy("undo")
        self.assertEqual(before, self.snapshot())

    # ----------------------------------------------------------- your rules

    def test_your_rules_come_first(self):
        self.rules("# mine\nDocuments/Recipes     recipe|cookbook\nPictures/Camping/{month}\tcamping\n"
                   "Documents/Clients/Acme  \\bacme\\b\nleave  keep *\nleave  Desktop\n")
        for path in ("Downloads/Best_Recipes.pdf", "Downloads/camping-1.jpg", "Downloads/ACME-invoice.pdf",
                     "Downloads/pacmea.pdf", "Downloads/Keep this.pdf", "Desktop/draft.docx"):
            self.put(path)
        self.goes({
            "Downloads/Best_Recipes.pdf": "Documents/Recipes/Best_Recipes.pdf",
            "Downloads/camping-1.jpg": f"Pictures/Camping/{MONTH}/camping-1.jpg",
            "Downloads/ACME-invoice.pdf": "Documents/Clients/Acme/ACME-invoice.pdf",
            "Downloads/pacmea.pdf": "Documents/PDFs/pacmea.pdf",
            "Downloads/Keep this.pdf": None,
            "Desktop/draft.docx": None,
        })
        self.tidy("apply")
        self.assertEqual(self.planned(), {})

    def test_a_rule_that_doesnt_work_is_explained(self):
        self.messy()
        for line, why in (("Documents  acme", "needs a name of its own"), ("Documents/Acme acme", "two spaces"),
                          ("Papers/Acme  acme", "has to start with"), ("Documents/Acme  (acme", "because"),
                          ("Documents/Acme  @acme", "there's no @acme"), ("Documents/../x  acme", "needs a name of its own")):
            with self.subTest(line):
                self.rules(line + "\n")
                code, out = self.tidy("plan")
                self.assertNotEqual(code, 0)
                self.assertIn(line, out)
                self.assertIn(why, out)
                self.assertFalse(self.plan_path.exists())

    def test_a_function_of_your_own(self):
        self.rules("Documents/Acme  @acme\n")
        self.rules("def acme(item, text, ctx, home):\n"
                   "    return '/' + tidy.month(item.when) if 'acme' in text and item.kind == 'pdf' else None\n", "rules.py")
        self.put("Downloads/acme one.pdf")
        self.put("Downloads/acme two.png")
        self.goes({"Downloads/acme one.pdf": f"Documents/Acme/{MONTH}/acme one.pdf",
                   "Downloads/acme two.png": "Pictures/Other pictures/acme two.png"})
        self.rules("def acme(:\n", "rules.py")
        code, out = self.tidy("plan")
        self.assertNotEqual(code, 0)
        self.assertIn("SyntaxError", out)

    def test_episodes(self):
        self.rules("Videos/My channel  @episode\n")
        for path in (f"{VIDEOS}/quiet mornings.mp4", f"{VIDEOS}/quiet mornings.srt", "Downloads/quiet mornings/voice.mp3",
                     "Downloads/quiet mornings/1.png", "Downloads/quiet mornings cover.png", "Downloads/Some Album/1.mp3",
                     "Downloads/Some Album/2.mp3", "Downloads/Some Album/front.jpg"):
            self.put(path)
        home = f"{VIDEOS}/My channel/quiet mornings"
        self.goes({f"{VIDEOS}/quiet mornings.mp4": f"{home}/quiet mornings.mp4",
                   f"{VIDEOS}/quiet mornings.srt": f"{home}/quiet mornings.srt",
                   "Downloads/quiet mornings": home,
                   "Downloads/quiet mornings cover.png": f"{home}/quiet mornings cover.png",
                   "Downloads/Some Album": "Downloads/Older folders/Some Album"})

    def test_rules_makes_a_file_once(self):
        code, out = self.tidy("rules")
        self.assertEqual(code, 0, out)
        path = Path(out.split("file:")[1].split("\n")[0].strip())
        self.assertIn("One rule per line", path.read_text(encoding="utf-8"))
        path.write_text("Documents/Recipes  recipe\n", encoding="utf-8")
        self.assertIn("1 rule of yours", self.tidy("rules")[1])
        self.assertEqual(path.read_text(encoding="utf-8"), "Documents/Recipes  recipe\n")
        self.assertEqual(self.planned(), {})

    # ------------------------------------------------------ editing the plan

    def edit(self, change):
        self.plan_path.write_text(change(self.plan_path.read_text(encoding="utf-8")), encoding="utf-8")

    def test_an_edited_plan(self):
        for name in "abc":
            self.put(f"Downloads/{name * 3}.pdf", name)
        self.planned()
        self.edit(lambda t: t.replace("~/Downloads/aaa.pdf  =>", "# ~/Downloads/aaa.pdf  =>")
                  .replace("Documents/PDFs/bbb.pdf", "Documents/Taxes/2025/"))
        code, out = self.tidy("plan")
        self.assertIn("haven't used yet", out)
        self.tidy("apply")
        self.assertTrue((self.home / "Downloads/aaa.pdf").exists())
        self.assertTrue((self.home / "Documents/Taxes/2025/bbb.pdf").exists())
        self.assertTrue((self.home / "Documents/PDFs/ccc.pdf").exists())

    def test_plans_that_are_refused(self):
        outside = "C:/Windows/a.pdf" if WINDOWS else "/etc/a.pdf"
        for line in (f"~/Downloads/aaa.pdf  =>  {outside}", "~/Downloads/aaa.pdf  =>  ~/.ssh/aaa.pdf",
                     "~/Downloads/box  =>  ~/Downloads/box/in/box", "~/Downloads/aaa.pdf", "Downloads/aaa.pdf  =>  Documents/a"):
            with self.subTest(line):
                self.put("Downloads/aaa.pdf")
                self.put("Downloads/box/a.txt")
                self.planned()
                self.edit(lambda t: t + line + "\n")
                before = self.snapshot()
                code, out = self.tidy("apply")
                self.assertNotEqual(code, 0)
                self.assertIn("Nothing moved", out)
                self.assertEqual(before, self.snapshot())
                self.plan_path.unlink()

    def test_apply_without_a_plan(self):
        code, out = self.tidy("apply")
        self.assertNotEqual(code, 0)
        self.assertIn("no plan waiting", out)
        self.assertIn(" plan", out)

    def test_help(self):
        code, out = self.tidy()
        self.assertEqual(code, 0)
        self.assertIn("puts everything back", out)


if __name__ == "__main__":
    unittest.main()
