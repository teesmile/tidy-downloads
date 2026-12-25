#!/usr/bin/env python3
"""
tidy.py - tidies the files on your computer: the usual folders, plus any other folder or drive you pick.

Run it on its own and it shows what would move in the places you pick, then asks before it moves anything.
Or do it in steps:

  plan     asks where, moves nothing and writes every move it would make to tidy-plan.txt in Downloads
  apply    does what the plan says
  undo     puts everything back
  rules    shows the file your own rules go in, and makes it if you haven't got one yet

To skip the question, say where:  plan downloads desktop,  plan "~/Old laptop"  or  plan all
Add --days 3 to count only the last 3 days as current work instead of 7.

It never deletes anything and never overwrites anything. Every move is written to a
log before it happens, so undo works even if the computer dies halfway.

https://github.com/teesmile/tidy-files
"""

import ctypes
import errno
import functools
import hashlib
import html
import json
import os
import plistlib
import re
import shlex
import shutil
import subprocess
import sys
import time
import unicodedata
import uuid
import zipfile
from collections import Counter, defaultdict, deque
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from urllib.parse import quote, unquote

# ------------------------------------------------------------------ settings

RECENT_DAYS = 7      # anything newer than this stays where it is
EDIT_DAYS = 30       # clips in a video project saved this recently stay where they are
MONTHS_ABOVE = 20    # a group with more things than this gets a folder per month (2026-11, 2026-12)

# The rules everyone starts with. Your own go in a separate file and are tried first: run "tidy.py rules".
# One rule per line: the folder, two or more spaces, then the pattern. Patterns are regular expressions,
# capitals don't matter and the first line that matches wins. What they're matched against is a simpler
# version of the name, so 'Jane_Doe-CV (1).pdf' is 'jane doe cv 1.pdf'. {month} turns into 2026-12.
# The @ ones are worked out by a function further down:
#   @cv        your own CVs, and a folder for each person you've made one for
#   @project   'Project Orion notes.pdf' goes in a folder called Project Orion
#   @paper     research papers
#   @fonts     a folder or zip of fonts
#   @episode   a video, its subtitles, its sound and its pictures in one folder. It isn't used below,
#              because only you know which folder your videos belong in.
RULES = r"""
Documents/CV and applications       @cv
Documents/CV and applications       cover ?letter|personal statement|statement of purpose
Documents/Money and forms           (account|customer|bank) statement|\breceipts?\b|\binvoices?\b|pay ?(slip|stub)|tax return
Documents/Meetings                  ^meeting|notes by gemini|\.ics$
Documents/Project                   @project
Documents/Papers/{month}            @paper
Downloads/Fonts                     @fonts
Pictures/Instagram saves            ^snap ?insta.*\.(jpe?g|png|webp)$
Videos/Instagram saves              ^snap ?insta.*\.mp4$
Music/TikTok sounds/{month}         ^ssstik.*\.mp3$
Videos/TikTok saves/{month}         ^ssstik.*\.mp4$
Music/WhatsApp                      ^aud \d+ wa
Videos/Movie subtitles              (\b(19|20)\d\d\b|bluray|brrip|yify|rarbg|720p|1080p).*\.(srt|smi|sub|ass)$
"""

# Never touched, wherever they are: programs put these folders there and look for them again.
LEAVE = ["Telegram Desktop", "AnyDesk", "RustDesk", "proxy", "titles"]

STARTER = r"""# Your own rules for tidy.py. They're tried before the built-in ones, from the top down.
#
# One rule per line: the folder, two or more spaces, then a pattern. Capitals don't matter, and - and _
# count as spaces, so the pattern  client notes  finds Client_Notes-3.pdf too.
# The folder starts with Documents, Downloads, Music, Pictures or Videos. Take the # off to use one:
#
# Documents/Recipes            recipe|cookbook
# Documents/Clients/Acme       \bacme\b
# Pictures/Camping/{month}     camping
# Videos/My channel            @episode
#
# Things to leave alone, wherever they are. A * stands for anything, and Desktop means all of it:
#
# leave                        Desktop
# leave                        keep *
#
# Your first name and any other you go by, so that your own CVs aren't filed as somebody else's:
#
# me                           Jane|Janie
"""

# ------------------------------------------------------------ where types go

# kind: (lives in, folder, split by month)
BINS = {
    "video": ("Videos", "Other videos", True),
    "subtitle": ("Videos", "Subtitles", False),
    "edit": ("Videos", "Video projects", False),
    "image": ("Pictures", "Other pictures", True),
    "audio": ("Music", "Other audio", True),
    "pdf": ("Documents", "PDFs", True),
    "text": ("Documents", "Notes and text", True),
    "sheet": ("Documents", "Spreadsheets", True),
    "slides": ("Documents", "Slides", True),
    "book": ("Documents", "Books", False),
    "archive": ("Downloads", "Zip files", True),
    "installer": ("Downloads", "Installers", False),
    "code": ("Downloads", "Scripts and code", True),
    "webpage": ("Downloads", "Saved web pages", True),
    "font": ("Downloads", "Fonts", False),
    "folder": ("Downloads", "Older folders", True),
    "other": ("Downloads", "Everything else", True),
}
COPIES = ("Downloads", "Exact copies")

# Names that say which app or device a file came from.
SOURCES = [
    ("image", r"^(screen ?shot|bildschirmfoto|captura de (pantalla|tela)|capture d ecran|schermata) ?",
     ("Pictures", "Screenshots", True)),
    ("image", r"^(chatgpt image|file 0{6}|dall e|gemini generated|generated image|grok|midjourney|ideogram|leonardo|"
              r"flux|firefly|freepik|seedream|nano ?banana|imagen)", ("Pictures", "AI images", True)),
    ("image", r"^(whatsapp image|img \d{8} wa\d+)", ("Pictures", "WhatsApp", True)),
    ("image", r"^photo \d{4} \d\d \d\d", ("Pictures", "Telegram", True)),
    ("image", r"^(img|pxl|dsc|dscn|mvimg) ?\d{4}|^\d{8} \d{6}", ("Pictures", "Camera", True)),
    ("video", r"^(screencast|screen ?rec|simplescreenrecorder|vokoscreen|kooha|obs )|"
              r"^\d{4} \d\d \d\d \d\d \d\d \d\d$", ("Videos", "Screencasts", True)),
    ("video", r"^(whatsapp video|vid \d{8} wa\d+)", ("Videos", "WhatsApp", True)),
    ("video", r"^video \d{4} \d\d \d\d", ("Videos", "Telegram", True)),
    ("video", r"^(vid|pxl|mov|mvi)( |\d)|^\d{8} \d{6}", ("Videos", "Camera", True)),
    ("video", r"^(kling|veo|sora|runway|gen ?[34]|hailuo|minimax|luma|pika|seedance|grok|higgsfield)( |\d|$)",
     ("Videos", "AI clips", True)),
    ("audio", r"^(whatsapp (audio|ptt)|ptt )", ("Music", "WhatsApp", True)),
    ("audio", r"^(elevenlabs|voice ?over)", ("Music", "Voiceovers", True)),
]

KINDS = {}
for _kind, _exts in {
    "video": "mp4 mkv mov webm avi m4v mts m2ts 3gp flv wmv mpg mpeg ogv",
    "subtitle": "srt vtt ass ssa",
    "edit": "kdenlive mlt blend aup3 prproj drp",
    "image": "png jpg jpeg jfif webp gif heic heif bmp tif tiff svg avif jxl ico psd xcf kra ai eps "
             "raw dng cr2 cr3 nef arw",
    "audio": "mp3 wav m4a ogg oga opus flac aac wma aiff amr",
    "pdf": "pdf",
    "text": "doc docx odt rtf txt md markdown pages tex",
    "sheet": "xls xlsx xlsm ods csv tsv numbers",
    "slides": "ppt pptx odp key",
    "book": "epub mobi azw3 djvu",
    "archive": "zip tar tar.gz tar.xz tar.bz2 tar.zst gz tgz bz2 xz zst 7z rar",
    "installer": "deb rpm appimage flatpakref flatpak snap run exe msi msix msixbundle appx dmg pkg iso apk crx vsix",
    "code": "py sh bash js jsx mjs cjs ts tsx html htm css scss json jsonl yaml yml toml ini cfg xml sql r "
            "ipynb java kt c h cpp hpp cs go rs rb php lua vue svelte log patch diff bat cmd ps1 jl",
    "font": "ttf otf woff woff2",
}.items():
    for _e in _exts.split():
        KINDS[_e] = _kind

# When files share a name, the first of these decides where they all go.
LEAD = ["webpage", "video", "edit", "folder", "pdf", "text", "sheet", "slides", "book", "image", "audio",
        "archive", "installer", "code", "subtitle", "font", "other"]

# Words that say nothing about what a file is.
STOP = set("a an and at by copy design doc docs document documents download downloads draft edit edited export "
           "file files final folder for from full image images img in is item items my new of old on or output "
           "page part photo photos picture pictures project projects render result results sample screen "
           "screenshot screenshots short test tests the to unnamed untitled version vid video videos voice audio "
           "with work stuff thing things misc other others data backup temp tmp name".split())

# Fine as part of a name, but four files that only share one of these don't get a folder called that.
VAGUE = set("abstract background beautiful boy cinematic cover dark emotional footer friend friends general girl group "
            "header happy home important info landscape light list local main minimal minimalist modern online other "
            "people person personal portrait random realistic scene simple single small something special studio summary "
            "today update woman women world young".split())

# Why something stays put.
RECENT = "changed in the last {} days"
OPEN = "open or running right now"
CODE = "code projects, which terminals and editors find by where they are"
USED = "a launcher, script or note of yours points at it"
CLIPS = "used by a video project you saved in the last {} days"
KEYS = "keys, logins, VPN and app data files, which programs look for by place"
TOLD = "on the leave-alone list"
LINKS = "shortcuts to somewhere else"
LAUNCH = "launchers and shortcuts"
APPS = "Mac apps and libraries, which get opened by where they are"
PARTIAL = "still downloading, or stopped halfway"
DRIVE = "on another drive"
ODD = "name has characters the plan can't write on one line"
ROOTED = "belongs to root, so it can't be moved without sudo"
UNKNOWN = "a kind of file this script doesn't know, and not in Downloads or on the Desktop"
LONG = "its new path would be too long for Windows"
WITH = "goes with something that's staying"
ELSEWHERE = "not in the places you picked"
PICKED = "tidied on the inside instead, because you picked it"

# ------------------------------------------------------------- this computer

WINDOWS = os.name == "nt"
MAC = sys.platform == "darwin"
MADE_UP = os.environ.get("TIDY_HOME")       # the tests run in a made-up home folder
HOME = Path(MADE_UP or Path.home())
STATE, OWN = HOME / ".local/share/tidy", HOME / ".config/tidy"      # undo logs, your own rules
if WINDOWS or MAC:
    STATE = OWN = HOME / ".tidy"
NOW = time.time()
LIBRARY = ("Documents", "Pictures", "Videos", "Music")
SETTLED = LIBRARY + ("place",)      # folders in these stay as they are; 'place' is any other folder you pick
LIBC = None if WINDOWS else ctypes.CDLL(None, use_errno=True)


def ask(*command, timeout=15):
    """What another program prints, or nothing if it isn't there."""
    try:
        return subprocess.run(command, capture_output=True, text=True, errors="replace", timeout=timeout).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def key(path):
    """For comparing paths. To Windows and Macs, Report.pdf and report.pdf are the same file."""
    s = path if isinstance(path, str) else path.as_posix()
    return unicodedata.normalize("NFC", s).casefold() if WINDOWS or MAC else s


def show(path):
    s, home = Path(path).as_posix(), HOME.as_posix()
    return "~" + s[len(home):] if key(s) == key(home) or key(s).startswith(key(home) + "/") else s


def windows_dirs():
    """Windows lets people and OneDrive move these, so it has to be asked."""
    ids = {"Downloads": "374DE290-123F-4565-9164-39C4925E467B", "Desktop": "B4BFCC3A-DB2C-424C-B029-7FE99A87C641",
           "Documents": "FDD39AD0-238F-46AF-ADB4-6C85480369C7", "Pictures": "33E28130-4E1E-4676-835A-98395C3BC3BB",
           "Videos": "18989B1D-99B5-455B-841C-AB7C74E4DDFC", "Music": "4BD8D571-6D19-48D3-BE97-422220080E43"}
    find, free = ctypes.windll.shell32.SHGetKnownFolderPath, ctypes.windll.ole32.CoTaskMemFree
    find.argtypes = [ctypes.c_char_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    free.argtypes = [ctypes.c_void_p]
    out = {}
    for name, guid in ids.items():
        where = ctypes.c_void_p()
        if find(uuid.UUID(guid).bytes_le, 0, None, ctypes.byref(where)) == 0:
            out[name] = Path(ctypes.wstring_at(where.value))
        free(where)
    return out


def xdg_dirs():
    """Linux writes them in a small file, because they have other names in other languages."""
    names = {"DOWNLOAD": "Downloads", "DESKTOP": "Desktop", "DOCUMENTS": "Documents",
             "PICTURES": "Pictures", "VIDEOS": "Videos", "MUSIC": "Music"}
    try:
        text = (HOME / ".config/user-dirs.dirs").read_text(errors="replace")
    except OSError:
        return {}
    out = {}
    for name, value in re.findall(r'^\s*XDG_(\w+)_DIR="(.*)"', text, re.M):
        p = Path(value.replace("$HOME", str(HOME)))
        if name in names and p.is_absolute() and p != HOME:
            out[names[name]] = p
    return out


def user_dirs():
    """Downloads, Videos and so on, wherever this computer has them."""
    dirs = {n: HOME / n for n in ("Downloads", "Desktop", "Documents", "Pictures", "Videos", "Music")}
    if MAC:
        dirs["Videos"] = HOME / "Movies"
    elif not WINDOWS:
        dirs.update(xdg_dirs())
    elif not MADE_UP:
        dirs.update(windows_dirs())
    for name, p in dirs.items():
        if not p.exists() and (p.is_symlink() or HOME not in p.parents) and name != "Downloads":
            dirs[name] = dirs["Downloads"] / name      # it's on a drive that isn't plugged in
    return dirs


@functools.lru_cache(maxsize=None)
def drive(path):
    """Which disk a path is on, or would be on."""
    while not path.exists() and path != path.parent:
        path = path.parent
    return path.stat().st_dev


def hidden(entry):
    if entry.name.startswith((".", "~$")) or entry.name.lower() in ("desktop.ini", "thumbs.db", "icon\r"):
        return True
    try:
        st = entry.stat(follow_symlinks=False)
    except OSError:
        return False
    return bool(getattr(st, "st_file_attributes", 0) & 6 or getattr(st, "st_flags", 0) & 0x8000)


def online_only(st):
    """OneDrive and iCloud can leave an empty stand-in on the disk and fetch the file when something reads it."""
    return bool(getattr(st, "st_file_attributes", 0) & 0x441000 or getattr(st, "st_flags", 0) & 0x40000000)


def synced(folder):
    """The service that copies this folder to the internet, if one does."""
    for part in folder.parts:
        for name in ("OneDrive", "Dropbox", "Google Drive", "iCloud"):
            if part.lower().startswith(name.lower()):
                return name
    if MAC and folder.parent == HOME and (HOME / "Library/Mobile Documents/com~apple~CloudDocs" / folder.name).exists():
        return "iCloud"
    return ""


def born(path, st):
    """When the file arrived on this disk, or 0 if the disk doesn't say."""
    if WINDOWS or MAC:
        return getattr(st, "st_birthtime", st.st_ctime)
    try:
        buf = ctypes.create_string_buffer(256)
        if LIBC.statx(-100, ctypes.c_char_p(os.fsencode(path)), 0x100, 0x800, buf) != 0:
            return 0
        if not int.from_bytes(buf[0:4], sys.byteorder) & 0x800:
            return 0
        return int.from_bytes(buf[0x50:0x58], sys.byteorder, signed=True)
    except (AttributeError, OSError):
        return 0


def move(src, dst):
    """Rename that refuses to replace anything."""
    if not WINDOWS:                 # Windows refuses by itself
        old, new = ctypes.c_char_p(os.fsencode(src)), ctypes.c_char_p(os.fsencode(dst))
        if MAC:
            rename, args = getattr(LIBC, "renamex_np", None), (old, new, ctypes.c_uint(4))
        else:
            rename, args = getattr(LIBC, "renameat2", None), (-100, old, -100, new, ctypes.c_uint(1))
        if rename is not None:
            if rename(*args) == 0:
                return
            code = ctypes.get_errno()
            if code not in (errno.ENOSYS, errno.EINVAL, errno.ENOTSUP):     # this disk can't do it that way
                raise OSError(code, os.strerror(code))
        if os.path.lexists(dst):
            raise FileExistsError(errno.EEXIST, "something is already there")
    os.rename(src, dst)


def why_not(e):
    """An error in words."""
    windows = getattr(e, "winerror", None)
    if e.errno == errno.EXDEV or windows == 17:
        return "is on another drive"
    if windows in (5, 32, 33):
        return "is open in another program, or Windows won't let it go"
    if windows in (3, 206):
        return "would get a path that's too long for Windows"
    if MAC and e.errno == errno.EPERM:
        return "couldn't be moved, because macOS didn't allow it"
    return (e.strerror or str(e)).lower()


# -------------------------------------------------------------- small helpers


def clean(s):
    """Safe to print, whatever bytes the name holds."""
    return s.encode("utf-8", "replace").decode("utf-8")


def human(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1000 or unit == "GB":
            return f"{n:.0f} {unit}" if unit in ("B", "KB") or n >= 100 else f"{n:.1f} {unit}"
        n /= 1000


def many(n, thing):
    return f"{n:,} {thing}" + ("" if n == 1 else "s")


def month(when):
    return datetime.fromtimestamp(when).strftime("%Y-%m")


def flat(s):
    """'Holiday_Plans-ep.3' -> 'holiday plans ep 3'"""
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c))
    return " ".join(re.findall(r"[^\W_]+", s.lower()))


def fold(s):
    """Plain letters: no accents, no fancy fonts, no apostrophes."""
    s = "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))
    return re.sub("['`\u2018\u2019]", "", s)


def simple(name, is_dir=False):
    """'Jane_Doe-CV (1).pdf' -> 'jane doe cv 1.pdf', which is what the rules look at"""
    stem, ext = (name, "") if is_dir else split_name(name)
    s = re.sub(r"(?<= )-(?= )", "\0", fold(stem))
    s = re.sub(r"[^\w.\0]+|_+", " ", s).replace("\0", "-")
    return " ".join(s.lower().split()) + ("." + ext if ext else "")


def split_caps(s):
    return re.sub(r"(?<=[a-z])(?=[A-Z])", " ", s)


def split_name(name):
    low = name.lower()
    for double in ("tar.gz", "tar.xz", "tar.bz2", "tar.zst"):
        if low.endswith("." + double) and len(name) > len(double) + 1:
            return name[:-len(double) - 1], double
    stem, dot, ext = name.rpartition(".")
    if not dot or not stem or not ext or len(ext) > 12 or " " in ext:
        return name, ""
    return stem, ext.lower()


def lost_ext(name):
    """'photo.png (1)' -> 'photo (1).png', so it opens again"""
    m = re.match(r"^(.+)\.(\w{2,8})( \(\d+\))$", name)
    return f"{m[1]}{m[3]}.{m[2]}" if m and m[2].lower() in KINDS else name


COPY_MARK = re.compile(r"(\s?\(\d+\)|\s?-\s?copy(\s?\(\d+\)|\s\d+)?|\scopy(\s\d+)?|_copy\d*)$", re.I)


def drop_copy_mark(stem):
    while True:
        shorter = COPY_MARK.sub("", stem).rstrip()
        if shorter == stem or not shorter:
            return stem
        stem = shorter


def is_generic(stem):
    return all(t in STOP or t.isdigit() for t in flat(stem).split())


def free_name(dst, taken=()):
    """dst itself, or 'name (2).ext' and so on if that's taken."""
    if key(dst) not in taken and not os.path.lexists(dst):
        return dst
    stem = dst.name if dst.is_dir() else split_name(dst.name)[0]
    ext = dst.name[len(stem):]
    n = 2
    while True:
        other = dst.with_name(f"{stem} ({n}){ext}")
        if key(other) not in taken and not os.path.lexists(other):
            return other
        n += 1


# ------------------------------------------------------------------- the rules


@dataclass
class Rules:
    lines: list = field(default_factory=list)      # (folder, pattern or function)
    leave: list = field(default_factory=list)      # patterns for names to leave alone
    me: set = field(default_factory=set)           # what you're called

    def left_alone(self, name):
        return any(rx.fullmatch(flat(name)) for rx in self.leave)


def account_name():
    """The name on your account. The first word of it tells your own CVs from other people's."""
    try:
        if WINDOWS:
            buf, size = ctypes.create_unicode_buffer(256), ctypes.c_ulong(256)
            full_name = buf.value if ctypes.windll.secur32.GetUserNameExW(3, buf, ctypes.byref(size)) else ""
            return full_name or os.environ.get("USERNAME", "")
        import pwd
        return pwd.getpwuid(os.getuid()).pw_gecos.split(",")[0]
    except (AttributeError, ImportError, KeyError, OSError):
        return ""


def own_functions():
    """Functions from your rules.py, for anything a pattern can't say. 'def acme(...)' there is @acme here."""
    path = OWN / "rules.py"
    if not path.is_file():
        return {}
    space = {"__name__": "own_rules", "__file__": str(path), "tidy": sys.modules[__name__]}
    try:
        exec(compile(path.read_text(encoding="utf-8"), str(path), "exec"), space)
    except Exception as e:
        sys.exit(f"Nothing has moved. {show(path)} stopped with this:\n  {type(e).__name__}: {e}")
    return {f"@{name}": f for name, f in space.items()
            if callable(f) and not name.startswith("_") and getattr(f, "__module__", "") == "own_rules"}


def read_rules():
    """Your rules, then the built-in ones."""
    functions = {"@cv": cv, "@project": project, "@paper": paper, "@fonts": fonts, "@episode": episode, **own_functions()}
    rules = Rules(me=set(flat(account_name()).split()[:1]))
    own = OWN / "rules.txt"
    try:
        yours = own.read_text(encoding="utf-8-sig") if own.is_file() else ""
    except (OSError, UnicodeError) as e:
        sys.exit(f"Nothing has moved. {show(own)} couldn't be read: {e}")
    builtin = RULES + "".join(f"leave  {name}\n" for name in LEAVE)
    for text, where in ((yours, show(own)), (builtin, "the built-in rules")):
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            try:
                read_rule(line, rules, functions)
            except (ValueError, re.error) as e:
                sys.exit(f"Nothing has moved. This line in {where} doesn't work:\n  {line}\n  because {e}")
    return rules


def read_rule(line, rules, functions):
    parts = re.split(r"\s{2,}|\t", line, maxsplit=1)
    if len(parts) < 2:
        raise ValueError("it needs a folder, two spaces and a pattern")
    folder, pattern = parts[0].rstrip("/"), parts[1].strip()
    if folder.lower() == "leave":
        rules.leave.append(re.compile(".*".join(re.escape(flat(bit)) for bit in pattern.split("*"))))
    elif folder.lower() == "me":
        rules.me.update(w for w in flat(pattern).split() if len(w) > 1)
    else:
        names = folder.split("/")
        if names[0] not in LIBRARY + ("Downloads",):
            raise ValueError("the folder has to start with Documents, Downloads, Music, Pictures or Videos")
        if len(names) < 2 or names[1] == "{month}" or not all(n.strip(". ") for n in names):
            raise ValueError(f"the folder needs a name of its own, like {names[0]}/Recipes")
        if pattern.startswith("@") and pattern not in functions:
            raise ValueError(f"there's no {pattern}")
        rules.lines.append((folder, functions.get(pattern) or re.compile(pattern, re.I)))


class Context:
    """What a rule's function can look at."""

    def __init__(self, dirs, items, rules):
        self.dirs, self.items, self.rules = dirs, items, rules
        self.known = {}

    def path(self, folder):
        """'Documents/Papers' -> where that is on this computer"""
        root, _, rest = folder.partition("/")
        return self.dirs[root] / rest

    def once(self, work, home):
        """work(context, home), done the first time it's needed."""
        if (work, home) not in self.known:
            self.known[work, home] = work(self, home)
        return self.known[work, home]


def place(item, ctx):
    """The folder a rule sends this to, or None when no rule knows it.

    A function gets the thing, its simplified name, the context and the rule's folder. It answers None for
    'not mine', or whatever goes after the folder: '' for the folder itself, '/Jane' for one inside it.
    """
    if item.root == "Music" or (item.is_dir and item.root in SETTLED):
        return None
    text = simple(item.label, item.is_dir)
    for folder, rule in ctx.rules.lines:
        if callable(rule):
            rest = rule(item, text, ctx, ctx.path(folder.replace("/{month}", "")))
            if rest is None:
                continue
            folder += rest
        elif not rule.search(text):
            continue
        return ctx.path(folder.replace("{month}", month(item.when)))
    return None


CV_WORDS = {"cv", "resume", "curriculum"}
NOT_A_NAME = {"ai", "ats", "my", "new", "old", "updated", "final", "template", "your", "the", "a", "draft", "copy",
              "pdf", "vitae"}


def people(ctx, home):
    """First name -> the folder with that person's CVs."""
    others = home / "Other people"
    found = sorted(p.name for p in others.iterdir() if p.is_dir() and p.name.split()) if others.is_dir() else []
    return {name.split()[0].lower(): name for name in found}


def cv(item, text, ctx, home):
    """Yours go straight in; anyone else's go in a folder with their name."""
    words = simple(item.label, True).replace(".", " ").split()
    at = next((n for n, w in enumerate(words) if w in CV_WORDS), None)
    if at is None or item.kind not in ("pdf", "text", "folder"):
        return None
    if ctx.rules.me & set(words):
        return ""
    name = [w for w in words[:at] or words[at + 1:] if w.isalpha() and w not in NOT_A_NAME | CV_WORDS][:2]
    if not name:
        return ""
    return "/Other people/" + ctx.once(people, home).setdefault(name[0], " ".join(w.capitalize() for w in name))


ORDINARY = set("proposal plan report management work file files notes brief timeline budget summary update meeting "
               "gutenberg manager schedule charter scope folder".split())


def project(item, text, ctx, home):
    m = re.match(r"Project[ _-]([A-Z][a-z]{2,})(?=[ _.-])", item.label)
    return f" {m[1]}" if m and m[1].lower() not in ORDINARY else None


PAPER = re.compile(r"^(arxiv|\d{4}\.\d{4,5}(v\d+)?\b|1 s2\.0|s\d{5} \d{3} \d{5}|journal\.p[a-z]{3}\.|10\.\d{4}|"
                   r"20\d\d\.\d\d\.\d\d\.\d{6,}|preprints20\d\d|nihms|pmc\d{5,})| - (19|20)\d\d - |\bet al\b")


def paper(item, text, ctx, home):
    return "" if item.kind == "pdf" and PAPER.search(text) else None


def fonts(item, text, ctx, home):
    kinds = {KINDS.get(split_name(n)[1]) for n in item.inside}
    return "" if "font" in kinds and not kinds & {"audio", "video", "code"} else None


END_MARKS = {"main", "daily", "final", "k", "ig", "yt", "ed", "edit", "copy", "fps", "kdenlive"}
NOT_EPISODE = re.compile(r"\b(backup|i?phone|samsung|tecno|infinix|whatsapp|telegram|camera|dcim|photos?|pictures?|"
                         r"wedding|birthday|convocation|graduation|trip|vacation|drone|dji|album|songs?|music|sounds?|"
                         r"sfx|effects|movies?|series|season|course|tutorial|lectures?|class|games?|assets|pack|"
                         r"templates?|kit|website|app|recordings?)\b| - ")
FILM = re.compile(r"\b(19|20)\d\d\b|\d{3,4}p\b|x26[45]|bluray|brrip|yify|rarbg|web ?dl", re.I)


def title(name, is_dir=False):
    """The words of an episode's name: 'quiet mornings BIG BOLD FINAL.ass' -> ['quiet', 'morning']"""
    stem = fold(name if is_dir else split_name(name)[0])
    stem = re.sub(r"( [A-Z]{2,}){2,}$", "", stem)       # subtitle styles
    out = []
    for w in re.findall(r"[^\W\d_]+", stem.lower()):
        w = re.sub(r"(.)\1{2,}", r"\1", w)              # soooo -> so
        out.append(w[:-1] if len(w) > 3 and w[-1] == "s" and w[-2] != "s" else w)
    while out and out[-1] in END_MARKS:
        out.pop()
    return out


def same_title(a, b):
    """'old harbour town' and 'the old harbour town' are the same episode."""
    short, long = sorted((a, b), key=len)
    if len(short) < 2:
        return bool(short) and short == long
    if len(long) > len(short) + 4 or not any(len(w) >= 4 and w not in STOP for w in short):
        return False
    if len(short) == 2:
        return any(long[n:n + 2] == short for n in range(len(long) - 1))
    rest = iter(long)
    return all(w in rest for w in short)


def episodes(ctx, home):
    """(title, folder) of the ones you already have, and new ones: a video with subtitles,
    or a folder with a voice track and at least as many pictures or clips."""
    found = [(title(p.name, True), p) for p in sorted(home.iterdir()) if p.is_dir()] if home.is_dir() else []

    def add(words, path):
        if words and not any(same_title(words, t) for t, _ in found):
            found.append((words, path))

    folders = [i for i in ctx.items
               if i.is_dir and not i.hold and i.root in ("Downloads", "Desktop") and not is_generic(i.name)]
    loose = [i for i in ctx.items if i.root == "Videos" and not i.is_dir and not i.hold and i.size < 700_000_000
             and not FILM.search(simple(i.label))]
    subs = [title(i.label) for i in loose if i.kind == "subtitle"]
    for v in loose:
        words = title(v.label)
        if v.kind == "video" and any(same_title(words, t) for t in subs):
            own = [f for f in folders if same_title(words, title(f.name, True))]
            add(words, home / (own[0].name if own else split_name(v.label)[0].strip(" ?.")))
    for i in loose:
        styled = re.sub(r"( [A-Z]{2,}){2,}$", "", split_name(i.label)[0])
        if i.kind == "subtitle" and styled != split_name(i.label)[0]:
            add(title(i.label), home / styled.strip(" ?."))
    for f in folders:
        kinds = Counter(KINDS.get(split_name(n)[1]) for n in f.inside)
        text = simple(f.name, True)
        if 0 < kinds["audio"] <= kinds["image"] + kinds["video"] and is_plain(f) \
                and not NOT_EPISODE.search(text) and not FILM.search(text):
            add(title(f.name, True), home / f.name)
    return found


def episode(item, text, ctx, home):
    if item.kind not in ("video", "subtitle", "audio", "image", "folder"):
        return None
    words = title(item.label, item.is_dir)
    hits = [(len(t), path) for t, path in ctx.once(episodes, home) if same_title(words, t)]
    if not hits:
        return None
    path = max(hits, key=lambda h: h[0])[1]
    return "" if item.is_dir and path.name == item.name and not path.exists() else "/" + path.name


# ---------------------------------------------------------- looking at things


@dataclass(eq=False)
class Item:
    path: Path
    root: str
    is_dir: bool
    size: int = 0
    count: int = 1
    when: float = 0      # decides the month
    newest: float = 0    # decides whether it's recent
    arrived: float = 0
    kind: str = "other"
    inside: set = field(default_factory=set)
    code: bool = False
    stub: bool = False   # online only
    away: bool = False   # in one of your main folders, but not one you picked
    hold: str = ""
    edits: list = field(default_factory=list)

    @property
    def name(self):
        return self.path.name

    @property
    def label(self):
        return self.name if self.is_dir else lost_ext(self.name)

    @property
    def stem(self):
        return self.name if self.is_dir else split_name(self.label)[0]

    @property
    def ext(self):
        return "" if self.is_dir else split_name(self.label)[1]


CODE_DIRS = {".git", "node_modules", ".venv", ".claude", ".codex"}
CODE_FILES = {"pyvenv.cfg", "claude.md", "agents.md", "gemini.md", ".git"}
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", ".cache"}
MAC_APPS = {"app", "photoslibrary", "musiclibrary", "tvlibrary", "imovielibrary", "fcpbundle", "aplibrary", "sparsebundle"}

SECRET_EXT = {"pem", "ppk", "kdbx", "asc", "gpg", "ovpn", "crt", "cer", "p12", "pfx", "conf",
              "db", "sqlite", "sqlite3", "env"}
SECRET_NAME = re.compile(r"(^| )(credentials?|client secret|service account|tokens?|recovery codes?|backup codes?|"
                         r"api keys?|id rsa|id ed25519)( |$)")
SECRET_IN = {"json", "txt", "csv", "yaml", "yml", "toml", "ini", ""}
PARTIAL_EXT = {"crdownload", "part", "partial", "download", "opdownload", "aria2", "tmp"}
LAUNCH_EXT = {"desktop", "lnk", "url", "webloc"}


def sane(t):
    return t if 1262304000 < t < NOW + 86400 else 0     # 2010 up to tomorrow


def look_in(item, levels=1000):
    """Size, newest change and tell-tale names of a folder."""
    stack = [(str(item.path), 0)]
    size = files = 0
    newest = 0
    while stack:
        here, depth = stack.pop()
        try:
            entries = list(os.scandir(here))
        except OSError:
            continue
        for e in entries:
            low = e.name.lower()
            if depth < 3:
                item.inside.add(low if depth == 0 else "/" + low)
            try:
                if e.is_dir(follow_symlinks=False):
                    if depth < 3 and low in CODE_DIRS:
                        item.code = True
                    if low not in SKIP_DIRS and depth < levels:
                        stack.append((e.path, depth + 1))
                    continue
                st = e.stat(follow_symlinks=False)
            except OSError:
                continue
            if depth < 3 and low in CODE_FILES:
                item.code = True
            if low.endswith((".kdenlive", ".mlt")):
                item.edits.append(e.path)
            files += 1
            size += st.st_size
            newest = max(newest, sane(st.st_mtime))
    item.size, item.count = size, files
    return newest


def zip_names(path):
    try:
        with zipfile.ZipFile(path) as z:
            names = [n.lower().strip("/").split("/") for n in z.namelist()[:3000]]
    except Exception:
        return set()
    return {("" if len(n) == 1 else "/") + n[-1] for n in names if len(n) <= 3}


MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split()


def date_in_name(name):
    """Screenshots, camera clips and AI images carry their date in the name."""
    m = re.search(r"(?<!\d)(20\d\d)[-_. ]?(0[1-9]|1[0-2])[-_. ]?(0[1-9]|[12]\d|3[01])(?!\d)", name)
    if m:
        y, mo, d = map(int, m.groups())
    else:
        m = re.search(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]* (\d{1,2}),? (20\d\d)\b", name, re.I)
        if not m:
            return 0
        y, mo, d = int(m[3]), MONTHS.index(m[1].lower()) + 1, int(m[2])
    try:
        return sane(datetime(y, mo, d, 12).timestamp())
    except ValueError:
        return 0


def make_item(entry, root, rules):
    path = Path(entry.path)
    item = Item(path, root, entry.is_dir(follow_symlinks=False))
    if entry.is_symlink():
        item.hold = LINKS
        return item
    st = entry.stat(follow_symlinks=False)
    item.size = st.st_size
    item.arrived = sane(born(path, st))
    own = sane(st.st_mtime)
    if item.is_dir:
        item.kind = "folder"
        item.newest = max(look_in(item, 1 if root == "place" else 1000), own)
        item.when = item.newest or item.arrived or NOW
        if MAC and split_name(item.name)[1] in MAC_APPS:
            item.hold = APPS
    else:
        ext = item.ext
        item.stub = online_only(st)
        item.kind = "code" if item.name in ("Dockerfile", "Makefile", "LICENSE") else KINDS.get(ext, "other")
        if ext == "ts" and st.st_size > 5_000_000:
            item.kind = "video"
        if ext == "zip" and not item.stub:
            item.inside = zip_names(path)
        if ext in ("kdenlive", "mlt") and not item.stub:
            item.edits.append(str(path))
        item.newest = own
        item.when = own or item.arrived or NOW
        if item.kind in ("image", "video", "audio"):
            item.when = date_in_name(item.name) or item.when
        if ext in PARTIAL_EXT:
            item.hold = PARTIAL
        elif ext in LAUNCH_EXT:
            item.hold = LAUNCH
        elif ext in SECRET_EXT or (ext in SECRET_IN and SECRET_NAME.search(flat(item.stem))) \
                or (ext == "key" and st.st_size < 65536):
            item.hold = KEYS
        elif item.kind == "other" and root in SETTLED:
            item.hold = UNKNOWN
    if "\n" in item.name or "\r" in item.name or " => " in item.name or item.name != item.name.strip():
        item.hold = ODD
    elif item.is_dir and not os.access(path, os.W_OK):
        item.hold = ROOTED
    elif item.code:
        item.hold = CODE
    if rules.left_alone(item.name):
        item.hold = TOLD
    return item


# ------------------------------------------------- what must not be disturbed


def running_paths():
    """Every file or folder under home that a running program has open, runs from or was started with."""
    found = set()
    if WINDOWS:
        return found            # Windows won't rename a file that's open, so apply finds out by itself
    if MAC:
        out = ask("/usr/sbin/lsof", "-w", "-n", "-P", "-F", "n", "-u", str(os.getuid()), timeout=60)
        found = {line[1:] for line in out.splitlines() if line.startswith("n/")}
    else:
        for pid in os.listdir("/proc") if os.path.isdir("/proc") else ():
            if pid.isdigit() and int(pid) != os.getpid():
                found |= opened_by(f"/proc/{pid}")
    return {key(p) for p in found if p.startswith(str(HOME) + "/")}


def opened_by(base):
    found = set()
    links = [f"{base}/cwd", f"{base}/exe"]
    try:
        links += [f"{base}/fd/{n}" for n in os.listdir(f"{base}/fd")]
    except OSError:
        pass
    for link in links:
        try:
            found.add(os.readlink(link))
        except OSError:
            pass
    try:
        cwd = os.readlink(f"{base}/cwd")
        with open(f"{base}/cmdline", "rb") as f:
            args = f.read(65536).split(b"\0")
    except OSError:
        return found
    for a in args:
        a = os.fsdecode(a)
        if "/" in a and not a.startswith("-") and len(a) < 4000:
            p = os.path.normpath(os.path.join(cwd, a))
            if p.startswith(str(HOME) + "/") and os.path.lexists(p):
                found.add(p)
    return found


def children_of(folder, paths):
    """Names directly inside folder that any of these paths sit in."""
    start = key(folder) + "/"
    return {p[len(start):].split("/", 1)[0] for p in paths if p.startswith(start)}


SHELL = [".bashrc", ".bash_aliases", ".profile", ".bash_profile", ".zshrc", ".zshenv", ".zprofile",
         ".config/fish/config.fish", ".local/bin/*", "bin/*"]
AGENTS = [".claude/*.md", ".claude/*.json", ".claude/projects/*/memory/*.md", ".claude/commands/**/*.md",
          ".claude/agents/**/*.md", ".claude/skills/**/*.md", ".claude/hooks/**/*", ".codex/*.md", ".codex/*.toml",
          ".gemini/*.md", ".gemini/*.json"]


def launchers():
    """Where each system keeps the files that start things."""
    chrome = ("Google/Chrome", "Chromium", "BraveSoftware/Brave-Browser")      # extensions loaded from a folder
    if WINDOWS:
        microsoft = "AppData/Roaming/Microsoft"
        return [f"{microsoft}/Windows/Start Menu/**/*.lnk", f"{microsoft}/Internet Explorer/Quick Launch/**/*.lnk"] + \
            [f"AppData/Local/{b}/User Data/*/*Preferences" for b in chrome + ("Microsoft/Edge",)]
    if MAC:
        return SHELL + ["Library/LaunchAgents/*.plist", "Library/Preferences/com.apple.dock.plist"] + \
            [f"Library/Application Support/{b}/*/*Preferences" for b in chrome + ("Microsoft Edge",)]
    return SHELL + [".config/gtk-3.0/bookmarks", ".config/kdenliverc", ".config/obs-studio/basic/profiles/*/basic.ini",
                    ".local/share/applications/*.desktop", ".config/autostart/*.desktop",
                    ".config/systemd/user/*.service", ".config/systemd/user/*.path", ".config/systemd/user/*.timer",
                    ".config/google-chrome/*/*Preferences", ".config/chromium/*/*Preferences",
                    ".config/BraveSoftware/Brave-Browser/*/*Preferences", ".config/microsoft-edge/*/*Preferences",
                    "snap/chromium/common/chromium/*/*Preferences"]


def reference_files(dirs):
    """Small text files that launch or drive things: (path, is it a launcher or script)."""
    seen = 0
    fixed = [(HOME, pattern) for pattern in launchers() + AGENTS]
    if WINDOWS:
        fixed += [(dirs["Desktop"], "*.lnk"), (dirs["Documents"], "*PowerShell/*.ps1")]
    for top, pattern in fixed:
        try:
            for p in top.glob(pattern):
                if p.is_file() and seen < 8000:
                    seen += 1
                    yield p, True
        except OSError:
            pass
    # your own tool folders that sit straight in home, such as ~/my-bot
    skip = {key(d) for d in dirs.values()}
    skip |= {key(HOME / n) for n in ("snap", "AppData", "Library", "Applications", "Public")}
    scripts = {"sh", "bash", "py", "js", "mjs", "ts", "json", "toml", "yaml", "yml", "cfg", "ini", "env", "bat", "cmd",
               "ps1", ""}
    queue = deque((e.path, 0) for e in sorted(os.scandir(HOME), key=lambda e: e.name)
                  if e.is_dir(follow_symlinks=False) and not hidden(e)
                  and key(Path(e.path)) not in skip and not synced(Path(e.name)))
    while queue and seen < 8000:
        here, depth = queue.popleft()
        try:
            entries = list(os.scandir(here))
        except OSError:
            continue
        for e in entries:
            if e.is_symlink():
                continue
            if e.is_dir():
                if depth < 4 and e.name not in SKIP_DIRS:
                    queue.append((e.path, depth + 1))
                continue
            ext = split_name(e.name)[1]
            strong = ext in scripts or e.name.upper() in ("CLAUDE.MD", "AGENTS.MD", "GEMINI.MD")
            if strong or ext in ("md", "txt"):
                seen += 1
                yield Path(e.path), strong


def read_text(path):
    """What a file says, whichever way it's written."""
    data = path.read_bytes()
    if path.suffix.lower() == ".lnk":       # a Windows shortcut has its target in there both ways
        return "\n".join(data[n:].decode("utf-16-le", "ignore") for n in (0, 1)) + data.decode("latin-1")
    if path.suffix == ".plist":
        try:
            return repr(plistlib.loads(data))
        except Exception:
            pass        # not a proper one, so take it as it is
    return data.decode("utf-16" if data[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8", "ignore")


def other_references():
    """Things that start programs or show pictures without a file of their own to read."""
    if WINDOWS:
        yield ask("reg", "query", r"HKCU\Software\Microsoft\Windows\CurrentVersion\Run")
        yield ask("reg", "query", r"HKCU\Control Panel\Desktop", "/v", "WallPaper")
        yield ask("schtasks", "/query", "/xml", timeout=30)
        yield ask("powershell", "-NoProfile", "-Command", "(Get-CimInstance Win32_Process).CommandLine", timeout=30)
        return
    yield ask("crontab", "-l")
    if MAC:
        yield ask("ps", "-xo", "command=")
    else:
        for area, name in (("background", "picture-uri"), ("background", "picture-uri-dark"), ("screensaver", "picture-uri")):
            yield ask("gsettings", "get", f"org.gnome.desktop.{area}", name, timeout=5)      # your wallpaper


def as_written(text):
    """Paths in text, all written the same way."""
    return re.sub(r"\\+", "/", text).lower() if WINDOWS else text


def pointed_at(items, dirs):
    """Items that one of those files mentions by path."""
    if not items:
        return set()
    home = as_written(HOME.as_posix())
    forms = {}
    for root in {i.path.parent for i in items}:
        root = as_written(root.as_posix())
        forms[root] = forms[quote(root, safe="/:")] = root
        if root.startswith(home):
            for lead in ("~", "$HOME", "${HOME}", "%h", "%USERPROFILE%", "$env:USERPROFILE"):
                forms[as_written(lead) + root[len(home):]] = root
    rx = re.compile("(" + "|".join(re.escape(f) for f in sorted(forms, key=len, reverse=True)) +
                    r")/(?=([^\n\"]{1,300}))")
    mentions = defaultdict(list)     # (folder, first letters) -> [(rest of the line, strong)]

    def scan(text, strong):
        for m in rx.finditer(as_written(text)):
            tail = m[2].replace("\\ ", " ")
            if "%" in tail:
                tail = unquote(tail)
            mentions[forms[m[1]], tail[:2]].append((tail, strong))

    for text in () if MADE_UP else other_references():
        scan(text, True)
    for path, strong in reference_files(dirs):
        try:
            if path.stat().st_size <= (20_000_000 if path.name.endswith("Preferences") else 512_000):
                scan(read_text(path), strong)
        except (OSError, ValueError):
            pass
    after = re.compile(r"$|[/'`,;:)\]}<>|&*\s\0]|\.(\s|$)")
    hit = set()
    for i in items:
        name = as_written(i.name)
        for tail, strong in mentions.get((as_written(i.path.parent.as_posix()), name[:2]), ()):
            if (strong or i.is_dir) and tail.startswith(name) and after.match(tail, len(name)):
                hit.add(i)
                break
    return hit


def project_clips(items):
    """Files used by Kdenlive and Shotcut projects: (still being worked on, older)."""
    active, older = set(), set()
    for item in items:
        for project_file in item.edits:
            try:
                st = os.stat(project_file)
                if st.st_size > 80_000_000 or online_only(st):
                    continue
                text = Path(project_file).read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            clips = older
            if NOW - st.st_mtime <= EDIT_DAYS * 86400:
                clips = active
                clips.add(key(Path(project_file)))
            m = re.search(r'<mlt\b[^>]*\broot="([^"]*)"', text)
            base = html.unescape(m[1]) if m and m[1] else os.path.dirname(project_file)
            for r in re.findall(r'<property name="(?:resource|kdenlive:originalurl|warp_resource)">([^<]+)<', text):
                r = re.sub(r"^-?[\d.]+:(?=/|[A-Za-z]:)", "", html.unescape(r).strip())
                clips.add(key(Path(os.path.normpath(os.path.join(base, r)))))
    return active, older


def protect(runs, clips, days, dirs):
    """Fill in why an item stays put. First reason wins."""
    everything = [i for _, items in runs for i in items]
    parents = {i.path.parent for i in everything}
    busy = running_paths()
    open_now = {p: children_of(p, busy) for p in parents}
    in_edit = {p: children_of(p, clips) for p in parents}
    try:
        sessions = os.listdir(HOME / ".claude/projects")
    except OSError:
        sessions = []
    used = pointed_at([i for i in everything if not i.hold], dirs)
    for _, items in runs:
        # After a restore or a fresh install every file "arrived" at once, so arrival says nothing.
        # The same goes for another folder you pick, which is often a pile of old files you've just copied over.
        old = [i for i in items if not i.is_dir and i.newest and NOW - i.newest > days * 86400]
        fresh = [i for i in old if NOW - i.arrived <= days * 86400]
        trust_arrival = (len(fresh) < 50 or len(fresh) < len(old) / 2) and not any(i.root == "place" for i in items)
        for i in items:
            if i.hold:
                continue
            code_name = re.sub(r"[^A-Za-z0-9]", "-", str(i.path))
            if i.is_dir and any(s == code_name or s.startswith(code_name + "-") for s in sessions):
                i.hold = CODE
            elif i in used:
                i.hold = USED
            elif key(i.name) in open_now[i.path.parent]:
                i.hold = OPEN
            elif key(i.name) in in_edit[i.path.parent]:
                i.hold = CLIPS.format(EDIT_DAYS)
            elif NOW - max(i.newest, i.arrived if trust_arrival else 0) <= days * 86400:
                i.hold = RECENT.format(days)
            elif i.is_dir and (os.path.ismount(i.path) or drive(i.path) != drive(i.path.parent)):
                i.hold = DRIVE


# --------------------------------------------------------------- the grouping


@dataclass(eq=False)
class Unit:
    """Things that share a name and travel together: clip.mp4 + clip.srt, foo.zip + foo/, report (1).pdf."""
    items: list
    kind: str = "other"
    lead: Item = None
    base: Path = None
    monthly: bool = False
    under: str = ""        # extra folder, for saved web pages
    ruled: bool = False    # a rule placed it
    copies: set = field(default_factory=set)

    @property
    def active(self):
        return [i for i in self.items if not i.hold]

    def pick_lead(self):
        self.lead = min(self.active or self.items, key=lambda i: (LEAD.index(i.kind), i.name))
        self.kind = self.lead.kind


def make_units(items):
    pages = {(i.path.parent, i.stem.lower()) for i in items if not i.is_dir and i.name.lower().endswith((".html", ".htm"))}
    groups = defaultdict(list)
    for n, i in enumerate(items):
        stem = i.stem
        page = False
        if i.is_dir and stem.lower().endswith("_files") and (i.path.parent, stem[:-6].lower()) in pages:
            stem, page = stem[:-6], True
        elif is_generic(drop_copy_mark(stem)):
            stem = f"{stem}\0{n}"        # 'image (1).png' has nothing to do with 'image (2).png'
        groups[(i.path.parent, drop_copy_mark(stem).lower())].append((stem.lower(), page, i))
    units = []
    for members in groups.values():
        unit = Unit([i for _, _, i in members])
        by_stem = defaultdict(list)
        for stem, _, i in members:
            by_stem[stem].append(i)
        for same in by_stem.values():
            if len(same) > 1 and any(i.hold for i in same):
                for i in same:
                    i.hold = i.hold or WITH
        if any(page for _, page, _ in members):
            unit.kind = "webpage"
            unit.lead = next(i for _, page, i in members if page)
            unit.under = unit.lead.name[:-6]
        else:
            unit.pick_lead()
        units.append(unit)
    return units


def digest(path):
    h = hashlib.blake2b()
    with open(path, "rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.digest()


def find_copies(units):
    """Same name, same size, same bytes: keep one, set the others aside."""
    same = defaultdict(list)
    for u in units:
        for i in u.items:
            if not i.is_dir and i.size >= 1024 and not i.stub and i.hold not in (LINKS, PARTIAL):
                same[(drop_copy_mark(i.stem).lower(), i.ext, i.size)].append((u, i))
    groups = [g for g in same.values() if len(g) > 1]
    if groups:
        total = sum(i.size for g in groups for _, i in g)
        print(f"Comparing {many(sum(map(len, groups)), 'file')} that look like copies ({human(total)})...")
    for g in groups:
        by_bytes = defaultdict(list)
        for u, i in g:
            try:
                by_bytes[digest(i.path)].append((u, i))
            except OSError:
                pass
        for twins in by_bytes.values():
            twins.sort(key=lambda t: (not t[1].hold, t[1].root not in SETTLED,
                                      drop_copy_mark(t[1].stem) != t[1].stem, t[1].arrived or t[1].newest))
            for u, i in twins[1:]:
                if not i.hold:
                    u.copies.add(i)


def family(name):
    """The leading words of a name that mean something: 'wedding-list v2.pdf' -> ('wedding', 'list')"""
    out = []
    for t in flat(split_caps(name)).split():
        if any(c.isdigit() for c in t):
            break
        out.append(t)
    while out and out[-1] in STOP:
        out.pop()
    return tuple(out)


def telling(words):
    strong = [w for w in words if w not in STOP and len(w) >= 4]
    return bool(strong) and (len(words) >= 2 or len(words[0]) >= 5)


NOT_PLAIN = {"package.json", "pyproject.toml", "requirements.txt", "setup.py", "dockerfile", "docker-compose.yml",
             "makefile", "index.html", "manifest.json", "cmakelists.txt", "go.mod", "cargo.toml"}


def is_plain(f):
    """An ordinary folder that other things can go into, not a website, an app or a bundle."""
    bundle = MAC and re.search(r"\.[A-Za-z][A-Za-z0-9]{2,}$", f.name)       # 'Song.band' looks like a file but is a folder
    return f.is_dir and not f.code and not bundle and not (f.inside & NOT_PLAIN) \
        and (not f.hold or ((f.hold == ELSEWHERE or f.hold.startswith("changed in the last")) and f.root in SETTLED))


def usable(path, items_by_path):
    """Don't drop files into a folder that's really a code project."""
    known = items_by_path.get(path)
    if path.is_dir() and ((known and known.code) or (path / ".git").exists()):
        return path.with_name(path.name + " files")
    return path


def group(units, dirs, items, rules):
    items_by_path = {i.path: i for i in items}
    folders = [i for i in items if i.is_dir and not i.code]

    # 1. The rules.
    ctx = Context(dirs, items, rules)
    for u in units:
        if u.active and u.kind != "webpage":
            u.base = place(u.lead, ctx)
            u.ruled = u.base is not None

    # 2. Loose files named exactly like a folder go inside it (a zip just stays beside it),
    #    and so do folders and files whose name starts with that folder's name.
    children = defaultdict(list)
    for u in list(units):
        f = next((i for i in u.items if is_plain(i)), None)
        rest = [i for i in u.items if i is not f]
        if f and u.kind != "webpage" and any(i.kind not in ("archive", "folder") and not i.hold for i in rest):
            named = Unit(rest, copies=u.copies)
            named.pick_lead()
            units.append(named)
            u.items = [f]
            u.pick_lead()
            u.base, named.base = place(f, ctx), place(named.lead, ctx)
            u.ruled = u.base is not None
            if named.base is None and u.ruled:
                named.base = u.base / f.name
            named.ruled = named.base is not None
            if not named.ruled:
                children[f].append(named)
    unit_of = {i: u for u in units for i in u.items}
    placed = {u for us in children.values() for u in us}

    parents = []
    for f in folders:
        words = family(f.name)
        if telling(words) and is_plain(f) and not unit_of[f].ruled:
            parents.append((len(words), f.root not in SETTLED, drop_copy_mark(f.name) != f.name, -f.count, f.name,
                            words, f))
    parents.sort(key=lambda t: t[:5])
    rank = {t[-1]: n for n, t in enumerate(parents)}
    nested = set()
    for u in units:
        if u.ruled or u in placed or not u.active or u.kind == "webpage" \
                or (u.lead.is_dir and u.lead.root in SETTLED):
            continue
        words = family(u.lead.stem)
        limit = min((rank[i] for i in u.items if i in rank), default=len(parents))
        for *_, theirs, f in parents[:limit]:
            if words[:len(theirs)] == theirs:
                children[f].append(u)
                nested.update(u.items)
                break
    first = {}      # folders that move to become a home, before anything goes into them
    for f, us in children.items():
        if f in nested:
            continue
        if f.root in SETTLED:
            base = f.path
        else:
            kinds = Counter(BINS[i.kind][0] for u in us for i in u.active if i.kind != "folder")
            best = kinds.most_common(1)[0][0] if kinds else "Documents"
            base = free_name(dirs[best if best in LIBRARY else "Documents"] / f.name)
            first[f] = base
        for u in us:
            u.base = base
    for f, us in children.items():
        if f in nested:
            for u in us:
                u.base = unit_of[f].base

    # 3. Everything else: by where it came from, by shared name, then by type.
    pool = {}
    for u in units:
        if not u.active or u.base:
            continue
        lead = u.lead
        if any(i.is_dir and i.root in SETTLED for i in u.items):
            continue        # a folder that's already filed, and whatever shares its name
        elif lead in first:
            u.base = first[lead]        # its zip goes in with it
        elif u.kind == "folder":
            u.base, u.monthly = dirs[BINS["folder"][0]] / BINS["folder"][1], True
        else:
            name = flat(lead.stem)
            for kind, rx, (root, folder, monthly) in SOURCES:
                if kind == u.kind and re.search(rx, name):
                    u.base, u.monthly = dirs[root] / folder, monthly
                    break
            else:
                pool[u] = family(lead.stem) if u.kind != "webpage" else ()

    for size in (2, 1):
        shared = defaultdict(list)
        for u, words in pool.items():
            if not u.base and len(words) >= size and telling(words[:size]) and not set(words[:size]) <= VAGUE:
                shared[words[:size]].append(u)
        for words, us in sorted(shared.items(), key=lambda t: (-len(t[1]), t[0])):
            if len(us) < 4:
                continue
            common = list(os.path.commonprefix([pool[u] for u in us]))
            while common and common[-1] in STOP:
                common.pop()
            kinds = Counter(BINS[u.kind][0] for u in us)
            best = kinds.most_common(1)[0][0]
            root = dirs[best if best in LIBRARY else "Documents"]
            name = " ".join(common or words)
            base = usable(root / (name[0].upper() + name[1:]), items_by_path)
            for u in us:
                u.base, u.monthly = base, True
    for u in pool:
        if not u.base and not (u.kind == "audio" and u.lead.root == "Music"):
            root, folder, u.monthly = BINS[u.kind]
            u.base = dirs[root] / folder
    return first


# ------------------------------------------------------------- where to tidy

# Folders that computers run from. Nothing is ever moved in or out of these.
SYSTEM = ("/Applications", "/Library", "/System", "/bin", "/boot", "/cores", "/dev", "/etc", "/lib", "/lib32", "/lib64",
          "/libx32", "/opt", "/private", "/proc", "/root", "/run", "/sbin", "/snap", "/srv", "/sys", "/tmp", "/usr", "/var")
WINDOWS_OWN = {"windows", "program files", "program files (x86)", "programdata", "system volume information",
               "$recycle.bin", "recovery", "perflogs", "msocache"}
PROGRAMS = {"snap", "appdata", "library", "applications"}       # and these ones in your home folder
PROJECT = CODE_DIRS | CODE_FILES | {"package.json", "pyproject.toml", "cargo.toml", "go.mod"}

DUMPS = {"downloads", "desktop", "unsorted", "to sort", "misc", "stuff", "dump", "new folder"}
FAMILY = {"pdf": "papers", "text": "papers", "sheet": "papers", "slides": "papers", "book": "papers",
          "image": "media", "video": "media", "audio": "media", "subtitle": "media",
          "archive": "downloads", "installer": "downloads"}
OWN_FILES = re.compile(r"tidy(-plan.*\.txt|( \(\d+\))?\.py)")


@dataclass
class Place:
    name: str       # 'Downloads' and so on for your main folders, 'home', or 'place' for any other folder
    path: Path
    count: int = 0
    size: int = 0


def off_limits(path):
    """Why nothing should be moved in or out of here, or '' if it's fine."""
    at_home = path == HOME or HOME in path.parents
    parts = [p.lower() for p in (path.relative_to(HOME) if at_home else path).parts]
    if any(p.startswith(".") for p in parts):
        return "hidden folders belong to programs"
    if at_home:
        return "programs keep their own files there" if parts and parts[0] in PROGRAMS else ""
    s = key(path).rstrip("/") + "/"
    system = s == "/" or any(s.startswith(key(top) + "/") for top in SYSTEM) and not s.startswith("/run/media/")
    return "it's part of the system" if system or WINDOWS_OWN & set(parts) else ""


def names_in(folder):
    try:
        return os.listdir(folder)
    except OSError:
        return []


def has_any(folder, marks):
    return any(n.lower() in marks for n in names_in(folder))


def runs_a_computer(folder):
    """True for the top of a disk that a computer starts from."""
    names = {n.lower() for n in names_in(folder)}
    return any(marks <= names for marks in ({"windows", "program files"}, {"etc", "usr"}, {"system", "library", "applications"}))


def in_project(folder):
    """True if a folder is a code project or somewhere inside one."""
    for p in (folder, *folder.parents):
        if p == HOME or os.path.ismount(p):
            return False
        if has_any(p, PROJECT):
            return True
    return False


def drives():
    """Other disks that are plugged in."""
    if MADE_UP:
        return []
    if WINDOWS:
        kernel = ctypes.windll.kernel32
        letters = [f"{chr(65 + n)}:\\" for n in range(26) if kernel.GetLogicalDrives() >> n & 1]
        return [Path(d) for d in letters if kernel.GetDriveTypeW(d) in (2, 3)]      # USB sticks and hard disks
    if MAC:
        return [Path("/Volumes", n) for n in sorted(names_in("/Volumes")) if not Path("/Volumes", n).is_symlink()]
    found = []
    not_disks = {"nfs", "nfs4", "cifs", "smb3", "9p", "drvfs", "autofs", "squashfs", "iso9660", "tmpfs", "overlay"}
    try:
        lines = Path("/proc/mounts").read_text(errors="replace").splitlines()
    except OSError:
        return found
    for line in lines:
        where, kind = line.split(" ")[1:3]
        where = re.sub(r"\\(\d{3})", lambda m: chr(int(m[1], 8)), where)       # spaces are written \040 there
        if where.startswith(("/media/", "/run/media/", "/mnt/")) and kind not in not_disks and not kind.startswith("fuse."):
            found.append(Path(where))
    return found


def messy(files):
    """True for a pile of different things, going by the names. Not for an album, a film's folder or a project."""
    kinds = Counter(KINDS.get(split_name(e.name)[1], "other") for e in files)
    families = Counter()
    for kind, n in kinds.items():
        families[FAMILY.get(kind, "")] += n
    del families[""]
    total = sum(families.values())
    mixed = len(families) > 1 and families.most_common(2)[1][1] >= max(3, total * .15)
    return mixed and total >= 25 and total >= len(files) * .7 and not kinds["edit"]


def listing(folder):
    try:
        return sorted(os.scandir(folder), key=lambda e: e.name)
    except PermissionError:
        where = "\nOn a Mac, allow it in System Settings > Privacy & Security > Files and Folders, then try again." if MAC else ""
        sys.exit(f"Nothing has moved. This isn't allowed to look inside {show(folder)}.{where}")


def tidy_bins(dirs, rules):
    """Folders this script fills, so it never sorts them again."""
    names = [b[:2] for b in BINS.values()] + [s[2][:2] for s in SOURCES] + [COPIES] + [("Downloads", n) for n in LIBRARY]
    names += [folder.split("/")[:2] for folder, rule in rules.lines if rule is not project]
    done = {key(dirs[root] / folder) for root, folder in names}
    if dirs["Documents"].is_dir():
        done |= {key(p) for p in dirs["Documents"].iterdir() if p.is_dir() and p.name.startswith("Project ")}
    return done


def not_filed(folder, dirs, rules):
    """Everything lying in a folder, apart from what's hidden, already sorted or part of this script."""
    done = tidy_bins(dirs, rules) | {key(d) for d in dirs.values()}
    here = key(Path(os.path.realpath(__file__))) + "/"
    return [e for e in listing(folder) if not hidden(e) and not OWN_FILES.fullmatch(e.name)
            and key(Path(e.path)) not in done and not here.startswith(key(Path(os.path.realpath(e.path))) + "/")]


def lying_around(dirs, rules):
    """(entry, main folder) for everything that isn't filed yet in your main folders."""
    dirs_open = {n: d for n, d in dirs.items() if d.is_dir() and not rules.left_alone(n) and not rules.left_alone(d.name)}
    found = [(e, root) for root, folder in dirs_open.items() for e in not_filed(folder, dirs, rules)]
    # screenshots and screencasts pile up loose in these two
    for root, folder in (("Pictures", "Screenshots"), ("Videos", "Screencasts")):
        inner = dirs[root] / folder
        if root in dirs_open and inner.is_dir() and not inner.is_symlink():
            found += [(e, f"{root}/{folder}") for e in listing(inner) if e.is_file(follow_symlinks=False) and not hidden(e)]
    # loose files sitting straight in home; folders there are never touched
    found += [(e, "home") for e in listing(HOME) if e.is_file(follow_symlinks=False) and not hidden(e)
              and KINDS.get(split_name(e.name)[1], "other") not in ("code", "other", "edit")]
    return found


def inside(folder):
    """The same layout as at home, all in one folder: its pictures go in a Pictures folder in there, and so on."""
    return {"Downloads": folder, **{n: folder / n for n in ("Desktop", *LIBRARY)}}


def make_items(found, rules):
    items = []
    for e, root in found:
        try:
            items.append(make_item(e, root, rules))
        except OSError:
            pass        # gone while we were looking, or not ours to look at
    return items


def piles(dirs, rules):
    """Other folders, at home and on other disks, that are a pile of different things. The fullest come first."""
    found = []
    done = {key(d) for d in dirs.values()} | {key(HOME)}
    skip = PROGRAMS | WINDOWS_OWN | SKIP_DIRS | {"users", "lost+found", "public"}
    stop = time.time() + 8      # a big slow disk shouldn't keep anyone waiting
    for top in (HOME, *drives()):
        queue = deque([(top, 0)])
        while queue and time.time() < stop:
            here, level = queue.popleft()
            try:
                entries = [e for e in os.scandir(here) if not hidden(e)]
            except OSError:
                continue
            if here != HOME:
                if has_any(here, CODE_DIRS | CODE_FILES | NOT_PLAIN) or not os.access(here, os.W_OK):
                    continue
                files = [e for e in entries if e.is_file(follow_symlinks=False)]
                known = sum(KINDS.get(split_name(e.name)[1], "other") in FAMILY for e in files)
                if messy(files) or known >= 5 and (here.name.lower() in DUMPS or level == 0 and not runs_a_computer(here)):
                    found.append((len(files), here))
            for e in entries if level < 3 else ():
                low = e.name.lower()
                if e.is_dir(follow_symlinks=False) and low not in skip and not low.endswith("_files") \
                        and split_name(low)[1] not in MAC_APPS and key(Path(e.path)) not in done \
                        and not rules.left_alone(e.name) and not os.path.ismount(e.path):
                    queue.append((Path(e.path), level + 1))
    found.sort(key=lambda t: -t[0])
    return [path for _, path in found[:12]]


def tally(moves, dirs, others):
    """How much would move out of each place, leaving out the ones where nothing would."""
    places = {**{dirs.get(n, HOME): Place(n, dirs.get(n, HOME)) for n in (*dirs, "home")}, **{p: Place("place", p) for p in others}}
    inner = {dirs["Pictures"] / "Screenshots": dirs["Pictures"], dirs["Videos"] / "Screencasts": dirs["Videos"]}
    for src, _, size in moves:
        place = places[inner.get(src.parent, src.parent)]
        place.count += 1
        place.size += size
    return [p for p in places.values() if p.count]


def named(word, dirs, rules):
    """The place somebody means by 'downloads', '~/Old laptop' or 'D:/Stuff'."""
    names = {**{n.lower(): n for n in dirs}, "home": "home", "~": "home"}
    name = names.get(word.lower().rstrip("/\\"))
    if name:
        return Place(name, dirs.get(name, HOME))
    path = Path(os.path.realpath(os.path.abspath(full(word))))
    if not path.exists():
        raise ValueError(f"there's no folder called {word}")
    if not path.is_dir():
        raise ValueError(f"{show(path)} is a file, not a folder")
    for name, folder in (*dirs.items(), ("home", HOME)):
        if key(path) == key(Path(os.path.realpath(folder))):
            return Place(name, path)
    if off_limits(path):
        raise ValueError(f"{show(path)} stays as it is, because {off_limits(path)}")
    if runs_a_computer(path):
        raise ValueError(f"a computer starts from {show(path)}, so pick a folder on it instead")
    if in_project(path):
        raise ValueError(f"{show(path)} is part of a code project, and moving its files would break it")
    if any((key(path) + "/").startswith(b + "/") for b in tidy_bins(dirs, rules)):
        raise ValueError(f"{show(path)} is one this script fills, so it's sorted already")
    if not os.access(path, os.W_OK):
        raise ValueError(f"you're not allowed to move things in {show(path)}")
    return Place("place", path)


def pick(text, places, dirs, rules):
    """'1 3', '2-4', 'all', '~/Old laptop' or a mix of them -> the places"""
    whole = text.strip().strip("'\"")
    if whole.lower() in ("", "all"):
        return places
    if not re.fullmatch(r"[\d ,-]+", whole) and full(whole).is_dir():
        return [named(whole, dirs, rules)]      # a path with spaces and no quotes
    if WINDOWS:
        words = [w.strip("'\"") for w in re.findall(r'"[^"]+"|[^\s,]+', text)]
    else:
        lex = shlex.shlex(text, posix=True)
        lex.whitespace += ","
        lex.whitespace_split, lex.commenters = True, ""
        words = list(lex)
    chosen = []
    for word in words:
        numbers = re.fullmatch(r"(\d+)(?:-(\d+))?", word)
        if not numbers:
            chosen.append(named(word, dirs, rules))
            continue
        first, last = int(numbers[1]), int(numbers[2] or numbers[1])
        if not 1 <= first <= last <= len(places):
            raise ValueError(f"there's no {word} in the list")
        chosen += places[first - 1:last]
    return chosen


def talking():
    """True when there's somebody at the keyboard to ask."""
    return sys.stdin is not None and sys.stdin.isatty() and sys.stdout.isatty()


def answer(question):
    """What you type, or None if nobody does."""
    try:
        return input(question).strip()
    except EOFError:
        print()
        return None


def split(chosen):
    """(which of your main folders, which other folders)"""
    return {p.name for p in chosen if p.name != "place"}, list(dict.fromkeys(p.path for p in chosen if p.name == "place"))


def ask_where(places, dirs, rules):
    """The places you pick from the list, or none of them if you'd rather stop."""
    print()
    width = max([len(clean(show(p.path))) for p in places] + [20]) + 2
    for n, p in enumerate(places, 1):
        note = "your home folder, loose files only" if p.name == "home" else \
            "another drive" if drive(p.path) != drive(HOME) else ""
        print(f"{n:>4}  {clean(show(p.path)):<{width}} {many(p.count, 'thing'):>14} {human(p.size):>9}   {note}".rstrip())
    if places:
        question = "\nWhich ones? Type their numbers, or any other folder, or press Enter for all: "
    else:
        question = "Type a folder to tidy it anyway, or press Enter to stop: "
    while True:
        text = answer(question)
        if text is None:
            return places
        if text.lower() in ("q", "quit", "no", "none"):
            return []
        try:
            return pick(text, places, dirs, rules)
        except ValueError as e:
            question = f"Sorry, {e}.\nWhich ones? "


# ----------------------------------------------------------------- the plan


def command(word):
    """What to type, for this computer."""
    me = Path(sys.argv[0]).resolve()
    if WINDOWS:
        path = me.name if me.parent == Path.cwd() else str(me)
        return f"{'py' if shutil.which('py') else 'python'} " + (f'"{path}"' if " " in path else path) + f" {word}"
    s = show(me)
    return f"python3 {'~/' + shlex.quote(s[2:]) if s.startswith('~/') else shlex.quote(s)} {word}"


def same_disk(to, src, dirs):
    """A thing can't go to another disk without being copied and deleted, so it gets the same folder inside Downloads."""
    if drive(src.parent) == drive(to):
        return to
    root = max((n for n in dirs if dirs[n] in to.parents), key=lambda n: len(dirs[n].parts), default="")
    if root and drive(dirs["Downloads"]) == drive(src.parent):
        return dirs["Downloads"] / root / to.relative_to(dirs[root])
    return None


def plan(days, wanted=(), last_question=False):
    """Works out every move and writes the list. Gives back how many there are."""
    dirs = user_dirs()
    for p in plan_files(dirs):
        if changed_by_hand(p):
            sys.exit(f"{show(p)} has changes in it that you haven't used yet. Use it first:\n\n  {command('apply')}\n\n"
                     "Or delete it, then run plan again.")
    rules = read_rules()
    main, others = {*dirs, "home"}, []
    asking = not wanted and talking()
    if asking or [w.lower() for w in wanted] == ["all"]:
        print("Looking for places that need tidying...")
        others = piles(dirs, rules)
    else:
        if wanted:
            try:
                main, others = split([named(w, dirs, rules) for w in wanted])
            except ValueError as e:
                sys.exit(f"Nothing has moved: {e}.")
        print("Looking through your folders...")
    runs, edited = look(main, others, dirs, rules, days)
    if asking:
        places = tally(all_moves(runs, rules, compare=False), dirs, others)
        if not places:
            report([], runs, dirs, days, last_question)
        chosen = ask_where(places, dirs, rules)
        if not chosen:
            if places:
                print("Nothing has moved.")
            sys.exit()
        main, picked = split(chosen)
        more, older = look(set(), [p for p in picked if p not in others], dirs, rules, days)
        edited |= older
        runs = [(layout, items) for layout, items in runs if (main if layout is dirs else layout["Downloads"] in picked)] + more
        for layout, items in runs:
            if layout is dirs:
                narrow(items, main, picked)
    moves = all_moves(runs, rules)
    report(moves, runs, dirs, days, last_question)
    lost = len({key(a) for a, _, _ in moves} & edited)
    if lost:
        print(f"\n  {many(lost, 'clip')} in this plan {'belongs' if lost == 1 else 'belong'} to video projects you haven't "
              f"saved in {EDIT_DAYS} days.\n  If you open one of those later, it'll ask where the clip went, so point it at "
              "the new folder.")
    return len(moves)


def look(main, others, dirs, rules, days):
    """What's lying in each place, with a reason on everything that stays: [(where things go, what's there)].
    The second half is the clips from older video projects."""
    runs = []
    if main:
        items = make_items(lying_around(dirs, rules), rules)
        narrow(items, main, others)
        runs.append((dirs, items))
    for p in others:
        layout = inside(p)
        runs.append((layout, make_items([(e, "place") for e in not_filed(p, layout, rules)], rules)))
    if not runs:
        return [], set()
    editing, edited = project_clips([i for _, items in runs for i in items])
    protect(runs, editing, days, dirs)
    return runs, edited


def narrow(items, main, others):
    """Leaves out your main folders that weren't picked. What's in them only counts as somewhere to put things."""
    for i in items:
        i.away = i.root.split("/")[0] not in main
        if i.away:
            i.hold = i.hold or ELSEWHERE
        elif any(i.path == p or i.path in p.parents for p in others):
            i.hold = PICKED


def all_moves(runs, rules, compare=True):
    taken = set()
    return [m for layout, items in runs for m in sort_out(layout, items, rules, taken, compare)]


def report(moves, runs, dirs, days, last_question):
    items = [i for _, items in runs for i in items if not i.away]
    write_plan(moves, items, dirs)
    print_plan(moves, items, runs, dirs, days, last_question)


def sort_out(dirs, items, rules, taken, compare):
    """The moves for one layout: your main folders together, or one other folder. Each is (from, to, size)."""
    units = make_units(items)
    if compare:
        find_copies(units)
    inner = {dirs["Pictures"] / "Screenshots": "Pictures/Screenshots", dirs["Videos"] / "Screencasts": "Videos/Screencasts"}
    shots = [u for u in units if u.lead.root in inner.values()]
    for u in shots:
        u.base, u.monthly = u.lead.path.parent, True
    units = [u for u in units if u.lead.root not in inner.values()]
    first = group(units, dirs, items, rules)
    units += shots
    bases = {u.base for u in units if u.active and u.base}
    if any(i.root == "place" for i in items) and len(bases) == 1:
        top = bases.pop().relative_to(dirs["Downloads"]).parts[0]
        if not (dirs["Downloads"] / top).exists():      # one kind of thing, like an album, so it's sorted already
            for u in units:
                u.base = None

    load = Counter()
    for u in units:
        if u.base:
            load[u.base] += len([i for i in u.active if i not in u.copies and i.path.parent != u.base])
    by_month = {}
    for base in load:
        there = [n for n in os.listdir(base) if not n.startswith(".")] if base.is_dir() else []
        by_month[base] = any(re.fullmatch(r"20\d\d-\d\d", n) for n in there) or load[base] + len(there) > MONTHS_ABOVE

    moves = []

    def send(item, to):
        to = same_disk(to, item.path, dirs)
        if to is None:
            item.hold = DRIVE
        elif to != item.path and item.path not in to.parents:
            to = free_name(to, taken)
            if WINDOWS and len(str(to)) > 259:
                item.hold = LONG
                return
            taken.add(key(to))
            moves.append((item.path, to, item.size))

    for f, base in first.items():
        send(f, base)
    for u in sorted(units, key=lambda u: u.lead.root not in LIBRARY):
        for i in u.active:
            if i in first or not (u.base or i in u.copies):
                continue
            if i in u.copies:
                to = dirs[COPIES[0]] / COPIES[1]
            else:
                to = u.base
                if u.monthly and by_month.get(u.base):
                    to = to / month(u.lead.when)
                if u.under:
                    to = to / u.under
            send(i, to / i.label)
    return moves


def plan_files(dirs):
    """A plan saved from a browser lands as 'tidy-plan (1).txt', so that counts too."""
    return [p for p in dirs["Downloads"].glob("tidy-plan*.txt") if re.fullmatch(r"tidy-plan( ?\(\d+\))?\.txt", p.name)]


SEAL = "# Leave this line, it's how the script can tell if you've changed anything: "


def seal(text):
    return hashlib.blake2b(text.encode("utf-8", "surrogateescape"), digest_size=8).hexdigest()


def changed_by_hand(path):
    text = path.read_text(encoding="utf-8-sig", errors="surrogateescape")
    body, found, mark = text.rpartition(SEAL)
    return mark.strip() != seal(body) if found else "corrected" in text.split("\n")[0]


def write_plan(moves, items, dirs):
    out = [
        f"# tidy plan, {datetime.now():%Y-%m-%d %H:%M}. {many(len(moves), 'move')}, {human(sum(m[2] for m in moves))}. "
        "Nothing has moved yet.",
        "#",
        "# One move per line:  where it is  =>  where it goes",
        "# Delete a line to leave that thing alone. Change the right side to send it somewhere else;",
        "# end it with / to drop the thing inside that folder.",
        "# Lines starting with # are ignored. To move something listed there, take the # off and add",
        "#   =>  and where it should go.",
        "",
    ]
    into = defaultdict(list)
    for a, b, size in moves:
        into[b.parent].append((a, b, size))
    for folder in sorted(into, key=str):        # outer folders come first, so they're there when things go into them
        out.append(f"## {show(folder)}   ({many(len(into[folder]), 'thing')}, {human(sum(m[2] for m in into[folder]))})")
        out += [f"{show(a)}  =>  {show(b)}" for a, b, _ in sorted(into[folder], key=lambda m: str(m[0]))]
        out.append("")
    held = defaultdict(list)
    for i in items:
        if i.hold:
            held[i.hold].append(i)
    out.append("# ------------------------------------------------------------ STAYING WHERE THEY ARE")
    out.append("")
    for why, them in sorted(held.items(), key=lambda t: -len(t[1])):
        out.append(f"## {why}   ({len(them)})")
        out += [f"# {show(i.path)}".replace("\n", "?").replace("\r", "?") for i in them]
        out.append("")
    moving = {a for a, _, _ in moves}
    settled = [i for i in items if not i.hold and i.path not in moving]
    if settled:
        out.append(f"## already in the right place   ({len(settled)})")
        out += [f"# {show(i.path)}   {many(i.count, 'file')}, {human(i.size)}" for i in settled]
        out.append("")
    known = {key(d) for d in dirs.values()}
    at_home = [Path(e.path) for e in listing(HOME)
               if e.is_dir(follow_symlinks=False) and not hidden(e) and key(Path(e.path)) not in known]
    if at_home:
        out.append("## folders straight in your home folder, never moved, listed in case one belongs inside another")
        out += [f"# {show(p)}" for p in at_home]
        out.append("")
    text = "\n".join(out) + "\n"
    path = dirs["Downloads"] / "tidy-plan.txt"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"{text}{SEAL}{seal(text)}\n", encoding="utf-8", errors="surrogateescape")
    except OSError as e:
        sys.exit(f"Couldn't write {show(path)}: {(e.strerror or str(e)).lower()}. Nothing has moved.")


def print_plan(moves, items, runs, dirs, days, last_question):
    roots = {r for layout, _ in [(dirs, []), *runs] for r in layout.values()}

    def root_of(path):
        return max((r for r in roots if r in path.parents), key=lambda r: len(r.parts), default=HOME)

    held = Counter(i.hold for i in items if i.hold)
    groups = defaultdict(list)          # one line per folder in Documents, Videos and so on
    uploads = defaultdict(list)
    for a, b, size in moves:
        root = root_of(b)
        groups[root / b.relative_to(root).parts[0]].append(size)
        if synced(root) and not synced(root_of(a)):
            uploads[synced(root)].append(size)
    print()
    if not moves:
        print("Nothing needs moving.")
    else:
        width = max([len(clean(show(b))) for b in groups] + [30]) + 2
        print(f"{'WHERE THINGS WOULD GO':<{width}} {'things':>7} {'size':>9}")
        for base, sizes in sorted(groups.items(), key=lambda t: -len(t[1])):
            print(f"{clean(show(base)):<{width}} {len(sizes):>7,} {human(sum(sizes)):>9}")
        print(f"{'Total':<{width}} {len(moves):>7,} {human(sum(m[2] for m in moves)):>9}")
    if held:
        print("\nSTAYING WHERE THEY ARE")
        for why, n in held.most_common():
            print(f"{n:>7,}  {why}")
    for layout, _ in runs:
        aside = layout[COPIES[0]] / COPIES[1]
        if aside in groups:
            n = len(groups[aside])
            print(f"\n{n:,} exact {'copy' if n == 1 else 'copies'} ({human(sum(groups[aside]))}) would go into "
                  f"{show(aside)}, to look at and delete yourself.")
    for service, sizes in uploads.items():
        print(f"\n{service} copies some of these folders to the internet, so {human(sum(sizes))} would be uploaded.")
    print(f"\n{'Nothing has moved yet. ' if moves else ''}The full list is in {show(dirs['Downloads'] / 'tidy-plan.txt')}")
    if moves and not last_question:
        print(f"\n  To do it:     {command('apply')}")
        print(f"  To undo it:   {command('undo')}")
    if held[RECENT.format(days)] and days > 3:
        again = "--days 3" if last_question else "plan --days 3"
        print(f"\n  To sort newer things too, count only the last 3 days as current work:\n  {command(again)}")


# ---------------------------------------------------------- apply and undo


def full(text):
    text = text.strip()
    if text == "~" or text.startswith(("~/", "~\\") if WINDOWS else "~/"):
        text = str(HOME) + text[1:]
    return Path(os.path.normpath(text))


def read_plan(path, dirs):
    moves, bad = [], []
    mine = set(dirs.values())
    text = path.read_text(encoding="utf-8-sig", errors="surrogateescape")
    for n, line in enumerate(text.split("\n"), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        left, arrow, right = line.partition(" => ")
        if not arrow or not left.strip() or not right.strip():
            bad.append(f"line {n}: needs to look like  this  =>  that")
            continue
        src, dst = full(left), full(right)
        if right.strip().endswith(("/", "\\") if WINDOWS else "/") or (dst.is_dir() and dst.name != src.name):
            dst = dst / src.name
        if not src.is_absolute() or not dst.is_absolute():
            bad.append(f"line {n}: both sides need to be whole paths, starting with ~/")
        elif src in dst.parents:
            bad.append(f"line {n}: that would put a folder inside itself")
        elif any(off_limits(p) and not mine & set(p.parents) for p in (src, dst)):
            p = next(p for p in (src, dst) if off_limits(p))
            bad.append(f"line {n}: {show(p.parent)} stays as it is, because {off_limits(p)}")
        elif src != dst:
            moves.append((src, dst))
    return moves, bad


def disk_of(path):
    """The folder a disk hangs on: /media/jane/Backup, or D:\\"""
    while not os.path.ismount(path) and path != path.parent:
        path = path.parent
    return path


def apply():
    dirs = user_dirs()
    plans = plan_files(dirs)
    if not plans:
        sys.exit(f"There's no plan waiting. Make one first:\n\n  {command('plan')}")
    path = max(plans, key=lambda p: p.stat().st_mtime)
    if len(plans) > 1:
        print(f"Using the newest plan, {show(path)}")
    moves, bad = read_plan(path, dirs)
    if bad:
        sys.exit("Nothing moved. These lines in the plan need fixing:\n  " + "\n  ".join(bad))
    if not moves:
        sys.exit("The plan has no moves in it.")
    gone = sorted({show(src.parent) for src, _ in moves if not src.parent.exists()})
    if gone:
        sys.exit(f"Nothing moved, because {gone[0]} isn't there right now. If it's on a drive, plug that in and run apply "
                 "again.")
    made_at = path.stat().st_mtime
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    busy = running_paths()
    done, problems, touched = 0, [], set()
    if len(moves) > 300:
        print(f"Moving {many(len(moves), 'thing')}...")

    def no_log(e):
        text = (f"Stopped after {many(done, 'move')}, because the undo log couldn't be written "
                f"({(e.strerror or str(e)).lower()}).\nFree a little space and run apply again.")
        if done:
            text += f" Or put back what moved:\n\n  {command('undo')}"
        sys.exit(text)

    def note(**what):
        line = (json.dumps(what) + "\n").encode()
        try:
            if os.write(log, line) != len(line):
                raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
            os.fsync(log)
        except OSError as e:
            no_log(e)

    try:
        STATE.mkdir(parents=True, exist_ok=True)
        log = os.open(STATE / f"{stamp}.log", os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
    except OSError as e:
        no_log(e)

    for disk in sorted({disk_of(src) for src, _ in moves} - {disk_of(HOME)}):
        note(disk=str(disk))
    for src, dst in moves:
        if not os.path.lexists(src):
            if not os.path.lexists(dst):        # if it's at the other end, an earlier run moved it
                problems.append((src, "isn't there any more"))
            continue
        if any(b == key(src) or b.startswith(key(src) + "/") for b in busy):
            problems.append((src, "is open or running right now"))
            continue
        if os.lstat(src).st_mtime > made_at + 1 and src not in touched:
            problems.append((src, "changed after the plan was made"))
            continue
        try:
            missing = []
            p = dst.parent
            while not p.exists():
                missing.append(p)
                p = p.parent
            for p in reversed(missing):
                note(made=str(p))
                p.mkdir()
            for _ in range(50):
                to = free_name(dst)
                note(src=str(src), dst=str(to))
                try:
                    move(src, to)
                    done += 1
                    touched.update(to.parents)
                    break
                except FileExistsError:
                    continue
        except OSError as e:
            problems.append((src, why_not(e)))
    os.close(log)
    for n, p in enumerate(plans):       # used plans go beside the undo log
        shutil.move(str(p), str(STATE / f"{stamp}.plan{n or ''}.txt"))
    print(f"Moved {many(done, 'thing')}.")
    if problems:
        print(f"\n{many(len(problems), 'thing')} stayed where they were:" if len(problems) > 1
              else "\n1 thing stayed where it was:")
        for p, why in problems[:30]:
            print(f"  {clean(show(p))} {why}")
        if len(problems) > 30:
            print(f"  and {len(problems) - 30} more")
    print(f"\nTo put everything back:   {command('undo')}")


def undo():
    logs = [p for p in sorted(STATE.glob("*.log")) if '"src"' in p.read_text(encoding="utf-8")] if STATE.is_dir() else []
    if not logs:
        sys.exit("There's nothing to undo.")
    log = logs[-1]
    steps = []
    for line in log.read_text(encoding="utf-8", errors="surrogateescape").splitlines():
        try:
            steps.append(json.loads(line))
        except ValueError:
            pass        # a half-written last line
    for step in steps:
        if "disk" in step and not (os.path.exists(step["disk"]) and os.path.ismount(step["disk"])):
            sys.exit(f"Some of these things are on {step['disk']}, which isn't there right now. Plug it in and run undo "
                     "again. Nothing has moved.")
    back, problems = 0, []
    for step in reversed(steps):
        if "disk" in step:
            continue
        if "made" in step:
            try:
                os.rmdir(step["made"])
            except OSError:
                pass
            continue
        src, dst = Path(step["src"]), Path(step["dst"])
        if not os.path.lexists(dst):
            if not os.path.lexists(src):
                problems.append((dst, "isn't there any more"))
            continue
        if os.path.lexists(src):
            if (os.lstat(src).st_ino, os.lstat(src).st_dev) != (os.lstat(dst).st_ino, os.lstat(dst).st_dev):
                problems.append((dst, f"stays, because {clean(show(src))} is taken again"))
            continue
        try:
            src.parent.mkdir(parents=True, exist_ok=True)
            move(dst, src)
            back += 1
        except OSError as e:
            problems.append((dst, why_not(e)))
    log.replace(log.with_suffix(".undone"))
    print(f"Put {many(back, 'thing')} back where they were." if back != 1 else "Put 1 thing back where it was.")
    for p, why in problems[:30]:
        print(f"  {clean(show(p))} {why}")
    if len(problems) > 30:
        print(f"  and {len(problems) - 30} more")
    if len(logs) > 1:
        print("There's an earlier run too. The same command puts that one back.")


def show_rules():
    path = OWN / "rules.txt"
    new = not path.exists()
    if new:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(STARTER, encoding="utf-8")
    builtin = sum(not line.startswith("#") for line in RULES.strip().splitlines())
    yours = len(read_rules().lines) - builtin
    print(f"Your rules go in this file:   {path}")
    print("It only has examples in it for now. Open it in any text editor, change what you like and save it."
          if new or not yours else f"There {'is' if yours == 1 else 'are'} {many(yours, 'rule')} of yours in it.")


def guide(days):
    """Everything in one go: where, what would move, and a last question before it does."""
    if plan(days, last_question=True):
        if (answer("\nMove them now? Type yes to go ahead: ") or "").lower() in ("y", "yes"):
            print()
            apply()
        else:
            print(f"Nothing has moved. If you change your mind:   {command('apply')}")


def main():
    args = sys.argv[1:]
    sys.stdout.reconfigure(errors="replace")
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        sys.exit("Run this as yourself, without sudo.")
    days = RECENT_DAYS
    if "--days" in args:
        at = args.index("--days")
        try:
            days = int(args[at + 1])
        except (IndexError, ValueError):
            sys.exit("--days needs a number, for example --days 3")
        del args[at:at + 2]
    if not args and talking():
        guide(days)
    elif args[:1] == ["plan"]:
        plan(days, args[1:])
    elif args == ["apply"]:
        apply()
    elif args == ["undo"]:
        undo()
    elif args == ["rules"]:
        show_rules()
    else:
        print(f"{__doc__.strip()}\n\nStart with:   {command('plan')}")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(f"\nStopped. Anything that already moved can be put back:   {command('undo')}")
