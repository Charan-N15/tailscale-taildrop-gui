"""Taildrop GUI Sender: send files from one tailnet device to another."""

import ctypes
import datetime
import json
import os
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

from PySide6.QtCore import QBuffer, QByteArray, QEvent, QIODevice, QObject, QPointF, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (QColor, QFont, QFontMetrics, QGuiApplication, QIcon, QImage, QImageReader, QKeySequence,
                           QPainter, QPalette, QPen, QPixmap, QPolygonF, QShortcut)
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QButtonGroup, QCheckBox, QFileDialog, QFrame,
                               QGridLayout, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMenu, QMessageBox,
                               QPlainTextEdit, QPushButton, QRadioButton, QScrollArea, QSizePolicy, QStackedWidget, QStyle,
                               QStyledItemDelegate, QStyleOptionViewItem, QSystemTrayIcon, QTreeWidget,
                               QTreeWidgetItem, QVBoxLayout, QWidget)

# zipfile is imported where it is used.

APP_NAME = "Taildrop GUI Sender"
APP_VERSION = "0.2.0"
WINDOWS = sys.platform == "win32"
MACOS = sys.platform == "darwin"
LINUX = not (WINDOWS or MACOS)


def _app_dir():
    """Where settings and history live: %APPDATA% on Windows, Application Support on macOS, ~/.config on Linux."""
    home = os.path.expanduser("~")
    if WINDOWS:
        base = os.environ.get("APPDATA") or home
    elif MACOS:
        base = os.path.join(home, "Library", "Application Support")
    else:
        base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(home, ".config")
    return os.path.join(base, "TaildropGUISender")


APP_DIR = _app_dir()
SETTINGS_PATH = os.path.join(APP_DIR, "settings.json")
INSTANCE_PATH = os.path.join(APP_DIR, "instance.json")
HISTORY_PATH = os.path.join(APP_DIR, "history.json")
HISTORY_LIMIT = 1000  # newest entries kept per list
TEMP_ROOT = os.path.join(tempfile.gettempdir(), "TaildropGUISender")
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
CREATE_NO_WINDOW = 0x08000000 if WINDOWS else 0  # Windows: no console window flashing up
DESKTOP_ID = "io.github.charan_n15.TaildropGUISender"  # .desktop files on Linux, LaunchAgent on macOS

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".tif", ".tiff", ".ico"}
PREVIEW_SIZES = {"small": 32, "medium": 64, "large": 128}
DEFAULT_IMAGE_NAME = "Pasted image {date} {time}"
DEFAULT_TEXT_NAME = "Pasted text {date} {time}"

DEFAULT_SETTINGS = {
    "previews": True,
    "preview_size": "small",
    "clear_after_send": False,
    "zip_folders": True,
    "image_name": DEFAULT_IMAGE_NAME,
    "text_name": DEFAULT_TEXT_NAME,
    "start_with_windows": False,
    "tray": False,
    "send_to_menu": False,
    "move_dropped": False,  # after a dropped file or folder is sent everywhere, move the original to the Recycle Bin
    "receive_folder": "",  # move received files here (empty: leave them in Downloads, where Tailscale puts them)
    "selected_devices": [],
    "geometry": "",
}

# Status colors as (light mode, dark mode). Everything else uses the system's own colors.
STATUS_COLORS = {
    "red": ("#C42B1C", "#FF99A4"),
    "green": ("#107C10", "#6CCB5F"),
}

# List columns
COL_X, COL_PREVIEW, COL_NAME, COL_TYPE, COL_SIZE, COL_TO, COL_STATUS = range(7)
CUT_OFF = ("other", "canceled")  # a send stopped by Cancel: counts as failed, so Retry covers it
LINES_ROLE = Qt.ItemDataRole.UserRole + 1     # status cell: list of (text, color kind) lines
PROGRESS_ROLE = Qt.ItemDataRole.UserRole + 2  # status cell: 0..1 while sending, else None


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


def load_history():
    history = {"sent": [], "received": []}
    try:
        with open(HISTORY_PATH, "r", encoding="utf-8") as f:
            saved = json.load(f)
        for key in history:
            if isinstance(saved.get(key), list):
                history[key] = [e for e in saved[key] if isinstance(e, dict)][-HISTORY_LIMIT:]
    except (OSError, ValueError, AttributeError):
        pass
    return history


def save_history(history):
    try:
        os.makedirs(APP_DIR, exist_ok=True)
        tmp = HISTORY_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({k: v[-HISTORY_LIMIT:] for k, v in history.items()}, f, indent=1)
        os.replace(tmp, HISTORY_PATH)
    except OSError:
        pass


def now_text():
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def downloads_dir():
    """The user's Downloads folder (wherever it was moved to), which is where Tailscale saves received files."""
    if not WINDOWS:
        from PySide6.QtCore import QStandardPaths  # macOS: ~/Downloads; Linux: XDG_DOWNLOAD_DIR
        found = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DownloadLocation)
        return found or os.path.join(os.path.expanduser("~"), "Downloads")
    path = ctypes.c_wchar_p()
    guid = _GUID.parse("374DE290-123F-4565-9164-39C4925E467B")  # FOLDERID_Downloads
    try:
        if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(path)) == 0:
            result = path.value
            ctypes.windll.ole32.CoTaskMemFree(path)
            return result
    except (OSError, AttributeError):
        pass
    return os.path.join(os.path.expanduser("~"), "Downloads")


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
    if WINDOWS:
        places = [os.path.join(os.environ[var], "Tailscale", "tailscale.exe")
                  for var in ("ProgramW6432", "ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA") if os.environ.get(var)]
    elif MACOS:
        # An app opened from Finder gets a short PATH, so look where each Tailscale install puts its CLI:
        # the app's own (Mac App Store and standalone), then Homebrew and the open source tailscaled.
        places = ["/Applications/Tailscale.app/Contents/MacOS/Tailscale",
                  os.path.expanduser("~/Applications/Tailscale.app/Contents/MacOS/Tailscale"),
                  "/opt/homebrew/bin/tailscale", "/usr/local/bin/tailscale"]
    else:
        places = ["/usr/bin/tailscale", "/usr/local/bin/tailscale", "/usr/sbin/tailscale", "/snap/bin/tailscale"]
    return next((p for p in places if os.path.isfile(p)), None)


def child_env():
    """Environment for programs we start. A Linux build sets LD_LIBRARY_PATH to its own bundled libraries;
    other programs (xdg-open, the file manager) must get the system's back."""
    if not LINUX or not getattr(sys, "frozen", False):
        return None
    env = dict(os.environ)
    original = env.pop("LD_LIBRARY_PATH_ORIG", None)
    if original is None:
        env.pop("LD_LIBRARY_PATH", None)
    else:
        env["LD_LIBRARY_PATH"] = original
    return env


def run_tailscale(exe, args, timeout=None):
    """Run the Tailscale CLI without flashing a console window."""
    return subprocess.run(
        [exe] + args,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
        creationflags=CREATE_NO_WINDOW,
        env=child_env(),
    )


def popen_tailscale(exe, args):
    """Start the Tailscale CLI with pipes on all three streams, without a console window."""
    return subprocess.Popen([exe] + args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, creationflags=CREATE_NO_WINDOW, env=child_env())


def send_file(exe, path, device, on_progress, on_start):
    """Send one file to one device. Returns None on success, else (kind, message) like send_error().

    The file is fed to `tailscale file cp --name <name> - <device>:` through stdin: Tailscale prints no
    progress into a pipe, but the bytes we have handed over are the progress. on_start(process) lets the
    caller kill the process to cancel."""
    try:
        size = os.path.getsize(path)
        f = open(path, "rb")
    except FileNotFoundError:
        return ("other", "File is missing")
    except OSError:
        return ("other", "File could not be read")
    with f:
        try:
            p = popen_tailscale(exe, ["file", "cp", "--name", os.path.basename(path), "-", device + ":"])
        except OSError:
            return ("other", "Tailscale could not be started")
        on_start(p)
        output = {}

        def drain(name, stream):
            output[name] = stream.read()

        readers = [threading.Thread(target=drain, args=(n, s), daemon=True)
                   for n, s in (("out", p.stdout), ("err", p.stderr))]
        for r in readers:
            r.start()
        sent = 0
        read_failed = False
        try:
            while True:
                try:
                    chunk = f.read(256 * 1024)
                except OSError:
                    read_failed = True
                    break
                if not chunk:
                    break
                p.stdin.write(chunk)
                sent += len(chunk)
                on_progress(sent / size if size else 1.0)
        except OSError:
            pass  # Tailscale stopped reading (it failed, or the send was cancelled); its output says why
        if read_failed:
            p.kill()  # never let a cut-off file arrive as if it were complete
        try:
            p.stdin.close()
        except OSError:
            pass
        p.wait()
        for r in readers:
            r.join()
    if read_failed:
        return ("other", "File could not be read")
    if p.returncode == 0:
        return None
    return send_error(decode(output.get("err")) + "\n" + decode(output.get("out")))


def describe_tailscale_problem(exe):
    try:
        r = run_tailscale(exe, ["status", "--json"], timeout=8)
        state = json.loads(decode(r.stdout) or "{}").get("BackendState", "")
    except (OSError, ValueError, subprocess.TimeoutExpired):
        state = ""
    if state == "Stopped":
        return "Tailscale is turned off"
    if state in ("NeedsLogin", "NoState"):
        return "Tailscale is not logged in"
    if state == "NeedsMachineAuth":
        return "This device is waiting for approval on your tailnet"
    return "Tailscale is not running"


OPERATOR_HELP = "Tailscale needs permission. Run this once:"
OPERATOR_COMMAND = "sudo tailscale set --operator=$USER"  # shown under OPERATOR_HELP, in a box to copy from


def needs_operator(output):
    """Linux: Tailscale refuses Taildrop to users other than root and its "operator"."""
    return LINUX and "access denied" in output.lower()


def load_devices(exe):
    """Return (devices, error). Uses `tailscale file cp --targets`, which only lists
    devices that can receive Taildrop files and never includes this PC."""
    if not exe:
        return None, "Tailscale is not installed"
    try:
        r = run_tailscale(exe, ["file", "cp", "--targets"], timeout=10)
    except subprocess.TimeoutExpired:
        return None, "Tailscale is not responding."
    except OSError:
        return None, "Tailscale could not be started."
    if r.returncode != 0:
        if needs_operator(decode(r.stderr) + decode(r.stdout)):
            return None, OPERATOR_HELP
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
    if needs_operator(low):
        return ("other", "Tailscale needs permission")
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


def launch_command():
    """(program, arguments) that start this app, for the Run key and the Send to shortcut."""
    if getattr(sys, "frozen", False):
        # A Linux AppImage runs from a temporary mount; $APPIMAGE is the file itself, which stays put.
        return os.environ.get("APPIMAGE") or sys.executable, ""
    exe = sys.executable
    pythonw = os.path.join(os.path.dirname(exe), "pythonw.exe")
    if os.path.isfile(pythonw):
        exe = pythonw
    return exe, f'"{os.path.abspath(__file__)}"'


def launch_argv(*extra):
    """launch_command() as a list, for macOS and Linux."""
    program, args = launch_command()
    return [program] + ([os.path.abspath(__file__)] if args else []) + list(extra)


def desktop_exec(argv):
    """Quote a command for the Exec line of a Linux .desktop file."""
    def quote(a):
        if a.startswith("%"):
            return a
        return '"' + a.replace("\\", "\\\\").replace('"', '\\"').replace("`", "\\`").replace("$", "\\$") + '"'
    return " ".join(quote(a) for a in argv)


def autostart_path():
    if MACOS:
        return os.path.expanduser(f"~/Library/LaunchAgents/{DESKTOP_ID}.plist")
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(base, "autostart", DESKTOP_ID + ".desktop")


def write_text_file(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


def set_start_at_login(enabled):
    """Windows: Run key. macOS: a LaunchAgent. Linux: an autostart .desktop file. All only for this user."""
    if WINDOWS:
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
        return
    path = autostart_path()
    if not enabled:
        if os.path.exists(path):
            os.remove(path)
        return
    if MACOS:
        import plistlib
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            plistlib.dump({"Label": DESKTOP_ID, "ProgramArguments": launch_argv("--startup"),
                           "RunAtLoad": True, "ProcessType": "Interactive"}, f)
    else:
        write_text_file(path, "[Desktop Entry]\nType=Application\n"
                              f"Name={APP_NAME}\nExec={desktop_exec(launch_argv('--startup'))}\n"
                              f"Icon={icon_file()}\nTerminal=false\nX-GNOME-Autostart-enabled=true\n")


def send_to_shortcut_path():
    """Windows: the "Send to" shortcut. Linux: a .desktop file that puts the app in "Open with" (and the app menu)."""
    if LINUX:
        base = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
        return os.path.join(base, "applications", DESKTOP_ID + ".desktop")
    return os.path.join(os.environ.get("APPDATA", ""), "Microsoft", "Windows", "SendTo", APP_NAME + ".lnk")


def icon_file():
    """The app icon as a PNG in the settings folder, for .desktop files on Linux."""
    path = os.path.join(APP_DIR, "icon.png")
    if not os.path.exists(path):
        os.makedirs(APP_DIR, exist_ok=True)
        icon_image(256).save(path, "PNG")
    return path


class _GUID(ctypes.Structure):
    _fields_ = [("Data1", ctypes.c_uint32), ("Data2", ctypes.c_uint16), ("Data3", ctypes.c_uint16),
                ("Data4", ctypes.c_ubyte * 8)]

    @classmethod
    def parse(cls, text):
        return cls.from_buffer_copy(uuid.UUID(text).bytes_le)


def _com_method(obj, index, *argtypes, restype=None):
    """Method number `index` of a COM object's vtable. HRESULT failures raise OSError. (Windows only)"""
    vtable = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
    return ctypes.WINFUNCTYPE(restype or ctypes.HRESULT, ctypes.c_void_p, *argtypes)(vtable[index])


def create_shortcut(path, target, args, description):
    """Write a .lnk file with the Windows Shell's own ShellLink object (what Explorer uses),
    called directly through ctypes. No PowerShell, no extra process."""
    ole32 = ctypes.OleDLL("ole32")
    init = ctypes.windll.ole32.CoInitialize(None)  # 0 or 1: we must balance it; Qt may have done it already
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
        if LINUX:
            refresh_desktop_database(os.path.dirname(path))
        return
    if LINUX:
        write_text_file(path, "[Desktop Entry]\nType=Application\n"
                              f"Name={APP_NAME}\n"
                              f"Exec={desktop_exec(launch_argv('%F'))}\nIcon={icon_file()}\nTerminal=false\n"
                              "Categories=Network;FileTransfer;\n"
                              "MimeType=application/octet-stream;inode/directory;text/plain;image/png;image/jpeg;"
                              "application/pdf;application/zip;all/all;\n")
        refresh_desktop_database(os.path.dirname(path))
        return
    program, args = launch_command()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    create_shortcut(path, program, args, "Send with " + APP_NAME)
    if not os.path.exists(path):
        raise OSError("The shortcut could not be created.")


def refresh_desktop_database(folder):
    """Linux: tell file managers about a changed .desktop file now rather than at next login (if the tool exists)."""
    tool = shutil.which("update-desktop-database")
    if tool:
        try:
            subprocess.run([tool, folder], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=10, env=child_env())
        except (OSError, subprocess.TimeoutExpired):
            pass


class _SHFILEOPSTRUCTW(ctypes.Structure):
    _fields_ = [("hwnd", ctypes.c_void_p), ("wFunc", ctypes.c_uint), ("pFrom", ctypes.c_wchar_p),
                ("pTo", ctypes.c_wchar_p), ("fFlags", ctypes.c_ushort), ("fAnyOperationsAborted", ctypes.c_int),
                ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", ctypes.c_wchar_p)]


def path_size(path):
    if os.path.isfile(path):
        return os.path.getsize(path)
    total = 0
    for dirpath, _, filenames in os.walk(path):
        for name in filenames:
            try:
                total += os.path.getsize(os.path.join(dirpath, name))
            except OSError:
                pass
    return total


def recycle_bin_limits(volume_root):
    """(max bytes, nuke_on_delete) of the Recycle Bin on this volume, from the user's Recycle Bin settings."""
    import winreg
    k32 = ctypes.windll.kernel32
    max_bytes, nuke = None, False
    buf = ctypes.create_unicode_buffer(64)
    if k32.GetVolumeNameForVolumeMountPointW(volume_root, buf, 64):
        guid = buf.value[buf.value.find("{"):buf.value.find("}") + 1]
        key = r"Software\Microsoft\Windows\CurrentVersion\Explorer\BitBucket\Volume" + "\\" + guid
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as k:
                try:
                    max_bytes = int(winreg.QueryValueEx(k, "MaxCapacity")[0]) * 1024 * 1024
                except OSError:
                    pass
                try:
                    nuke = bool(winreg.QueryValueEx(k, "NukeOnDelete")[0])
                except OSError:
                    pass
        except OSError:
            pass
    if max_bytes is None:  # never changed in Recycle Bin settings: Windows' default is about 5% of the drive
        total = ctypes.c_ulonglong(0)
        k32.GetDiskFreeSpaceExW(volume_root, None, ctypes.byref(total), None)
        max_bytes = total.value * 5 // 100
    return max_bytes, nuke


def can_recycle(path):
    """True only if Windows would put this file or folder in the Recycle Bin. Windows deletes for good,
    without asking, anything on a network drive or a removable drive, anything bigger than the Recycle Bin,
    and everything when the Recycle Bin is set to "Don't move files to the Recycle Bin"."""
    full = os.path.abspath(path)
    k32 = ctypes.windll.kernel32
    root = ctypes.create_unicode_buffer(1024)
    if not k32.GetVolumePathNameW(full, root, 1024):
        return False
    if k32.GetDriveTypeW(root.value) != 3:  # DRIVE_FIXED only: not network, removable, CD or RAM disk
        return False
    max_bytes, nuke = recycle_bin_limits(root.value)
    return not nuke and path_size(full) <= max_bytes


def move_to_recycle_bin(path):
    """Move a file or folder to the Recycle Bin (it can be restored from there). True if it is gone.
    If Windows couldn't put it in the Recycle Bin (it would delete it for good), it is left where it is.
    macOS and Linux: Qt moves it to the Trash, and leaves it where it is if it can't (it never deletes)."""
    if not WINDOWS:
        from PySide6.QtCore import QFile
        return bool(QFile.moveToTrash(os.path.abspath(path))) and not os.path.exists(path)
    if not can_recycle(path):
        return False
    FO_DELETE = 3
    flags = 0x0040 | 0x0010 | 0x0004 | 0x0400  # ALLOWUNDO | NOCONFIRMATION | SILENT | NOERRORUI
    names = ctypes.create_unicode_buffer(os.path.abspath(path) + "\0")  # list must end with two nulls
    op = _SHFILEOPSTRUCTW(None, FO_DELETE, ctypes.cast(names, ctypes.c_wchar_p), None, flags, 0, None, None)
    ok = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op)) == 0 and not op.fAnyOperationsAborted
    return ok and not os.path.exists(path)


def icon_image(size):
    """Placeholder icon: plain dark square with an up arrow. (build.py also uses it for the app files.)"""
    img = QImage(size, size, QImage.Format.Format_ARGB32)
    img.fill(QColor("#2b2b2b"))
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#ffffff"))
    s = size / 64
    p.drawPolygon(QPolygonF([QPointF(x * s, y * s) for x, y in
                             ((32, 12), (52, 34), (40, 34), (40, 52), (24, 52), (24, 34), (12, 34))]))
    p.end()
    return img


def make_icon():
    """The window and tray icon."""
    icon = QIcon()
    for size in (16, 20, 24, 32, 40, 48, 64, 128, 256):
        icon.addPixmap(QPixmap.fromImage(icon_image(size)))
    return icon


def is_dark():
    return QGuiApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark


def color_for(kind):
    """'red' / 'green' (status), 'muted' (secondary text) or 'normal'."""
    if kind in STATUS_COLORS:
        return QColor(STATUS_COLORS[kind][1 if is_dark() else 0])
    if kind == "muted":
        return QApplication.palette().color(QPalette.ColorRole.PlaceholderText)
    return QApplication.palette().color(QPalette.ColorRole.WindowText)


# ----------------------------------------------------------------------------- single instance

_instance_mutex = None


def another_instance_running():
    """Instant check using a named Windows mutex. Only when one exists do we try to
    connect: on Windows a refused connection to localhost takes about 2 seconds."""
    global _instance_mutex
    if not WINDOWS:
        # macOS and Linux: a lock on a file in the settings folder, held until this copy exits.
        import fcntl
        try:
            _instance_mutex = open(os.path.join(APP_DIR, "instance.lock"), "a")
            fcntl.flock(_instance_mutex, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return False
        except BlockingIOError:
            return True
        except OSError:
            return False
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


# ----------------------------------------------------------------------------- receiving

class IncomingWatcher:
    """Listens to Tailscale's event stream (`tailscale debug watch-ipn`) and calls on_file(info) from its own
    thread for every file that finishes arriving on this PC. Tailscale doesn't say which device sent it.
    Restarts the stream if it ends (Tailscale restarted or stopped). Only sees files while the app runs."""

    def __init__(self, exe, on_file):
        self.exe = exe
        self.on_file = on_file
        self.proc = None
        self.stopped = False
        self.seen = set()
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        while not self.stopped:
            try:
                self.proc = subprocess.Popen(
                    [self.exe, "debug", "watch-ipn", "--peer-changes=false", "--peer-patches=false"],
                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    creationflags=CREATE_NO_WINDOW, env=child_env())
                self.read(self.proc.stdout)
            except OSError:
                pass
            if not self.stopped:
                time.sleep(10)

    def read(self, stream):
        decoder, buf = json.JSONDecoder(), ""
        for chunk in iter(lambda: stream.read1(65536), b""):
            buf += chunk.decode("utf-8", errors="replace")
            while True:
                buf = buf.lstrip()
                if not buf:
                    break
                try:
                    msg, end = decoder.raw_decode(buf)
                except ValueError:
                    if len(buf) > 5_000_000:  # never grow without bound on something unexpected
                        buf = ""
                    break
                buf = buf[end:]
                files = msg.get("IncomingFiles") if isinstance(msg, dict) else None
                for f in files or []:
                    key = (f.get("Name"), f.get("Started"))
                    if f.get("Done") and key not in self.seen:
                        self.seen.add(key)
                        self.on_file(f)

    def stop(self):
        self.stopped = True
        if self.proc is not None:
            try:
                self.proc.kill()
            except OSError:
                pass


class FileGetter:
    """Linux: Tailscale keeps received files in its own inbox until `tailscale file get` takes them out (they wait
    there, even across restarts). While the app runs this takes them into the receive folder as they come, and
    first whatever came while it was closed. Calls on_file(path, size) from its own thread for each one."""

    WROTE = re.compile(r"wrote (.*) as (.*) \((\d+) bytes\)\s*$")  # printed by --verbose (cmd/tailscale/cli/file.go)

    def __init__(self, exe, folder, on_file):
        self.exe = exe
        self.folder = folder  # called each time the getter starts, so a changed setting takes effect
        self.on_file = on_file
        self.proc = None
        self.stopped = False
        self.quick = False
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        while not self.stopped:
            folder = self.folder()
            try:
                self.proc = subprocess.Popen(
                    [self.exe, "file", "get", "--loop", "--verbose", "--conflict=rename", folder],
                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=child_env(),
                    start_new_session=True)  # its own process group, so restart() stops all of it
                for line in iter(self.proc.stdout.readline, b""):
                    # "wrote <name> as <folder>/<saved name> (<n> bytes)". The name could contain " as ", so
                    # find where the folder starts.
                    m = self.WROTE.search(decode(line).rstrip("\n"))
                    if m:
                        text = m.group(0)
                        at = text.rfind(" as " + os.path.join(folder, ""))
                        path = text[at + 4:text.rfind(" (")] if at >= 0 else m.group(2)
                        self.on_file(path, int(m.group(3)))
                self.proc.wait()
            except OSError:
                pass
            if self.quick:
                self.quick = False
            elif not self.stopped:
                time.sleep(10)  # Tailscale stopped, or no permission yet: try again

    def restart(self):
        """Start again right away with the current receive folder."""
        self.quick = True
        if self.proc is not None:
            try:
                os.killpg(self.proc.pid, 9)  # SIGKILL to the process group (POSIX only, like this class)
            except OSError:
                pass

    def stop(self):
        self.stopped = True
        self.restart()


_claimed_lock = threading.Lock()
_claimed = set()  # received files already matched, so two arrivals never claim the same file


def find_received_file(name, size, since, folder, timeout=20.0):
    """Tailscale saves a received file in its own inbox, then the Tailscale app moves it into Downloads about a
    second later, adding " (1)" etc. if the name is taken. Find that new file: same name (or name + " (n)"),
    same size, created after it arrived. Returns its path, or None."""
    stem, ext = os.path.splitext(name)
    pattern = re.compile(re.escape(stem) + r"( \(\d+\))?" + re.escape(ext) + "$", re.IGNORECASE)
    end = time.time() + timeout
    while time.time() < end:
        best = None
        try:
            names = os.listdir(folder)
        except OSError:
            names = []
        for n in names:
            if not pattern.match(n):
                continue
            full = os.path.join(folder, n)
            try:
                st = os.stat(full)
            except OSError:
                continue
            if st.st_ctime < since - 10 or (size and size > 0 and st.st_size != size):
                continue
            if os.path.normcase(full) in _claimed:
                continue
            if best is None or st.st_ctime > best[0]:
                best = (st.st_ctime, full)
        if best:
            with _claimed_lock:
                if os.path.normcase(best[1]) not in _claimed:
                    _claimed.add(os.path.normcase(best[1]))
                    return best[1]
        time.sleep(0.5)
    return None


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
        self.origin = None  # original file/folder of a dropped item, recycled after a full send if the setting is on
        self.is_image = os.path.splitext(name)[1].lower() in IMAGE_EXTS
        self.state = "ready"  # ready, zipping, broken, queued, sending, done, failed
        self.status = "Ready"
        self.status_kind = "muted"
        self.status_lines = None  # several (text, kind) lines, e.g. "Sent to:" / device names
        self.progress = None  # 0..1 while this item is being sent
        self.targets = []  # devices it was sent to (the To column); empty until it is sent
        self.pending = []  # devices the running send/retry is sending it to
        self.sent_to = []  # devices it has reached, in order
        self.failed = {}  # device -> reason, for devices it hasn't reached yet (what Retry resends)
        self.recycled = False
        self.animate = False
        self.row = None  # QTreeWidgetItem

    def discard_temp(self):
        if self.temp and self.path:
            try:
                os.remove(self.path)
            except OSError:
                pass


class Bridge(QObject):
    """Worker threads talk to the window only through these signals (Qt delivers them on the UI thread)."""
    devices = Signal(object, object)
    sending = Signal(int, str)
    progress = Signal(int, float)
    result = Signal(int, object, object)
    send_done = Signal(int, int, bool)
    zipped = Signal(int, object, object, object)
    opened = Signal(object)
    received = Signal(object)  # a history entry for a file that arrived on this PC


# ----------------------------------------------------------------------------- widgets

class Window(QWidget):
    """The one top-level window. Forwards close, focus, theme and drag and drop events to the App."""

    def __init__(self, app):
        super().__init__()
        self.app = app
        self.setAcceptDrops(True)

    def closeEvent(self, event):
        if self.app.on_close():
            event.accept()
        else:
            event.ignore()

    def changeEvent(self, event):
        if event.type() == QEvent.Type.ActivationChange and self.isActiveWindow():
            self.app.on_focus()
        super().changeEvent(event)

    def event(self, event):
        if event.type() in (QEvent.Type.ApplicationPaletteChange, QEvent.Type.ThemeChange) and hasattr(self, "app"):
            QTimer.singleShot(0, self.app.apply_colors)
        return super().event(event)

    def dragEnterEvent(self, event):
        self.app.on_drag_enter(event)

    def dragMoveEvent(self, event):
        if event.mimeData().hasUrls() or event.mimeData().hasText():
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()
        else:
            event.ignore()

    def dragLeaveEvent(self, event):
        self.app.set_drop_highlight(False)

    def dropEvent(self, event):
        self.app.on_drop(event)


class AppEvents(QObject):
    """macOS sends some things to the application rather than as program arguments or to the window:
    files opened with the app (Finder's Open With, dropped on its Dock icon), Quit (Cmd+Q, the Dock menu,
    logging out) and clicks on the Dock icon."""

    def __init__(self, app):
        super().__init__()
        self.app = app

    def eventFilter(self, obj, event):
        kind = event.type()
        if kind == QEvent.Type.FileOpen:
            path = event.file()
            if path:
                self.app.bridge.opened.emit([os.path.abspath(path)])
            return True
        if kind == QEvent.Type.Quit and not self.app.quitting:
            # Closing to the tray would refuse Qt's own quit, so quit our way (which asks if a send is running).
            QTimer.singleShot(0, self.app.quit)
            return True
        if kind == QEvent.Type.ApplicationActivate and obj is self.app.qapp and not self.app.win.isVisible():
            QTimer.singleShot(0, self.app.show_window)  # Dock icon clicked while the window is hidden in the tray
        return False


class DeviceGrid(QWidget):
    """Device checkboxes in as many columns as fit, or a message when there are none."""

    def __init__(self):
        super().__init__()
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.msg = QLabel()
        self.msg.setWordWrap(True)
        outer.addWidget(self.msg)
        self.command = QLineEdit()  # a command to run, under the message: one line, easy to select and copy
        self.command.setReadOnly(True)
        self.command.hide()
        outer.addWidget(self.command)
        self.inner = QWidget()
        self.grid = QGridLayout(self.inner)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setHorizontalSpacing(12)
        self.grid.setVerticalSpacing(2)
        outer.addWidget(self.inner)
        self.checks = []
        self.cols = 0

    def show_message(self, text, command=""):
        self.set_checks([])
        self.msg.setText(text)
        self.msg.show()
        self.command.setText(command)
        self.command.setCursorPosition(0)
        self.command.setVisible(bool(command))

    def set_checks(self, checks):
        for cb in self.checks:
            self.grid.removeWidget(cb)
            cb.hide()
            cb.deleteLater()
        self.checks = checks
        self.cols = 0
        self.msg.setVisible(not checks)
        if checks:
            self.command.hide()
        self.inner.setVisible(bool(checks))
        self.relayout()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.relayout()

    def relayout(self):
        if not self.checks:
            return
        cell = max(190, max(cb.sizeHint().width() for cb in self.checks) + 16)
        cols = max(1, self.width() // cell)
        if cols == self.cols:
            return
        self.cols = cols
        for cb in self.checks:
            self.grid.removeWidget(cb)
        for i, cb in enumerate(self.checks):
            self.grid.addWidget(cb, i // cols, i % cols, Qt.AlignmentFlag.AlignLeft)
        for c in range(max(self.grid.columnCount(), cols + 1)):
            self.grid.setColumnMinimumWidth(c, cell if c < cols else 0)
            self.grid.setColumnStretch(c, 1 if c == cols else 0)


class ElidedLabel(QLabel):
    """A one-line label that shortens long text in the middle (a long folder path) instead of
    widening the window. The full text shows on hover."""

    def __init__(self, text=""):
        super().__init__()
        self.full = ""
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setText(text)

    def setText(self, text):
        self.full = text
        self.setToolTip(text)
        super().setText(text)
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setPen(self.palette().color(QPalette.ColorRole.WindowText))
        shown = self.fontMetrics().elidedText(self.full, Qt.TextElideMode.ElideMiddle, self.width())
        p.drawText(self.rect(), int(Qt.AlignmentFlag.AlignLeft.value | Qt.AlignmentFlag.AlignVCenter.value), shown)
        p.end()


class StatusDelegate(QStyledItemDelegate):
    """Draws the Status cell: a green progress bar across the whole cell while sending, with the status
    text on top. The text can be several lines, each with its own color, and long lines wrap."""

    PAD = 4
    WRAP = Qt.TextFlag.TextWordWrap.value | Qt.AlignmentFlag.AlignLeft.value

    def lines(self, index):
        return index.data(LINES_ROLE) or [(index.data() or "", "muted")]

    def text_width(self, index):
        return max(20, self.parent().header().sectionSize(index.column()) - 2 * self.PAD)

    def blocks(self, font, index):
        fm = QFontMetrics(font)
        width = self.text_width(index)
        return [(text, kind, fm.boundingRect(QRect(0, 0, width, 100000), self.WRAP, text).height())
                for text, kind in self.lines(index)]

    def sizeHint(self, option, index):
        base = super().sizeHint(option, index)
        return QSize(base.width(), max(base.height(), sum(b[2] for b in self.blocks(option.font, index)) + 10))

    def paint(self, painter, option, index):
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        opt.text = ""
        style = opt.widget.style() if opt.widget else QApplication.style()
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, opt.widget)  # row background
        painter.save()
        rect = option.rect
        progress = index.data(PROGRESS_ROLE)
        if progress is not None:
            bar = rect.adjusted(2, 3, -2, -3)
            green = color_for("green")
            track = QColor(green)
            track.setAlpha(40)
            painter.fillRect(bar, track)
            fill = QColor(green)
            fill.setAlpha(110)
            done = int(bar.width() * max(0.0, min(1.0, progress)))
            painter.fillRect(QRect(bar.left(), bar.top(), done, bar.height()), fill)
        blocks = self.blocks(option.font, index)
        y = rect.top() + (rect.height() - sum(b[2] for b in blocks)) // 2
        painter.setFont(option.font)
        for text, kind, height in blocks:
            painter.setPen(color_for(kind))
            painter.drawText(QRect(rect.left() + self.PAD, y, self.text_width(index), height), self.WRAP, text)
            y += height
        painter.restore()


class FileList(QTreeWidget):
    """The list of things to send. Also shows the drop hint and the drag highlight."""

    def __init__(self, app):
        super().__init__()
        self.app = app
        self.dragging = False
        self.hover = None
        self.setColumnCount(7)
        self.setHeaderLabels(["", "", "Name", "Type", "Size", "To", "Status"])
        self.setRootIsDecorated(False)
        self.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.setUniformRowHeights(False)
        self.setMouseTracking(True)
        self.setItemDelegateForColumn(COL_STATUS, StatusDelegate(self))
        self.setItemDelegateForColumn(COL_TO, StatusDelegate(self))  # colored lines, no progress bar
        h = self.header()
        h.setStretchLastSection(False)
        h.setSectionsMovable(False)
        h.setSectionResizeMode(COL_X, QHeaderView.ResizeMode.Fixed)
        h.setSectionResizeMode(COL_PREVIEW, QHeaderView.ResizeMode.Fixed)
        h.setSectionResizeMode(COL_NAME, QHeaderView.ResizeMode.Stretch)
        h.resizeSection(COL_X, 30)
        h.resizeSection(COL_TYPE, 64)
        h.resizeSection(COL_SIZE, 78)
        h.resizeSection(COL_TO, 160)
        h.resizeSection(COL_STATUS, 190)
        h.sectionResized.connect(lambda *a: self.relayout())

    def relayout(self):
        """Row heights depend on the status text, so recompute them after it changes."""
        self.scheduleDelayedItemsLayout()

    def paintEvent(self, event):
        super().paintEvent(event)
        empty = self.topLevelItemCount() == 0
        if not (empty or self.dragging):
            return
        p = QPainter(self.viewport())
        rect = self.viewport().rect()
        accent = self.palette().color(QPalette.ColorRole.Highlight)
        if self.dragging:
            fill = QColor(accent)
            fill.setAlpha(28)
            p.fillRect(rect, fill)
            p.setPen(QPen(accent, 2))
            p.drawRect(rect.adjusted(1, 1, -1, -1))
        if empty:
            p.setPen(accent if self.dragging else color_for("muted"))
            p.drawText(rect, Qt.AlignmentFlag.AlignCenter,
                       "Drop to add" if self.dragging else "Drop files, folders, or text here")
        p.end()

    def _x_item_at(self, pos):
        row = self.itemAt(pos)
        return row if row is not None and self.columnAt(pos.x()) == COL_X else None

    def set_hover(self, row):
        if row is self.hover:
            return
        if self.hover is not None:
            try:
                self.hover.setForeground(COL_X, color_for("muted"))
            except RuntimeError:  # row was removed
                pass
        self.hover = row
        if row is not None:
            row.setForeground(COL_X, color_for("red"))
            self.viewport().setCursor(Qt.CursorShape.PointingHandCursor)
        else:
            self.viewport().unsetCursor()

    def mouseMoveEvent(self, event):
        self.set_hover(self._x_item_at(event.position().toPoint()))
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):
        self.set_hover(None)
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        row = self._x_item_at(event.position().toPoint())
        if row is not None and event.button() == Qt.MouseButton.LeftButton:
            self.set_hover(None)
            self.app.remove_item_by_id(row.data(COL_X, Qt.ItemDataRole.UserRole))
            return
        super().mousePressEvent(event)


# ----------------------------------------------------------------------------- app

class App:
    def __init__(self, qapp, initial_paths, startup):
        self.qapp = qapp
        self.settings = load_settings()
        self.tailscale = find_tailscale()
        self.items = []
        self.devices = []
        self.device_error = None
        self.device_checks = {}
        self.device_key = None
        self.selected = set(self.settings["selected_devices"])
        self.sending = False
        self.batch_ids = set()
        self.batch_failed = False
        self.cancel_event = threading.Event()
        self.proc = None  # the Tailscale process sending right now, so Cancel can stop it
        self.proc_lock = threading.Lock()
        self.refreshing = False
        self.last_refresh = 0.0
        self.tick = 0
        self.tray = None
        self.tray_menu = None
        self.quitting = False
        self.thumbs = {}
        self.dragging = False
        self.label_kinds = {}  # QLabel -> color kind, re-applied when Windows switches light/dark
        self.notice_kind = "muted"

        self.settings_view = None  # built the first time Settings is opened
        self.history_view = None  # built the first time History is opened
        self.history = load_history()
        self.watcher = None
        self.temp_dir = os.path.join(TEMP_ROOT, uuid.uuid4().hex[:8])
        os.makedirs(self.temp_dir, exist_ok=True)

        self.bridge = Bridge()
        self.bridge.devices.connect(self.apply_devices)
        self.bridge.sending.connect(self.on_sending)
        self.bridge.progress.connect(self.on_progress)
        self.bridge.result.connect(self.handle_result)
        self.bridge.send_done.connect(self.handle_send_done)
        self.bridge.zipped.connect(self.handle_zipped)
        self.bridge.opened.connect(self.on_opened)
        self.bridge.received.connect(self.on_received)

        self.icon = make_icon()
        qapp.setWindowIcon(self.icon)
        self.win = Window(self)
        self.win.setWindowTitle(APP_NAME)
        self.win.setMinimumSize(800, 460)  # room for the device pane and the file list's columns
        self.restore_geometry()

        self.title_font = QFont(qapp.font())
        self.title_font.setBold(True)
        self.title_font.setPointSizeF(self.title_font.pointSizeF() + 1)
        self.bold = QFont(qapp.font())
        self.bold.setBold(True)

        layout = QVBoxLayout(self.win)
        layout.setContentsMargins(0, 0, 0, 0)
        self.build_main()  # makes self.stack: the main pane, which switches between Send, Settings and History
        layout.addWidget(self.main)

        def shortcut(keys, handler):
            # Text boxes keep their own Ctrl+V: Qt lets the focused text box claim it first.
            QShortcut(QKeySequence(keys), self.win).activated.connect(handler)

        shortcut(QKeySequence.StandardKey.Paste, self.on_paste)
        shortcut("Ctrl+Return", self.on_ctrl_enter)
        shortcut("Ctrl+Enter", self.on_ctrl_enter)
        shortcut("Ctrl+O", self.upload_files)
        shortcut("Escape", self.on_escape)
        QGuiApplication.styleHints().colorSchemeChanged.connect(lambda *a: QTimer.singleShot(0, self.apply_colors))

        self.server = InstanceServer(self.bridge.opened.emit)
        if MACOS:
            self.app_events = AppEvents(self)
            qapp.installEventFilter(self.app_events)

        if initial_paths:
            self.add_paths(initial_paths)

        self.refresh_devices()
        self.anim_timer = QTimer()
        self.anim_timer.timeout.connect(self.animate)
        self.anim_timer.start(350)
        self.refresh_timer = QTimer()
        self.refresh_timer.timeout.connect(self.periodic_refresh)
        self.refresh_timer.start(10000)
        self.update_send_button()

        self.startup = startup
        if startup:
            if not self.settings["tray"]:
                self.win.showMinimized()
        else:
            self.win.show()
        # The window is on screen now; load what it doesn't need yet.
        QTimer.singleShot(0, self.finish_startup)

    def finish_startup(self):
        if self.tailscale and LINUX:
            self.watcher = FileGetter(self.tailscale, self.receive_target, self.on_file_got)
        elif self.tailscale:
            self.watcher = IncomingWatcher(self.tailscale, self.on_incoming_file)
        if self.settings["tray"]:
            self.ensure_tray()
            if self.startup and self.tray is None:  # no tray to hide in: start minimized instead
                self.win.showMinimized()

        def background():
            # Remove temp folders left by earlier runs.
            try:
                for old in os.listdir(TEMP_ROOT):
                    if os.path.join(TEMP_ROOT, old) != self.temp_dir:
                        shutil.rmtree(os.path.join(TEMP_ROOT, old), ignore_errors=True)
            except OSError:
                pass

        threading.Thread(target=background, daemon=True).start()

    # ------------------------------------------------------------------ colors

    def set_label_color(self, label, kind):
        self.label_kinds[label] = kind
        pal = label.palette()
        pal.setColor(QPalette.ColorRole.WindowText, color_for(kind))
        label.setPalette(pal)

    def apply_colors(self):
        for label, kind in list(self.label_kinds.items()):
            try:
                self.set_label_color(label, kind)
            except RuntimeError:  # label was deleted
                del self.label_kinds[label]
        for it in self.items:
            if it.row is not None:
                it.row.setForeground(COL_X, color_for("muted"))
                self.show_done_look(it)
        self.tree.viewport().update()  # the status cell picks its colors when it paints

    # ------------------------------------------------------------------ layout: main view

    def build_main(self):
        m = self.main = QWidget()
        panes = QHBoxLayout(m)
        panes.setContentsMargins(14, 12, 14, 12)
        panes.setSpacing(12)

        # ---- left pane: devices. "Send to", Select all / Deselect all, then one device per line.
        left = QWidget()
        left.setFixedWidth(200)
        lv = QVBoxLayout(left)
        lv.setContentsMargins(0, 0, 0, 0)
        lv.setSpacing(0)
        title = QLabel("Send to")
        title.setFont(self.title_font)
        lv.addWidget(title)
        sel = QHBoxLayout()
        sel.setSpacing(6)
        self.btn_select = QPushButton("Select all")
        self.btn_select.clicked.connect(self.select_all)
        sel.addWidget(self.btn_select)
        self.btn_deselect = QPushButton("Deselect all")
        self.btn_deselect.clicked.connect(self.deselect_all)
        sel.addWidget(self.btn_deselect)
        lv.addSpacing(8)
        lv.addLayout(sel)
        self.dev_grid = DeviceGrid()
        self.dev_msg = self.dev_grid.msg
        self.dev_grid.show_message("Looking for devices...")
        self.set_label_color(self.dev_msg, "muted")
        dev_scroll = QScrollArea()  # a long device list scrolls
        dev_scroll.setWidgetResizable(True)
        dev_scroll.setFrameShape(QFrame.Shape.NoFrame)
        dev_holder = QWidget()
        hv = QVBoxLayout(dev_holder)
        hv.setContentsMargins(0, 0, 0, 0)
        hv.addWidget(self.dev_grid)
        hv.addStretch(1)
        dev_scroll.setWidget(dev_holder)
        lv.addSpacing(10)
        lv.addWidget(dev_scroll, 1)
        panes.addWidget(left)

        divider = QFrame()
        divider.setFrameShape(QFrame.Shape.VLine)
        divider.setFrameShadow(QFrame.Shadow.Sunken)
        panes.addWidget(divider)

        # ---- main pane: the Send page, or Settings / History in its place (the device pane stays)
        self.stack = QStackedWidget()
        panes.addWidget(self.stack, 1)
        right = self.page_send = QWidget()
        self.stack.addWidget(right)
        v = QVBoxLayout(right)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)

        # Hint line with bold keywords, and the Upload and Enter text buttons on its right.
        hint_row = QHBoxLayout()
        hint_row.setSpacing(6)
        paste = "Cmd+V" if MACOS else "Ctrl+V"
        hint = QLabel(f"<b>{paste}</b>, <b>Upload</b>, <b>Drag and drop</b>, or <b>Directly enter</b>"
                      " your images, text, files, folders, and more!")
        hint.setTextFormat(Qt.TextFormat.RichText)
        hint.setWordWrap(True)
        hint_row.addWidget(hint, 1)
        self.btn_upload = QPushButton("Upload")
        self.upload_menu = QMenu(self.btn_upload)
        self.upload_menu.addAction("Files...", self.upload_files)
        self.upload_menu.addAction("Folder...", self.upload_folder)
        self.btn_upload.setMenu(self.upload_menu)
        hint_row.addWidget(self.btn_upload, 0, Qt.AlignmentFlag.AlignVCenter)
        enter = QPushButton("Enter text")
        enter.clicked.connect(self.show_text_box)
        hint_row.addWidget(enter, 0, Qt.AlignmentFlag.AlignVCenter)
        v.addLayout(hint_row)
        v.addSpacing(6)

        # The list, which is also where drops are shown.
        self.tree = FileList(self)
        self.apply_preview_columns()
        v.addWidget(self.tree, 1)

        # Inline text entry (hidden until "Enter text").
        self.text_frame = QWidget()
        tg = QGridLayout(self.text_frame)
        tg.setContentsMargins(0, 8, 0, 0)
        tg.addWidget(QLabel("Text to send"), 0, 0)
        self.text_box = QPlainTextEdit()
        self.text_box.setFixedHeight(self.text_box.fontMetrics().lineSpacing() * 5 + 12)
        tg.addWidget(self.text_box, 1, 0)
        tb = QHBoxLayout()
        tb.addStretch(1)
        add = QPushButton("Add")
        add.clicked.connect(self.add_entered_text)
        tb.addWidget(add)
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.hide_text_box)
        tb.addWidget(cancel)
        tg.addLayout(tb, 2, 0)
        self.text_frame.hide()
        v.addWidget(self.text_frame)

        self.notice = QLabel("")
        self.notice.setWordWrap(True)
        self.set_label_color(self.notice, "muted")
        v.addSpacing(6)
        v.addWidget(self.notice)

        bar = QHBoxLayout()
        bar.setSpacing(6)
        settings = QPushButton("Settings")
        settings.clicked.connect(self.show_settings)
        bar.addWidget(settings)
        history = QPushButton("History")
        history.clicked.connect(self.show_history)
        bar.addWidget(history)
        bar.addStretch(1)
        self.btn_retry = QPushButton("Retry")  # shown only while something has failed
        self.btn_retry.clicked.connect(self.retry_failed)
        self.btn_retry.hide()
        bar.addWidget(self.btn_retry)
        self.btn_clear = QPushButton("Clear")
        self.btn_clear.clicked.connect(self.clear_list)
        bar.addWidget(self.btn_clear)
        self.btn_send = QPushButton("Send")  # becomes "Cancel" while sending
        self.btn_send.setDefault(True)
        self.btn_send.clicked.connect(self.on_send_clicked)
        bar.addWidget(self.btn_send)
        v.addSpacing(8)
        v.addLayout(bar)

    def preview_px(self):
        return PREVIEW_SIZES[self.settings["preview_size"]]

    def apply_preview_columns(self):
        on = self.settings["previews"]
        self.tree.setColumnHidden(COL_PREVIEW, not on)
        if on:
            px = self.preview_px()
            self.tree.setIconSize(QSize(px, px))
            self.tree.header().resizeSection(COL_PREVIEW, px + 8)

    def main_showing(self):
        return self.stack.currentWidget() is self.page_send

    # ------------------------------------------------------------------ layout: settings view

    def build_settings(self):
        page = self.settings_view = QWidget()
        outer = QVBoxLayout(page)
        outer.setContentsMargins(0, 0, 0, 0)  # inside the main pane, which has the margins
        title = QLabel("Settings")
        title.setFont(self.title_font)
        outer.addWidget(title)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.viewport().setAutoFillBackground(False)
        body = QWidget()
        body.setAutoFillBackground(False)
        f = QVBoxLayout(body)
        f.setContentsMargins(0, 0, 0, 0)
        f.setSpacing(2)
        scroll.setWidget(body)
        outer.addWidget(scroll, 1)

        # Back sits bottom left, where the Settings button is on the main view.
        bottom = QHBoxLayout()
        back = QPushButton("Back")
        back.clicked.connect(self.show_main)
        bottom.addWidget(back)
        bottom.addStretch(1)
        outer.addSpacing(8)
        outer.addLayout(bottom)

        def section(text):
            f.addSpacing(12)
            line = QFrame()
            line.setFrameShape(QFrame.Shape.HLine)
            line.setFrameShadow(QFrame.Shadow.Sunken)
            f.addWidget(line)
            f.addSpacing(6)
            label = QLabel(text)
            label.setFont(self.bold)
            f.addWidget(label)
            f.addSpacing(2)

        def check(text, value, handler):
            cb = QCheckBox(text)
            cb.setChecked(value)
            cb.clicked.connect(handler)
            f.addWidget(cb)
            return cb

        section("List")
        self.cb_previews = check("Show image previews", self.settings["previews"], self.on_previews_changed)
        sizes = QHBoxLayout()
        sizes.setContentsMargins(22, 0, 0, 0)
        sizes.addWidget(QLabel("Preview size:"))
        sizes.addSpacing(8)
        self.size_group = QButtonGroup(page)
        self.size_buttons = {}
        for key, label in (("small", "Small"), ("medium", "Medium"), ("large", "Large")):
            rb = QRadioButton(label)
            rb.setChecked(self.settings["preview_size"] == key)
            self.size_group.addButton(rb)
            self.size_buttons[key] = rb
            sizes.addWidget(rb)
            sizes.addSpacing(10)
        sizes.addStretch(1)
        self.size_group.buttonClicked.connect(lambda b: self.on_previews_changed())
        f.addLayout(sizes)
        f.addSpacing(2)
        check("Clear the list after sending", self.settings["clear_after_send"],
              lambda on: self.set_setting("clear_after_send", on))
        self.cb_move = check("Move drag and dropped files to recycle bin after sending",
                             self.settings["move_dropped"], lambda on: self.set_setting("move_dropped", on))

        section("Folders")
        check("Zip folders automatically so they can be sent", self.settings["zip_folders"],
              lambda on: self.set_setting("zip_folders", on))

        section("Receiving")
        recv = QHBoxLayout()
        recv.setSpacing(6)
        recv.addWidget(QLabel("Save received files to:"))
        self.recv_path = ElidedLabel()
        recv.addWidget(self.recv_path, 1)
        change = QPushButton("Change...")
        change.clicked.connect(self.choose_receive_folder)
        recv.addWidget(change)
        self.btn_recv_reset = QPushButton("Use Downloads")
        self.btn_recv_reset.clicked.connect(lambda: self.set_receive_folder(""))
        recv.addWidget(self.btn_recv_reset)
        f.addLayout(recv)
        f.addSpacing(2)
        recv_note = QLabel("Only works while the app is running")
        self.set_label_color(recv_note, "muted")
        f.addWidget(recv_note)
        self.show_receive_folder()

        section("Names for pasted items")
        names = QGridLayout()
        names.setColumnStretch(1, 1)
        names.setHorizontalSpacing(8)
        for row, (label, key, ext) in enumerate((("Images:", "image_name", ".png"), ("Text:", "text_name", ".txt"))):
            names.addWidget(QLabel(label), row, 0)
            entry = QLineEdit(self.settings[key])
            entry.textEdited.connect(lambda text, k=key: self.set_setting(k, text))
            names.addWidget(entry, row, 1)
            suffix = QLabel(ext)
            self.set_label_color(suffix, "muted")
            names.addWidget(suffix, row, 2)
        f.addLayout(names)
        f.addSpacing(2)
        note = QLabel("{date} and {time} are replaced with the current date and time.")
        self.set_label_color(note, "muted")
        f.addWidget(note)

        section("Windows" if WINDOWS else "macOS" if MACOS else "Linux")
        self.cb_startup = check("Start at login", self.settings["start_with_windows"], self.on_startup_changed)
        self.cb_tray = check("Minimize to the tray when closed", self.settings["tray"], self.on_tray_changed)
        # Some Linux desktops (GNOME without the AppIndicator extension) have no tray: then there is no such setting.
        self.cb_tray.setVisible(QSystemTrayIcon.isSystemTrayAvailable())
        self.cb_sendto = None
        if WINDOWS:
            self.cb_sendto = check('Add to the Explorer "Send to" menu', self.settings["send_to_menu"],
                                   self.on_sendto_changed)
        elif LINUX:
            self.cb_sendto = check('Add to the "Open with" menu', self.settings["send_to_menu"],
                                   self.on_sendto_changed)
        # macOS: no setting. The app is always in Finder's "Open With" menu and takes files dropped on its Dock icon.

        f.addSpacing(12)
        line = QFrame()
        line.setFrameShape(QFrame.Shape.HLine)
        line.setFrameShadow(QFrame.Shadow.Sunken)
        f.addWidget(line)
        f.addSpacing(6)
        where = QLabel(f"Tailscale: {self.tailscale or 'not found'}")
        where.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.set_label_color(where, "muted")
        f.addWidget(where)
        self.settings_notice = QLabel("")
        self.settings_notice.setWordWrap(True)
        self.set_label_color(self.settings_notice, "red")
        f.addSpacing(6)
        f.addWidget(self.settings_notice)
        f.addStretch(1)
        self.update_size_buttons()
        self.stack.addWidget(page)

    # ------------------------------------------------------------------ history view

    def build_history(self):
        page = self.history_view = QWidget()
        outer = QVBoxLayout(page)
        outer.setContentsMargins(0, 0, 0, 0)  # inside the main pane, which has the margins
        title = QLabel("History")
        title.setFont(self.title_font)
        outer.addWidget(title)

        tabs = QHBoxLayout()
        tabs.setSpacing(6)
        self.btn_hist_sent = QPushButton("Sent")
        self.btn_hist_recv = QPushButton("Received")
        group = QButtonGroup(page)
        group.setExclusive(True)
        for b in (self.btn_hist_sent, self.btn_hist_recv):
            b.setCheckable(True)
            group.addButton(b)
            tabs.addWidget(b)
        tabs.addStretch(1)
        self.btn_hist_sent.setChecked(True)
        group.buttonClicked.connect(lambda b: self.fill_history())
        outer.addSpacing(8)
        outer.addLayout(tabs)

        self.hist_note = QLabel("Only files that were received while the app was running will show up here")
        self.hist_note.setWordWrap(True)
        self.set_label_color(self.hist_note, "muted")
        outer.addSpacing(6)
        outer.addWidget(self.hist_note)
        outer.addSpacing(6)

        lst = self.hist_list = QTreeWidget()
        lst.setRootIsDecorated(False)
        lst.setUniformRowHeights(False)
        lst.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        lst.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        lst.itemDoubleClicked.connect(self.open_history_item)
        self.hist_to_delegate = StatusDelegate(lst)  # colored "device: sent / failed" lines
        self.hist_plain_delegate = QStyledItemDelegate(lst)
        outer.addWidget(lst, 1)

        bottom = QHBoxLayout()  # Back sits bottom left, where the Settings button is on the main view
        back = QPushButton("Back")
        back.clicked.connect(self.show_main)
        bottom.addWidget(back)
        bottom.addStretch(1)
        outer.addSpacing(8)
        outer.addLayout(bottom)
        self.stack.addWidget(page)

    def show_history(self):
        if self.history_view is None:
            self.build_history()
        self.hide_text_box()
        self.fill_history()
        self.stack.setCurrentWidget(self.history_view)

    def fill_history(self):
        sent = self.btn_hist_sent.isChecked()
        self.hist_note.setVisible(not sent and not LINUX)  # Linux: the app takes in what came while it was closed
        lst = self.hist_list
        lst.clear()
        lst.setItemDelegateForColumn(2, self.hist_to_delegate if sent else self.hist_plain_delegate)
        headers = ["Name", "Size", "To", "Date"] if sent else ["Name", "Size", "Location", "Date"]
        lst.setColumnCount(len(headers))
        lst.setHeaderLabels(headers)
        h = lst.header()
        h.setStretchLastSection(False)
        h.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        h.resizeSection(1, 78)
        h.resizeSection(2, 160 if sent else 240)
        h.resizeSection(len(headers) - 1, 130)
        for e in reversed(self.history["sent" if sent else "received"]):
            date = str(e.get("time", ""))[:16]
            if sent:
                results = e.get("results") or []
                lines = [(f"{d}: {r}", "green" if r == "sent" else "red") for d, r, _ in results]
                row = QTreeWidgetItem([e.get("name", ""), format_size(e.get("size")),
                                       "\n".join(t for t, _ in lines), date])
                row.setData(2, LINES_ROLE, lines)
                row.setToolTip(2, "\n".join(f"{d}: {why}" if why else f"{d}: {r}" for d, r, why in results))
            else:
                path = e.get("path", "")
                folder = os.path.dirname(path) if path else ""
                row = QTreeWidgetItem([e.get("name", ""), format_size(e.get("size")), folder, date])
                row.setData(0, Qt.ItemDataRole.UserRole, path)
                if path:
                    row.setToolTip(0, path)
                    row.setToolTip(2, folder)
            lst.addTopLevelItem(row)

    def open_history_item(self, row, column):
        """Double-clicking a received file shows it in Explorer or Finder (Linux: opens its folder)."""
        path = row.data(0, Qt.ItemDataRole.UserRole)
        folder = os.path.dirname(path) if path else ""
        if not (folder and os.path.isdir(folder)):
            return
        exists = os.path.exists(path)
        try:
            if WINDOWS:
                if exists:
                    subprocess.Popen(f'explorer /select,"{path}"')
                else:
                    os.startfile(folder)
            elif MACOS:
                subprocess.Popen(["open", "-R", path] if exists else ["open", folder])
            else:
                subprocess.Popen(["xdg-open", folder], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, env=child_env())
        except OSError:
            pass

    def add_history(self, kind, entry):
        self.history[kind].append(entry)
        del self.history[kind][:-HISTORY_LIMIT]
        save_history(self.history)
        if self.history_view is not None and self.stack.currentWidget() is self.history_view:
            self.fill_history()

    # ------------------------------------------------------------------ receiving

    def on_incoming_file(self, info):
        """From the watcher's thread: a file finished arriving. Find it and file it away in its own thread."""
        threading.Thread(target=self.place_received, args=(info, time.time()), daemon=True).start()

    def place_received(self, info, arrived):
        name = info.get("Name") or ""
        size = info.get("DeclaredSize")
        path = find_received_file(name, size, arrived, downloads_dir())
        target = self.settings.get("receive_folder") or ""
        if path and target and os.path.isdir(target) and \
                os.path.normcase(os.path.dirname(path)) != os.path.normcase(os.path.abspath(target)):
            dest = unique_path(target, os.path.basename(path))
            try:
                shutil.move(path, dest)
                path = dest
            except OSError:
                pass  # left in Downloads
        try:
            size = os.path.getsize(path) if path else size
        except OSError:
            pass
        self.bridge.received.emit({"name": os.path.basename(path) if path else name,
                                   "size": size if isinstance(size, int) and size >= 0 else None,
                                   "time": now_text(), "path": path or ""})

    def receive_target(self):
        """Linux: the folder `tailscale file get` saves into (the setting, or Downloads)."""
        folder = self.settings.get("receive_folder") or ""
        if not (folder and os.path.isdir(folder)):
            folder = downloads_dir()
            os.makedirs(folder, exist_ok=True)
        return folder

    def on_file_got(self, path, size):
        """From the Linux getter's thread: a file was saved into the receive folder."""
        self.bridge.received.emit({"name": os.path.basename(path), "size": size, "time": now_text(), "path": path})

    def on_received(self, entry):
        self.add_history("received", entry)

    def show_main(self):
        self.stack.setCurrentWidget(self.page_send)

    def show_settings(self):
        if self.settings_view is None:
            self.build_settings()
        self.hide_text_box()
        self.settings_notice.setText("")
        self.stack.setCurrentWidget(self.settings_view)

    def show_receive_folder(self):
        if self.settings_view is None:  # Settings not built yet: shown when it is
            return
        folder = self.settings.get("receive_folder") or ""
        self.recv_path.setText(folder or downloads_dir())
        self.btn_recv_reset.setEnabled(bool(folder))

    def choose_receive_folder(self):
        start = self.settings.get("receive_folder") or downloads_dir()
        path = QFileDialog.getExistingDirectory(self.win, "Save received files to", start)
        if path:
            path = os.path.abspath(path)
            same_as_downloads = os.path.normcase(path) == os.path.normcase(os.path.abspath(downloads_dir()))
            self.set_receive_folder("" if same_as_downloads else path)

    def set_receive_folder(self, path):
        self.set_setting("receive_folder", path)
        self.show_receive_folder()
        if isinstance(self.watcher, FileGetter):
            self.watcher.restart()

    def set_setting(self, key, value):
        self.settings[key] = value
        save_settings(self.settings)

    def update_size_buttons(self):
        for rb in self.size_buttons.values():
            rb.setEnabled(self.cb_previews.isChecked())

    def on_previews_changed(self, *args):
        self.settings["previews"] = self.cb_previews.isChecked()
        self.settings["preview_size"] = next(k for k, rb in self.size_buttons.items() if rb.isChecked())
        save_settings(self.settings)
        self.update_size_buttons()
        self.apply_preview_columns()
        self.rebuild_rows()

    def on_startup_changed(self, want):
        try:
            set_start_at_login(want)
            self.set_setting("start_with_windows", want)
        except OSError as e:
            self.cb_startup.setChecked(not want)
            self.settings_notice.setText(f"Could not change the startup setting: {e}")

    def on_tray_changed(self, want):
        self.set_setting("tray", want)
        if want:
            self.ensure_tray()
        else:
            self.stop_tray()

    def on_sendto_changed(self, want):
        try:
            set_send_to_menu(want)
            self.set_setting("send_to_menu", want)
        except OSError as e:
            self.cb_sendto.setChecked(not want)
            menu = '"Open with"' if LINUX else '"Send to"'
            self.settings_notice.setText(f"Could not change the {menu} menu: {e}")

    # ------------------------------------------------------------------ devices

    def refresh_devices(self):
        if self.refreshing:
            return
        self.refreshing = True
        self.last_refresh = time.time()

        def work():
            devices, err = load_devices(self.tailscale)
            self.bridge.devices.emit(devices, err)

        threading.Thread(target=work, daemon=True).start()

    def periodic_refresh(self):
        if self.win.isVisible():
            self.refresh_devices()

    def on_focus(self):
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
        self.device_checks = {}
        if err or not self.devices:
            self.dev_grid.show_message(err or "No eligible devices on tailnet",
                                       OPERATOR_COMMAND if err == OPERATOR_HELP else "")
            self.set_label_color(self.dev_msg, "red" if err else "muted")
        else:
            checks = []
            for d in self.devices:
                cb = QCheckBox(d["name"])  # offline devices are just greyed out
                cb.setChecked(d["online"] and d["name"] in self.selected)
                cb.setEnabled(d["online"])
                cb.clicked.connect(lambda on, n=d["name"]: self.on_device_toggled(n, on))
                self.device_checks[d["name"]] = cb
                checks.append(cb)
            self.dev_grid.set_checks(checks)
        self.update_send_button()

    def on_device_toggled(self, name, on):
        if on:
            self.selected.add(name)
        else:
            self.selected.discard(name)
        self.save_selection()

    def select_all(self):
        for d in self.devices:
            if d["online"]:
                self.selected.add(d["name"])
                self.device_checks[d["name"]].setChecked(True)
        self.save_selection()

    def deselect_all(self):
        self.selected.clear()
        for cb in self.device_checks.values():
            cb.setChecked(False)
        self.save_selection()

    def save_selection(self):
        self.set_setting("selected_devices", sorted(self.selected))
        self.update_send_button()

    def ticked_devices(self):
        return [d["name"] for d in self.devices if d["online"] and d["name"] in self.selected]

    # ------------------------------------------------------------------ adding items

    def known_sources(self):
        # A finished (greyed out) row doesn't count: adding the same file again makes a new row to send.
        return {it.source for it in self.items if it.source and it.state != "done"}

    def add_paths(self, paths, dropped=False):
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
                    self.set_notice('Turn on "zip folders" in settings to send folders', "red")
                    continue
                self.add_folder(p, dropped)
            elif os.path.isfile(p):
                try:
                    size = os.path.getsize(p)
                except OSError:
                    size = None
                item = Item(p, os.path.basename(p), size, source=p)
                if dropped:
                    item.origin = p
                self.add_item(item)
            else:
                continue
            known.add(key)
            added += 1
        if dupes and not added:
            self.set_notice("Already in the list")
        return added

    def add_folder(self, folder, dropped=False):
        base = os.path.basename(folder.rstrip("\\/")) or (folder[0] + " drive" if folder[:1].isalpha() else "Folder")
        item = Item(None, base + ".zip", None, temp=True, source=folder)
        if dropped and os.path.basename(folder.rstrip("\\/")):  # never a whole drive
            item.origin = folder
        item.state = "zipping"
        self.add_item(item)
        self.set_status(item, "Zipping", "muted", animate=True)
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
                self.bridge.zipped.emit(item.id, dest, os.path.getsize(dest), None)
            except Exception as e:  # report any zip failure on the row
                try:
                    os.remove(dest)
                except OSError:
                    pass
                self.bridge.zipped.emit(item.id, None, None, str(e))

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
        buf = QBuffer()
        buf.open(QIODevice.OpenModeFlag.WriteOnly)
        image.save(buf, "PNG")
        with open(path, "wb") as f:  # written by Python so a failure raises a normal OSError
            f.write(bytes(buf.data()))
        self.add_item(Item(path, os.path.basename(path), os.path.getsize(path), temp=True))

    def add_item(self, item):
        self.items.append(item)
        self.make_row(item)
        self.update_placeholder()
        self.update_send_button()

    def on_paste(self):
        if not self.main_showing() or isinstance(QApplication.focusWidget(), (QLineEdit, QPlainTextEdit)):
            return
        md = QApplication.clipboard().mimeData()
        if md is None:
            self.set_notice("The clipboard has nothing that can be sent.")
            return
        files = [u.toLocalFile() for u in md.urls() if u.isLocalFile()] if md.hasUrls() else []
        if files:
            if not self.add_paths(files):
                if not self.notice.text():
                    self.set_notice("Nothing new to add from clipboard")
            else:
                self.set_notice("")
            return
        text = md.text() if md.hasText() else ""
        image = md.imageData() if md.hasImage() else None
        if isinstance(image, QPixmap):
            image = image.toImage()
        is_image = isinstance(image, QImage) and not image.isNull()
        # Office apps put a picture of the selection next to the text. Prefer the text there.
        office_text = bool(text.strip()) and any("Rich Text Format" in fmt for fmt in md.formats())
        try:
            if is_image and not office_text:
                self.add_image(image)
            elif text.strip():
                self.add_text(text)
            elif is_image:
                self.add_image(image)
            else:
                self.set_notice("The clipboard has nothing that can be sent.")
                return
        except OSError as e:
            self.set_notice(f"Could not add from the clipboard: {e}", "red")
            return
        self.set_notice("")

    def upload_files(self):
        paths, _ = QFileDialog.getOpenFileNames(self.win, "Upload files")
        if paths:
            self.set_notice("")
            self.add_paths(paths)

    def upload_folder(self):
        path = QFileDialog.getExistingDirectory(self.win, "Upload folder")
        if path:
            self.set_notice("")
            self.add_paths([path])

    def show_text_box(self):
        self.text_frame.show()
        self.text_box.setFocus()

    def hide_text_box(self):
        self.text_box.clear()
        self.text_frame.hide()

    def add_entered_text(self):
        text = self.text_box.toPlainText()
        if not text.strip():
            self.text_box.setFocus()
            return
        try:
            self.add_text(text)
        except OSError as e:
            self.set_notice(f"Could not add the text: {e}", "red")
            return
        self.set_notice("")
        self.hide_text_box()

    def on_ctrl_enter(self):
        if self.text_frame.isVisible() and self.text_box.hasFocus():
            self.add_entered_text()
        else:
            self.start_send()

    def on_escape(self):
        if self.text_frame.isVisible() and self.text_box.hasFocus():
            self.hide_text_box()

    # drag and drop
    def set_drop_highlight(self, on):
        if on == self.dragging:
            return
        self.dragging = on
        self.tree.dragging = on
        self.tree.viewport().update()

    def on_drag_enter(self, event):
        md = event.mimeData()
        if md.hasUrls() or md.hasText():
            event.setDropAction(Qt.DropAction.CopyAction)  # never Move: Explorer could delete the source
            event.accept()
            if self.main_showing():
                self.set_drop_highlight(True)
        else:
            event.ignore()

    def on_drop(self, event):
        self.set_drop_highlight(False)
        event.setDropAction(Qt.DropAction.CopyAction)
        event.accept()
        if not self.main_showing():
            return
        md = event.mimeData()
        self.set_notice("")
        files = [u.toLocalFile() for u in md.urls() if u.isLocalFile()] if md.hasUrls() else []
        if files:
            self.add_paths(files, dropped=True)
        elif md.hasText() and md.text().strip():
            try:
                self.add_text(md.text())
            except OSError as e:
                self.set_notice(f"Could not add the text: {e}", "red")

    # ------------------------------------------------------------------ rows

    def status_lines(self, item):
        """The status cell's lines; the animated "..." goes on a single-line status."""
        if item.status_lines:
            return item.status_lines
        return [(item.status + ("." * (self.tick + 1) if item.animate else ""), item.status_kind)]

    def show_status(self, item, relayout=True):
        if item.row is None:
            return
        lines = self.status_lines(item)
        item.row.setData(COL_STATUS, LINES_ROLE, lines)
        item.row.setData(COL_STATUS, PROGRESS_ROLE, item.progress)
        item.row.setText(COL_STATUS, "\n".join(text for text, _ in lines))
        item.row.setToolTip(COL_STATUS, "\n".join(text for text, _ in lines))
        if relayout:
            self.show_to(item)
            self.show_done_look(item)
            self.tree.relayout()

    def to_lines(self, item):
        """To column lines. Not sent yet: the devices ticked now. Sent: each device with its result,
        "<device>: sent" (green) or "<device>: failed" (red); a device being sent to right now is plain."""
        if not item.targets:
            devices = self.ticked_devices() if item.state in ("ready", "zipping") else []
            return [(d, "normal") for d in devices]
        busy = item.state in ("queued", "sending")
        lines = []
        for d in item.targets:
            if busy and d in item.pending:
                lines.append((d, "normal"))
            elif d in item.sent_to:
                lines.append((f"{d}: sent", "green"))
            elif d in item.failed:
                lines.append((f"{d}: failed", "red"))
            else:
                lines.append((d, "normal"))
        return lines

    def show_to(self, item):
        if item.row is None:
            return
        lines = self.to_lines(item)
        if item.row.data(COL_TO, LINES_ROLE) != lines:
            item.row.setData(COL_TO, LINES_ROLE, lines)
            item.row.setText(COL_TO, "\n".join(t for t, _ in lines))
            # Hovering shows why a device failed, e.g. "phone: not online".
            tip = [f"{d}: {item.failed[d]}" if item.failed.get(d) else t
                   for (t, _), d in zip(lines, item.targets or [None] * len(lines))]
            item.row.setToolTip(COL_TO, "\n".join(tip))
            self.tree.relayout()

    def show_done_look(self, item):
        """A finished row (arrived everywhere it was sent) is greyed out; its status stays green."""
        if item.row is None:
            return
        for col in (COL_NAME, COL_TYPE, COL_SIZE):
            if item.state == "done":
                item.row.setForeground(col, color_for("muted"))
            else:
                item.row.setData(col, Qt.ItemDataRole.ForegroundRole, None)

    def make_row(self, item):
        row = QTreeWidgetItem(["✕", "", item.name, type_label(item.name), format_size(item.size), "", ""])
        row.setData(COL_X, Qt.ItemDataRole.UserRole, item.id)
        row.setTextAlignment(COL_X, Qt.AlignmentFlag.AlignCenter)
        row.setForeground(COL_X, color_for("muted"))
        row.setToolTip(COL_NAME, item.name)
        item.row = row
        self.show_status(item, relayout=False)
        self.show_to(item)
        self.show_done_look(item)
        if self.settings["previews"] and item.is_image:
            icon = self.thumbnail(item)
            if icon is not None:
                row.setIcon(COL_PREVIEW, icon)
        self.tree.addTopLevelItem(row)

    def rebuild_rows(self):
        self.tree.set_hover(None)
        self.tree.clear()
        for it in self.items:
            self.make_row(it)

    def thumbnail(self, item):
        px = self.preview_px()
        dpr = self.win.devicePixelRatioF()
        key = (item.id, px, dpr)
        if key not in self.thumbs:
            icon = None
            if item.path:
                reader = QImageReader(item.path)
                reader.setAutoTransform(True)
                size = reader.size()
                limit = int(px * dpr)
                if size.isValid() and (size.width() > limit or size.height() > limit):
                    reader.setScaledSize(size.scaled(limit, limit, Qt.AspectRatioMode.KeepAspectRatio))
                img = reader.read()
                if not img.isNull():
                    pm = QPixmap.fromImage(img)
                    pm.setDevicePixelRatio(dpr)
                    icon = QIcon(pm)
            self.thumbs[key] = icon
        return self.thumbs[key]

    def set_status(self, item, text, kind="muted", animate=False, lines=None):
        """One line of status text, or `lines`: several (text, kind) lines."""
        item.status = text
        item.status_kind = kind
        item.status_lines = lines
        item.animate = animate
        self.show_status(item)

    def remove_item_by_id(self, item_id):
        item = next((it for it in self.items if it.id == item_id), None)
        if item:
            self.remove_item(item)

    def remove_item(self, item, quiet=False):
        if item.id in self.batch_ids:
            if not quiet:
                self.set_notice("Item is being sent")
            return
        if item in self.items:
            self.items.remove(item)
        if item.row is not None:
            if item.row is self.tree.hover:
                self.tree.set_hover(None)
            self.tree.takeTopLevelItem(self.tree.indexOfTopLevelItem(item.row))
            item.row = None
        for key in [k for k in self.thumbs if k[0] == item.id]:
            del self.thumbs[key]
        item.discard_temp()
        self.update_placeholder()
        self.update_send_button()

    def clear_list(self):
        for it in list(self.items):
            self.remove_item(it, quiet=True)
        self.set_notice("Item is being sent" if self.items else "")
        self.tree.scrollToTop()

    def update_placeholder(self):
        self.tree.viewport().update()

    # ------------------------------------------------------------------ sending

    def send_batch(self):
        """What Send sends: only files that have never been sent. Sent and failed files are never
        touched by Send (failed ones are Retry's job)."""
        return [it for it in self.items if it.state == "ready"]

    def retry_items(self):
        return [it for it in self.items if it.state == "failed" and it.failed]

    def update_send_button(self):
        if not hasattr(self, "btn_send"):
            return
        for it in self.items:  # not-yet-sent rows show the devices ticked right now
            if not it.targets:
                self.show_to(it)
        retry = self.retry_items()
        retry_devices = {d for it in retry for d in it.failed}
        f, k = len(retry), len(retry_devices)
        self.btn_retry.setText(f"Retry {f} file" + ("" if f == 1 else "s") + f" to {k} device" + ("" if k == 1 else "s"))
        self.btn_retry.setVisible(bool(retry) and not self.sending)  # shows up once a send has finished
        if self.sending:
            self.btn_send.setText("Cancel")
            self.btn_send.setEnabled(not self.cancel_event.is_set())
            self.btn_clear.setEnabled(True)
            return
        n = len(self.ticked_devices())
        self.btn_send.setText(f"Send to {n} device" + ("" if n == 1 else "s"))
        zipping = any(it.state == "zipping" for it in self.items)
        self.btn_send.setEnabled(n > 0 and bool(self.send_batch()) and not zipping)
        self.btn_clear.setEnabled(bool(self.items))
        self.btn_select.setEnabled(any(d["online"] for d in self.devices))
        self.btn_deselect.setEnabled(bool(self.device_checks))

    def on_send_clicked(self):
        if self.sending:
            self.cancel_send()
        else:
            self.start_send()

    def start_send(self):
        if self.sending or not self.main_showing():
            return
        devices = self.ticked_devices()
        batch = self.send_batch()
        if not devices or not batch or any(it.state == "zipping" for it in self.items):
            return
        for it in batch:
            it.targets = list(devices)  # fixed from now on: the To column
        self.run_batch([(it, devices) for it in batch])

    def retry_failed(self):
        """Resend each failed item only to the devices it failed on, whatever is ticked now."""
        if self.sending or not self.main_showing():
            return
        pairs = [(it, list(it.failed)) for it in self.retry_items()]
        if pairs:
            self.run_batch(pairs)

    def run_batch(self, pairs):
        """pairs: (item, [devices]) to send."""
        self.sending = True
        self.batch_failed = False
        self.cancel_event.clear()
        self.batch_ids = {it.id for it, _ in pairs}
        for it, devs in pairs:
            it.pending = list(devs)
            it.state = "queued"
            it.progress = None
            self.set_status(it, "Waiting", "muted")
        self.set_notice("")
        self.update_send_button()
        jobs = [(it.id, it.path, devs) for it, devs in pairs]
        threading.Thread(target=self.send_worker, args=(jobs,), daemon=True).start()

    def cancel_send(self):
        """Stop the send: kill the Tailscale process sending right now and skip everything after it."""
        if not self.sending or self.cancel_event.is_set():
            return
        self.cancel_event.set()
        self.kill_current_send()
        self.update_send_button()

    def kill_current_send(self):
        with self.proc_lock:
            if self.proc is not None:
                try:
                    self.proc.kill()
                except OSError:
                    pass

    def set_proc(self, proc):
        """Called by the worker with the Tailscale process it started (None when it ended)."""
        with self.proc_lock:
            self.proc = proc
            if proc is not None and self.cancel_event.is_set():
                try:
                    proc.kill()
                except OSError:
                    pass

    def send_worker(self, jobs):
        """jobs: (item id, path, [devices]). Each item can go to its own devices (Retry)."""
        fresh, _ = load_devices(self.tailscale)
        online = {d["name"]: d["online"] for d in (fresh or [])}
        all_devices = {d for _, _, devs in jobs for d in devs}
        cancelled = self.cancel_event.is_set
        for item_id, path, devices in jobs:
            if cancelled():
                break
            n = len(devices)
            results = {}
            for i, dev in enumerate(devices):
                if cancelled():
                    break
                if fresh is not None and not online.get(dev, False):
                    results[dev] = ("device", "not online" if dev in online else "not found")
                    continue
                self.bridge.sending.emit(item_id, dev)
                last = [0.0]

                def progress(fraction, i=i):
                    now = time.monotonic()
                    if now - last[0] >= 0.05 or fraction >= 1.0:  # at most 20 updates a second
                        last[0] = now
                        self.bridge.progress.emit(item_id, (i + fraction) / n)

                results[dev] = send_file(self.tailscale, path, dev, progress, self.set_proc)
                self.set_proc(None)
                if cancelled() and results[dev] is not None:
                    results[dev] = CUT_OFF  # Cancel stopped it on the way: it did not arrive
                    break
                if results[dev] and results[dev][1] == "not online":
                    online[dev] = False  # skip it for the rest of this batch
            if cancelled():
                # Keep what already arrived, so the device that has it never gets it twice. The device that
                # was cut off and any not reached yet count as failed, so Retry sends there and only there.
                # If it arrived nowhere, the item goes back to how it was before this send.
                if any(r is None for r in results.values()):
                    for dev in devices:
                        results.setdefault(dev, CUT_OFF)
                    self.bridge.result.emit(item_id, devices, results)
                break
            self.bridge.result.emit(item_id, devices, results)
        self.bridge.send_done.emit(len(jobs), len(all_devices), cancelled())

    def on_sending(self, item_id, device):
        item = next((it for it in self.items if it.id == item_id), None)
        if item:
            item.state = "sending"
            if item.progress is None:
                item.progress = 0.0
            self.set_status(item, f"Sending to {device}", "normal", animate=True)

    def on_progress(self, item_id, fraction):
        item = next((it for it in self.items if it.id == item_id), None)
        if item and item.row is not None and item.state == "sending":
            item.progress = fraction
            item.row.setData(COL_STATUS, PROGRESS_ROLE, fraction)

    def refresh_item_status(self, item):
        """After sending: status "Done"; where it arrived or failed is shown per device in the To column."""
        item.progress = None
        item.pending = []
        if item.sent_to or item.failed:
            item.state = "failed" if item.failed else "done"
            self.set_status(item, "Done", "normal" if item.failed else "green")
        else:
            item.state = "ready"
            item.targets = []  # never sent after all (cancelled): To follows the ticked devices again
            self.set_status(item, "Ready", "muted")

    def handle_result(self, item_id, devices, results):
        self.batch_ids.discard(item_id)
        item = next((it for it in self.items if it.id == item_id), None)
        if not item:
            return
        self.add_history("sent", {
            "name": item.name, "size": item.size, "time": now_text(),
            "results": [[d, "sent" if results[d] is None else "failed", "" if results[d] is None else results[d][1]]
                        for d in devices if d in results]})
        for dev in devices:
            if dev not in results:
                continue
            if results[dev] is None:
                if dev not in item.sent_to:
                    item.sent_to.append(dev)
                item.failed.pop(dev, None)
            else:
                self.batch_failed = True
                if dev not in item.sent_to:  # it already arrived there earlier
                    item.failed[dev] = results[dev][1]
        if not item.failed:
            if self.settings["move_dropped"] and item.origin and not item.recycled:
                # Everywhere it was sent, it arrived: the dropped original goes to the Recycle Bin.
                # While any device is still failing it stays, so nothing is lost.
                item.recycled = True
                threading.Thread(target=move_to_recycle_bin, args=(item.origin,), daemon=True).start()
            if self.settings["clear_after_send"]:
                self.remove_item(item, quiet=True)
                return
        self.refresh_item_status(item)

    def handle_send_done(self, n_items, n_devices, cancelled):
        self.sending = False
        for it in self.items:
            if it.id in self.batch_ids:  # not finished (cancelled): back to how it was before this send
                self.refresh_item_status(it)
        self.batch_ids = set()
        if cancelled:
            self.set_notice("")
        elif self.batch_failed:
            self.set_notice("Some items failed. Press retry to try again", "red")
        else:
            items = f"{n_items} item" + ("" if n_items == 1 else "s")
            devs = f"{n_devices} device" + ("" if n_devices == 1 else "s")
            self.set_notice(f"Sent {items} to {devs}.", "green")
        self.update_send_button()

    # ------------------------------------------------------------------ events, animation

    def on_opened(self, paths):
        self.show_window()
        if paths:
            self.show_main()
            self.set_notice("")
            self.add_paths(paths)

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
            self.set_status(item, "Failed: Folder could not be zipped", "red")
        else:
            item.path = path
            item.size = size
            item.state = "ready"
            if item.row is not None:
                item.row.setText(COL_SIZE, format_size(size))
            self.set_status(item, "Ready", "muted")
        self.update_send_button()

    def animate(self):
        self.tick = (self.tick + 1) % 3
        for it in self.items:
            if it.animate and it.row is not None:
                self.show_status(it, relayout=False)

    def set_notice(self, text, kind="muted"):
        self.notice.setText(text)
        self.set_label_color(self.notice, kind)

    # ------------------------------------------------------------------ window, tray, quit

    def restore_geometry(self):
        saved = self.settings.get("geometry") or ""
        # Older versions saved Tk's "760x560+10+10"; Qt's is base64 and also keeps the window on a visible screen.
        if saved and not re.match(r"^\d+x\d+", saved):
            if self.win.restoreGeometry(QByteArray.fromBase64(saved.encode("ascii", "ignore"))):
                return
        self.win.resize(960, 600)

    def save_geometry(self):
        self.settings["geometry"] = bytes(self.win.saveGeometry().toBase64()).decode("ascii")
        save_settings(self.settings)

    def show_window(self):
        if self.win.isMinimized():
            self.win.showNormal()
        self.win.show()
        self.win.raise_()
        self.win.activateWindow()
        self.refresh_devices()

    def ensure_tray(self):
        if self.tray or not QSystemTrayIcon.isSystemTrayAvailable():
            return
        self.tray_menu = QMenu()
        open_action = self.tray_menu.addAction("Open", self.show_window)
        self.tray_menu.setDefaultAction(open_action)
        self.tray_menu.addAction("Quit", self.quit)
        self.tray = QSystemTrayIcon(self.icon)
        self.tray.setToolTip(APP_NAME)
        self.tray.setContextMenu(self.tray_menu)
        self.tray.activated.connect(self.on_tray_activated)
        self.tray.show()

    def on_tray_activated(self, reason):
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            self.show_window()

    def stop_tray(self):
        if self.tray:
            self.tray.hide()
            self.tray.deleteLater()
            self.tray = None
            self.tray_menu = None

    def on_close(self):
        """Close button. Returns True if the window may close (the app is quitting)."""
        if self.quitting:  # Qt closes the windows as part of quitting
            return True
        if self.settings["tray"] and self.tray:
            self.save_geometry()
            self.win.hide()
            return False
        return self.quit()

    def quit(self):
        if self.sending:
            self.show_window()
            answer = QMessageBox.question(self.win, APP_NAME, "A send is still running. Quit anyway?")
            if answer != QMessageBox.StandardButton.Yes:
                return False
            self.cancel_event.set()  # stop the send so Tailscale isn't left running after we quit
            self.kill_current_send()
        if self.watcher is not None:
            self.watcher.stop()
        self.save_geometry()
        save_settings(self.settings)
        self.stop_tray()
        self.server.close()
        shutil.rmtree(self.temp_dir, ignore_errors=True)
        self.quitting = True
        self.qapp.quit()
        return True


def main():
    args = sys.argv[1:]
    startup = "--startup" in args
    paths = [os.path.abspath(a) for a in args if not a.startswith(("--", "-psn_"))]  # -psn_: old macOS adds it
    os.makedirs(APP_DIR, exist_ok=True)
    if another_instance_running():
        # Let the open copy bring its window to the front, then hand it our files.
        # It may still be starting, so retry briefly.
        if WINDOWS:
            try:
                ctypes.windll.user32.AllowSetForegroundWindow(-1)  # ASFW_ANY
            except Exception:
                pass
        deadline = time.time() + 3
        while time.time() < deadline:
            if forward_to_running_instance(paths):
                return
            time.sleep(0.1)
    qapp = QApplication(sys.argv[:1])  # file arguments are ours, not Qt's
    qapp.setQuitOnLastWindowClosed(False)
    app = App(qapp, paths, startup)  # noqa: F841 (kept alive for the event loop)
    sys.exit(qapp.exec())


if __name__ == "__main__":
    main()
