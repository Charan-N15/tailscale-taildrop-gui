"""Builds Taildrop GUI Sender for the system it runs on, into dist/.

    python build.py              the app, plus the files to upload to a GitHub release:
        Windows   dist/Taildrop GUI Sender/ (folder with the .exe)
                  dist/Taildrop-GUI-Sender-Windows.zip
                  dist/Taildrop-GUI-Sender-Windows-Setup.exe   (needs Inno Setup 6)
        macOS     dist/Taildrop GUI Sender.app
                  dist/Taildrop-GUI-Sender-macOS.dmg
        Linux     dist/Taildrop GUI Sender/ (folder with the program)
                  dist/Taildrop-GUI-Sender-Linux-x64.AppImage   (or -arm64; needs appimagetool)
    python build.py --app-only   only the app, no zip, installer, .dmg or AppImage

PyInstaller can only build for the system it runs on, so each system builds its own (GitHub Actions does all of
them, see .github/workflows/build.yml). Uses its own Python environment in .venv, made from requirements.txt.
A folder build, not a single file: a single-file build unpacks itself on every launch and opens seconds slower.
"""

import os
import platform
import re
import shutil
import struct
import subprocess
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
NAME = "Taildrop GUI Sender"
FILE_NAME = "Taildrop-GUI-Sender"
PUBLISHER = "Charan Nemarugommula"
BUNDLE_ID = "io.github.charan_n15.TaildropGUISender"
WINDOWS = sys.platform == "win32"
MACOS = sys.platform == "darwin"
LINUX = not (WINDOWS or MACOS)
DIST = os.path.join(ROOT, "dist")
WORK = os.path.join(ROOT, "build")

# Modules the app never uses. QtNetwork and ssl/_hashlib would pull in OpenSSL (about 12 MB).
EXCLUDES = ["PySide6.QtNetwork", "ssl", "_ssl", "_hashlib", "numpy", "unittest", "pydoc"]
# Files Qt ships that the app never loads, removed after the build:
#   opengl32sw.dll  Windows software OpenGL fallback (about 20 MB); plain widgets don't use OpenGL
#   translations    Qt's own strings in other languages; the app is English only
#   tls, networkinformation   network plugins (no QtNetwork)
UNUSED_FILES = {"opengl32sw.dll"}
UNUSED_DIRS = {"translations", "tls", "networkinformation"}


def run(cmd, **kw):
    print("+", " ".join(f'"{c}"' if " " in str(c) else str(c) for c in cmd), flush=True)
    subprocess.run(cmd, check=True, **kw)


def app_version():
    with open(os.path.join(ROOT, "taildrop_gui_sender.py"), encoding="utf-8") as f:
        return re.search(r'^APP_VERSION = "([^"]+)"', f.read(), re.M).group(1)


def venv_python():
    """The build environment's Python, made from requirements.txt on first run."""
    venv = os.path.join(ROOT, ".venv")
    py = os.path.join(venv, "Scripts", "python.exe") if WINDOWS else os.path.join(venv, "bin", "python")
    if not os.path.exists(py):
        run([sys.executable, "-m", "venv", venv])
    run([py, "-m", "pip", "install", "--disable-pip-version-check", "-q", "-r",
         os.path.join(ROOT, "requirements.txt")])
    return py


# ----------------------------------------------------------------------------- icons

def render_icons(out):
    """Runs inside .venv (needs PySide6): the app's icon as PNGs, out/<size>.png."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    sys.path.insert(0, ROOT)
    from PySide6.QtGui import QGuiApplication
    import taildrop_gui_sender as app
    QGuiApplication([])
    os.makedirs(out, exist_ok=True)
    for size in (16, 24, 32, 48, 64, 128, 256, 512, 1024):
        app.icon_image(size).save(os.path.join(out, f"{size}.png"), "PNG")


def make_icon(py):
    """The icon file for this system: .ico (Windows), .icns (macOS) or .png (Linux)."""
    pngs = os.path.join(WORK, "icon")
    run([py, os.path.abspath(__file__), "--render-icons", pngs])
    png = lambda size: os.path.join(pngs, f"{size}.png")
    if WINDOWS:
        sizes = (16, 24, 32, 48, 64, 128, 256)
        datas = [open(png(s), "rb").read() for s in sizes]
        ico = os.path.join(WORK, "icon.ico")
        with open(ico, "wb") as f:  # an .ico holding PNG images (Windows Vista and later read these)
            f.write(struct.pack("<HHH", 0, 1, len(sizes)))
            offset = 6 + 16 * len(sizes)
            for s, data in zip(sizes, datas):
                f.write(struct.pack("<BBBBHHII", s % 256, s % 256, 0, 0, 1, 32, len(data), offset))
                offset += len(data)
            for data in datas:
                f.write(data)
        return ico
    if MACOS:
        iconset = os.path.join(WORK, "icon.iconset")
        os.makedirs(iconset, exist_ok=True)
        for s in (16, 32, 128, 256, 512):
            shutil.copy(png(s), os.path.join(iconset, f"icon_{s}x{s}.png"))
            shutil.copy(png(s * 2), os.path.join(iconset, f"icon_{s}x{s}@2x.png"))
        icns = os.path.join(WORK, "icon.icns")
        run(["iconutil", "-c", "icns", iconset, "-o", icns])
        return icns
    return png(256)


def windows_version_file(version):
    """Version info shown in the .exe's Properties > Details."""
    nums = tuple(int(n) for n in (version.split(".") + ["0", "0", "0"])[:4])
    path = os.path.join(WORK, "version_info.txt")
    strings = {
        "CompanyName": PUBLISHER,
        "FileDescription": NAME,
        "FileVersion": version,
        "InternalName": NAME,
        "LegalCopyright": f"Copyright (c) 2026 {PUBLISHER}",
        "OriginalFilename": f"{NAME}.exe",
        "ProductName": NAME,
        "ProductVersion": version,
    }
    table = ",\n".join(f"      StringStruct({k!r}, {v!r})" for k, v in strings.items())
    with open(path, "w", encoding="utf-8") as f:
        f.write("VSVersionInfo(\n"
                f"  ffi=FixedFileInfo(filevers={nums}, prodvers={nums}, mask=0x3f, flags=0x0, OS=0x40004,\n"
                "                    fileType=0x1, subtype=0x0, date=(0, 0)),\n"
                "  kids=[\n"
                "    StringFileInfo([StringTable('040904B0', [\n"
                f"{table}\n"
                "    ])]),\n"
                "    VarFileInfo([VarStruct('Translation', [1033, 1200])])\n"
                "  ]\n"
                ")\n")
    return path


# ----------------------------------------------------------------------------- the app

def universal2():
    """macOS: build for Apple Silicon and Intel Macs at once if this Python can (python.org's can)."""
    if not MACOS:
        return False
    exe = os.path.realpath(getattr(sys, "_base_executable", sys.executable))
    try:
        archs = subprocess.run(["lipo", "-archs", exe], capture_output=True, text=True).stdout.split()
    except OSError:
        return False
    return "arm64" in archs and "x86_64" in archs


def drop_gtk_theme(py):
    """Linux: Qt's GTK theme plugin would make PyInstaller bundle the system's whole GTK (about 40 MB), which is
    also known to clash with the GTK of the system it runs on. Without it Qt still follows the desktop's light or
    dark mode (through the desktop portal). Removed from the build environment, so PyInstaller never sees it."""
    if not LINUX:
        return
    pyside = subprocess.run([py, "-c", "import PySide6, os; print(os.path.dirname(PySide6.__file__))"],
                            capture_output=True, text=True, check=True).stdout.strip()
    plugin = os.path.join(pyside, "Qt", "plugins", "platformthemes", "libqgtk3.so")
    if os.path.exists(plugin):
        os.remove(plugin)


def pyinstaller(py, version):
    drop_gtk_theme(py)
    icon = make_icon(py)
    cmd = [py, "-m", "PyInstaller", "--noconfirm", "--clean", "--onedir", "--windowed", "--name", NAME,
           "--icon", icon, "--workpath", WORK, "--specpath", WORK, "--distpath", DIST]
    for module in EXCLUDES:
        cmd += ["--exclude-module", module]
    if WINDOWS:
        cmd += ["--version-file", windows_version_file(version)]
    if MACOS:
        cmd += ["--osx-bundle-identifier", BUNDLE_ID]
        if universal2():
            cmd += ["--target-arch", "universal2"]
            print("Building for Apple Silicon and Intel Macs", flush=True)
        else:
            print(f"Building for {platform.machine()} Macs only (this Python isn't universal2)", flush=True)
    run(cmd + [os.path.join(ROOT, "taildrop_gui_sender.py")])
    return icon


def trim(top):
    """Delete the Qt files listed in UNUSED_FILES / UNUSED_DIRS from a PySide6 folder."""
    for dirpath, dirnames, filenames in os.walk(top):
        if "PySide6" not in dirpath:
            continue
        for d in list(dirnames):
            if d in UNUSED_DIRS:
                full = os.path.join(dirpath, d)
                if os.path.islink(full):
                    os.unlink(full)
                else:
                    shutil.rmtree(full)
                dirnames.remove(d)
        for name in filenames:
            if name in UNUSED_FILES:
                os.remove(os.path.join(dirpath, name))


def copy_licenses(py, folder):
    """License texts shipped with the app (Qt and PySide6 are used under the LGPL v3, which builds on the GPL v3)."""
    os.makedirs(folder, exist_ok=True)
    shutil.copy(os.path.join(ROOT, "LICENSE"), os.path.join(folder, f"{NAME} LICENSE.txt"))
    shutil.copy(os.path.join(ROOT, "licenses", "LGPL-3.0.txt"), os.path.join(folder, "Qt and PySide6 LGPL-3.0.txt"))
    shutil.copy(os.path.join(ROOT, "licenses", "GPL-3.0.txt"), os.path.join(folder, "GPL-3.0.txt"))
    found = subprocess.run([py, "-c", """
import glob, os, sys, sysconfig
import importlib.metadata as m
places = [os.path.join(sys.base_prefix, 'LICENSE.txt'), os.path.join(sysconfig.get_path('stdlib'), 'LICENSE.txt')]
places += glob.glob(os.path.join(sys.base_prefix, 'lib', 'python3*', 'LICENSE.txt'))
places += glob.glob('/usr/share/doc/python3*/copyright')
print(next((p for p in places if os.path.isfile(p)), ''))
print(next((str(f.locate()) for f in m.distribution('pyinstaller').files if f.name == 'COPYING.txt'), ''))
"""], capture_output=True, text=True, check=True).stdout.splitlines()
    for src, name in zip(found, ("Python LICENSE.txt", "PyInstaller COPYING.txt")):
        if src:
            shutil.copy(src, os.path.join(folder, name))
        else:
            print(f"warning: {name} not found", flush=True)


def folder_mb(path):
    total = sum(os.path.getsize(os.path.join(d, f)) for d, _, fs in os.walk(path) for f in fs
                if not os.path.islink(os.path.join(d, f)))
    return total / 1024 / 1024


# ----------------------------------------------------------------------------- packages

def package_windows(app_folder, icon, version):
    zip_base = os.path.join(DIST, f"{FILE_NAME}-Windows")
    # Python's zipfile, not Compress-Archive or .NET's ZipFile: under Windows PowerShell 5.1 both write "\" in
    # the paths inside the zip, which the zip format doesn't allow and some unzip tools get wrong.
    shutil.make_archive(zip_base, "zip", DIST, NAME)
    print(f"Zipped {zip_base}.zip ({os.path.getsize(zip_base + '.zip') / 1024 / 1024:.1f} MB)")

    iscc = os.environ.get("ISCC") or shutil.which("iscc") or next(
        (p for p in (os.path.join(os.environ.get(v, ""), "Inno Setup 6", "ISCC.exe")
                     for v in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA")) if os.path.isfile(p)), None)
    if not iscc:
        print("Inno Setup 6 not found: no Setup.exe (the zip is built)")
        return
    run([iscc, "/Q", f"/DAppVersion={version}", f"/DSourceDir={app_folder}", f"/DOutputDir={DIST}",
         f"/DOutputName={FILE_NAME}-Windows-Setup", f"/DIconFile={icon}",
         os.path.join(ROOT, "packaging", "windows-installer.iss")])
    print(f"Built {os.path.join(DIST, FILE_NAME + '-Windows-Setup.exe')}")


def macos_app_extras(py, app, version):
    """Info.plist additions, licenses inside the app, then sign it again (ad hoc: Apple Silicon needs a signature,
    and changing the app breaks the one PyInstaller made)."""
    import plistlib
    info_path = os.path.join(app, "Contents", "Info.plist")
    with open(info_path, "rb") as f:
        info = plistlib.load(f)
    info.update({
        "CFBundleShortVersionString": version,
        "CFBundleVersion": version,
        "NSHumanReadableCopyright": f"Copyright (c) 2026 {PUBLISHER}",
        "LSMinimumSystemVersion": "14.0",  # what PySide6's Qt needs
        "NSHighResolutionCapable": True,
        # Any file or folder: Finder's "Open With" and dropping onto the Dock icon.
        "CFBundleDocumentTypes": [{"CFBundleTypeName": "Item", "CFBundleTypeRole": "Viewer",
                                   "LSHandlerRank": "Alternate",
                                   "LSItemContentTypes": ["public.item", "public.folder"]}],
    })
    with open(info_path, "wb") as f:
        plistlib.dump(info, f)
    copy_licenses(py, os.path.join(app, "Contents", "Resources", "licenses"))
    run(["codesign", "--force", "--deep", "--sign", "-", app])


def package_macos(app):
    staging = os.path.join(WORK, "dmg")
    shutil.rmtree(staging, ignore_errors=True)
    os.makedirs(staging)
    run(["ditto", app, os.path.join(staging, os.path.basename(app))])  # ditto keeps the app's links and signature
    os.symlink("/Applications", os.path.join(staging, "Applications"))  # drag the app onto this to install
    dmg = os.path.join(DIST, f"{FILE_NAME}-macOS.dmg")
    if os.path.exists(dmg):
        os.remove(dmg)
    for attempt in range(3):  # hdiutil sometimes fails with "Resource busy" on build machines
        try:
            run(["hdiutil", "create", "-volname", NAME, "-srcfolder", staging, "-format", "UDZO", "-ov", dmg])
            break
        except subprocess.CalledProcessError:
            if attempt == 2:
                raise
    print(f"Built {dmg} ({os.path.getsize(dmg) / 1024 / 1024:.1f} MB)")


def package_linux(app_folder, icon):
    tool = os.environ.get("APPIMAGETOOL") or shutil.which("appimagetool")
    if not tool:
        print("appimagetool not found: no AppImage (the app folder is built)")
        return
    arch = {"x86_64": "x86_64", "amd64": "x86_64", "aarch64": "aarch64", "arm64": "aarch64"}[platform.machine().lower()]
    appdir = os.path.join(WORK, "AppDir")
    shutil.rmtree(appdir, ignore_errors=True)
    shutil.copytree(app_folder, os.path.join(appdir, "usr", "lib", "taildrop-gui-sender"), symlinks=True)
    with open(os.path.join(appdir, "AppRun"), "w", newline="\n") as f:
        f.write('#!/bin/sh\nHERE="$(dirname "$(readlink -f "$0")")"\n'
                f'exec "$HERE/usr/lib/taildrop-gui-sender/{NAME}" "$@"\n')
    os.chmod(os.path.join(appdir, "AppRun"), 0o755)
    with open(os.path.join(appdir, BUNDLE_ID + ".desktop"), "w", newline="\n") as f:
        f.write(f"[Desktop Entry]\nType=Application\nName={NAME}\nExec=AppRun %F\nIcon={BUNDLE_ID}\n"
                "Terminal=false\nCategories=Network;FileTransfer;\n")
    shutil.copy(icon, os.path.join(appdir, BUNDLE_ID + ".png"))
    shutil.copy(icon, os.path.join(appdir, ".DirIcon"))
    out = os.path.join(DIST, f"{FILE_NAME}-Linux-{'x64' if arch == 'x86_64' else 'arm64'}.AppImage")
    env = dict(os.environ, ARCH=arch, APPIMAGE_EXTRACT_AND_RUN="1")  # no FUSE needed to run the tool itself
    run([tool, appdir, out], env=env)
    print(f"Built {out} ({os.path.getsize(out) / 1024 / 1024:.1f} MB)")


# ----------------------------------------------------------------------------- main

def main():
    if "--render-icons" in sys.argv:
        render_icons(sys.argv[sys.argv.index("--render-icons") + 1])
        return
    app_only = "--app-only" in sys.argv
    version = app_version()
    py = venv_python()
    icon = pyinstaller(py, version)
    app_folder = os.path.join(DIST, NAME)
    if MACOS:
        app = os.path.join(DIST, NAME + ".app")
        trim(app)
        macos_app_extras(py, app, version)
        print(f"Built {app} ({folder_mb(app):.1f} MB)")
        if not app_only:
            package_macos(app)
        return
    trim(app_folder)
    copy_licenses(py, os.path.join(app_folder, "licenses"))
    print(f"Built {app_folder} ({folder_mb(app_folder):.1f} MB)")
    if app_only:
        return
    if WINDOWS:
        package_windows(app_folder, icon, version)
    else:
        package_linux(app_folder, icon)


if __name__ == "__main__":
    main()
