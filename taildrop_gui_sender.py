"""Taildrop GUI Sender: send files from one tailnet device to another."""

import ctypes
import datetime
import json
import os
import queue
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import zlib

import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from tkinter import font as tkfont

# Pillow, zipfile and pystray are imported where they are used, so the window opens faster.

try:
    from tkinterdnd2 import DND_FILES, DND_TEXT, TkinterDnD

    class Root(tk.Tk, TkinterDnD.DnDWrapper):
        """Tk root with drag and drop methods. The tkdnd library itself is loaded
        after the window is on screen (see App.finish_startup)."""
except Exception:  # drag and drop is optional
    TkinterDnD = None
    Root = tk.Tk

APP_NAME = "Taildrop GUI Sender"
APP_DIR = os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"), "TaildropGUISender")
SETTINGS_PATH = os.path.join(APP_DIR, "settings.json")
INSTANCE_PATH = os.path.join(APP_DIR, "instance.json")
TEMP_ROOT = os.path.join(tempfile.gettempdir(), "TaildropGUISender")
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
CREATE_NO_WINDOW = 0x08000000

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".tif", ".tiff", ".ico"}
PREVIEW_SIZES = {"small": 32, "medium": 64, "large": 128}
DEFAULT_IMAGE_NAME = "Pasted image {date} {time}"
DEFAULT_TEXT_NAME = "Pasted text {date} {time}"

DEFAULT_SETTINGS = {
    "previews": True,
    "preview_size": "small",
    "clear_after_send": True,
    "zip_folders": True,
    "image_name": DEFAULT_IMAGE_NAME,
    "text_name": DEFAULT_TEXT_NAME,
    "start_with_windows": False,
    "tray": False,
    "send_to_menu": False,
    "selected_devices": [],
    "geometry": "",
}

# Colors
LIST_BG = "#FFFFFF"
HEADER_BG = "#F5F5F5"
BORDER = "#B4B4B4"
SEPARATOR = "#ECECEC"
DROP_BORDER = "#0078D7"
DROP_BG = "#E5F1FB"
MUTED = "#6B6B6B"
RED = "#C42B1C"
GREEN = "#107C10"
X_FG = "#8A8A8A"


# ----------------------------------------------------------------------------- helpers

def load_settings():
    settings = dict(DEFAULT_SETTINGS)
    try:
        with open(SETTINGS_PATH, "r", encoding="utf-8") as f:
            saved = json.load(f)
        if isinstance(saved, dict):
            settings.update({k: v for k, v in saved.items() if k in DEFAULT_SETTINGS})
    except (OSError, ValueError):
        pass
    if settings["preview_size"] not in PREVIEW_SIZES:
        settings["preview_size"] = "small"
    return settings


def save_settings(settings):
    try:
        os.makedirs(APP_DIR, exist_ok=True)
        tmp = SETTINGS_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(settings, f, indent=2)
        os.replace(tmp, SETTINGS_PATH)
    except OSError:
        pass


def decode(data):
    if not data:
        return ""
    return data.decode("utf-8", errors="replace").lstrip("﻿")


def strip_ansi(text):
    return re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", text).replace("\r", "\n")


def find_tailscale():
    found = shutil.which("tailscale")
    if found:
        return found
    for var in ("ProgramW6432", "ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        base = os.environ.get(var)
        if base:
            path = os.path.join(base, "Tailscale", "tailscale.exe")
            if os.path.isfile(path):
                return path
    return None


def run_tailscale(exe, args, timeout=None):
    """Run the Tailscale CLI without flashing a console window."""
    return subprocess.run(
        [exe] + args,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
        creationflags=CREATE_NO_WINDOW,
    )


def describe_tailscale_problem(exe):
    try:
        r = run_tailscale(exe, ["status", "--json"], timeout=8)
        state = json.loads(decode(r.stdout) or "{}").get("BackendState", "")
    except (OSError, ValueError, subprocess.TimeoutExpired):
        state = ""
    if state == "Stopped":
        return "Tailscale is turned off. Turn it on and this list will update."
    if state in ("NeedsLogin", "NoState"):
        return "Tailscale is not logged in. Log in and this list will update."
    if state == "NeedsMachineAuth":
        return "This PC is waiting for approval on your tailnet."
    return "Tailscale is not running. Start Tailscale and this list will update."


def load_devices(exe):
    """Return (devices, error). Uses `tailscale file cp --targets`, which only lists
    devices that can receive Taildrop files and never includes this PC."""
    if not exe:
        return None, "Tailscale is not installed. Install it from tailscale.com and restart this app."
    try:
        r = run_tailscale(exe, ["file", "cp", "--targets"], timeout=10)
    except subprocess.TimeoutExpired:
        return None, "Tailscale is not responding."
    except OSError:
        return None, "Tailscale could not be started."
    if r.returncode != 0:
        return None, describe_tailscale_problem(exe)
    devices = []
    for line in decode(r.stdout).splitlines():
        parts = line.split("\t")
        if len(parts) < 2 or not parts[1].strip():
            continue
        status = parts[2].strip().lower() if len(parts) > 2 else ""
        devices.append({"name": parts[1].strip(), "online": "offline" not in status})
    devices.sort(key=lambda d: (not d["online"], d["name"].lower()))
    return devices, None


def send_error(output):
    """Turn Tailscale CLI output into (kind, message). kind 'device' means the
    message reads after a device name, e.g. 'laptop' + ' not online'."""
    low = output.lower()
    if "offline" in low or "502 bad gateway" in low:
        return ("device", "not online")
    if "no such host" in low or "unknown target" in low or ("not found" in low and "lookup" in low):
        return ("device", "not found")
    if "cannot find the file" in low or "no such file" in low:
        return ("other", "File is missing")
    if "access is denied" in low or "permission denied" in low:
        return ("other", "File could not be read")
    if "not a valid target" in low or "owned by" in low or "file sharing" in low:
        return ("device", "can't receive files")
    if "failed to connect to local tailscale" in low or "is tailscale running" in low:
        return ("other", "Tailscale is not running")
    lines = [ln.strip() for ln in strip_ansi(output).splitlines() if ln.strip() and not ln.startswith("#")]
    msg = lines[-1] if lines else "Unknown error"
    msg = msg.replace("—", ",").replace("–", ",")
    return ("other", msg[:80])


def format_size(n):
    if n is None:
        return ""
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            if unit == "B":
                return f"{n} B"
            return f"{n:.0f} {unit}" if n >= 100 else f"{n:.1f} {unit}"
        n /= 1024
    return ""


def type_label(name):
    ext = os.path.splitext(name)[1]
    return ext[1:].upper() if ext else "File"


def safe_filename(text, fallback):
    text = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", text).strip().rstrip(".")
    return text or fallback


def fill_pattern(pattern, fallback):
    now = datetime.datetime.now()
    name = (pattern or fallback).replace("{date}", now.strftime("%Y-%m-%d")).replace("{time}", now.strftime("%H%M%S"))
    return safe_filename(name, safe_filename(fallback.replace("{date}", "").replace("{time}", ""), "Pasted"))


def unique_path(folder, filename):
    stem, ext = os.path.splitext(filename)
    path = os.path.join(folder, filename)
    n = 2
    while os.path.exists(path):
        path = os.path.join(folder, f"{stem} ({n}){ext}")
        n += 1
    return path


def clipboard_has_format(name):
    try:
        user32 = ctypes.windll.user32
        fmt = user32.RegisterClipboardFormatW(name)
        return bool(fmt and user32.IsClipboardFormatAvailable(fmt))
    except Exception:
        return False


def launch_command():
    """(program, arguments) that start this app, for the Run key and the Send to shortcut."""
    if getattr(sys, "frozen", False):
        return sys.executable, ""
    exe = sys.executable
    pythonw = os.path.join(os.path.dirname(exe), "pythonw.exe")
    if os.path.isfile(pythonw):
        exe = pythonw
    return exe, f'"{os.path.abspath(__file__)}"'


def set_start_with_windows(enabled):
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
        if enabled:
            program, args = launch_command()
            winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, f'"{program}" {args} --startup'.replace("  ", " "))
        else:
            try:
                winreg.DeleteValue(key, APP_NAME)
            except FileNotFoundError:
                pass


def send_to_shortcut_path():
    return os.path.join(os.environ.get("APPDATA", ""), "Microsoft", "Windows", "SendTo", APP_NAME + ".lnk")


class _GUID(ctypes.Structure):
    _fields_ = [("Data1", ctypes.c_uint32), ("Data2", ctypes.c_uint16), ("Data3", ctypes.c_uint16),
                ("Data4", ctypes.c_ubyte * 8)]

    @classmethod
    def parse(cls, text):
        return cls.from_buffer_copy(uuid.UUID(text).bytes_le)


def _com_method(obj, index, *argtypes, restype=ctypes.HRESULT):
    """Method number `index` of a COM object's vtable. HRESULT failures raise OSError."""
    vtable = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
    return ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(vtable[index])


def create_shortcut(path, target, args, description):
    """Write a .lnk file with the Windows Shell's own ShellLink object (what Explorer uses),
    called directly through ctypes. No PowerShell, no extra process."""
    ole32 = ctypes.OleDLL("ole32")
    init = ctypes.windll.ole32.CoInitialize(None)  # 0 or 1: we must balance it; tkdnd may have done it already
    try:
        link = ctypes.c_void_p()
        ole32.CoCreateInstance(ctypes.byref(_GUID.parse("00021401-0000-0000-C000-000000000046")), None, 1,
                               ctypes.byref(_GUID.parse("000214F9-0000-0000-C000-000000000046")), ctypes.byref(link))
        try:
            _com_method(link, 20, ctypes.c_wchar_p)(link, target)       # IShellLinkW::SetPath
            _com_method(link, 11, ctypes.c_wchar_p)(link, args)         # IShellLinkW::SetArguments
            _com_method(link, 7, ctypes.c_wchar_p)(link, description)   # IShellLinkW::SetDescription
            persist = ctypes.c_void_p()
            _com_method(link, 0, ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p))(
                link, ctypes.byref(_GUID.parse("0000010B-0000-0000-C000-000000000046")), ctypes.byref(persist))
            try:
                _com_method(persist, 6, ctypes.c_wchar_p, ctypes.c_int)(persist, path, 1)  # IPersistFile::Save
            finally:
                _com_method(persist, 2, restype=ctypes.c_ulong)(persist)  # Release
        finally:
            _com_method(link, 2, restype=ctypes.c_ulong)(link)  # Release
    finally:
        if init in (0, 1):
            ctypes.windll.ole32.CoUninitialize()


def set_send_to_menu(enabled):
    path = send_to_shortcut_path()
    if not enabled:
        if os.path.exists(path):
            os.remove(path)
        return
    program, args = launch_command()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    create_shortcut(path, program, args, "Send with " + APP_NAME)
    if not os.path.exists(path):
        raise OSError("The shortcut could not be created.")


def make_icon_image(size=64):
    """Placeholder icon for the tray: plain dark square with an up arrow."""
    from PIL import Image, ImageDraw
    img = Image.new("RGBA", (size, size), (43, 43, 43, 255))
    d = ImageDraw.Draw(img)
    s = size / 64
    d.polygon([(32 * s, 12 * s), (52 * s, 34 * s), (40 * s, 34 * s), (40 * s, 52 * s),
               (24 * s, 52 * s), (24 * s, 34 * s), (12 * s, 34 * s)], fill=(255, 255, 255, 255))
    return img


def make_icon_photo(size=32):
    """The same placeholder icon as a Tk image, so the window needs no Pillow at startup."""
    photo = tk.PhotoImage(width=size, height=size)
    photo.put("#2b2b2b", to=(0, 0, size, size))
    s = size / 64
    for y in range(size):
        yy = (y + 0.5) / s
        if 12 <= yy < 34:
            half = (yy - 12) / 22 * 20
            x0, x1 = 32 - half, 32 + half
        elif 34 <= yy < 52:
            x0, x1 = 24, 40
        else:
            continue
        a, b = int(round(x0 * s)), int(round(x1 * s))
        if b > a:
            photo.put("#ffffff", to=(a, y, b, y + 1))
    return photo


# ----------------------------------------------------------------------------- single instance

_instance_mutex = None


def another_instance_running():
    """Instant check using a named Windows mutex. Only when one exists do we try to
    connect: on Windows a refused connection to localhost takes about 2 seconds."""
    global _instance_mutex
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    name = "Local\\TaildropGUISender-%08x" % zlib.crc32(os.path.normcase(APP_DIR).encode("utf-8"))
    _instance_mutex = kernel32.CreateMutexW(None, False, name)
    return ctypes.get_last_error() == 183  # ERROR_ALREADY_EXISTS

def forward_to_running_instance(paths):
    """If the app is already open, hand it our files and return True."""
    try:
        with open(INSTANCE_PATH, "r", encoding="utf-8") as f:
            info = json.load(f)
        with socket.create_connection(("127.0.0.1", int(info["port"])), timeout=1.5) as s:
            s.sendall((json.dumps({"token": info["token"], "paths": paths}) + "\n").encode("utf-8"))
            s.settimeout(3)
            return s.recv(16).startswith(b"ok")
    except (OSError, ValueError, KeyError, TypeError):
        return False


class InstanceServer:
    def __init__(self, on_message):
        self.on_message = on_message
        self.token = uuid.uuid4().hex
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(5)
        try:
            with open(INSTANCE_PATH, "w", encoding="utf-8") as f:
                json.dump({"port": self.sock.getsockname()[1], "token": self.token}, f)
        except OSError:
            pass
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            try:
                conn.settimeout(3)
                data = b""
                while not data.endswith(b"\n") and len(data) < 1_000_000:
                    chunk = conn.recv(65536)
                    if not chunk:
                        break
                    data += chunk
                msg = json.loads(data.decode("utf-8"))
                if msg.get("token") == self.token:
                    self.on_message([p for p in msg.get("paths", []) if isinstance(p, str)])
                    conn.sendall(b"ok")
            except (OSError, ValueError):
                pass
            finally:
                conn.close()

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass
        try:
            with open(INSTANCE_PATH, "r", encoding="utf-8") as f:
                ours = json.load(f).get("token") == self.token
            if ours:
                os.remove(INSTANCE_PATH)
        except (OSError, ValueError):
            pass


# ----------------------------------------------------------------------------- data

class Item:
    _next_id = 0

    def __init__(self, path, name, size, temp=False, source=None):
        Item._next_id += 1
        self.id = Item._next_id
        self.path = path
        self.name = name
        self.size = size
        self.temp = temp  # file lives in our temp folder and is deleted with the row
        self.source = os.path.normcase(os.path.abspath(source)) if source else None
        self.is_image = os.path.splitext(name)[1].lower() in IMAGE_EXTS
        self.state = "ready"  # ready, zipping, broken, queued, sending, done, failed
        self.status = "Ready"
        self.status_color = MUTED
        self.animate = False
        self.row = None
        self.status_label = None

    def discard_temp(self):
        if self.temp and self.path:
            try:
                os.remove(self.path)
            except OSError:
                pass


# ----------------------------------------------------------------------------- app

class App:
    def __init__(self, initial_paths, startup):
        self.settings = load_settings()
        self.tailscale = find_tailscale()
        self.events = queue.Queue()
        self.items = []
        self.devices = []
        self.device_error = None
        self.device_vars = {}
        self.device_checks = []
        self.device_key = None
        self.selected = set(self.settings["selected_devices"])
        self.sending = False
        self.batch_ids = set()
        self.refreshing = False
        self.last_refresh = 0.0
        self.tick = 0
        self.tray = None
        self.thumbs = {}
        self.dragging = False

        self.settings_view = None  # built the first time Settings is opened
        self.temp_dir = os.path.join(TEMP_ROOT, uuid.uuid4().hex[:8])
        os.makedirs(self.temp_dir, exist_ok=True)

        self.root = Root()
        self.root.title(APP_NAME)
        self.scale = self.root.winfo_fpixels("1i") / 96.0
        self.root.minsize(int(600 * self.scale), int(460 * self.scale))
        self.root.geometry(self.settings["geometry"] or f"{int(760 * self.scale)}x{int(560 * self.scale)}")
        self.icon_photo = make_icon_photo()
        self.root.iconphoto(True, self.icon_photo)

        style = ttk.Style(self.root)
        if "vista" in style.theme_names():
            style.theme_use("vista")
        self.bg = style.lookup("TFrame", "background") or "#F0F0F0"
        self.root.configure(bg=self.bg)
        self.font = tkfont.nametofont("TkDefaultFont")
        self.bold = self.font.copy()
        self.bold.configure(weight="bold")
        self.title_font = self.font.copy()
        self.title_font.configure(weight="bold", size=self.font.cget("size") + 1)

        self.build_main()
        self.show_main()

        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.root.bind("<Control-v>", self.on_paste)
        self.root.bind("<Control-V>", self.on_paste)
        self.root.bind("<Control-Return>", lambda e: self.start_send())
        self.root.bind("<Control-o>", lambda e: self.upload_files())
        self.root.bind("<FocusIn>", self.on_focus)

        self.server = InstanceServer(lambda paths: self.events.put(("open", paths)))

        if startup:
            if self.settings["tray"]:
                self.root.withdraw()
            else:
                self.root.iconify()
        if initial_paths:
            self.add_paths(initial_paths)

        self.refresh_devices()
        self.root.after(50, self.process_events)
        self.root.after(350, self.animate)
        self.root.after(10000, self.periodic_refresh)
        self.update_send_button()
        # Put the window on screen now, then load everything it doesn't need yet.
        if not startup:
            self.root.update()
        self.root.after(1, self.finish_startup)

    def finish_startup(self):
        if TkinterDnD:
            try:
                TkinterDnD._require(self.root)
                self.root.drop_target_register(DND_FILES, DND_TEXT)
                self.root.dnd_bind("<<DropEnter>>", self.on_drag_enter)
                self.root.dnd_bind("<<DropPosition>>", lambda e: e.action)
                self.root.dnd_bind("<<DropLeave>>", self.on_drag_leave)
                self.root.dnd_bind("<<Drop>>", self.on_drop)
            except (RuntimeError, tk.TclError):
                pass  # drag and drop unavailable; everything else still works
        if self.settings["tray"]:
            self.ensure_tray()

        def background():
            # Remove temp folders left by earlier runs, then warm up Pillow for the first paste.
            try:
                for old in os.listdir(TEMP_ROOT):
                    if os.path.join(TEMP_ROOT, old) != self.temp_dir:
                        shutil.rmtree(os.path.join(TEMP_ROOT, old), ignore_errors=True)
            except OSError:
                pass
            try:
                import PIL.Image, PIL.ImageGrab, PIL.ImageOps, PIL.ImageTk  # noqa: F401
            except ImportError:
                pass

        threading.Thread(target=background, daemon=True).start()

    # ------------------------------------------------------------------ layout: main view

    def build_main(self):
        s = self.scale
        m = self.main = ttk.Frame(self.root, padding=(int(14 * s), int(12 * s), int(14 * s), int(12 * s)))
        m.columnconfigure(0, weight=1)
        m.rowconfigure(3, weight=1)

        top = ttk.Frame(m)
        top.grid(row=0, column=0, sticky="ew")
        ttk.Label(top, text="Send to", font=self.title_font).pack(side="left")
        self.btn_deselect = ttk.Button(top, text="Deselect all", command=self.deselect_all)
        self.btn_deselect.pack(side="right")
        self.btn_select = ttk.Button(top, text="Select all", command=self.select_all)
        self.btn_select.pack(side="right", padx=(0, int(6 * s)))

        self.dev_frame = ttk.Frame(m)
        self.dev_frame.grid(row=1, column=0, sticky="ew", pady=(int(6 * s), 0))
        self.dev_frame.bind("<Configure>", lambda e: self.layout_devices())
        self.dev_msg = ttk.Label(self.dev_frame, text="Looking for devices...", foreground=MUTED)

        # Hint line with bold keywords.
        self.hint = tk.Text(m, height=1, wrap="word", borderwidth=0, highlightthickness=0, bg=self.bg,
                            font=self.font, cursor="arrow", takefocus=0, exportselection=False)
        self.hint.tag_configure("b", font=self.bold)
        for text, tag in (("Ctrl+V", "b"), (", ", ""), ("Upload", "b"), (", ", ""), ("Drag and drop", "b"),
                          (", or ", ""), ("Directly enter", "b"),
                          (" your images, text, files, folders, and more!", "")):
            self.hint.insert("end", text, tag)
        self.hint.configure(state="disabled")
        for seq in ("<Button-1>", "<B1-Motion>", "<Double-Button-1>"):
            self.hint.bind(seq, lambda e: "break")
        self.hint.bind("<Configure>", self.fit_hint)
        self.hint.grid(row=2, column=0, sticky="ew", pady=(int(12 * s), int(6 * s)))

        # The list, which is also the drop zone.
        self.list_box = tk.Frame(m, bg=LIST_BG, highlightthickness=1, highlightbackground=BORDER,
                                 highlightcolor=BORDER)
        self.list_box.grid(row=3, column=0, sticky="nsew")
        self.list_box.columnconfigure(0, weight=1)
        self.list_box.rowconfigure(2, weight=1)
        self.header = tk.Frame(self.list_box, bg=HEADER_BG)
        self.header.grid(row=0, column=0, sticky="ew")
        tk.Frame(self.list_box, bg=BORDER, height=1).grid(row=1, column=0, columnspan=2, sticky="ew")
        self.header_fill = tk.Frame(self.list_box, bg=HEADER_BG)
        self.header_fill.grid(row=0, column=1, sticky="nsew")
        self.canvas = tk.Canvas(self.list_box, bg=LIST_BG, highlightthickness=0, borderwidth=0)
        self.canvas.grid(row=2, column=0, sticky="nsew")
        self.scrollbar = ttk.Scrollbar(self.list_box, orient="vertical", command=self.canvas.yview)
        self.scrollbar.grid(row=2, column=1, sticky="ns")
        self.canvas.configure(yscrollcommand=self.scrollbar.set)
        self.inner = tk.Frame(self.canvas, bg=LIST_BG)
        self.inner_window = self.canvas.create_window(0, 0, window=self.inner, anchor="nw")
        self.placeholder = self.canvas.create_text(0, 0, text="Drop files, folders, or text here",
                                                   fill=MUTED, font=self.font)
        self.canvas.bind("<Configure>", self.on_canvas_resize)
        self.inner.bind("<Configure>", lambda e: self.canvas.configure(scrollregion=self.canvas.bbox(self.inner_window)))
        self.root.bind_all("<MouseWheel>", self.on_wheel)
        self.build_header()

        # Inline text entry (hidden until "Enter text").
        self.text_frame = ttk.Frame(m)
        self.text_frame.columnconfigure(0, weight=1)
        ttk.Label(self.text_frame, text="Text to send (arrives as a .txt file)").grid(row=0, column=0, sticky="w")
        self.text_box = tk.Text(self.text_frame, height=5, wrap="word", font=self.font, relief="solid",
                                borderwidth=1, highlightthickness=0, undo=True)
        self.text_box.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(int(4 * s), int(6 * s)))
        self.text_box.bind("<Control-Return>", lambda e: (self.add_entered_text(), "break")[1])
        self.text_box.bind("<Escape>", lambda e: self.hide_text_box())
        tb = ttk.Frame(self.text_frame)
        tb.grid(row=2, column=0, sticky="e")
        ttk.Button(tb, text="Cancel", command=self.hide_text_box).pack(side="right")
        ttk.Button(tb, text="Add", command=self.add_entered_text).pack(side="right", padx=(0, int(6 * s)))

        self.notice = ttk.Label(m, text="", foreground=MUTED)
        self.notice.grid(row=5, column=0, sticky="ew", pady=(int(6 * s), 0))
        self.notice.bind("<Configure>", lambda e: self.notice.configure(wraplength=max(100, e.width)))

        bar = ttk.Frame(m)
        bar.grid(row=6, column=0, sticky="ew", pady=(int(8 * s), 0))
        ttk.Button(bar, text="Settings", command=self.show_settings).pack(side="left")
        self.btn_send = ttk.Button(bar, text="Send", command=self.start_send, default="active")
        self.btn_send.pack(side="right")
        self.btn_clear = ttk.Button(bar, text="Clear", command=self.clear_list)
        self.btn_clear.pack(side="right", padx=(0, int(6 * s)))
        ttk.Button(bar, text="Enter text", command=self.show_text_box).pack(side="right", padx=(0, int(6 * s)))
        self.btn_upload = ttk.Button(bar, text="Upload", command=self.show_upload_menu)
        self.btn_upload.pack(side="right", padx=(0, int(6 * s)))
        self.upload_menu = tk.Menu(self.root, tearoff=0)
        self.upload_menu.add_command(label="Files...", command=self.upload_files)
        self.upload_menu.add_command(label="Folder...", command=self.upload_folder)

    def column_setup(self, frame):
        s = self.scale
        frame.grid_columnconfigure(0, minsize=int(30 * s))
        thumb = self.preview_px() + int(8 * s) if self.settings["previews"] else 0
        frame.grid_columnconfigure(1, minsize=thumb)
        frame.grid_columnconfigure(2, weight=1)
        frame.grid_columnconfigure(3, minsize=int(64 * s))
        frame.grid_columnconfigure(4, minsize=int(78 * s))
        frame.grid_columnconfigure(5, minsize=int(250 * s))

    def build_header(self):
        for w in self.header.winfo_children():
            w.destroy()
        self.column_setup(self.header)
        pad = int(4 * self.scale)
        for col, text in ((2, "Name"), (3, "Type"), (4, "Size"), (5, "Status")):
            tk.Label(self.header, text=text, bg=HEADER_BG, fg=MUTED, anchor="w", font=self.font).grid(
                row=0, column=col, sticky="w", pady=pad)

    def preview_px(self):
        return int(PREVIEW_SIZES[self.settings["preview_size"]] * self.scale)

    def fit_hint(self, event=None):
        try:
            lines = self.hint.count("1.0", "end", "displaylines")
            lines = lines[0] if isinstance(lines, tuple) else lines
        except tk.TclError:
            return
        lines = max(1, int(lines or 1))
        if int(self.hint.cget("height")) != lines:
            self.hint.configure(height=lines)

    def on_canvas_resize(self, event):
        self.canvas.itemconfigure(self.inner_window, width=event.width)
        self.canvas.coords(self.placeholder, event.width / 2, event.height / 2)

    def on_wheel(self, event):
        w = self.root.winfo_containing(event.x_root, event.y_root)
        while w is not None and w is not self.list_box:
            w = w.master
        if w is not None and self.inner.winfo_height() > self.canvas.winfo_height():
            self.canvas.yview_scroll(int(-event.delta / 120), "units")

    # ------------------------------------------------------------------ layout: settings view

    def build_settings(self):
        s = self.scale
        f = self.settings_view = ttk.Frame(self.root, padding=(int(14 * s), int(12 * s), int(14 * s), int(12 * s)))
        top = ttk.Frame(f)
        top.pack(fill="x")
        ttk.Button(top, text="Back", command=self.show_main).pack(side="left")
        ttk.Label(top, text="Settings", font=self.title_font).pack(side="left", padx=(int(12 * s), 0))

        self.v_previews = tk.BooleanVar(value=self.settings["previews"])
        self.v_size = tk.StringVar(value=self.settings["preview_size"])
        self.v_clear = tk.BooleanVar(value=self.settings["clear_after_send"])
        self.v_zip = tk.BooleanVar(value=self.settings["zip_folders"])
        self.v_image_name = tk.StringVar(value=self.settings["image_name"])
        self.v_text_name = tk.StringVar(value=self.settings["text_name"])
        self.v_startup = tk.BooleanVar(value=self.settings["start_with_windows"])
        self.v_tray = tk.BooleanVar(value=self.settings["tray"])
        self.v_sendto = tk.BooleanVar(value=self.settings["send_to_menu"])

        def section(title):
            ttk.Separator(f).pack(fill="x", pady=(int(14 * s), int(8 * s)))
            ttk.Label(f, text=title, font=self.bold).pack(anchor="w", pady=(0, int(4 * s)))

        indent = int(22 * s)
        section("List")
        ttk.Checkbutton(f, text="Show image previews", variable=self.v_previews,
                        command=self.on_previews_changed).pack(anchor="w")
        sizes = ttk.Frame(f)
        sizes.pack(anchor="w", padx=(indent, 0), pady=(int(2 * s), 0))
        ttk.Label(sizes, text="Preview size:").pack(side="left", padx=(0, int(8 * s)))
        self.size_buttons = []
        for key, label in (("small", "Small"), ("medium", "Medium"), ("large", "Large")):
            b = ttk.Radiobutton(sizes, text=label, value=key, variable=self.v_size, command=self.on_previews_changed)
            b.pack(side="left", padx=(0, int(10 * s)))
            self.size_buttons.append(b)
        ttk.Checkbutton(f, text="Clear the list after sending", variable=self.v_clear,
                        command=lambda: self.set_setting("clear_after_send", self.v_clear.get())).pack(anchor="w", pady=(int(4 * s), 0))

        section("Folders")
        ttk.Checkbutton(f, text="Zip folders automatically so they can be sent", variable=self.v_zip,
                        command=lambda: self.set_setting("zip_folders", self.v_zip.get())).pack(anchor="w")

        section("Names for pasted items")
        names = ttk.Frame(f)
        names.pack(fill="x")
        names.columnconfigure(1, weight=1)
        ttk.Label(names, text="Images:").grid(row=0, column=0, sticky="w", padx=(0, int(8 * s)))
        ttk.Entry(names, textvariable=self.v_image_name).grid(row=0, column=1, sticky="ew")
        ttk.Label(names, text=".png", foreground=MUTED).grid(row=0, column=2, sticky="w", padx=(int(4 * s), 0))
        ttk.Label(names, text="Text:").grid(row=1, column=0, sticky="w", padx=(0, int(8 * s)), pady=(int(4 * s), 0))
        ttk.Entry(names, textvariable=self.v_text_name).grid(row=1, column=1, sticky="ew", pady=(int(4 * s), 0))
        ttk.Label(names, text=".txt", foreground=MUTED).grid(row=1, column=2, sticky="w", padx=(int(4 * s), 0), pady=(int(4 * s), 0))
        ttk.Label(f, text="{date} and {time} are replaced with the current date and time.",
                  foreground=MUTED).pack(anchor="w", pady=(int(4 * s), 0))
        self.v_image_name.trace_add("write", lambda *a: self.set_setting("image_name", self.v_image_name.get()))
        self.v_text_name.trace_add("write", lambda *a: self.set_setting("text_name", self.v_text_name.get()))

        section("Windows")
        ttk.Checkbutton(f, text="Start with Windows", variable=self.v_startup,
                        command=self.on_startup_changed).pack(anchor="w")
        ttk.Checkbutton(f, text="Minimize to the tray when closed", variable=self.v_tray,
                        command=self.on_tray_changed).pack(anchor="w", pady=(int(2 * s), 0))
        ttk.Checkbutton(f, text='Add to the Explorer "Send to" menu', variable=self.v_sendto,
                        command=self.on_sendto_changed).pack(anchor="w", pady=(int(2 * s), 0))

        ttk.Separator(f).pack(fill="x", pady=(int(14 * s), int(8 * s)))
        where = self.tailscale or "not found"
        ttk.Label(f, text=f"Tailscale: {where}", foreground=MUTED).pack(anchor="w")
        self.settings_notice = ttk.Label(f, text="", foreground=RED)
        self.settings_notice.pack(anchor="w", pady=(int(6 * s), 0))
        self.update_size_buttons()

    def show_main(self):
        if self.settings_view is not None:
            self.settings_view.pack_forget()
        self.main.pack(fill="both", expand=True)

    def show_settings(self):
        if self.settings_view is None:
            self.build_settings()
        self.hide_text_box()
        self.main.pack_forget()
        self.settings_notice.configure(text="")
        self.settings_view.pack(fill="both", expand=True)

    def set_setting(self, key, value):
        self.settings[key] = value
        save_settings(self.settings)

    def update_size_buttons(self):
        state = "!disabled" if self.v_previews.get() else "disabled"
        for b in self.size_buttons:
            b.state([state])

    def on_previews_changed(self):
        self.settings["previews"] = self.v_previews.get()
        self.settings["preview_size"] = self.v_size.get()
        save_settings(self.settings)
        self.update_size_buttons()
        self.build_header()
        self.rebuild_rows()

    def on_startup_changed(self):
        want = self.v_startup.get()
        try:
            set_start_with_windows(want)
            self.set_setting("start_with_windows", want)
        except OSError as e:
            self.v_startup.set(not want)
            self.settings_notice.configure(text=f"Could not change the startup setting: {e}")

    def on_tray_changed(self):
        want = self.v_tray.get()
        self.set_setting("tray", want)
        if want:
            self.ensure_tray()
        else:
            self.stop_tray()

    def on_sendto_changed(self):
        want = self.v_sendto.get()
        try:
            set_send_to_menu(want)
            self.set_setting("send_to_menu", want)
        except (OSError, subprocess.SubprocessError) as e:
            self.v_sendto.set(not want)
            self.settings_notice.configure(text=f'Could not change the "Send to" menu: {e}')

    # ------------------------------------------------------------------ devices

    def refresh_devices(self):
        if self.refreshing:
            return
        self.refreshing = True
        self.last_refresh = time.time()

        def work():
            devices, err = load_devices(self.tailscale)
            self.events.put(("devices", devices, err))

        threading.Thread(target=work, daemon=True).start()

    def periodic_refresh(self):
        if self.root.state() != "withdrawn":
            self.refresh_devices()
        self.root.after(10000, self.periodic_refresh)

    def on_focus(self, event):
        if time.time() - self.last_refresh > 3:
            self.refresh_devices()

    def apply_devices(self, devices, err):
        self.refreshing = False
        self.devices = devices or []
        self.device_error = err
        key = (tuple((d["name"], d["online"]) for d in self.devices), err)
        if key == self.device_key:
            return
        self.device_key = key
        for w in self.dev_frame.winfo_children():
            if w is not self.dev_msg:
                w.destroy()
        self.device_vars = {}
        self.device_checks = []
        if err or not self.devices:
            self.dev_msg.configure(
                text=err or "No other devices on your tailnet can receive files. Taildrop may be turned off for your tailnet.",
                foreground=RED if err else MUTED)
        else:
            for d in self.devices:
                var = tk.BooleanVar(value=d["online"] and d["name"] in self.selected)
                text = d["name"] if d["online"] else f"{d['name']} (offline)"
                cb = ttk.Checkbutton(self.dev_frame, text=text, variable=var,
                                     command=lambda n=d["name"], v=var: self.on_device_toggled(n, v))
                if not d["online"]:
                    cb.state(["disabled"])
                self.device_vars[d["name"]] = var
                self.device_checks.append(cb)
        self.layout_devices()
        self.update_send_button()

    def layout_devices(self):
        for w in self.dev_frame.grid_slaves():
            w.grid_forget()
        if not self.device_vars:
            self.dev_msg.grid(row=0, column=0, sticky="w")
            self.dev_msg.configure(wraplength=max(200, self.dev_frame.winfo_width()))
            return
        width = max(1, self.dev_frame.winfo_width())
        cell = int(190 * self.scale)
        widest = max(cb.winfo_reqwidth() for cb in self.device_checks) + int(16 * self.scale)
        cell = max(cell, widest)
        cols = max(1, width // cell)
        for i, cb in enumerate(self.device_checks):
            cb.grid(row=i // cols, column=i % cols, sticky="w", padx=(0, int(12 * self.scale)), pady=int(1 * self.scale))
        for c in range(cols):
            self.dev_frame.grid_columnconfigure(c, minsize=cell, weight=0)

    def on_device_toggled(self, name, var):
        if var.get():
            self.selected.add(name)
        else:
            self.selected.discard(name)
        self.save_selection()

    def select_all(self):
        for d in self.devices:
            if d["online"]:
                self.selected.add(d["name"])
                self.device_vars[d["name"]].set(True)
        self.save_selection()

    def deselect_all(self):
        self.selected.clear()
        for var in self.device_vars.values():
            var.set(False)
        self.save_selection()

    def save_selection(self):
        self.set_setting("selected_devices", sorted(self.selected))
        self.update_send_button()

    def ticked_devices(self):
        return [d["name"] for d in self.devices if d["online"] and d["name"] in self.selected]

    # ------------------------------------------------------------------ adding items

    def known_sources(self):
        return {it.source for it in self.items if it.source}

    def add_paths(self, paths):
        added = dupes = 0
        known = self.known_sources()
        for p in paths:
            p = os.path.abspath(p)
            key = os.path.normcase(p)
            if key in known:
                dupes += 1
                continue
            if os.path.isdir(p):
                if not self.settings["zip_folders"]:
                    self.set_notice('Folders can\'t be sent as they are. Turn on "Zip folders" in Settings to send them.', RED)
                    continue
                self.add_folder(p)
            elif os.path.isfile(p):
                try:
                    size = os.path.getsize(p)
                except OSError:
                    size = None
                self.add_item(Item(p, os.path.basename(p), size, source=p))
            else:
                continue
            known.add(key)
            added += 1
        if dupes and not added:
            self.set_notice("That is already in the list.")
        return added

    def add_folder(self, folder):
        base = os.path.basename(folder.rstrip("\\/")) or (folder[0] + " drive" if folder[:1].isalpha() else "Folder")
        item = Item(None, base + ".zip", None, temp=True, source=folder)
        item.state = "zipping"
        self.add_item(item)
        self.set_status(item, "Zipping", MUTED, animate=True)
        dest = unique_path(self.temp_dir, base + ".zip")

        def work():
            import zipfile
            try:
                parent = os.path.dirname(folder.rstrip("\\/")) or folder
                with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as z:
                    for dirpath, dirnames, filenames in os.walk(folder):
                        rel_dir = os.path.relpath(dirpath, parent)
                        if not filenames and not dirnames:
                            z.write(dirpath, rel_dir + "/")
                        for name in filenames:
                            full = os.path.join(dirpath, name)
                            z.write(full, os.path.join(rel_dir, name))
                self.events.put(("zipped", item.id, dest, os.path.getsize(dest), None))
            except Exception as e:  # report any zip failure on the row
                try:
                    os.remove(dest)
                except OSError:
                    pass
                self.events.put(("zipped", item.id, None, None, str(e)))

        threading.Thread(target=work, daemon=True).start()

    def add_text(self, text):
        name = fill_pattern(self.settings["text_name"], DEFAULT_TEXT_NAME) + ".txt"
        path = unique_path(self.temp_dir, name)
        with open(path, "w", encoding="utf-8", newline="") as f:
            f.write(text)
        self.add_item(Item(path, os.path.basename(path), os.path.getsize(path), temp=True))

    def add_image(self, image):
        name = fill_pattern(self.settings["image_name"], DEFAULT_IMAGE_NAME) + ".png"
        path = unique_path(self.temp_dir, name)
        if image.mode not in ("RGB", "RGBA", "L", "LA", "P"):
            image = image.convert("RGBA")
        image.save(path, "PNG")
        self.add_item(Item(path, os.path.basename(path), os.path.getsize(path), temp=True))

    def add_item(self, item):
        self.items.append(item)
        self.make_row(item)
        self.update_placeholder()
        self.update_send_button()

    def on_paste(self, event):
        if isinstance(event.widget, (tk.Text, tk.Entry, ttk.Entry)) or not self.main.winfo_ismapped():
            return
        from PIL import Image, ImageGrab
        try:
            data = ImageGrab.grabclipboard()
        except Exception:
            data = None
        if isinstance(data, list):
            if not self.add_paths([p for p in data if isinstance(p, str)]):
                if not self.notice.cget("text"):
                    self.set_notice("Nothing new to add from the clipboard.")
            else:
                self.set_notice("")
            return "break"
        try:
            text = self.root.clipboard_get()
        except tk.TclError:
            text = ""
        is_image = isinstance(data, Image.Image)
        # Office apps put a picture of the selection next to the text. Prefer the text there.
        office_text = bool(text.strip()) and clipboard_has_format("Rich Text Format")
        try:
            if is_image and not office_text:
                self.add_image(data)
            elif text.strip():
                self.add_text(text)
            elif is_image:
                self.add_image(data)
            else:
                self.set_notice("The clipboard has nothing that can be sent.")
                return "break"
        except OSError as e:
            self.set_notice(f"Could not add from the clipboard: {e}", RED)
            return "break"
        self.set_notice("")
        return "break"

    def show_upload_menu(self):
        b = self.btn_upload
        self.upload_menu.tk_popup(b.winfo_rootx(), b.winfo_rooty() + b.winfo_height())

    def upload_files(self):
        paths = filedialog.askopenfilenames(parent=self.root, title="Upload files")
        if paths:
            self.set_notice("")
            self.add_paths(list(paths))

    def upload_folder(self):
        path = filedialog.askdirectory(parent=self.root, title="Upload folder", mustexist=True)
        if path:
            self.set_notice("")
            self.add_paths([path])

    def show_text_box(self):
        self.text_frame.grid(row=4, column=0, sticky="ew", pady=(int(8 * self.scale), 0))
        self.text_box.focus_set()

    def hide_text_box(self):
        self.text_box.delete("1.0", "end")
        self.text_frame.grid_remove()

    def add_entered_text(self):
        text = self.text_box.get("1.0", "end-1c")
        if not text.strip():
            self.text_box.focus_set()
            return
        try:
            self.add_text(text)
        except OSError as e:
            self.set_notice(f"Could not add the text: {e}", RED)
            return
        self.set_notice("")
        self.hide_text_box()

    # drag and drop
    def set_drop_highlight(self, on):
        if on == self.dragging:
            return
        self.dragging = on
        bg = DROP_BG if on else LIST_BG
        self.list_box.configure(highlightbackground=DROP_BORDER if on else BORDER,
                                highlightcolor=DROP_BORDER if on else BORDER, highlightthickness=2 if on else 1)
        self.canvas.configure(bg=bg)
        self.canvas.itemconfigure(self.placeholder, text="Drop to add" if on else "Drop files, folders, or text here",
                                  fill=DROP_BORDER if on else MUTED)

        def paint(w):
            if isinstance(w, (tk.Frame, tk.Label)) and w.cget("bg") in (LIST_BG, DROP_BG):
                w.configure(bg=bg)
            for c in w.winfo_children():
                paint(c)

        paint(self.inner)

    def on_drag_enter(self, event):
        if self.main.winfo_ismapped():
            self.set_drop_highlight(True)
        return event.action

    def on_drag_leave(self, event):
        self.set_drop_highlight(False)
        return event.action

    def on_drop(self, event):
        self.set_drop_highlight(False)
        if not self.main.winfo_ismapped():
            return event.action
        kind = (event.type or "").upper()
        self.set_notice("")
        if "HDROP" in kind or "FILE" in kind:
            self.add_paths(list(self.root.tk.splitlist(event.data)))
        elif event.data and str(event.data).strip():
            try:
                self.add_text(str(event.data))
            except OSError as e:
                self.set_notice(f"Could not add the text: {e}", RED)
        return event.action

    # ------------------------------------------------------------------ rows

    def make_row(self, item):
        s = self.scale
        pad = int(5 * s)
        bg = DROP_BG if self.dragging else LIST_BG
        row = tk.Frame(self.inner, bg=bg)
        self.column_setup(row)
        x = tk.Label(row, text="✕", bg=bg, fg=X_FG, cursor="hand2", font=self.font)
        x.grid(row=0, column=0, pady=pad)
        x.bind("<Button-1>", lambda e, i=item: self.remove_item(i))
        x.bind("<Enter>", lambda e: x.configure(fg=RED))
        x.bind("<Leave>", lambda e: x.configure(fg=X_FG))
        if self.settings["previews"]:
            photo = self.thumbnail(item) if item.is_image else None
            if photo:
                tk.Label(row, image=photo, bg=bg).grid(row=0, column=1, sticky="w", pady=pad)
        name = tk.Label(row, text=item.name, bg=bg, anchor="w", width=1, font=self.font)
        name.grid(row=0, column=2, sticky="ew", pady=pad, padx=(0, int(10 * s)))
        name.bind("<Configure>", lambda e, lbl=name, i=item: self.elide(lbl, i.name, e.width))
        tk.Label(row, text=type_label(item.name), bg=bg, anchor="w", font=self.font).grid(row=0, column=3, sticky="w", pady=pad)
        item.size_label = tk.Label(row, text=format_size(item.size), bg=bg, anchor="w", font=self.font)
        item.size_label.grid(row=0, column=4, sticky="w", pady=pad)
        item.status_label = tk.Label(row, text=item.status, bg=bg, fg=item.status_color, anchor="w",
                                     justify="left", wraplength=int(244 * s), font=self.font)
        item.status_label.grid(row=0, column=5, sticky="w", pady=pad)
        tk.Frame(row, bg=SEPARATOR, height=1).grid(row=1, column=0, columnspan=6, sticky="ew")
        row.pack(fill="x")
        item.row = row

    def rebuild_rows(self):
        for it in self.items:
            if it.row:
                it.row.destroy()
                it.row = None
        for it in self.items:
            self.make_row(it)

    def thumbnail(self, item):
        px = self.preview_px()
        key = (item.id, px)
        if key not in self.thumbs:
            from PIL import Image, ImageOps, ImageTk
            try:
                with Image.open(item.path) as im:
                    im.draft("RGB", (px * 2, px * 2))
                    im = ImageOps.exif_transpose(im)
                    im.thumbnail((px, px))
                    self.thumbs[key] = ImageTk.PhotoImage(im.copy())
            except Exception:
                self.thumbs[key] = None
        return self.thumbs[key]

    def elide(self, label, text, width):
        avail = width - 2
        if avail <= 0 or self.font.measure(text) <= avail:
            label.configure(text=text)
            return
        stem, ext = os.path.splitext(text)
        lo, hi = 0, len(stem)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if self.font.measure(stem[:mid] + "…" + ext) <= avail:
                lo = mid
            else:
                hi = mid - 1
        label.configure(text=stem[:lo] + "…" + ext)

    def set_status(self, item, text, color=MUTED, animate=False):
        item.status = text
        item.status_color = color
        item.animate = animate
        if item.status_label is not None and item.status_label.winfo_exists():
            item.status_label.configure(text=text + ("." * (self.tick + 1) if animate else ""), fg=color)

    def remove_item(self, item, quiet=False):
        if item.id in self.batch_ids:
            if not quiet:
                self.set_notice("That item is being sent. Wait for the send to finish.")
            return
        if item in self.items:
            self.items.remove(item)
        if item.row:
            item.row.destroy()
            item.row = None
        for key in [k for k in self.thumbs if k[0] == item.id]:
            del self.thumbs[key]
        item.discard_temp()
        self.update_placeholder()
        self.update_send_button()

    def clear_list(self):
        for it in list(self.items):
            self.remove_item(it, quiet=True)
        self.set_notice("Items being sent stay until the send finishes." if self.items else "")
        self.canvas.yview_moveto(0)

    def update_placeholder(self):
        self.canvas.itemconfigure(self.placeholder, state="hidden" if self.items else "normal")

    # ------------------------------------------------------------------ sending

    def sendable_items(self):
        pending = [it for it in self.items if it.state in ("ready", "failed")]
        if pending:
            return pending
        # Everything has been sent already (clear after sending is off): send it all again.
        if self.items and all(it.state == "done" for it in self.items):
            return list(self.items)
        return []

    def update_send_button(self):
        if not hasattr(self, "btn_send"):
            return
        if self.sending:
            self.btn_send.configure(text="Sending" + "." * (self.tick + 1))
            self.btn_send.state(["disabled"])
            self.btn_clear.state(["!disabled"])
            return
        n = len(self.ticked_devices())
        self.btn_send.configure(text=f"Send to {n} device" + ("" if n == 1 else "s"))
        zipping = any(it.state == "zipping" for it in self.items)
        ok = n > 0 and bool(self.sendable_items()) and not zipping
        self.btn_send.state(["!disabled" if ok else "disabled"])
        self.btn_clear.state(["!disabled" if self.items else "disabled"])
        has_online = any(d["online"] for d in self.devices)
        self.btn_select.state(["!disabled" if has_online else "disabled"])
        self.btn_deselect.state(["!disabled" if self.device_vars else "disabled"])

    def start_send(self):
        if self.sending or not self.main.winfo_ismapped():
            return
        devices = self.ticked_devices()
        batch = self.sendable_items()
        if not devices or not batch or any(it.state == "zipping" for it in self.items):
            return
        self.sending = True
        self.batch_ids = {it.id for it in batch}
        for it in batch:
            it.state = "queued"
            self.set_status(it, "Waiting", MUTED)
        self.set_notice("")
        self.update_send_button()
        jobs = [(it.id, it.path) for it in batch]
        threading.Thread(target=self.send_worker, args=(jobs, devices), daemon=True).start()

    def send_worker(self, jobs, devices):
        fresh, _ = load_devices(self.tailscale)
        online = {d["name"]: d["online"] for d in (fresh or [])}
        for item_id, path in jobs:
            results = {}
            for dev in devices:
                if fresh is not None and not online.get(dev, False):
                    results[dev] = ("device", "not online" if dev in online else "not found")
                    continue
                self.events.put(("sending", item_id, dev))
                try:
                    r = run_tailscale(self.tailscale, ["file", "cp", path, dev + ":"])
                    results[dev] = None if r.returncode == 0 else send_error(decode(r.stderr) + "\n" + decode(r.stdout))
                except OSError:
                    results[dev] = ("other", "Tailscale could not be started")
                if results[dev] and results[dev][1] == "not online":
                    online[dev] = False  # skip it for the rest of this batch
            self.events.put(("result", item_id, devices, results))
        self.events.put(("send_done", len(jobs), len(devices)))

    def result_text(self, devices, results):
        failed = [(d, results[d]) for d in devices if results.get(d)]
        if not failed:
            return None
        if len(devices) == 1:
            kind, msg = failed[0][1]
            return "Failed: " + (("Device " + msg) if kind == "device" else msg)
        parts = [(f"{d} {msg}" if kind == "device" else f"{d}: {msg}") for d, (kind, msg) in failed]
        ok = len(devices) - len(failed)
        prefix = f"Sent to {ok} of {len(devices)}. " if ok else ""
        return prefix + "Failed: " + ", ".join(parts)

    def handle_result(self, item_id, devices, results):
        self.batch_ids.discard(item_id)
        item = next((it for it in self.items if it.id == item_id), None)
        if not item:
            return
        failure = self.result_text(devices, results)
        if failure:
            item.state = "failed"
            self.set_status(item, failure, RED)
        else:
            item.state = "done"
            if self.settings["clear_after_send"]:
                self.remove_item(item, quiet=True)
            else:
                self.set_status(item, "Done", GREEN)

    def handle_send_done(self, n_items, n_devices):
        self.sending = False
        self.batch_ids = set()
        if any(it.state == "failed" for it in self.items):
            self.set_notice("Items that failed are still in the list. Press Send to try them again.", RED)
        else:
            items = f"{n_items} item" + ("" if n_items == 1 else "s")
            devs = f"{n_devices} device" + ("" if n_devices == 1 else "s")
            self.set_notice(f"Sent {items} to {devs}.", GREEN)
        self.update_send_button()

    # ------------------------------------------------------------------ events, animation

    def process_events(self):
        try:
            while True:
                ev = self.events.get_nowait()
                kind = ev[0]
                if kind == "devices":
                    self.apply_devices(ev[1], ev[2])
                elif kind == "sending":
                    item = next((it for it in self.items if it.id == ev[1]), None)
                    if item:
                        item.state = "sending"
                        self.set_status(item, f"Sending to {ev[2]}", MUTED, animate=True)
                elif kind == "result":
                    self.handle_result(ev[1], ev[2], ev[3])
                elif kind == "send_done":
                    self.handle_send_done(ev[1], ev[2])
                elif kind == "zipped":
                    self.handle_zipped(*ev[1:])
                elif kind == "open":
                    self.show_window()
                    if ev[1]:
                        self.show_main()
                        self.set_notice("")
                        self.add_paths(ev[1])
                elif kind == "show":
                    self.show_window()
                elif kind == "quit":
                    if self.quit():
                        return
        except queue.Empty:
            pass
        self.root.after(50, self.process_events)

    def handle_zipped(self, item_id, path, size, err):
        item = next((it for it in self.items if it.id == item_id), None)
        if not item:
            if path:
                try:
                    os.remove(path)
                except OSError:
                    pass
            return
        if err:
            item.state = "broken"
            self.set_status(item, "Failed: Folder could not be zipped", RED)
        else:
            item.path = path
            item.size = size
            item.state = "ready"
            item.size_label.configure(text=format_size(size))
            self.set_status(item, "Ready", MUTED)
        self.update_send_button()

    def animate(self):
        self.tick = (self.tick + 1) % 3
        for it in self.items:
            if it.animate:
                self.set_status(it, it.status, it.status_color, animate=True)
        if self.sending:
            self.update_send_button()
        self.root.after(350, self.animate)

    def set_notice(self, text, color=MUTED):
        self.notice.configure(text=text, foreground=color)

    # ------------------------------------------------------------------ window, tray, quit

    def show_window(self):
        self.root.deiconify()
        self.root.state("normal")
        self.root.lift()
        self.root.attributes("-topmost", True)
        self.root.after(200, lambda: self.root.attributes("-topmost", False))
        self.root.focus_force()
        self.refresh_devices()

    def ensure_tray(self):
        if self.tray:
            return
        try:
            import pystray
        except ImportError:
            return
        menu = pystray.Menu(
            pystray.MenuItem("Open", lambda icon, item: self.events.put(("show",)), default=True),
            pystray.MenuItem("Quit", lambda icon, item: self.events.put(("quit",))),
        )
        self.tray = pystray.Icon("TaildropGUISender", make_icon_image(64), APP_NAME, menu)
        threading.Thread(target=self.tray.run, daemon=True).start()

    def stop_tray(self):
        if self.tray:
            try:
                self.tray.stop()
            except Exception:
                pass
            self.tray = None

    def on_close(self):
        if self.settings["tray"] and self.tray:
            self.save_geometry()
            self.root.withdraw()
            return
        self.quit()

    def save_geometry(self):
        if self.root.state() == "normal":
            self.settings["geometry"] = self.root.geometry()
            save_settings(self.settings)

    def quit(self):
        if self.sending:
            self.show_window()
            if not messagebox.askyesno(APP_NAME, "A send is still running. Quit anyway?", parent=self.root):
                return False
        self.save_geometry()
        save_settings(self.settings)
        self.stop_tray()
        self.server.close()
        shutil.rmtree(self.temp_dir, ignore_errors=True)
        self.root.destroy()
        return True

    def run(self):
        self.root.mainloop()


def set_dpi_awareness():
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def main():
    args = sys.argv[1:]
    startup = "--startup" in args
    paths = [os.path.abspath(a) for a in args if not a.startswith("--")]
    os.makedirs(APP_DIR, exist_ok=True)
    if another_instance_running():
        # Hand our files to the open copy. It may still be starting, so retry briefly.
        deadline = time.time() + 3
        while time.time() < deadline:
            if forward_to_running_instance(paths):
                return
            time.sleep(0.1)
    set_dpi_awareness()
    App(paths, startup).run()


if __name__ == "__main__":
    main()
