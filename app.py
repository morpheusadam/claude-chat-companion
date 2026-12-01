"""Claude Chat - lightweight game companion (tkinter, no browser).
Talks to the local `claude` CLI (subscription login, no API key), model Sonnet.
- Detects a running game (Hogwarts Legacy) and screenshots ITS monitor.
- Global hotkey Ctrl+Shift+Win+S: screenshot of the game -> Claude.
- History lives only in memory; on close a short summary + durable memory go to a notes folder (Markdown, Obsidian-compatible).
"""
import base64, ctypes, ctypes.wintypes as wt, datetime, io, json, os, queue, re, shutil, subprocess, threading, time
import tkinter as tk
from tkinter import filedialog, font as tkfont
from PIL import Image, ImageDraw, ImageFont, ImageGrab, ImageTk

try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    pass
try:
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("ClaudeChat.App")
except Exception:
    pass

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "ClaudeChat")
CONFIG_FILE = os.path.join(DATA, "config.json")


def load_config():
    """Optional user config (see config.example.json). Missing file = defaults."""
    try:
        with open(CONFIG_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


CFG = load_config()
WORK = os.path.join(DATA, "work")
VAULT = CFG.get("notes_dir") or os.path.join(DATA, "notes")  # memory, session summaries, per-game guides (Markdown)
MEMORY = os.path.join(VAULT, "Memory.md")
SESSIONS = os.path.join(VAULT, "Sessions")
LOGF = os.path.join(WORK, "app.log")
GEOM = os.path.join(WORK, "window.json")
TITLE = "Claude Chat"
MODEL = "sonnet"
GAMES = CFG.get("games") or {"hogwartslegacy.exe": "Hogwarts Legacy"}  # process name -> game title
SHOT_PROMPT = "این صفحه بازیه. بگو چی می‌بینی و الان دقیقاً چی کار کنم؟ کوتاه."
SYSTEM = (
    "You are Claude, a friendly companion in a small chat window the user keeps open next to a PC game. "
    "Help with games: quests, puzzles, builds, controls, settings, lore, where to find things, and any other question. "
    "When the user sends a screenshot of the game, look at it carefully, say briefly what is on screen and what to do next. "
    "Keep answers short and practical (steps or bullets), since the user is mid-game. "
    "You may use WebSearch/WebFetch for walkthroughs, patch notes or facts you are unsure of. "
    "You have no other tools; never write tool-call markup as text. "
    "Answer in the language the user writes in. Use simple Markdown (bold, bullets, short headings)."
)
CLAUDE = os.path.join(os.environ.get("APPDATA", ""), r"npm\node_modules\@anthropic-ai\claude-code\bin\claude.exe")
if not os.path.exists(CLAUDE):  # .cmd shims cut multi-line args, so prefer the real exe
    CLAUDE = shutil.which("claude.exe") or shutil.which("claude")
NOWIN = 0x08000000
FA = re.compile("[\u0600-\u06FF]")

# colours
BG, PANEL, RAISE, LINE = "#0F1012", "#15171A", "#1D2024", "#2A2D33"
TEXT, MUTED, DIM = "#E6E8EB", "#9AA0A8", "#666C74"
ACC, ACCH, INK, ERR, OK = "#E0A84A", "#EDB95F", "#16120A", "#E5484D", "#3FB950"

# ---------------- Win32 helpers ----------------
u32, k32 = ctypes.windll.user32, ctypes.windll.kernel32
u32.MonitorFromWindow.restype = wt.HANDLE
u32.MonitorFromWindow.argtypes = [wt.HWND, wt.DWORD]
u32.GetMonitorInfoW.argtypes = [wt.HANDLE, ctypes.c_void_p]
u32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
u32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
u32.IsWindowVisible.argtypes = [wt.HWND]
u32.IsIconic.argtypes = [wt.HWND]
u32.GetParent.restype = wt.HWND
u32.GetParent.argtypes = [wt.HWND]
u32.FindWindowW.restype = wt.HWND
k32.OpenProcess.restype = wt.HANDLE
k32.QueryFullProcessImageNameW.argtypes = [wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)]
k32.CloseHandle.argtypes = [wt.HANDLE]
WNDENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
MONENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HANDLE, wt.HDC, ctypes.POINTER(wt.RECT), wt.LPARAM)


class MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("rcMonitor", wt.RECT), ("rcWork", wt.RECT), ("dwFlags", wt.DWORD)]


def log(*a):
    try:
        with open(LOGF, "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + " ".join(map(str, a)) + "\n")
    except OSError:
        pass


_names = {}


def proc_name(pid):
    if pid in _names:
        return _names[pid]
    if len(_names) > 400:
        _names.clear()
    name = ""
    h = k32.OpenProcess(0x1000, False, pid)
    if h:
        buf, n = ctypes.create_unicode_buffer(520), wt.DWORD(520)
        if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)):
            name = os.path.basename(buf.value).lower()
        k32.CloseHandle(h)
    _names[pid] = name
    return name


def find_game():
    found = []

    def cb(h, _):
        if not u32.IsWindowVisible(h) or u32.IsIconic(h):
            return True
        pid = wt.DWORD()
        u32.GetWindowThreadProcessId(h, ctypes.byref(pid))
        name = proc_name(pid.value)
        if name in GAMES:
            r = wt.RECT()
            u32.GetWindowRect(h, ctypes.byref(r))
            if r.right - r.left > 400:
                found.append((GAMES[name], h))
                return False
        return True

    u32.EnumWindows(WNDENUMPROC(cb), 0)
    return found[0] if found else (None, None)


def monitors():
    out = []

    def cb(hm, hdc, rc, lp):
        r = rc.contents
        out.append((r.left, r.top, r.right, r.bottom))
        return True

    u32.EnumDisplayMonitors(None, None, MONENUMPROC(cb), 0)
    return out


def monitor_of(hwnd):
    mi = MONITORINFO()
    mi.cbSize = ctypes.sizeof(mi)
    u32.GetMonitorInfoW(u32.MonitorFromWindow(hwnd, 2), ctypes.byref(mi))
    r = mi.rcMonitor
    return (r.left, r.top, r.right, r.bottom)


def to_b64(im, side=1568):
    im = im.convert("RGB")
    if max(im.size) > side:
        k = side / max(im.size)
        im = im.resize((round(im.width * k), round(im.height * k)), Image.LANCZOS)
    b = io.BytesIO()
    im.save(b, "JPEG", quality=85)
    return base64.b64encode(b.getvalue()).decode()


def memory_text():
    try:
        lines = open(MEMORY, encoding="utf-8").read().splitlines()
        return "\n".join(l for l in lines if l.strip() and not l.startswith(("# ", ">")))[-4000:]
    except OSError:
        return ""


GUIDES = os.path.join(VAULT, "Games")
HL_INI = CFG.get("hogwarts_settings_ini") or os.path.join(
    os.environ.get("LOCALAPPDATA", ""), "Phoenix", "Saved", "Config", "WindowsNoEditor", "GameUserSettings.ini")
HL_KEYS = ("UpscaleMode", "AntiAliasingMode", "LatencyMode", "FrameGeneration", "bFrameRateUncapped", "FullscreenMode",
           "ResolutionSizeX", "ResolutionSizeY", "MonitorIdx", "bUseHDRDisplayOutput", "Brightness", "SubtitlesEnabled",
           "bEnableRaytracingShadows", "bEnableRaytracingReflections", "bEnableRaytracingAO", "sg.")


def game_guide(game):
    """Settings guide for the game (vault note) + its live settings, so the companion can teach them."""
    out = ""
    try:
        out = open(os.path.join(GUIDES, game + ".md"), encoding="utf-8").read()[:6000]
    except OSError:
        pass
    if game == "Hogwarts Legacy":
        try:
            txt = open(HL_INI, encoding="utf-8", errors="ignore").read()
            vals = [l.strip() for l in txt.splitlines() if l.strip().startswith(HL_KEYS)]
            cam = re.search(r"FieldOfViewOffset=([-\d.]+).*?bDepthOfField=(\w+).*?bChromaticAberration=(\w+)"
                            r".*?bFilmGrain=(\w+).*?bMotionBlur=(\w+)", txt)
            if cam:
                vals.append("FOV=%s DepthOfField=%s ChromaticAberration=%s FilmGrain=%s MotionBlur=%s" % cam.groups())
            out += "\n\nCurrent Hogwarts Legacy settings (read from the ini just now):\n" + "\n".join(vals)
        except OSError:
            pass
    return out


def claude_cmd(sid, game=None, tools=True):
    sp = SYSTEM
    if game:
        sp += f"\n\nThe user is playing {game} right now; assume game questions are about it unless clearly not."
    g = game_guide(game or "Hogwarts Legacy")
    if g:
        sp += "\n\n" + g
    mem = memory_text()
    if mem:
        sp += "\n\nLong-term memory from earlier sessions (use only when relevant):\n" + mem
    cmd = [CLAUDE, "-p", "--model", MODEL, "--settings", '{"disableAllHooks":true}', "--strict-mcp-config",
           "--system-prompt", sp]
    cmd += ["--tools", "WebSearch,WebFetch", "--allowedTools", "WebSearch,WebFetch"] if tools else ["--tools", ""]
    if sid:
        cmd += ["--resume", sid]
    return cmd


fin_lock = threading.Lock()


def finalize(sid, game):
    """Chat ended: write a short summary + updated memory to the notes folder. The chat itself is dropped."""
    with fin_lock:
        old = memory_text() or "(empty)"
        prompt = ("The chat session is ending. Current long-term memory file:\n<memory>\n" + old + "\n</memory>\n"
                  "Reply with EXACTLY these two sections and nothing else:\n"
                  "### SUMMARY\n2-5 short bullet lines in Persian: what we talked about and any result or progress.\n"
                  "### MEMORY\nThe full updated memory file: at most 30 short bullet lines in Persian, durable facts only "
                  "(games being played, story/quest progress, character builds, settings that worked, the user's "
                  "preferences). Keep old facts unless outdated, merge duplicates, no small talk, no secrets.")
        try:
            p = subprocess.run(claude_cmd(sid, game, tools=False), input=prompt.encode(), capture_output=True,
                               timeout=180, cwd=WORK, creationflags=NOWIN)
            out = p.stdout.decode("utf-8", "replace").strip()
            if "### MEMORY" not in out:
                log("summary failed", out[:300], p.stderr[-300:])
                return
            summary = out.split("### MEMORY")[0].replace("### SUMMARY", "").strip()
            mem = "\n".join(l for l in out.split("### MEMORY", 1)[1].strip().splitlines()
                            if not l.startswith(("# ", ">"))).strip()
            os.makedirs(SESSIONS, exist_ok=True)
            now = datetime.datetime.now()
            day = os.path.join(SESSIONS, now.strftime("%Y-%m-%d") + ".md")
            new = not os.path.exists(day)
            with open(day, "a", encoding="utf-8") as f:
                if new:
                    f.write(f"# Claude Chat sessions {now:%Y-%m-%d}\n\nBack to [[Memory]]\n")
                f.write(f"\n## {now:%H:%M}{' · ' + game if game else ''}\n{summary}\n")
            with open(MEMORY, "w", encoding="utf-8") as f:
                f.write("# Claude Chat memory\n\n> Written by the Claude Chat app (C:\\Tools\\ClaudeChat) at the end of "
                        f"each chat and loaded into every new chat. Updated {now:%Y-%m-%d %H:%M}.\n\n{mem}\n")
            log("session saved", sid)
        except Exception as e:
            log("finalize error", e)


def make_icon(path):
    im = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle((2, 2, 61, 61), 14, fill=ACC)
    try:
        f = ImageFont.truetype("segoeuib.ttf", 40)
    except OSError:
        f = ImageFont.load_default()
    d.text((32, 31), "C", font=f, fill=INK, anchor="mm")
    im.save(path, sizes=[(16, 16), (32, 32), (48, 48), (64, 64)])


# ---------------- Markdown -> Text segments ----------------
def _plain(t):
    return re.sub(r"(?<![\*\w])\*(?!\s)([^*\n]+?)\*(?!\*)", r"\1", t)


def _inline(s):
    s = re.sub(r"\[([^\]]+)\]\((https?://[^)\s]+)\)", r"\1", s)
    out, pos = [], 0
    for m in re.finditer(r"\*\*(.+?)\*\*|`([^`]+)`", s):
        if m.start() > pos:
            out.append((_plain(s[pos:m.start()]), None))
        out.append((m.group(1), "b") if m.group(1) is not None else (m.group(2), "ic"))
        pos = m.end()
    out.append((_plain(s[pos:]), None))
    return out


def md_segments(src):
    segs, code, blank = [], False, False
    for line in src.replace("\r", "").split("\n"):
        if line.strip().startswith("```"):
            code = not code
            continue
        if code:
            segs.append((line + "\n", ("code", "l")))
            continue
        s = line.rstrip()
        if not s.strip():
            if not blank and segs:
                segs.append(("\n", ("gap",)))
            blank = True
            continue
        blank = False
        d = "r" if FA.search(s) else "l"
        m = re.match(r"^(#{1,6})\s+(.*)", s)
        if m:
            segs.append((_plain(m.group(2).replace("**", "")) + "\n", ("h", d)))
            continue
        if s.strip().startswith("|"):
            if set(s.replace(" ", "")) <= set("|:-"):
                continue
            s = "   ·   ".join(c.strip() for c in s.strip().strip("|").split("|"))
        s = re.sub(r"^(\s*)[-*+]\s+", lambda m: m.group(1) + "•  ", s)
        s = re.sub(r"^>\s?", "", s)
        for part, tag in _inline(s):
            if part:
                segs.append((part, (tag, d) if tag else (d,)))
        segs.append(("\n", (d,)))
    return segs


# ---------------- App ----------------
_u = ctypes.WinDLL("user32", use_last_error=True)
_LR = ctypes.c_ssize_t
_WNDPROC = ctypes.WINFUNCTYPE(_LR, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
_u.CreateWindowExW.restype = wt.HWND
_u.CreateWindowExW.argtypes = [wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                               ctypes.c_int, wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID]
_u.SendMessageW.restype = _LR
_u.SendMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, ctypes.c_void_p]
_u.SetWindowLongPtrW.restype = ctypes.c_void_p
_u.SetWindowLongPtrW.argtypes = [wt.HWND, ctypes.c_int, ctypes.c_void_p]
_u.CallWindowProcW.restype = _LR
_u.CallWindowProcW.argtypes = [ctypes.c_void_p, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
_u.MoveWindow.argtypes = [wt.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.BOOL]
_u.SetFocus.argtypes = [wt.HWND]
_u.GetFocus.restype = wt.HWND
_u.GetKeyState.restype = ctypes.c_short
_u.GetWindowTextLengthW.argtypes = [wt.HWND]
_u.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
_u.SetWindowTextW.argtypes = [wt.HWND, wt.LPCWSTR]
_u.IsClipboardFormatAvailable.argtypes = [wt.UINT]


class _CF2(ctypes.Structure):
    _fields_ = [("cbSize", wt.UINT), ("dwMask", wt.DWORD), ("dwEffects", wt.DWORD), ("yHeight", wt.LONG),
                ("yOffset", wt.LONG), ("crTextColor", wt.DWORD), ("bCharSet", wt.BYTE), ("bPitchAndFamily", wt.BYTE),
                ("szFaceName", wt.WCHAR * 32), ("wWeight", wt.WORD), ("sSpacing", wt.SHORT), ("crBackColor", wt.DWORD),
                ("lcid", wt.DWORD), ("dwReserved", wt.DWORD), ("sStyle", wt.SHORT), ("wKerning", wt.WORD),
                ("bUnderlineType", wt.BYTE), ("bAnimation", wt.BYTE), ("bRevAuthor", wt.BYTE), ("bUnderlineColor", wt.BYTE)]


class _PF2(ctypes.Structure):
    _fields_ = [("cbSize", wt.UINT), ("dwMask", wt.DWORD), ("wNumbering", wt.WORD), ("wEffects", wt.WORD),
                ("dxStartIndent", wt.LONG), ("dxRightIndent", wt.LONG), ("dxOffset", wt.LONG), ("wAlignment", wt.WORD),
                ("cTabCount", wt.SHORT), ("rgxTabs", wt.LONG * 32), ("dySpaceBefore", wt.LONG), ("dySpaceAfter", wt.LONG),
                ("dyLineSpacing", wt.LONG), ("sStyle", wt.SHORT), ("bLineSpacingRule", wt.BYTE), ("bOutlineLevel", wt.BYTE),
                ("wShadingWeight", wt.WORD), ("wShadingStyle", wt.WORD), ("wNumberingStart", wt.WORD),
                ("wNumberingStyle", wt.WORD), ("wNumberingTab", wt.WORD), ("wBorderSpace", wt.WORD),
                ("wBorderWidth", wt.WORD), ("wBorders", wt.WORD)]


def _cref(hx):
    hx = hx.lstrip("#")
    return int(hx[4:6] + hx[2:4] + hx[0:2], 16)


class RtlInput:
    """Native Windows RichEdit input inside a tk Frame: real bidi for Persian/English typing."""
    PAD = 7

    def __init__(self, master, font, bg, fg, q):
        self.root = master.winfo_toplevel()
        self.q, self.dirty = q, False
        self.lh = tkfont.Font(root=self.root, font=font).metrics("linespace") + 1
        self.frame = tk.Frame(master, bg=bg, height=self.lh + 2 * self.PAD, width=50)
        self.frame.pack_propagate(False)
        ctypes.windll.kernel32.LoadLibraryW("Msftedit.dll")
        style = 0x40000000 | 0x10000000 | 0x0004 | 0x0040 | 0x0002  # CHILD|VISIBLE|MULTILINE|AUTOVSCROLL|ES_RIGHT
        self.h = _u.CreateWindowExW(0x2000 | 0x1000, "RICHEDIT50W", "", style, 0, 0, 10, 10, self.frame.winfo_id(), None, None, None)
        if not self.h:
            raise OSError("RichEdit create failed")
        _u.SendMessageW(self.h, 0x0459, 1, None)                 # EM_SETTEXTMODE plain text
        _u.SendMessageW(self.h, 0x0443, 0, _cref(bg))            # EM_SETBKGNDCOLOR
        cf = _CF2(cbSize=ctypes.sizeof(_CF2), dwMask=0x40000000 | 0x20000000 | 0x80000000,
                  yHeight=int(font[1]) * 20, crTextColor=_cref(fg), szFaceName=font[0])
        _u.SendMessageW(self.h, 0x0444, 0, ctypes.byref(cf))     # EM_SETCHARFORMAT default
        _u.SendMessageW(self.h, 0x0444, 4, ctypes.byref(cf))     # ... all
        _u.SendMessageW(self.h, 0x00D3, 3, (4 << 16) | 4)        # EM_SETMARGINS left/right 4px
        bo = (ctypes.c_uint * 2)(8, 0x0004 | (0x0004 << 16))     # BIDIOPTIONS: BOM_CONTEXTREADING on
        _u.SendMessageW(self.h, 0x0400 + 200, 0, ctypes.byref(bo))  # EM_SETBIDIOPTIONS
        self.set_dir()
        self._proc = _WNDPROC(self._wndproc)
        self._old = _u.SetWindowLongPtrW(self.h, -4, ctypes.cast(self._proc, ctypes.c_void_p))
        self.frame.bind("<Configure>", self._fit)

    def pack(self, **kw):
        self.frame.pack(**kw)

    def _fit(self, e=None):
        w, h = self.frame.winfo_width(), self.frame.winfo_height()
        _u.MoveWindow(self.h, 2, self.PAD, max(10, w - 4), max(10, h - 2 * self.PAD), True)

    def _clip_image(self):
        if _u.IsClipboardFormatAvailable(13):  # text wins
            return False
        return bool(_u.IsClipboardFormatAvailable(8) or _u.IsClipboardFormatAvailable(15))

    def _wndproc(self, h, msg, wp, lp):
        # runs inside Tcl's event loop: never touch tkinter here, only queue events
        try:
            shift = _u.GetKeyState(0x10) < 0
            ctrl = _u.GetKeyState(0x11) < 0
            if msg == 0x0100:  # WM_KEYDOWN
                if wp == 0x0D and not shift:
                    self.q.put(("inp", "enter"))
                    return 0
                if wp == 0x1B:
                    self.q.put(("inp", "esc"))
                    return 0
                if wp == 0x56 and ctrl and self._clip_image():
                    self.q.put(("inp", "paste"))
                    return 0
            elif msg == 0x0102 and wp in (0x0D, 0x0A) and not shift:
                return 0
            elif msg == 0x0302 and self._clip_image():
                self.q.put(("inp", "paste"))
                return 0
            r = _u.CallWindowProcW(self._old, h, msg, wp, lp)
            if msg in (0x0102, 0x0101, 0x0302, 0x0300, 0x0304, 0x000C) and not self.dirty:
                self.dirty = True
                self.q.put(("inp", "chg"))
            return r
        except Exception:
            return _u.CallWindowProcW(self._old, h, msg, wp, lp)

    def get(self, *a):
        n = _u.GetWindowTextLengthW(self.h)
        b = ctypes.create_unicode_buffer(n + 2)
        _u.GetWindowTextW(self.h, b, n + 2)
        return b.value.replace("\r\n", "\n").replace("\r", "\n")

    def delete(self, *a):
        _u.SetWindowTextW(self.h, "")
        self.set_dir()

    def focus_set(self):
        _u.SetFocus(self.h)

    def has_focus(self):
        return _u.GetFocus() == self.h

    def set_dir(self, *a):
        """Always RTL + right aligned; context reading lets an English-first line read left-to-right."""
        sel = (wt.LONG * 2)()
        _u.SendMessageW(self.h, 0x0434, 0, ctypes.byref(sel))    # EM_EXGETSEL
        _u.SendMessageW(self.h, 0x00B1, 0, -1)                   # select all
        pf = _PF2(cbSize=ctypes.sizeof(_PF2), dwMask=0x00010000 | 0x8, wEffects=1, wAlignment=2)
        _u.SendMessageW(self.h, 0x0447, 0, ctypes.byref(pf))     # EM_SETPARAFORMAT RTL + PFA_RIGHT
        _u.SendMessageW(self.h, 0x0437, 0, ctypes.byref(sel))    # EM_EXSETSEL

    def changed(self):
        t = self.get()
        if len(t) <= 2:
            self.set_dir()
        n = max(1, min(6, _u.SendMessageW(self.h, 0x00BA, 0, None)))  # EM_GETLINECOUNT
        hh = n * self.lh + 2 * self.PAD
        if self.frame.winfo_reqheight() != hh:
            self.frame.config(height=hh)
        self.dirty = False


HW_EVERY = 20 * 60 * 1000
SUSPECT_DIRS = ("\\appdata\\local\\temp\\", "\\appdata\\roaming\\", "\\programdata\\", "\\users\\public\\", "\\windows\\temp\\")
MINER_RE = re.compile(r"xmrig|miner|t-rex|trex|nbminer|lolminer|gminer|nanominer|ethminer|teamredminer|srbminer|cryptonight", re.I)
CPU_IGNORE = {"system idle process", "idle", "claude.exe", "pythonw.exe", "python.exe"}


def _run(cmd, t=15):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=t, creationflags=0x08000000).stdout


def hw_check(game_pid=None):
    """Local hardware check. Returns (problems [(level, text)], summary). level 2 = serious."""
    import psutil
    probs, info = [], []
    n = psutil.cpu_count() or 1
    procs = list(psutil.process_iter(["name", "exe"]))
    psutil.cpu_percent(None)
    for p in procs:
        try:
            p.cpu_percent(None)
        except Exception:
            pass
    time.sleep(4)
    cpu = psutil.cpu_percent(None)
    info.append(f"CPU {cpu:.0f}%")
    if cpu >= 97:
        probs.append((1, f"پردازنده تقریباً کامل درگیره ({cpu:.0f}%)"))
    try:
        lim = float(_run(["typeperf", r"\Processor Information(_Total)\% Performance Limit", "-sc", "1"])
                    .strip().splitlines()[1].split(",")[1].strip('"'))
        if lim < 75:
            probs.append((2, f"پردازنده به‌خاطر داغی/برق کند شده (فقط {lim:.0f}% توان مجاز)"))
    except Exception as e:
        log("hw perflimit", e)
    for p in procs:
        try:
            c = p.cpu_percent(None) / n
            name, exe = (p.info["name"] or "").lower(), (p.info["exe"] or "").lower()
        except Exception:
            continue
        if p.pid == game_pid or name in CPU_IGNORE:
            continue
        if MINER_RE.search(name) and c >= 5:
            probs.append((2, f"مشکوک: «{p.info['name']}» اسمش شبیه ماینره و {c:.0f}% پردازنده رو می‌خوره"))
            continue
        if c < 20:
            continue
        if any(d in exe for d in SUSPECT_DIRS) and "\\programs\\" not in exe:
            probs.append((2, f"مشکوک: «{p.info['name']}» از پوشه‌ی موقت/AppData اجرا شده و {c:.0f}% پردازنده رو می‌خوره"))
        elif c >= 30:
            probs.append((1, f"«{p.info['name']}» داره {c:.0f}% پردازنده رو مصرف می‌کنه"))
    vm = psutil.virtual_memory()
    info.append(f"RAM {vm.percent:.0f}%")
    if vm.percent >= 90:
        top = []
        for p in procs:
            try:
                if p.pid != game_pid:
                    top.append((p.memory_info().rss, p.info["name"]))
            except Exception:
                pass
        top = sorted(top, reverse=True)[:3]
        extra = "، ".join(f"{n} {r / 2**30:.1f}G" for r, n in top)
        probs.append((2 if vm.percent >= 95 else 1, f"رم تقریباً پره ({vm.percent:.0f}%) · پرمصرف‌ها: {extra}"))
    try:
        free = psutil.disk_usage("C:\\").free / 2**30
        if free < 10:
            probs.append((1, f"درایو C فقط {free:.0f} گیگ جای خالی داره"))
    except Exception:
        pass
    try:
        b = psutil.sensors_battery()
        if b and not b.power_plugged:
            if b.percent < 20:
                probs.append((2, f"باتری {b.percent:.0f}% و شارژر وصل نیست"))
            elif game_pid:
                probs.append((1, "بازی روی باتری اجرا می‌شه؛ شارژر رو وصل کن (کندتر و باتری فشار می‌بینه)"))
    except Exception:
        pass
    try:
        q = "temperature.gpu,utilization.gpu,power.draw,clocks_throttle_reasons.active,memory.used,memory.total"
        t, u, pw, thr, mu, mt = [x.strip() for x in _run(["nvidia-smi", "--query-gpu=" + q,
                                 "--format=csv,noheader,nounits"]).strip().splitlines()[0].split(",")]
        t, thr = int(float(t)), int(thr, 16)
        info.insert(0, f"GPU {t}°C {float(u):.0f}%")
        if t >= 87:
            probs.append((2, f"دمای کارت گرافیک خیلی بالاست: {t}°C"))
        elif t >= 82:
            probs.append((1, f"دمای کارت گرافیک بالاست: {t}°C"))
        if thr & 0x60:
            probs.append((2, "کارت گرافیک به‌خاطر داغی خودش رو کند کرده (thermal throttle)"))
        elif thr & 0x88:
            probs.append((1, "کارت گرافیک به‌خاطر محدودیت برق/سخت‌افزار کند شده"))
        if float(mu) / float(mt) >= 0.95:
            probs.append((1, f"حافظه‌ی کارت گرافیک تقریباً پره ({mu}/{mt} MB)"))
        for ln in _run(["nvidia-smi", "--query-compute-apps=pid,process_name",
                        "--format=csv,noheader"]).strip().splitlines():
            pid, pn = [x.strip() for x in ln.split(",", 1)]
            if not pid.isdigit() or int(pid) == game_pid:
                continue
            try:
                exe = (psutil.Process(int(pid)).exe() or pn).lower()
            except Exception:
                exe = pn.lower()
            base = os.path.basename(exe)
            if MINER_RE.search(base) or (any(d in exe for d in SUSPECT_DIRS) and "\\programs\\" not in exe):
                probs.append((2, f"مشکوک: «{base}» از کارت گرافیک استفاده می‌کنه و از مسیر ناآشنا اجرا شده "
                                 "(اگه نمی‌شناسیش ممکنه ماینر باشه)"))
    except Exception as e:
        log("hw gpu", e)
    return probs, "  ·  ".join(info)


class App:
    def __init__(self):
        self.q = queue.Queue()
        self.sid, self.turns, self.busy, self.proc, self.stopped = None, 0, False, None, False
        self.game, self.game_hwnd = None, None
        self.pending, self.refs, self.acc, self.tool_note, self.last = [], [], "", "", None
        self.render_due = False

        r = self.root = tk.Tk()
        r.title(TITLE)
        r.configure(bg=BG)
        r.minsize(360, 480)
        fams = set(tkfont.families())
        fam = "Vazirmatn" if "Vazirmatn" in fams else "Segoe UI"
        mono = "Cascadia Mono" if "Cascadia Mono" in fams else "Consolas"
        icon = "Segoe Fluent Icons" if "Segoe Fluent Icons" in fams else "Segoe MDL2 Assets"
        self.F, self.FB, self.FS = (fam, 10), (fam, 10, "bold"), (fam, 9)
        self.FH, self.MONO, self.ICO, self.ICOS = (fam, 11, "bold"), (mono, 9), (icon, 11), (icon, 9)
        try:
            ip = os.path.join(WORK, "icon.ico")
            if not os.path.exists(ip):
                make_icon(ip)
            r.iconbitmap(ip)
        except Exception as e:
            log("icon", e)
        self.build()
        self.restore_geom()
        r.protocol("WM_DELETE_WINDOW", self.on_close)
        r.after(50, self.dark_titlebar)
        r.after(60, self.poll)
        r.after(200, self.detect_game)
        self.hw_last, self.hw_alert_t, self.hw_running = None, 0, False
        r.after(90 * 1000, self.hw_tick)
        threading.Thread(target=self.hotkey_loop, daemon=True).start()
        if not CLAUDE:
            self.toast("claude CLI پیدا نشد")

    # ---- UI ----
    def btn(self, parent, text, cmd, font=None, fg=MUTED, bg=PANEL, hbg=RAISE, hfg=TEXT, padx=7, pady=3, tip=None):
        b = tk.Label(parent, text=text, fg=fg, bg=bg, font=font or self.ICO, padx=padx, pady=pady, cursor="hand2")
        b._fg, b._bg, b._hfg, b._hbg = fg, bg, hfg, hbg
        b.bind("<Button-1>", lambda e: cmd())
        b.bind("<Enter>", lambda e: b.config(bg=b._hbg, fg=b._hfg))
        b.bind("<Leave>", lambda e: b.config(bg=b._bg, fg=b._fg))
        return b

    def chip(self, parent, glyph, text, cmd, primary=False):
        fg = ACC if primary else MUTED
        f = tk.Frame(parent, bg=PANEL, highlightthickness=1, highlightbackground="#4A3A1C" if primary else LINE,
                     cursor="hand2")
        a = tk.Label(f, text=glyph, font=self.ICOS, fg=fg, bg=PANEL, padx=0)
        t = tk.Label(f, text=text, font=self.FS, fg=fg, bg=PANEL)
        a.pack(side="right", padx=(0, 8), pady=4)
        t.pack(side="right", padx=(8, 5))

        def on(e, h):
            for w in (f, a, t):
                w.config(bg=RAISE if h else PANEL)
            for w in (a, t):
                w.config(fg=(ACCH if primary else TEXT) if h else fg)

        for w in (f, a, t):
            w.bind("<Button-1>", lambda e: cmd())
            w.bind("<Enter>", lambda e: on(e, True))
            w.bind("<Leave>", lambda e: on(e, False))
        return f

    def build(self):
        r = self.root
        hd = tk.Frame(r, bg=PANEL, height=44)
        hd.pack(side="top", fill="x")
        hd.pack_propagate(False)
        mk = tk.Label(hd, text="C", font=(self.F[0], 10, "bold"), fg=INK, bg=ACC, width=2)
        mk.pack(side="right", padx=(0, 10), pady=11)
        tk.Label(hd, text="Claude", font=self.FB, fg=TEXT, bg=PANEL).pack(side="right", padx=(0, 7))
        tk.Label(hd, text="Sonnet", font=(self.F[0], 8), fg=MUTED, bg=PANEL, padx=5,
                 highlightthickness=1, highlightbackground=LINE).pack(side="right", padx=(0, 8))
        self.game_lbl = tk.Label(hd, text="", font=self.FS, fg=DIM, bg=PANEL)
        self.game_lbl.pack(side="right", padx=(0, 4))
        self.btn(hd, "\uE710", self.new_chat).pack(side="left", padx=(6, 0))
        self.pin_b = self.btn(hd, "\uE718", self.toggle_pin)
        self.pin_b.pack(side="left")
        self.hw_lbl = tk.Label(hd, text="●", font=self.FS, fg=DIM, bg=PANEL, cursor="hand2", padx=6)
        self.hw_lbl.pack(side="left")
        self.hw_lbl.bind("<Button-1>", lambda e: self.hw_tick(manual=True))
        tk.Frame(r, bg=LINE, height=1).pack(side="top", fill="x")

        ft = tk.Frame(r, bg=BG)
        ft.pack(side="bottom", fill="x", padx=12, pady=(0, 10))
        qk = tk.Frame(ft, bg=BG)
        qk.pack(side="top", fill="x", pady=(8, 8))
        row1, row2 = tk.Frame(qk, bg=BG), tk.Frame(qk, bg=BG)
        row1.pack(side="top", fill="x")
        row2.pack(side="top", fill="x", pady=(6, 0))
        self.chip(row1, "\uE722", "ببین و راهنمایی کن", lambda: self.shot(SHOT_PROMPT), True).pack(side="right")
        self.chip(row1, "\uE707", "کجا برم؟", lambda: self.shot(
            "الان کجام و برای مأموریت فعلی دقیقاً کجا باید برم؟ مسیر رو کوتاه بگو.")).pack(side="right", padx=(0, 6))
        self.chip(row2, "\uE99A", "حل معما", lambda: self.shot(
            "این معما/پازل رو قدم‌به‌قدم حل کن.")).pack(side="right")
        self.chip(row2, "\uE8C1", "ترجمه صفحه", lambda: self.shot(
            "همه متن‌های این صفحه رو روان به فارسی ترجمه کن.")).pack(side="right", padx=(0, 6))
        self.chip(row2, "\uE713", "تنظیمات گرافیک", lambda: self.send(
            "بهترین تنظیمات گرافیک برای این بازی روی " + (CFG.get("hardware") or "سیستم من") + " رو بگو: FPS بالا با کیفیت خوب. کوتاه و فهرستی.",
            [])).pack(side="right", padx=(0, 6))

        self.pv = tk.Frame(ft, bg=BG)
        self.pv.pack(side="top", fill="x")
        box = tk.Frame(ft, bg=PANEL, highlightthickness=1, highlightbackground=LINE, highlightcolor="#4B5058")
        box.pack(side="top", fill="x")
        self.send_b = self.btn(box, "\uE724", self.on_send, fg=INK, bg=ACC, hbg=ACCH, hfg=INK, padx=9, pady=6)
        self.send_b.pack(side="left", padx=5, pady=5, anchor="s")
        self.btn(box, "\uE723", self.attach).pack(side="right", padx=(0, 4), pady=6, anchor="s")
        self.btn(box, "\uE722", lambda: self.shot(None)).pack(side="right", pady=6, anchor="s")
        self.inp = RtlInput(box, self.F, PANEL, TEXT, self.q)
        self.inp.pack(side="left", fill="x", expand=True, anchor="s")
        tk.Label(ft, text="Enter ارسال   ·   Ctrl+Shift+Win+S اسکرین بازی   ·   Ctrl+V عکس", font=(self.F[0], 8),
                 fg=DIM, bg=BG).pack(side="top", anchor="e", pady=(5, 0))

        self.chat = c = tk.Text(r, bg=BG, fg=TEXT, relief="flat", bd=0, wrap="word", font=self.F, padx=16, pady=12,
                                cursor="arrow", highlightthickness=0, spacing1=1, spacing3=1,
                                selectbackground="#4A3A1C", inactiveselectbackground="#33291A")
        c.pack(side="top", fill="both", expand=True)
        c.tag_configure("r", justify="right")
        c.tag_configure("l", justify="left")
        c.tag_configure("center", justify="center", foreground=MUTED, font=self.FS, spacing1=4)
        c.tag_configure("title", justify="center", foreground=TEXT, font=self.FH, spacing1=4)
        c.tag_configure("who_u", foreground=DIM, font=(self.F[0], 8), spacing1=14, justify="right")
        c.tag_configure("who_b", foreground=ACC, font=(self.F[0], 8, "bold"), spacing1=14, justify="right")
        c.tag_configure("u", foreground="#CDD1D6", lmargin1=40, lmargin2=40)
        c.tag_configure("b", font=self.FB, foreground="#FFFFFF")
        c.tag_configure("h", font=self.FH, foreground="#FFFFFF", spacing1=6)
        c.tag_configure("ic", font=self.MONO, background=RAISE)
        c.tag_configure("code", font=self.MONO, background="#0A0B0D", foreground="#D6D9DD", lmargin1=8, lmargin2=8)
        c.tag_configure("gap", font=(self.F[0], 4))
        c.tag_configure("muted", foreground=MUTED, font=self.FS)
        c.tag_configure("err", foreground=ERR)
        c.bind("<Key>", lambda e: None if (e.state & 4 and e.keysym.lower() in ("c", "a")) else "break")
        c.bind("<Button-3>", self.menu)
        self.toast_l = tk.Label(r, font=self.FS, fg=TEXT, bg=RAISE, padx=12, pady=5,
                                highlightthickness=1, highlightbackground=LINE)
        self.empty()
        r.after(400, self.inp.focus_set)

    def dark_titlebar(self):
        try:
            hwnd = u32.GetParent(self.root.winfo_id())
            self.hwnd = hwnd
            dwm = ctypes.windll.dwmapi
            dwm.DwmSetWindowAttribute(wt.HWND(hwnd), 20, ctypes.byref(ctypes.c_int(1)), 4)
            col = int(PANEL[5:7] + PANEL[3:5] + PANEL[1:3], 16)  # COLORREF 0x00BBGGRR
            dwm.DwmSetWindowAttribute(wt.HWND(hwnd), 35, ctypes.byref(ctypes.c_int(col)), 4)
        except Exception as e:
            log("titlebar", e)

    def empty(self):
        c = self.chat
        c.delete("1.0", "end")
        c.insert("end", "\n\n\n\n\n")
        c.insert("end", "آماده‌ام\n", "title")
        c.insert("end", "سؤالت رو بپرس یا از دکمه‌های پایین استفاده کن.\n", "center")
        c.insert("end", "Ctrl+Shift+Win+S  =  اسکرین‌شات بازی برای من\n", "center")
        self.is_empty = True

    def toast(self, msg, ms=2400):
        self.toast_l.config(text=msg)
        self.toast_l.place(relx=0.5, rely=1.0, y=-150, anchor="s")
        self.toast_l.lift()
        if getattr(self, "_tid", None):
            self.root.after_cancel(self._tid)
        self._tid = self.root.after(ms, self.toast_l.place_forget)

    def menu(self, e):
        m = tk.Menu(self.root, tearoff=0, bg=RAISE, fg=TEXT, activebackground="#4A3A1C", activeforeground=TEXT,
                    bd=0, font=self.FS)
        m.add_command(label="کپی", command=lambda: self.copy(self.chat.get("sel.first", "sel.last")
                                                              if self.chat.tag_ranges("sel") else ""))
        m.add_command(label="کپی آخرین پاسخ", command=lambda: self.copy(self.acc))
        m.add_command(label="دوباره بپرس", command=self.retry)
        m.tk_popup(e.x_root, e.y_root)

    def copy(self, t):
        if t:
            self.root.clipboard_clear()
            self.root.clipboard_append(t)
            self.toast("کپی شد")

    # ---- input ----
    def on_type(self, e=None):
        self.inp.changed()

    def on_paste(self, e):
        try:
            data = ImageGrab.grabclipboard()
        except Exception:
            data = None
        if isinstance(data, Image.Image):
            self.add_pending(data)
            return "break"
        if isinstance(data, list):
            imgs = [p for p in data if p.lower().endswith((".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"))]
            for p in imgs:
                self.add_pending(Image.open(p))
            if imgs:
                return "break"
        return None

    def attach(self):
        for p in filedialog.askopenfilenames(parent=self.root, title="انتخاب عکس",
                                             filetypes=[("Images", "*.png *.jpg *.jpeg *.webp *.bmp *.gif")]):
            try:
                self.add_pending(Image.open(p))
            except Exception:
                self.toast("این فایل باز نشد")

    def add_pending(self, im):
        if len(self.pending) >= 6:
            return self.toast("حداکثر ۶ عکس")
        b64 = to_b64(im)
        th = im.convert("RGB")
        th.thumbnail((96, 54))
        ph = ImageTk.PhotoImage(th)
        item = {"b64": b64, "thumb": im.convert("RGB"), "ph": ph}
        lb = tk.Label(self.pv, image=ph, bg=BG, cursor="hand2", highlightthickness=1, highlightbackground=LINE)
        lb.pack(side="right", padx=(0, 6), pady=(0, 6))
        lb.bind("<Button-1>", lambda e: self.remove_pending(item))
        item["w"] = lb
        self.pending.append(item)

    def remove_pending(self, item):
        item["w"].destroy()
        self.pending.remove(item)

    def take_pending(self):
        p = self.pending
        self.pending = []
        for it in p:
            it["w"].destroy()
        return p

    # ---- actions ----
    def on_send(self):
        if self.busy:
            return self.stop()
        text = self.inp.get("1.0", "end-1c").strip()
        imgs = self.take_pending()
        if not text and not imgs:
            return
        self.inp.delete("1.0", "end")
        self.on_type()
        self.send(text, imgs)

    def shot(self, prompt=None):
        if self.busy:
            return self.toast("صبر کن جواب تموم بشه")
        if prompt is None:
            prompt = self.inp.get("1.0", "end-1c").strip() or SHOT_PROMPT
            self.inp.delete("1.0", "end")
            self.on_type()
        try:
            game, gh = find_game()
            own = getattr(self, "hwnd", None)
            mine = monitor_of(own) if own else None
            if gh:
                box = monitor_of(gh)
            else:
                ms = [m for m in monitors() if m != mine] or monitors()
                box = max(ms, key=lambda m: (m[2] - m[0]) * (m[3] - m[1]))
            hide = box == mine and self.root.state() != "iconic"
            if hide:
                self.root.attributes("-alpha", 0.0)
                self.root.update()
                time.sleep(0.12)
            im = ImageGrab.grab(bbox=box, all_screens=True)
            if hide:
                self.root.attributes("-alpha", 1.0)
        except Exception as e:
            self.root.attributes("-alpha", 1.0)
            log("shot", e)
            return self.toast("اسکرین‌شات نشد")
        imgs = self.take_pending()
        imgs.insert(0, {"b64": to_b64(im), "thumb": im})
        self.send(prompt, imgs)

    def toggle_pin(self):
        on = not self.root.attributes("-topmost")
        self.root.attributes("-topmost", on)
        self.pin_b._fg = ACC if on else MUTED
        self.pin_b.config(text="\uE840" if on else "\uE718", fg=self.pin_b._fg)
        self.toast("همیشه روی بازی" if on else "سنجاق برداشته شد")

    def new_chat(self):
        if self.busy:
            self.stop()
        if self.sid and self.turns:
            threading.Thread(target=finalize, args=(self.sid, self.game)).start()
            self.toast("گفتگو خلاصه و ذخیره شد")
        self.sid, self.turns, self.refs, self.acc, self.last = None, 0, [], "", None
        self.empty()

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.stopped = True
            self.proc.kill()

    def retry(self):
        if self.last and not self.busy:
            self.send(*self.last)

    # ---- chat ----
    def at_bottom(self):
        return self.chat.yview()[1] > 0.97

    def send(self, text, imgs):
        if self.busy:
            return self.toast("صبر کن جواب تموم بشه")
        if not CLAUDE:
            return self.toast("claude CLI پیدا نشد")
        c = self.chat
        if self.is_empty:
            c.delete("1.0", "end")
            self.is_empty = False
        self.last = (text, imgs)
        c.insert("end", "تو  ·  " + time.strftime("%H:%M") + "\n", "who_u")
        if imgs:
            for it in imgs:
                th = it["thumb"].convert("RGB")
                th.thumbnail((260, 146))
                ph = ImageTk.PhotoImage(th)
                self.refs.append(ph)
                c.image_create("end", image=ph, padx=2, pady=3)
            c.insert("end", "\n", "r")
        if text:
            d = "r" if FA.search(text) else "l"
            c.insert("end", text + "\n", ("u", d))
        c.insert("end", "Claude\n", "who_b")
        c.mark_set("bstart", "end-1c")
        c.mark_gravity("bstart", "left")
        self.acc, self.tool_note, self.stopped = "", "", False
        self.busy = True
        self.send_b._bg, self.send_b._hbg = RAISE, LINE
        self.send_b._fg = self.send_b._hfg = TEXT
        self.send_b.config(text="\uE71A", bg=RAISE, fg=TEXT)
        self.render(thinking=True)
        c.see("end")
        threading.Thread(target=self.worker, args=(text, [i["b64"] for i in imgs], self.sid, self.game),
                         daemon=True).start()

    def render(self, thinking=False, final=False, err=False):
        self.render_due = False
        c = self.chat
        stick = self.at_bottom()
        c.delete("bstart", "end-1c")
        if self.tool_note:
            c.insert("end-1c", self.tool_note + "\n", ("muted", "r"))
        if thinking and not self.acc:
            c.insert("end-1c", "در حال فکر کردن…\n", ("muted", "r"))
        for s, tags in md_segments(self.acc):
            c.insert("end-1c", s, tags + (("err",) if err else ()))
        if final and not self.acc:
            c.insert("end-1c", ("متوقف شد." if self.stopped else "پاسخی نیامد.") + "\n", ("muted", "r"))
        if stick:
            c.see("end")

    def worker(self, text, images, sid, game):
        content = [{"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": b}}
                   for b in images]
        if text:
            content.append({"type": "text", "text": text})
        msg = {"type": "user", "message": {"role": "user", "content": content}}
        cmd = claude_cmd(sid, game) + ["--input-format", "stream-json", "--output-format", "stream-json",
                                       "--verbose", "--include-partial-messages"]
        try:
            p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 cwd=WORK, creationflags=NOWIN)
        except Exception as e:
            return self.q.put(("end", None, True, str(e)))
        self.proc = p
        err = []
        threading.Thread(target=lambda: err.append(p.stderr.read()), daemon=True).start()
        got, ended = False, False
        try:
            p.stdin.write((json.dumps(msg) + "\n").encode())
            p.stdin.close()
            for line in p.stdout:
                try:
                    o = json.loads(line)
                except ValueError:
                    continue
                t = o.get("type")
                if t == "stream_event":
                    ev = o.get("event") or {}
                    et = ev.get("type")
                    if et == "content_block_delta" and (ev.get("delta") or {}).get("type") == "text_delta":
                        got = True
                        self.q.put(("d", ev["delta"]["text"]))
                    elif et == "content_block_start" and (ev.get("content_block") or {}).get("type") in (
                            "tool_use", "server_tool_use"):
                        self.q.put(("tool", ev["content_block"].get("name", "")))
                    elif et == "message_start" and got:
                        self.q.put(("d", "\n\n"))
                elif t == "result":
                    ended = True
                    self.q.put(("end", o.get("session_id"), bool(o.get("is_error")),
                                "" if got else (o.get("result") or "")))
            p.wait(timeout=10)
        except Exception as e:
            log("worker", e)
        if not ended:
            time.sleep(0.2)
            e = "" if self.stopped else (err[0] if err else b"").decode("utf-8", "replace")[-300:]
            self.q.put(("end", None, not self.stopped, e))

    def poll(self):
        try:
            while True:
                ev = self.q.get_nowait()
                k = ev[0]
                if k == "d":
                    self.acc += ev[1]
                    if not self.render_due:
                        self.render_due = True
                        self.root.after(70, self.render)
                elif k == "tool":
                    self.tool_note = "در حال جستجو در وب…" if "Search" in ev[1] else "در حال خواندن صفحه وب…"
                    self.render(thinking=True)
                elif k == "end":
                    _, sid, error, extra = ev
                    if sid and not error:
                        self.sid = sid
                        self.turns += 1
                    if extra:
                        self.acc += ("\n\n" if self.acc else "") + extra
                    self.tool_note = ""
                    self.render(final=True, err=error and not self.stopped)
                    self.busy, self.proc = False, None
                    self.send_b._bg, self.send_b._hbg, self.send_b._fg, self.send_b._hfg = ACC, ACCH, INK, INK
                    self.send_b.config(text="\uE724", bg=ACC, fg=INK)
                elif k == "hotkey":
                    self.shot(None)
                elif k == "info":
                    self.toast(ev[1], 4000)
                elif k == "hw":
                    self.hw_done(*ev[1:])
                elif k == "inp":
                    a = ev[1]
                    if a == "enter":
                        self.on_send()
                    elif a == "esc":
                        self.stop()
                    elif a == "paste":
                        self.on_paste(None)
                    else:
                        self.inp.changed()
        except queue.Empty:
            pass
        self.root.after(60, self.poll)

    # ---- hardware watch (every 20 min, local, no tokens) ----
    def hw_tick(self, manual=False):
        if not manual:
            self.root.after(HW_EVERY, self.hw_tick)
        if self.hw_running:
            return
        self.hw_running = True
        if manual:
            self.toast("در حال بررسی سخت‌افزار…")
        gpid = None
        if self.game_hwnd:
            pid = wt.DWORD()
            u32.GetWindowThreadProcessId(wt.HWND(self.game_hwnd), ctypes.byref(pid))
            gpid = pid.value

        def run():
            try:
                probs, summ = hw_check(gpid)
            except Exception as e:
                log("hw", e)
                probs, summ = [], "بررسی ناموفق"
            self.q.put(("hw", probs, summ, manual))

        threading.Thread(target=run, daemon=True).start()

    def hw_done(self, probs, summ, manual):
        self.hw_running = False
        lvl = max([p[0] for p in probs], default=0)
        self.hw_lbl.config(text=f"●  {summ.split('  ·  ')[0]}", fg=(OK, ACC, ERR)[lvl])
        log("hw", summ, "|", "; ".join(p[1] for p in probs) or "ok")
        key = tuple(sorted(p[1].split(":")[0] for p in probs))
        repeat = key == self.hw_last and time.time() - self.hw_alert_t < 3600
        self.hw_last = key
        if not probs:
            if manual:
                self.toast("سخت‌افزار سالمه  ·  " + summ, 5000)
            return
        if repeat and not manual:
            return
        self.hw_alert_t = time.time()
        msg = "\n".join(("⚠ " if l == 2 else "• ") + t for l, t in sorted(probs, reverse=True))
        if not self.busy:
            c = self.chat
            if self.is_empty:
                c.delete("1.0", "end")
                self.is_empty = False
            c.insert("end", "پایش سخت‌افزار  ·  " + time.strftime("%H:%M") + "\n", "who_b")
            c.insert("end", msg + "\n" + summ + "\n", ("r", "err" if lvl == 2 else "muted"))
            c.see("end")
        self.hw_popup(msg, summ, lvl)

    def hw_popup(self, msg, summ, lvl):
        try:
            import winsound
            winsound.MessageBeep(0x30 if lvl == 2 else 0x40)
        except Exception:
            pass
        w = tk.Toplevel(self.root)
        w.overrideredirect(True)
        w.attributes("-topmost", True)
        w.configure(bg=ERR if lvl == 2 else ACC)
        f = tk.Frame(w, bg=PANEL)
        f.pack(fill="both", expand=True, padx=2, pady=2)
        tk.Label(f, text="Claude Chat  ·  هشدار سخت‌افزار", font=self.FB, fg=ERR if lvl == 2 else ACC,
                 bg=PANEL, anchor="e").pack(fill="x", padx=12, pady=(10, 4))
        tk.Label(f, text=msg, font=self.F, fg=TEXT, bg=PANEL, justify="right", wraplength=380,
                 anchor="e").pack(fill="x", padx=12)
        tk.Label(f, text=summ, font=self.FS, fg=MUTED, bg=PANEL, anchor="e").pack(fill="x", padx=12, pady=(4, 10))
        w.update_idletasks()
        sw = w.winfo_screenwidth()
        w.geometry(f"+{sw - w.winfo_reqwidth() - 24}+24")
        for x in (w, f) + tuple(f.winfo_children()):
            x.bind("<Button-1>", lambda e: w.destroy())
        w.after(30000, lambda: w.winfo_exists() and w.destroy())

    def detect_game(self):
        try:
            g, h = find_game()
        except Exception:
            g, h = None, None
        if g != self.game:
            self.game = g
            self.game_lbl.config(text=f"●  {g}" if g else "", fg=OK if g else DIM)
        self.root.after(4000, self.detect_game)

    def hotkey_loop(self):
        for mod, name in ((0x2 | 0x4 | 0x8 | 0x4000, "Ctrl+Shift+Win+S"), (0x2 | 0x1 | 0x4000, "Ctrl+Alt+S")):
            if u32.RegisterHotKey(None, 1, mod, 0x53):
                log("hotkey", name)
                if name != "Ctrl+Shift+Win+S":
                    self.q.put(("info", "Ctrl+Shift+Win+S آزاد نبود؛ شورت‌کات: " + name))
                break
        else:
            log("hotkey failed")
            self.q.put(("info", "شورت‌کات ثبت نشد"))
            return
        msg = wt.MSG()
        while u32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == 0x0312:
                self.q.put(("hotkey",))

    # ---- window ----
    def restore_geom(self):
        g = "440x800"
        try:
            s = json.load(open(GEOM))
            x, y = s["x"], s["y"]
            if any(m[0] <= x + 50 < m[2] and m[1] <= y + 20 < m[3] for m in monitors()):
                g = f"{s['w']}x{s['h']}+{x}+{y}"
        except Exception:
            pass
        self.root.geometry(g)

    def save_geom(self):
        try:
            if self.root.state() == "normal":
                json.dump({"w": self.root.winfo_width(), "h": self.root.winfo_height(),
                           "x": self.root.winfo_x(), "y": self.root.winfo_y()}, open(GEOM, "w"))
        except Exception:
            pass

    def on_close(self):
        self.save_geom()
        self.stop()
        self.root.withdraw()
        if self.sid and self.turns:  # non-daemon thread: process stays alive until the note is written
            threading.Thread(target=finalize, args=(self.sid, self.game)).start()
        self.root.destroy()


def main():
    os.makedirs(WORK, exist_ok=True)
    k32.CreateMutexW(None, False, "ClaudeChat.App.Single")
    if k32.GetLastError() == 183:  # already running: bring it forward
        h = u32.FindWindowW(None, TITLE)
        if h:
            u32.ShowWindow(h, 9)
            u32.SetForegroundWindow(h)
        return
    App().root.mainloop()


if __name__ == "__main__":
    main()
