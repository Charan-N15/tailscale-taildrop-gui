"""Launch the built exe with a PNG and a folder, with the tray setting on, then check:
thumbnail + zip render (screenshot), tray works (closing hides instead of quitting).
Usage: frozen_check.py <exe> <out.png>. Needs PySide6 (in requirements.txt)."""
import ctypes, ctypes.wintypes as wt, json, os, subprocess, sys, time
from PySide6.QtGui import QColor, QImage
exe, out = sys.argv[1], sys.argv[2]
here = os.path.dirname(os.path.abspath(__file__))
appdata = os.path.join(here, "appdata_frozen")
os.makedirs(os.path.join(appdata, "TaildropGUISender"), exist_ok=True)
json.dump({"tray": True}, open(os.path.join(appdata, "TaildropGUISender", "settings.json"), "w"))
os.makedirs(os.path.join(here, "testdata"), exist_ok=True)
png = os.path.join(here, "testdata", "preview.png")
img = QImage(200, 120, QImage.Format.Format_RGB32)
img.fill(QColor(30, 140, 90))
img.save(png)
folder = os.path.join(here, "testdata", "TGS test folder")
os.makedirs(os.path.join(folder, "sub"), exist_ok=True)
open(os.path.join(folder, "a.txt"), "w").write("a")
env = dict(os.environ, APPDATA=appdata)
ctypes.windll.shcore.SetProcessDpiAwareness(2)
user32 = ctypes.windll.user32
TITLE = "Taildrop GUI Sender"

def find_new(before):
    found = set(); buf = ctypes.create_unicode_buffer(256)
    @ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)
    def cb(h, _):
        user32.GetWindowTextW(h, buf, 256)
        if buf.value == TITLE and user32.IsWindowVisible(h): found.add(h)
        return True
    user32.EnumWindows(cb, 0)
    return found - before

before = find_new(set())
p = subprocess.Popen([exe, png, folder], env=env)
new = set(); t0 = time.time()
while not new and time.time() - t0 < 20:
    new = find_new(before); time.sleep(0.05)
hwnd = next(iter(new))
time.sleep(3)  # let zipping and the deferred startup work finish
r = wt.RECT(); user32.GetWindowRect(hwnd, ctypes.byref(r)); w, h = r.right - r.left, r.bottom - r.top
gdi = ctypes.windll.gdi32
hdc = user32.GetWindowDC(hwnd); mdc = gdi.CreateCompatibleDC(hdc); bmp = gdi.CreateCompatibleBitmap(hdc, w, h)
gdi.SelectObject(mdc, bmp); user32.PrintWindow(hwnd, mdc, 2)
buf = ctypes.create_string_buffer(w * h * 4)
class BIH(ctypes.Structure):
    _fields_ = [("biSize", wt.DWORD), ("biWidth", ctypes.c_long), ("biHeight", ctypes.c_long), ("biPlanes", wt.WORD), ("biBitCount", wt.WORD), ("biCompression", wt.DWORD), ("biSizeImage", wt.DWORD), ("a", ctypes.c_long), ("b", ctypes.c_long), ("c", wt.DWORD), ("d", wt.DWORD)]
bi = BIH(ctypes.sizeof(BIH), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
gdi.GetDIBits(mdc, bmp, 0, h, buf, ctypes.byref(bi), 0)
QImage(buf.raw, w, h, QImage.Format.Format_RGB32).copy().save(out)
user32.PostMessageW(hwnd, 0x0010, 0, 0)  # close button
time.sleep(1.5)
print("after close: process alive =", p.poll() is None, "| window visible =", bool(user32.IsWindowVisible(hwnd)))
p.kill()
