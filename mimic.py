# -*- coding: utf-8 -*-
"""
Mimic - голосовой помощник для Windows (v2).

* Слово «Мимик» вызывает помощника в любой момент («Мимик, открой Хром»).
* Кнопка «Обратиться к Мимику» и чёрный шар-виджет - то же самое мышкой.
* Естественный голос (нейроголос Microsoft, нужен интернет), запасной - голос Windows.
* Открытие программ, громкость, копировать/вставить, раскладка, скриншот,
  запись экрана, создание zip-проектов с папками и файлами - всё голосом.
"""
import ast
import datetime
import difflib
import urllib.parse
import urllib.request
import faulthandler
import gc
import glob
import hashlib
import html
import json
import math
import multiprocessing
import os
import queue
import random
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
import traceback
import zipfile
from array import array
from tkinter import scrolledtext

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
RATE = 16000                 # частота записи микрофона
END_SILENCE = 0.6            # столько секунд тишины - и фраза закончена (раньше 0,9: ответ приходил медленнее)
KEY = "#010101"              # цвет «прозрачности» для мини-виджета
BG = "#0a0a0e"               # фон главного окна
WAKE_RE = r"\bм[иеэ]м[иеэ]к\w*"
STOP_RE = re.compile(r"\b(стоп|стой|стойте|хватит|замолчи|замолчите|помолчи|тихо|прекрати|прекратите|"
                     r"достаточно|остановись|остановитесь|отмена|отставить)\b")



# ======================================================================
#  Вспомогательное
# ======================================================================
def enhance_audio(raw):
    """Убирает постоянное смещение и подтягивает тихую речь до нормальной громкости - Google понимает чётче."""
    try:
        import audioop
        raw = bytes(raw)
        if len(raw) < 4:
            return raw
        avg = audioop.avg(raw, 2)
        if abs(avg) > 30:
            raw = audioop.bias(raw, 2, -avg)
        peak = audioop.max(raw, 2)
        if 120 < peak < 17000:
            raw = audioop.mul(raw, 2, min(10.0, 21000.0 / peak))
        return raw
    except Exception:                                    # в новых Python модуля audioop нет
        try:
            a = array("h")
            a.frombytes(bytes(raw))
            peak = max(max(a), -min(a)) if a else 0
            if 120 < peak < 17000:
                g = min(10.0, 21000.0 / peak)
                a = array("h", [max(-32768, min(32767, int(x * g))) for x in a])
            return a.tobytes()
        except Exception:
            return raw


def mix(c1, c2, a):
    """Смешивает два цвета #rrggbb: a=0 -> c1, a=1 -> c2."""
    a = max(0.0, min(1.0, a))
    p1 = [int(c1[i:i + 2], 16) for i in (1, 3, 5)]
    p2 = [int(c2[i:i + 2], 16) for i in (1, 3, 5)]
    return "#%02x%02x%02x" % tuple(int(x * (1 - a) + y * a) for x, y in zip(p1, p2))


def resource_path(name):
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, name)


def norm(text):
    text = text.lower().replace("ё", "е")
    text = re.sub(r"[^\w\s]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _wake_key(word):
    return to_latin(re.sub(r"[^\w]", "", word.lower().replace("ё", "е")))


def _is_wake_key(key):
    if re.fullmatch(r"m[iey]m[iey][kgxc]\w{0,3}|m[iey]mm?[iey]?[kgc]\w{0,2}", key):
        return True
    if 3 <= len(key) <= 8 and key not in ("mimo", "mina", "mimy", "mama", "mila"):
        return difflib.SequenceMatcher(None, key, "mimik").ratio() >= 0.8
    return False


def find_wake(text):
    """Ищет слово «Мимик» (и его искажения: мими, мимика, мэмик, mimic, ми мик...).
    Возвращает (найдено, остаток фразы без него)."""
    low = text.lower().replace("ё", "е")
    words = low.split()
    for i, w in enumerate(words):
        key = _wake_key(w)
        if key and _is_wake_key(key):
            rest = words[:i] + words[i + 1:]
            break
        if i + 1 < len(words):                         # «ми мик» -> «мимик»
            pair = key + _wake_key(words[i + 1])
            if key and 4 <= len(pair) <= 7 and _is_wake_key(pair):
                rest = words[:i] + words[i + 2:]
                break
    else:
        return False, re.sub(r"\s+", " ", low).strip(" ,.!?-")
    return True, re.sub(r"\s+", " ", " ".join(rest)).strip(" ,.!?-")


def split_wake(text):
    """Возвращает (есть ли слово «Мимик», остаток фразы без него)."""
    return find_wake(text)


def settings_file():
    base = os.environ.get("APPDATA") or os.path.expanduser("~")
    folder = os.path.join(base, "Mimic")
    os.makedirs(folder, exist_ok=True)
    return os.path.join(folder, "settings.json")


def load_settings():
    data = {"always": True}
    try:
        with open(settings_file(), "r", encoding="utf-8") as f:
            data.update(json.load(f))
    except Exception:
        pass
    return data


def save_settings(data):
    try:
        with open(settings_file(), "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
    except Exception:
        pass


# ======================================================================
#  Журнал: %APPDATA%\Mimic\mimic.log (в exe без консоли иначе ошибок не видно)
# ======================================================================
LOG_FILE = None


def log(msg):
    try:
        if LOG_FILE:
            LOG_FILE.write("%s  %s\n" % (time.strftime("%H:%M:%S"), msg))
    except Exception:
        pass


def log_exc(kind, exc, tb):
    log("ОШИБКА: " + "".join(traceback.format_exception(kind, exc, tb)).rstrip())


def setup_logging():
    """Пишет в журнал ошибки, аварийные падения (faulthandler) и ход работы."""
    global LOG_FILE
    try:
        path = os.path.join(os.path.dirname(settings_file()), "mimic.log")
        if os.path.isfile(path) and os.path.getsize(path) > 500000:
            os.replace(path, path + ".old")
        LOG_FILE = open(path, "a", encoding="utf-8", buffering=1)
        LOG_FILE.write("\n===== %s  запуск =====\n" % time.strftime("%Y-%m-%d %H:%M:%S"))
        faulthandler.enable(file=LOG_FILE, all_threads=True)      # жёсткое падение -> трассировка в журнал
        sys.excepthook = log_exc
        threading.excepthook = lambda a: log_exc(a.exc_type, a.exc_value, a.exc_traceback)
    except Exception:
        LOG_FILE = None
    return LOG_FILE


KNOWN = {
    "desktop": ("B4BFCC3A-DB2C-424C-B029-7FE99A87C641", "Desktop"),
    "documents": ("FDD39AD0-238F-46AF-ADB4-6C85480369C7", "Documents"),
    "downloads": ("374DE290-123F-4565-9164-39C4925E467B", "Downloads"),
    "pictures": ("33E28130-4E1E-4676-835A-98395C3BC3BB", "Pictures"),
    "music": ("4BD8D571-6D19-48D3-BE97-422220080E43", "Music"),
    "video": ("18989B1D-99B5-455B-841C-AB7C74E4DDFC", "Videos"),
}
PLACE_NAME_GEN = {"desktop": "рабочем столе", "documents": "документах", "downloads": "загрузках",
                  "pictures": "картинках", "music": "музыке", "video": "видео"}
PLACE_NAME = {"desktop": "Рабочий стол", "documents": "Документы", "downloads": "Загрузки",
              "pictures": "Изображения", "music": "Музыку", "video": "Видео"}
PLACE_DESC = {"desktop": "на рабочем столе", "documents": "в Документах",
              "downloads": "в Загрузках", "pictures": "в Изображениях",
              "music": "в Музыке", "video": "в Видео"}


def known_folder(kind):
    """Настоящий путь к Рабочему столу, Документам и т.д. (учитывает OneDrive)."""
    guid_s, fallback = KNOWN[kind]
    try:
        import ctypes
        import uuid

        class GUID(ctypes.Structure):
            _fields_ = [("a", ctypes.c_uint32), ("b", ctypes.c_uint16),
                        ("c", ctypes.c_uint16), ("d", ctypes.c_ubyte * 8)]
        u = uuid.UUID(guid_s)
        g = GUID()
        g.a, g.b, g.c = u.time_low, u.time_mid, u.time_hi_version
        for i, b in enumerate(u.bytes[8:]):
            g.d[i] = b
        p = ctypes.c_wchar_p()
        if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(g), 0, None, ctypes.byref(p)) == 0:
            path = p.value
            ctypes.windll.ole32.CoTaskMemFree(p)
            if path and os.path.isdir(path):
                return path
    except Exception:
        pass
    return os.path.join(os.path.expanduser("~"), fallback)


# ======================================================================
#  Клавиши и системные действия (Windows)
# ======================================================================
VK = {"COMMA": 0xBC, "MEDIA_PLAY": 0xB3, "MEDIA_STOP": 0xB2, "MEDIA_NEXT": 0xB0, "MEDIA_PREV": 0xB1, "WIN": 0x5B, "BACK": 0x08, "DELETE": 0x2E, "PERIOD": 0xBE, "PLUS": 0xBB, "MINUS": 0xBD, "D": 0x44, "H": 0x48, "J": 0x4A, "P": 0x50, "R": 0x52, "L": 0x4C,
      "0": 0x30, "1": 0x31, "2": 0x32, "3": 0x33, "4": 0x34, "5": 0x35, "6": 0x36, "7": 0x37, "8": 0x38, "9": 0x39,
      "LEFT": 0x25, "UP": 0x26, "RIGHT": 0x27, "DOWN": 0x28, "PGUP": 0x21, "PGDN": 0x22, "END": 0x23,
      "HOME": 0x24, "TAB": 0x09, "F5": 0x74, "F11": 0x7A, "W": 0x57, "T": 0x54, "F": 0x46, "ENTER": 0x0D,
      "ESC": 0x1B, "CTRL": 0x11, "SHIFT": 0x10, "ALT": 0x12, "WIN": 0x5B, "SPACE": 0x20,
      "C": 0x43, "V": 0x56, "X": 0x58, "A": 0x41, "Z": 0x5A, "R": 0x52,
      "PRTSC": 0x2C, "F4": 0x73, "VOL_MUTE": 0xAD, "VOL_DOWN": 0xAE, "VOL_UP": 0xAF}


VK.update({chr(_c): _c for _c in range(0x41, 0x5B)})        # все буквы A-Z
VK.setdefault("SPACE", 0x20)
VK.setdefault("ENTER", 0x0D)


def key_combo(*names, hold=0.04):
    import ctypes
    u = ctypes.windll.user32
    codes = [VK[n] for n in names]
    ext = {0x25, 0x26, 0x27, 0x28, 0x21, 0x22, 0x23, 0x24}          # стрелки, Home/End, PgUp/PgDn - «расширенные» клавиши
    for c in codes:
        u.keybd_event(c, 0, 1 if c in ext else 0, 0)
        time.sleep(hold)
    for c in reversed(codes):
        u.keybd_event(c, 0, (1 if c in ext else 0) | 2, 0)
        time.sleep(hold)


def voice_flag():
    return os.path.join(os.path.dirname(settings_file()), "speaking.flag")


def _rm(path):
    try:
        os.remove(path)
    except OSError:
        pass


def check_voice_crash():
    """Если прошлый запуск умер прямо во время речи Александра - отключаем RHVoice, чтобы Mimic не падал."""
    flag = voice_flag()
    if os.path.exists(flag):
        _rm(flag)
        data = load_settings()
        data["no_rhvoice"] = True
        save_settings(data)
        log("ПРОШЛЫЙ ЗАПУСК УПАЛ ВО ВРЕМЯ РЕЧИ RHVoice - голос Александра отключён, говорю нейроголосом.")


_COM = threading.local()


def com_volume(action):
    """Точное управление громкостью через pycaw. Возвращает (True, результат) или None."""
    try:
        import comtypes
        from comtypes import CLSCTX_ALL
        from ctypes import POINTER, cast
        from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume
    except Exception:
        return None
    if not getattr(_COM, "ready", False):                 # COM включаем один раз на поток
        try:
            comtypes.CoInitialize()
        except Exception:
            pass
        _COM.ready = True
    dev = ev = iface = None
    try:
        dev = AudioUtilities.GetSpeakers()
        ev = getattr(dev, "EndpointVolume", None)
        if ev is None:
            iface = dev.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
            ev = cast(iface, POINTER(IAudioEndpointVolume))
        return True, action(ev)
    except Exception as e:
        log("громкость: %s" % e)
        return None
    finally:
        # CoUninitialize больше НЕ вызываем: освобождение COM-объектов после него
        # роняло весь процесс без единого сообщения (Mimic «просто закрывался»).
        ev = dev = iface = None
        gc.collect()


# ======================================================================
#  Запуск программ
# ======================================================================
def app_path(exe):
    """Ищет exe в реестре «App Paths» и в PATH."""
    try:
        import winreg
    except ImportError:
        return shutil.which(exe)
    key = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths" + "\\" + exe
    for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            try:
                with winreg.OpenKey(root, key, 0, winreg.KEY_READ | view) as k:
                    p = winreg.QueryValueEx(k, None)[0]
                p = os.path.expandvars(str(p).strip('"'))
                if os.path.isfile(p):
                    return p
            except OSError:
                continue
    return shutil.which(exe)


def first_file(paths):
    for p in paths:
        p = os.path.expandvars(p)
        if os.path.isfile(p):
            return p
    return None


def first_glob(patterns):
    for pat in patterns:
        for f in glob.glob(os.path.expandvars(pat), recursive=True):
            if os.path.isfile(f):
                return f
    return None


def open_exe(exe, extra=()):
    p = app_path(exe) or first_file(extra)
    if not p:
        return False
    os.startfile(p)
    return True


def find_shortcut(*names):
    """Ищет ярлык (.lnk) в меню «Пуск» и на рабочем столе."""
    roots = [os.path.expandvars(r"%APPDATA%\Microsoft\Windows\Start Menu\Programs"),
             os.path.expandvars(r"%ProgramData%\Microsoft\Windows\Start Menu\Programs"),
             known_folder("desktop"), os.path.expandvars(r"%PUBLIC%\Desktop")]
    for name in names:
        for root in roots:
            for f in glob.glob(os.path.join(root, "**", name + "*.lnk"), recursive=True):
                return f
    return None


def open_chrome(_):
    return open_exe("chrome.exe", [
        r"%ProgramFiles%\Google\Chrome\Application\chrome.exe",
        r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe",
        r"%LocalAppData%\Google\Chrome\Application\chrome.exe"])


def open_firefox(_):
    return open_exe("firefox.exe", [
        r"%ProgramFiles%\Mozilla Firefox\firefox.exe",
        r"%ProgramFiles(x86)%\Mozilla Firefox\firefox.exe"])


def open_edge(_):
    if open_exe("msedge.exe", [
            r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe",
            r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"]):
        return True
    try:
        os.startfile("microsoft-edge:")
        return True
    except OSError:
        return False


def open_explorer(_):
    subprocess.Popen(["explorer.exe"])
    return True


def open_notepad(_):
    subprocess.Popen(["notepad.exe"])
    return True


def open_steam(_):
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as k:
            p = winreg.QueryValueEx(k, "SteamExe")[0]
        if os.path.isfile(p):
            os.startfile(p)
            return True
    except Exception:
        pass
    return open_exe("steam.exe", [
        r"%ProgramFiles(x86)%\Steam\steam.exe", r"%ProgramFiles%\Steam\steam.exe"])


def open_vs(_):
    vswhere = first_file([
        r"%ProgramFiles(x86)%\Microsoft Visual Studio\Installer\vswhere.exe",
        r"%ProgramFiles%\Microsoft Visual Studio\Installer\vswhere.exe"])
    if vswhere:
        try:
            out = subprocess.check_output(
                [vswhere, "-latest", "-prerelease", "-property", "productPath"],
                creationflags=NO_WINDOW, timeout=15)
            lines = out.decode("utf-8", "ignore").strip().splitlines()
            if lines and os.path.isfile(lines[0].strip()):
                os.startfile(lines[0].strip())
                return True
        except Exception:
            pass
    return open_exe("devenv.exe")


def open_roblox(text):
    studio = "студ" in text
    names = ["Roblox Studio"] if studio else ["Roblox Player", "Roblox Studio"]
    f = find_shortcut(*names)
    if f:
        os.startfile(f)
        return True
    exe = "RobloxStudioBeta.exe" if studio else "RobloxPlayerBeta.exe"
    f = first_glob([os.path.join(r"%LocalAppData%\Roblox\Versions", "*", exe),
                    os.path.join(r"%ProgramFiles(x86)%\Roblox\Versions", "*", exe)])
    if f:
        os.startfile(f)
        return True
    if studio:
        return False
    import webbrowser
    webbrowser.open("https://www.roblox.com/home")
    return True


def open_epic(_):
    f = first_file([
        r"%ProgramFiles(x86)%\Epic Games\Launcher\Portal\Binaries\Win64\EpicGamesLauncher.exe",
        r"%ProgramFiles(x86)%\Epic Games\Launcher\Portal\Binaries\Win32\EpicGamesLauncher.exe",
        r"%ProgramFiles%\Epic Games\Launcher\Portal\Binaries\Win64\EpicGamesLauncher.exe"])
    f = f or find_shortcut("Epic Games Launcher")
    if not f:
        return False
    os.startfile(f)
    return True


def open_tlauncher(_):
    f = find_shortcut("TLauncher")
    f = f or first_glob([
        r"%APPDATA%\.minecraft\TLauncher*.exe", r"%APPDATA%\.tlauncher\TLauncher*.exe",
        r"%USERPROFILE%\Desktop\TLauncher*.exe", r"%USERPROFILE%\Downloads\TLauncher*.exe",
        r"%USERPROFILE%\Downloads\TLauncher*.jar", r"%ProgramFiles%\TLauncher\*.exe",
        r"%LocalAppData%\Programs\TLauncher\*.exe"])
    if not f:
        return False
    os.startfile(f)
    return True


def open_recycle(_):
    subprocess.Popen(["explorer.exe", "shell:RecycleBinFolder"])
    return True


def open_taskmgr(_):
    try:
        os.startfile("taskmgr.exe")
    except OSError:
        key_combo("CTRL", "SHIFT", "ESC")
    return True


def open_obs(_):
    f = find_shortcut("OBS Studio")
    if f:
        os.startfile(f)
        return True
    exe = first_file([r"%ProgramFiles%\obs-studio\bin\64bit\obs64.exe",
                      r"%ProgramFiles(x86)%\obs-studio\bin\64bit\obs64.exe",
                      r"%ProgramFiles(x86)%\obs-studio\bin\32bit\obs32.exe"])
    exe = exe or first_glob([r"%ProgramFiles%\obs-studio\bin\*\obs64.exe",
                             r"%LocalAppData%\Programs\obs-studio\bin\*\obs64.exe"])
    if not exe:
        return False
    subprocess.Popen([exe], cwd=os.path.dirname(exe))      # OBS должен стартовать из своей папки
    return True


OPEN_VERB = (r"\b(открой|открыть|запусти|запустить|включи|включить|покажи|показать|вызови|открывай|стартани|стартуй|загрузи|запускай|"
             r"зайди\s+(?:в|на)|перейди\s+(?:в|на)|мне\s+нужен|мне\s+нужна|мне\s+нужно|мне\s+надо|хочу\s+(?:открыть|запустить|зайти\s+в)|"
             r"вруби|врубай|подними|высвети|выведи|нужен|нужна)\b")

def launch_start_app(rx):
    """Ищет программу в списке установленных (меню «Пуск», в том числе из Microsoft Store) и запускает."""
    try:
        appid = run_ps("$ErrorActionPreference='SilentlyContinue'; Get-StartApps | "
                       "Where-Object { $_.Name -match $env:MIMIC_RX } | Select-Object -First 1 -ExpandProperty AppID",
                       {"MIMIC_RX": rx}, timeout=25)
    except Exception as e:
        log("поиск программы %s: %s" % (rx, e))
        return False
    if appid:
        subprocess.Popen(["explorer.exe", "shell:AppsFolder\\" + appid])
        return True
    return False


def make_launcher(spec):
    """Сначала ищем программу на компьютере (ярлык, exe, список установленных), иначе открываем сайт."""
    def fn(text):
        f = find_shortcut(*spec["lnk"]) if spec.get("lnk") else None
        if f:
            os.startfile(f)
            return True
        exe = first_file(spec.get("exe", [])) or (app_path(spec["appexe"]) if spec.get("appexe") else None)
        if exe:
            subprocess.Popen([exe] + spec.get("args", []), cwd=os.path.dirname(exe))
            return True
        if spec.get("rx") and launch_start_app(spec["rx"]):
            return True
        if spec.get("url"):
            import webbrowser
            webbrowser.open(spec["url"])
            return True if spec.get("site") else "%s: на компьютере не нашёл, открываю в браузере" % spec["title"]
        return False
    return fn


def open_cmd(text):
    admin = re.search(r"администратор|админ|admin", text) is not None
    if admin:
        subprocess.Popen(["powershell.exe", "-NoProfile", "-Command", "Start-Process cmd.exe -Verb RunAs"],
                         creationflags=NO_WINDOW)
    else:
        subprocess.Popen(["cmd.exe"], creationflags=0x10)           # CREATE_NEW_CONSOLE
    return True


def open_powershell(text):
    admin = re.search(r"администратор|админ|admin", text) is not None
    if admin:
        subprocess.Popen(["powershell.exe", "-NoProfile", "-Command", "Start-Process powershell.exe -Verb RunAs"],
                         creationflags=NO_WINDOW)
    else:
        subprocess.Popen(["powershell.exe"], creationflags=0x10)
    return True


def open_terminal(text):
    p = shutil.which("wt.exe")
    if not p:
        return False
    subprocess.Popen([p])
    return True


APP_SPECS = [
    # программы: ярлык / exe / поиск среди установленных / запасной сайт
    {"title": "Яндекс Игры", "pat": r"яндекс\w*\s*игр\w*|yandex\s*games", "url": "https://yandex.ru/games/", "site": True},
    {"title": "Яндекс Браузер", "pat": r"яндекс\w*\s*браузер\w*|yandex\s*browser", "lnk": ["Yandex", "Яндекс"],
     "exe": [r"%LOCALAPPDATA%\Yandex\YandexBrowser\Application\browser.exe", r"%ProgramFiles%\Yandex\YandexBrowser\Application\browser.exe"],
     "rx": "Яндекс\\s*Браузер|Yandex\\s*Browser", "url": "https://browser.yandex.ru", "close": "browser"},
    {"title": "Яндекс Карты", "pat": r"яндекс\w*\s*карт\w*", "url": "https://yandex.ru/maps", "site": True},
    {"title": "Яндекс Почту", "pat": r"яндекс\w*\s*почт\w*", "url": "https://mail.yandex.ru", "site": True},
    {"title": "Яндекс Диск", "pat": r"яндекс\w*\s*диск\w*", "url": "https://disk.yandex.ru", "site": True},
    {"title": "Яндекс Маркет", "pat": r"яндекс\w*\s*маркет\w*", "url": "https://market.yandex.ru", "site": True},
    {"title": "Яндекс Такси", "pat": r"яндекс\w*\s*такси", "url": "https://taxi.yandex.ru", "site": True},
    {"title": "Алису", "pat": r"\bалис\w+|яндекс\w*\s*алис\w*", "url": "https://alice.yandex.ru", "site": True},
    {"title": "Яндекс", "pat": r"\bяндекс\w*\b(?!\s+(?:игр|браузер|музык|мьюзик|карт|почт|диск|маркет|такси|алис))", "url": "https://yandex.ru",
     "site": True},
    {"title": "ВК Видео", "pat": r"\b(?:вк|вконтакте|контакте)\w*\s*видео|\bvk\s*video|вк\s*клипы", "url": "https://vkvideo.ru", "site": True},
    {"title": "ВК", "pat": r"\b(?:вк|вконтакте|контакте|vk)\b(?!\s*(?:видео|video|клипы))", "url": "https://vk.com", "site": True},
    {"title": "Рутуб", "pat": r"\bрутуб\w*|\brutube\b|\bрутьюб\w*", "url": "https://rutube.ru", "site": True},
    {"title": "Спотифай", "pat": r"спотифа\w*|спотик|spotify", "lnk": ["Spotify"],
     "exe": [r"%APPDATA%\Spotify\Spotify.exe"], "rx": "Spotify", "url": "https://open.spotify.com",
     "close": "Spotify"},
    {"title": "Яндекс Музыка", "pat": r"яндекс\w*\s*(музык\w*|мьюзик)|yandex\s*music",
     "lnk": ["Яндекс Музыка", "Yandex Music"], "rx": "Яндекс.?Музыка|Yandex.?Music",
     "url": "https://music.yandex.ru", "close": "YandexMusic"},
    {"title": "Телеграм", "pat": r"телеграм\w*|telegram|\bтг\b", "lnk": ["Telegram"],
     "exe": [r"%APPDATA%\Telegram Desktop\Telegram.exe", r"%ProgramFiles%\Telegram Desktop\Telegram.exe"],
     "rx": "Telegram", "url": "https://web.telegram.org", "close": "Telegram", "force": True},
    {"title": "Ватсап", "pat": r"ват\s*[цс]ап\w*|вотс\w*ап|whats\s*app|вацап", "lnk": ["WhatsApp"],
     "rx": "WhatsApp", "url": "https://web.whatsapp.com", "close": "WhatsApp,WhatsApp.Root", "force": True},
    {"title": "Дискорд", "pat": r"дискорд\w*|дискорт|discord", "lnk": ["Discord"],
     "exe": [r"%LOCALAPPDATA%\Discord\Update.exe"], "args": ["--processStart", "Discord.exe"],
     "rx": "Discord", "url": "https://discord.com/app", "close": "Discord", "force": True},
    {"title": "Хапп", "pat": r"\bх[аэе]пп?\b|\bhapp\b", "lnk": ["Happ"],
     "exe": [r"%ProgramFiles%\Happ\Happ.exe", r"%LOCALAPPDATA%\Programs\Happ\Happ.exe", r"%LOCALAPPDATA%\Happ\Happ.exe",
             r"%APPDATA%\Happ\Happ.exe"], "rx": "^Happ", "url": "https://www.happ.su/main/ru"},
    {"title": "Тор браузер", "pat": r"\bтор\b|\bтора\b|тор\s*браузер|tor\s*browser",
     "lnk": ["Start Tor Browser", "Tor Browser"],
     "exe": [r"%USERPROFILE%\Desktop\Tor Browser\Browser\firefox.exe", r"%LOCALAPPDATA%\Tor Browser\Browser\firefox.exe",
             r"%ProgramFiles%\Tor Browser\Browser\firefox.exe"], "rx": "Tor Browser",
     "url": "https://www.torproject.org/download/"},
    {"title": "Ворд", "pat": r"\bворд\b|\bворлд\b|\bword\b|\bмс\s*ворд", "appexe": "winword.exe", "rx": "^Word$|Microsoft Word",
     "url": "https://www.microsoft365.com/launch/word", "close": "WINWORD"},
    {"title": "Эксель", "pat": r"\bэксель\b|\bексель\b|\bэксел\b|\bexcel\b|\bэкселя\b", "appexe": "excel.exe",
     "rx": "^Excel$|Microsoft Excel", "url": "https://www.microsoft365.com/launch/excel", "close": "EXCEL"},
    {"title": "Клауд", "pat": r"\bклауд\b|\bклод\b|\bclaude\b", "lnk": ["Claude"],
     "exe": [r"%LOCALAPPDATA%\AnthropicClaude\claude.exe"], "rx": "^Claude$", "url": "https://claude.ai"},
    {"title": "Чат ДжиПиТи", "pat": r"чат\s*(джи\s*пи\s*ти|джипити|гпт|gpt)|chat\s*gpt|chatgpt|чатжпт", "lnk": ["ChatGPT"],
     "rx": "^ChatGPT$", "url": "https://chatgpt.com"},
    # сайты: открываются в браузере
    {"title": "Ютуб Музыку", "pat": r"\b(?:ютуб|ютьюб|ютюб|youtube)\w*\s+(?:мьюзик|музык\w*|music)|youtube\s*music",
     "url": "https://music.youtube.com", "site": True},
    {"title": "Ютуб Шортс", "pat": r"\b(?:ютуб|ютьюб|ютюб|youtube)\w*\s+(?:шорт\w*|shorts)|\bшортс\b",
     "url": "https://www.youtube.com/shorts", "site": True},
    {"title": "Ютуб Студию", "pat": r"\b(?:ютуб|ютьюб|ютюб|youtube)\w*\s+(?:студи\w*|studio)",
     "url": "https://studio.youtube.com", "site": True},
    {"title": "Ютуб", "pat": r"\b(?:ютуб|ютьюб|ютюб|youtube)\w*\b(?!\s+(?:мьюзик|музык|music|шорт|shorts|студи|studio))",
     "url": "https://www.youtube.com", "site": True},
    {"title": "Твич Трекер", "pat": r"твич\w*\s*трекер\w*|твитч\w*\s*трекер\w*|twitch\s*tracker|твич\s*трек\b",
     "url": "https://twitchtracker.com", "site": True},
    {"title": "Твич", "pat": r"\b(?:твич|твитч|twitch)\b(?!\s*(?:трек|tracker|чат))", "url": "https://www.twitch.tv", "site": True},
    {"title": "Суно", "pat": r"\bсуно\b|\bsuno\b|\bсуна\b", "url": "https://suno.com", "site": True},
    {"title": "Курсфордж", "pat": r"(?:курс|кёрс|керс|курз)\s*форд?ж\w*|curse\s*forge",
     "lnk": ["CurseForge"], "exe": [r"%LOCALAPPDATA%\Programs\CurseForge Windows\CurseForge.exe"], "rx": "CurseForge",
     "url": "https://www.curseforge.com", "close": "CurseForge"},
    {"title": "Итч ио", "pat": r"\bитч\s*ио\b|\bитч\b|itch\.?io|\bич\s*ио\b", "url": "https://itch.io", "site": True},
    {"title": "Гугл Таблицы", "pat": r"гугл\s*таблиц\w*|google\s*sheets|гугл\s*шитс", "url": "https://docs.google.com/spreadsheets",
     "site": True},
    {"title": "Гугл Документы", "pat": r"гугл\s*(?:документ\w*|докс|доки)|google\s*docs", "url": "https://docs.google.com/document",
     "site": True},
    {"title": "Гугл Заметки", "pat": r"гугл\s*(?:заметк\w*|кип)|google\s*keep", "url": "https://keep.google.com", "site": True},
    {"title": "Гугл Видс", "pat": r"гугл\s*(?:видс|вид\s*с|vids)|google\s*vids|\bвидс\b", "url": "https://vids.google.com", "site": True},
    {"title": "Гугл Новости", "pat": r"гугл\s*новост\w*|google\s*news", "url": "https://news.google.com", "site": True},
    {"title": "Саундклауд", "pat": r"саунд\s*клауд|soundcloud|саунд\s*клод", "url": "https://soundcloud.com", "site": True},
    {"title": "Гитхаб", "pat": r"гит\s*хаб|гид\s*хаб|гид\s*хап|github", "url": "https://github.com", "site": True},
    {"title": "Джемини", "pat": r"джемини|гемини|gemini|джеминай|джемени", "url": "https://gemini.google.com", "site": True},
    {"title": "Грок", "pat": r"\bгрок\b|\bgrok\b|\bгрог\b", "url": "https://grok.com", "site": True},
    {"title": "Квен", "pat": r"\bквен\b|\bqwen\b|\bкуэн\b|\bквэн\b", "url": "https://chat.qwen.ai", "site": True},
    {"title": "ДипСик", "pat": r"дип\s*сик|дипсик|deep\s*seek|дипсек", "url": "https://chat.deepseek.com", "site": True},
    {"title": "Гугл Эй Ай Студио", "pat": r"(?:гугл\s*)?(?:эй\s*ай|аи|ai)\s*(?:студ\w*|studio)|ai\s*studio",
     "url": "https://aistudio.google.com", "site": True},
    {"title": "Гугл Переводчик", "pat": r"(?:гугл\s*)?переводчик|google\s*translate", "url": "https://translate.google.com", "site": True},
    {"title": "Гугл Карты", "pat": r"гугл\s*(?:мапс|мэпс|карт\w*)|google\s*maps|\bмапс\b|карты\s*гугл",
     "url": "https://www.google.com/maps", "site": True},
    {"title": "Почту Гугл", "pat": r"\bg?mail\b|джимейл|джимэйл|джи\s*мейл|гмейл|гугл\s*почт\w*|почт\w*\s*(?:гугл|google)",
     "url": "https://mail.google.com", "site": True},
    {"title": "Озон", "pat": r"\bозон\w*|\bozon\b", "url": "https://www.ozon.ru", "site": True},
    {"title": "Вайлдберриз", "pat": r"валдберис\w*|вайлдберр\w*|вайлдбер\w*|вилдберис\w*|валберис\w*|wildberries",
     "url": "https://www.wildberries.ru", "site": True},
    {"title": "Авито", "pat": r"\bавито\b|\bavito\b", "url": "https://www.avito.ru", "site": True},
    {"title": "Спидтест", "pat": r"спид\s*тест|speed\s*test|скорост\w*\s+интернет\w*", "url": "https://www.speedtest.net",
     "site": True},
]
NEW_APPS = [
    ("Командную строку", r"командн\w*\s+строк\w*|\bcmd\b|\bсмд\b|\bкмд\b", open_cmd),
    ("PowerShell", r"пау?э?р\s*шелл|повер\s*шелл|павер\s*шелл|powershell|поуэр\s*шелл", open_powershell),
    ("Терминал", r"\bтерминал\b|windows\s*terminal", open_terminal),
] + [(sp["title"], sp["pat"], make_launcher(sp)) for sp in APP_SPECS]
SITE_PATTERNS = [(sp["title"], sp["pat"], sp["url"]) for sp in APP_SPECS if sp.get("site")]


def default_browser():
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\https\UserChoice") as k:
            prog = winreg.QueryValueEx(k, "ProgId")[0].lower()
        for key, word in (("chrome", "chrome"), ("edge", "msedge"), ("firefox", "firefox")):
            if word in prog:
                return key
    except Exception:
        pass
    return None


def browser_exe(kind):
    if kind == "chrome":
        return app_path("chrome.exe") or first_file([
            r"%ProgramFiles%\Google\Chrome\Application\chrome.exe",
            r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe",
            r"%LocalAppData%\Google\Chrome\Application\chrome.exe"])
    if kind == "edge":
        return app_path("msedge.exe") or first_file([
            r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe",
            r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"])
    return app_path("firefox.exe") or first_file([
        r"%ProgramFiles%\Mozilla Firefox\firefox.exe", r"%ProgramFiles(x86)%\Mozilla Firefox\firefox.exe"])


BROWSER_NAME = {"chrome": "Хроме", "edge": "Эдже", "firefox": "Фаерфоксе"}


PLACES = [  # (шаблон, ключ места, shell-путь)
    (r"загрузк", "downloads", "shell:Downloads"),
    (r"документ", "documents", "shell:Personal"),
    (r"рабоч\w*\s+стол", "desktop", "shell:Desktop"),
    (r"музык", "music", "shell:My Music"),
    (r"видео", "video", "shell:My Video"),
    (r"изображен|картинк|фотографи", "pictures", "shell:My Pictures"),
]

# (название для ответа, регулярное выражение, обработчик)
APPS = NEW_APPS + [
    ("Диспетчер задач", r"диспе?т?чер\w*(?!\s+устройств)(\s+задач\w*)?|таск\s*менед|taskmgr|task\s*manager", open_taskmgr),
    ("ОБС", r"\bобс\b|\bобэс\b|\bобес\b|\bobs\b|о\s*би\s*эс", open_obs),
    ("Визуал Студио", r"(визуал|вижуал|вижал|visual)\w*\s*(студ|studio)(?!\w*\s*(?:код|code))", open_vs),
    ("Роблокс", r"робл|рабл|roblox", open_roblox),
    ("Эпик Геймс", r"\bэпик|\bepic|\bэпак", open_epic),
    ("Ти Лаунчер", r"\bт[иэе]?\s*лаунч|\bt\s*launcher|\btlauncher|\bтл[ао]унч", open_tlauncher),
    ("Фаерфокс", r"фаер|файер|файр|фаир|firefox", open_firefox),
    ("Хром", r"\bхром|chrome", open_chrome),
    ("Эдж", r"\bэ[йи]?дж|\bedge", open_edge),
    ("Стим", r"\bстим|\bsteam", open_steam),
    ("Блокнот", r"блокнот|notepad", open_notepad),
    ("Проводник", r"проводник|explorer", open_explorer),
    ("Корзину", r"корзин|recycle", open_recycle),
]

GREET = ["Привет, {name}! Я Мимик. Скажи, что сделать.", "Привет-привет, {name}! Чем помочь?",
         "Здравствуй, {name}! Я на связи.", "Приветствую, {name}! Слушаю тебя."]
WHO = ["Меня зовут Мимик. Я твой голосовой помощник: открываю программы, завожу таймеры, "
       "включаю музыку и отвечаю на вопросы.",
       "Я Мимик, голосовой помощник. Живу на твоём компьютере и выполняю команды голосом."]
HOWARE = ["Отлично! Процессор не греется, память свободна. А у тебя как, {name}?",
          "Всё хорошо, я же программа: багов нет, только фичи. Как у тебя дела?",
          "Прекрасно, {name}! Готов к работе. Что делаем?",
          "Лучше всех! Жду твоих команд."]
THANKS = ["Всегда пожалуйста, {name}!", "Обращайся!", "Рад помочь, {name}!"]
JOKES = [
    "Жена программисту: сходи в магазин, купи батон хлеба, и если будут яйца, возьми десяток. "
    "Он вернулся с десятью батонами. Потому что яйца были.",
    "Сколько программистов нужно, чтобы поменять лампочку? Ни одного. Это аппаратная проблема.",
    "Что сказал ноль восьмёрке? Классный ремень!",
    "Программист ложится спать и ставит рядом два стакана. Один с водой, если захочет пить. "
    "Другой пустой, если не захочет.",
    "Чтобы понять рекурсию, нужно сначала понять рекурсию.",
    "Я хотел рассказать шутку про UDP, но боюсь, что вы её не получите.",
    "Почему компьютер замёрз? Потому что оставил открытыми окна.",
    "Почему искусственный интеллект не ходит на вечеринки? Он всё время в облаке.",
    "Заходит байт в бар и говорит: налейте мне один бит. Бармен отвечает: тебе хватит.",
]
HELP = ("Я открываю программы и папки, меняю громкость и яркость, делаю скриншоты, записываю экран, "
        "завожу таймер, секундомер и будильник, считаю примеры, веду заметки, "
        "включаю музыку из твоей библиотеки, говорю дату и день недели, включаю блютуз, открываю сайты и программы, "
        "командную строку и повершелл, выключаю и перезагружаю компьютер, и собираю и распаковываю зипы.")
SMALLTALK = [   # (шаблон, ответ или список ответов - выбирается случайный)
    (r"расскажи.{0,15}(шутк|анекдот)|пошути|рассмеши|\bшутк|\bанекдот", JOKES),
    (r"как тебя зовут|кто ты\b|ты кто|что ты такое|как твое имя|представься|расскажи\s+(?:мне\s+)?(?:про|о)\s+(?:себя|себе|тебе|тебя)", WHO),
    (r"как дела|как ты|как жизнь|как поживаешь|как настроение|что нового|как сам", HOWARE),
    (r"привет|здравств|добрый|здорово|\bхай\b|доброе утро", GREET),
    (r"что ты умеешь|помощь|команды|что умеешь", HELP),
    (r"спасибо|благодар", THANKS),
]


# ======================================================================
#  Создание зип-проектов, папок и файлов
# ======================================================================
EXT_MAP = {
    "html": "html", "хтмл": "html", "htm": "html", "эйчтиэмэл": "html",
    "css": "css", "цсс": "css", "ксс": "css",
    "js": "js", "джс": "js", "джиэс": "js", "джиес": "js", "джейэс": "js",
    "джиси": "js", "джаваскрипт": "js",
    "py": "py", "питон": "py", "пайтон": "py",
    "json": "json", "джейсон": "json",
    "txt": "txt", "текстовый": "txt",
    "md": "md", "маркдаун": "md",
    "lua": "lua", "луа": "lua",
    "cs": "cs", "csharp": "cs",
    "xml": "xml", "bat": "bat", "бат": "bat", "cpp": "cpp",
}
PHRASES = [("аш ти эм эл", "html"), ("эйч ти эм эл", "html"), ("джава скрипт", "js"),
           ("джей эс", "js"), ("джи эс", "js"), ("джи си", "js"), ("си эс эс", "css"),
           ("цэ эс эс", "css"), ("си шарп", "csharp"), ("джей сон", "json")]
DEFAULT_NAMES = {"html": "index", "css": "style", "js": "script", "py": "main",
                 "json": "data", "txt": "note", "md": "README", "lua": "script",
                 "cs": "Program", "xml": "data", "bat": "run", "cpp": "main"}
LATIN_EXTS = {"html", "css", "js", "py", "json", "lua", "cs", "xml", "bat", "cpp"}
WORD_MAP = {"индекс": "index", "мейн": "main", "майн": "main", "стайл": "style",
            "стиль": "style", "стили": "style", "скрипт": "script", "тест": "test",
            "приложение": "app", "данные": "data", "игра": "game", "гейм": "game"}
TRANSLIT = dict(zip(
    "абвгдеёжзийклмнопрстуфхцчшщъыьэюя",
    ["a", "b", "v", "g", "d", "e", "e", "zh", "z", "i", "y", "k", "l", "m", "n", "o", "p",
     "r", "s", "t", "u", "f", "h", "c", "ch", "sh", "sch", "", "y", "", "e", "yu", "ya"]))
ZIP_NOUNS = {"зип", "зипку", "зипа", "зипник", "zip", "архив", "зипфайл"}
FOLDER_NOUNS = {"папку", "папка", "папки", "директорию", "каталог"}
FILE_NOUNS = {"файл", "файлы", "файлик"}
VERB_RE = re.compile(r"^(созда\w*|сдела\w*|добав\w*|завед\w*|сгенерир\w*)$")
STOP = {"в", "во", "на", "и", "с", "со", "там", "туда", "внутри", "потом", "затем", "для",
        "новый", "новую", "новое", "еще", "ещё", "мне", "пожалуйста", "называется",
        "названием", "именем", "назови", "имя", "название", "под", "а", "также", "тоже"}
STOP |= ZIP_NOUNS | FOLDER_NOUNS | FILE_NOUNS | set(EXT_MAP)

LOC_PATTERNS = [
    ("place", r"\b(?:на|в)\s+рабоч\w*\s+стол\w*", "desktop"),
    ("place", r"\bв\s+документ\w*", "documents"),
    ("place", r"\bв\s+загрузк\w*", "downloads"),
    ("place", r"\bв\s+(?:изображени\w*|картинк\w*)", "pictures"),
    ("place", r"\bв\s+музык\w*", "music"),
    ("place", r"\bв\s+видео\b", "video"),
    ("root", r"\b(?:в|во)\s+корн\w*(?:\s+(?:архива|зипа|проекта))?", True),
    ("project", r"\b(?:в|во|внутри)\s+(?:зип\w*|архив\w*|проект\w*)", True),
    ("there", r"\b(?:в|во)\s+(?:ней|нее|неё|нем|нём|этой\s+папке|эту\s+папку)\b", True),
    ("there", r"\b(?:там|туда|внутри|внутрь)\b", True),
]


def strip_location(t):
    """Вырезает из фразы указание места, возвращает (фраза, словарь места)."""
    loc = {"place": None, "root": False, "project": False, "there": False, "folder": None}
    m = re.search(r"\b(?:в|во)\s+папке\s+(\w+)", t)
    if m:
        loc["folder"] = m.group(1)
        t = t[:m.start()] + " " + t[m.end():]
    for kind, pattern, value in LOC_PATTERNS:
        m = re.search(pattern, t)
        if m:
            loc[kind] = value
            t = t[:m.start()] + " " + t[m.end():]
    return re.sub(r"\s+", " ", t).strip(), loc


def sanitize(name, default="Без названия"):
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", name).strip(" .")
    name = re.sub(r"\s+", " ", name)[:60]
    return name or default


def to_latin(word):
    return "".join(TRANSLIT.get(ch, ch) for ch in word)


def file_base(words, ext):
    parts = []
    for w in words:
        w = WORD_MAP.get(w, w)
        if ext in LATIN_EXTS:
            w = to_latin(w)
        parts.append(w)
    base = re.sub(r"[^\w\-]", "", "_".join(parts))
    return base or DEFAULT_NAMES.get(ext, "file")


def unique_path(path):
    if not os.path.exists(path):
        return path
    base, ext = os.path.splitext(path)
    i = 2
    while os.path.exists("%s_%d%s" % (base, i, ext)):
        i += 1
    return "%s_%d%s" % (base, i, ext)


def html_template(title):
    return ('<!DOCTYPE html>\n<html lang="ru">\n<head>\n  <meta charset="UTF-8">\n'
            '  <meta name="viewport" content="width=device-width, initial-scale=1.0">\n'
            '  <title>%s</title>\n</head>\n<body>\n\n</body>\n</html>\n' % title)


def file_template(ext, base):
    if ext == "html":
        return html_template(base)
    if ext == "json":
        return "{}\n"
    if ext == "md":
        return "# %s\n" % base
    if ext == "bat":
        return "@echo off\r\n"
    return ""


CLOSE_VERB = r"\b(закрой|закрыть|закрывай|выруби|выключи|заверши|завершить|убей|убить)\b"
FORCE_WORDS = r"принудительн|насильно|жестко|убей|убить"

PS_CLOSE = (
    "$ErrorActionPreference = 'SilentlyContinue'\n"
    "$names = $env:MIMIC_NAMES -split ','\n"
    "$title = $env:MIMIC_TITLE\n"
    "function Get-Targets { if ($title) { Get-Process | Where-Object "
    "{ $_.MainWindowTitle -like ('*' + $title + '*') } } else { Get-Process -Name $names } }\n"
    "$p = @(Get-Targets)\n"
    "if ($p.Count -eq 0) { 'none'; exit }\n"
    "foreach ($x in $p) { if ($env:MIMIC_FORCE -eq '1') { $x.Kill() } else { [void]$x.CloseMainWindow() } }\n"
    "Start-Sleep -Milliseconds 2500\n"
    "$left = @(Get-Targets)\n"
    "if ($left.Count -gt 0 -and $env:MIMIC_FORCE_AFTER -eq '1') { $left | Stop-Process -Force; "
    "Start-Sleep -Milliseconds 600; $left = @(Get-Targets) }\n"
    "if ($left.Count -gt 0) { 'left' } else { 'closed' }\n")

PS_CLOSE_EXPLORER = (
    "$s = New-Object -ComObject Shell.Application\n"
    "$w = @($s.Windows())\n"
    "if ($w.Count -eq 0) { 'none'; exit }\n"
    "foreach ($x in $w) { try { $x.Quit() } catch {} }\n"
    "'closed'\n")

PS_COUNT = (
    "$n = $env:MIMIC_NAMES -split ','\n"
    "@(Get-Process -Name $n -ErrorAction SilentlyContinue).Count\n")

# программы, которые безопасно закрывать только «вежливо» (могут попросить сохранить)
CLOSE_SPECS = {
    "Диспетчер задач": {"names": "Taskmgr"},
    "ОБС": {"names": "obs64,obs32"},
    "Хром": {"names": "chrome"},
    "Фаерфокс": {"names": "firefox"},
    "Эдж": {"names": "msedge"},
    "Блокнот": {"names": "notepad"},
    "Визуал Студио": {"names": "devenv"},
    "Эпик Геймс": {"names": "EpicGamesLauncher,EpicWebHelper", "force_after": True},
    "Ти Лаунчер": {"title": "TLauncher", "force_after": True},
}

for _sp in APP_SPECS:
    if _sp.get("close"):
        CLOSE_SPECS[_sp["title"]] = {"names": _sp["close"], "force_after": bool(_sp.get("force"))}


# ======================================================================
#  Больше программ, сайтов и настроек Windows; поиск любой установленной программы по названию
# ======================================================================
def S(title, pat, lnk=None, rx=None, exe=None, close=None, url=None, site=False, force=False, appexe=None):
    sp = {"title": title, "pat": pat}
    for k, v in (("lnk", lnk), ("rx", rx), ("exe", exe), ("close", close), ("url", url), ("appexe", appexe)):
        if v:
            sp[k] = v
    if site:
        sp["site"] = True
    if force:
        sp["force"] = True
    return sp


EXTRA_SPECS = [
    # программы для работы и творчества
    S("Ви Эс Код", r"\bвс\s*код\w*|\bvs\s*code|visual\s*studio\s*code|вижуал\s*студио\s*код|визуал\s*студио\s*код|\bвскод",
      lnk=["Visual Studio Code"], rx="Visual Studio Code", exe=[r"%LOCALAPPDATA%\Programs\Microsoft VS Code\Code.exe", r"%ProgramFiles%\Microsoft VS Code\Code.exe"],
      appexe="Code.exe", close="Code"),
    S("ПайЧарм", r"пай\s*чарм|pycharm", lnk=["PyCharm"], rx="PyCharm", close="pycharm64"),
    S("Юнити", r"\bюнити\b|unity\s*hub|\bunity\b", lnk=["Unity Hub", "Unity"], rx="Unity", close="Unity Hub,Unity"),
    S("Блендер", r"блендер\w*|blender", lnk=["Blender"], rx="Blender", close="blender"),
    S("Фотошоп", r"фотошоп\w*|photoshop", lnk=["Adobe Photoshop", "Photoshop"], rx="Photoshop", close="Photoshop"),
    S("Премьер Про", r"премь?ер\s*про|adobe\s*premiere|premiere\s*pro|\bпремьер\b", lnk=["Adobe Premiere Pro"], rx="Premiere", close="Adobe Premiere Pro"),
    S("Афтер Эффектс", r"афтер\s*эффект\w*|after\s*effects|афтер\s*эффекс", lnk=["Adobe After Effects"], rx="After Effects", close="AfterFX"),
    S("Иллюстратор", r"иллюстратор\w*|illustrator", lnk=["Adobe Illustrator"], rx="Illustrator", close="Illustrator"),
    S("Давинчи", r"да\s*винчи|давинчи|davinci", lnk=["DaVinci Resolve"], rx="DaVinci", close="Resolve"),
    S("КэпКат", r"кап\s*кат\w*|кэп\s*кат\w*|capcut", lnk=["CapCut"], rx="CapCut", exe=[r"%LOCALAPPDATA%\CapCut\Apps\CapCut.exe"], close="CapCut"),
    S("Аудасити", r"аудасити|audacity", lnk=["Audacity"], rx="Audacity", close="Audacity"),
    S("Ви Эл Си", r"\bвлц\b|\bvlc\b|\bвелси\b|\bвиэлси\b", lnk=["VLC media player"], rx="VLC", close="vlc"),
    S("Винрар", r"винрар\w*|winrar", lnk=["WinRAR"], rx="WinRAR", close="WinRAR"),
    S("Семь Зип", r"7\s*зип|7\s*zip|сем[ьи]\s*зип|7-zip", lnk=["7-Zip File Manager"], rx="7-Zip", close="7zFM"),
    S("Торрент", r"кью\s*бит\w*|qbittorrent|торрент\w*|ю\s*торрент|utorrent", lnk=["qBittorrent", "uTorrent"], rx="torrent", close="qbittorrent,uTorrent"),
    S("Ножницы", r"ножниц\w*|snipping\s*tool|снипинг|сниппинг", lnk=["Snipping Tool", "Ножницы"], rx="Ножницы|Snipping", close="SnippingTool"),
    S("Зум", r"\bзум\b|\bzoom\b", lnk=["Zoom"], rx="Zoom", close="Zoom"),
    S("Скайп", r"\bскайп\w*|skype", lnk=["Skype"], rx="Skype", close="Skype"),
    S("Тимс", r"\bтимс\b|майкрософт\s*тимс|microsoft\s*teams|\bteams\b", lnk=["Microsoft Teams"], rx="Teams", close="Teams,ms-teams"),
    S("Вайбер", r"вайбер\w*|viber", lnk=["Viber"], rx="Viber", close="Viber"),
    S("Слак", r"\bслак\b|\bslack\b", lnk=["Slack"], rx="Slack", close="slack"),
    S("Ношн", r"\bношн\b|\bnotion\b", lnk=["Notion"], rx="Notion", url="https://www.notion.so", close="Notion"),
    S("Обсидиан", r"обсидиан\w*|obsidian", lnk=["Obsidian"], rx="Obsidian", close="Obsidian"),
    S("Фигму", r"\bфигм\w*|\bfigma\b", lnk=["Figma"], rx="Figma", url="https://www.figma.com", close="Figma"),
    # игровые лаунчеры
    S("Батл Нет", r"б[аэе]тт?л\s*нет|battle\s*net|battle\.net|близард\w*|blizzard", lnk=["Battle.net", "Blizzard Battle.net"], rx="Battle\\.net", close="Battle.net"),
    S("Юбисофт Коннект", r"юби\s*софт\w*|ubisoft|юплей|uplay", lnk=["Ubisoft Connect"], rx="Ubisoft", close="UbisoftConnect,upc"),
    S("И Эй Апп", r"\bea\s*app\b|иэй\s*апп|и\s*эй\s*апп|ориджин|\borigin\b", lnk=["EA", "EA app", "Origin"], rx="^EA\\b|Origin", close="EADesktop,Origin"),
    S("ГОГ", r"\bгог\b|\bgog\b|гог\s*галакси|gog\s*galaxy", lnk=["GOG GALAXY"], rx="GOG", close="GalaxyClient"),
    S("Райот", r"райот\w*|riot\s*client|валорант\w*|valorant", lnk=["Riot Client", "VALORANT"], rx="Riot|VALORANT", close="RiotClientServices"),
    S("Лигу Легенд", r"лиг[ауе]\s*легенд|league\s*of\s*legends", lnk=["League of Legends"], rx="League of Legends", close="LeagueClient"),
    S("Майнкрафт", r"майн\s*крафт\w*|minecraft|\bмайнкрафт", lnk=["Minecraft Launcher", "Minecraft"], rx="Minecraft", close="MinecraftLauncher,javaw"),
    S("Рокстар", r"рок\s*стар\w*|rockstar", lnk=["Rockstar Games Launcher"], rx="Rockstar", close="Launcher,LauncherPatcher"),
    S("Вайпер Энджин", r"уоллпейпер\s*энджин|вол+пейпер\s*энджин|wallpaper\s*engine|живые\s*обои", lnk=["Wallpaper Engine"], rx="Wallpaper Engine", close="wallpaper32,wallpaper64"),
    S("Джифорс", r"джи\s*форс\w*|geforce|нвидиа\s*апп|nvidia\s*app|\bнвидиа\b", lnk=["NVIDIA", "GeForce Experience"], rx="NVIDIA|GeForce", close="NVIDIA app,GeForce Experience"),
    S("Афтербёрнер", r"афтербер\w*|afterburner", lnk=["MSI Afterburner"], rx="Afterburner", close="MSIAfterburner"),
    S("Иксбокс", r"икс\s*бокс\w*|\bxbox\b", rx="Xbox", close="XboxPcApp"),
    # браузеры
    S("Оперу", r"\bопер[аыуе]\b(?!\s*(?:джи\s*икс|gx))|\bopera\b(?!\s*gx)", lnk=["Opera"], rx="^Opera$|Opera Stable", close="opera"),
    S("Опера ДжиИкс", r"опер[аыуе]\s*(?:джи\s*икс|gx)|opera\s*gx", lnk=["Opera GX"], rx="Opera GX", close="opera"),
    S("Брейв", r"\bбрейв\w*|\bbrave\b", lnk=["Brave"], rx="Brave", close="brave"),
    S("Вивальди", r"вивальди|vivaldi", lnk=["Vivaldi"], rx="Vivaldi", close="vivaldi"),
    # офис
    S("Пауэр Поинт", r"пау?эр\s*по[ие]нт|повер\s*по[ие]нт|powerpoint", lnk=["PowerPoint"], rx="PowerPoint", close="POWERPNT"),
    S("Аутлук", r"аутлук\w*|outlook", lnk=["Outlook"], rx="Outlook", close="OUTLOOK,olk"),
    S("Ван Ноут", r"ван\s*ноут|one\s*note|onenote", lnk=["OneNote"], rx="OneNote", close="ONENOTE"),
    S("Ван Драйв", r"ван\s*драйв|onedrive", lnk=["OneDrive"], rx="OneDrive"),
    # сайты и сервисы
    S("Гугл Диск", r"гугл\w*\s*диск\w*|google\s*drive", url="https://drive.google.com", site=True),
    S("Гугл Календарь", r"гугл\w*\s*календар\w*|google\s*calendar", url="https://calendar.google.com", site=True),
    S("Гугл Мит", r"гугл\w*\s*мит\b|google\s*meet", url="https://meet.google.com", site=True),
    S("Гугл Фото", r"гугл\w*\s*фот\w*|google\s*photos", url="https://photos.google.com", site=True),
    S("Гугл Класс", r"гугл\w*\s*класс\w*|классрум|google\s*classroom", url="https://classroom.google.com", site=True),
    S("Гугл Линзу", r"гугл\w*\s*линз\w*|google\s*lens", url="https://lens.google.com", site=True),
    S("Гугл Землю", r"гугл\w*\s*земл\w*|google\s*earth", url="https://earth.google.com/web", site=True),
    S("Перплексити", r"перплекс\w*|perplexity", url="https://www.perplexity.ai", site=True),
    S("Копайлот", r"ко\s*пайлот\w*|copilot|копилот\w*", url="https://copilot.microsoft.com", site=True),
    S("Дипл", r"\bдипл\b|deepl", url="https://www.deepl.com/translator", site=True),
    S("Википедию", r"википеди\w*|wikipedia", url="https://ru.wikipedia.org", site=True),
    S("Пинтерест", r"пинтерест\w*|pinterest", url="https://www.pinterest.com", site=True),
    S("Реддит", r"реддит\w*|reddit", url="https://www.reddit.com", site=True),
    S("Икс Твиттер", r"твиттер\w*|twitter|\bикс\s*точка\s*ком|\bx\.com", url="https://x.com", site=True),
    S("Инстаграм", r"инстаграм\w*|instagram|\bинста\b", url="https://www.instagram.com", site=True),
    S("Фейсбук", r"фейсбук\w*|facebook", url="https://www.facebook.com", site=True),
    S("Тикток", r"тик\s*ток\w*|tiktok", url="https://www.tiktok.com", site=True),
    S("Нетфликс", r"нетфликс\w*|netflix", url="https://www.netflix.com", site=True),
    S("Кинопоиск", r"кинопоиск\w*|kinopoisk", url="https://www.kinopoisk.ru", site=True),
    S("Иви", r"\bиви\b|\bivi\b", url="https://www.ivi.ru", site=True),
    S("Два Гис", r"два\s*гис|2\s*гис|\b2gis\b|двагис", url="https://2gis.ru", site=True),
    S("Хэдхантер", r"хэд\s*хантер\w*|\bхх\s*ру\b|headhunter|\bhh\.ru", url="https://hh.ru", site=True),
    S("Госуслуги", r"госуслуг\w*|gosuslugi", url="https://www.gosuslugi.ru", site=True),
    S("Алиэкспресс", r"али\s*экспресс\w*|aliexpress", url="https://aliexpress.ru", site=True),
    S("Яндекс Еду", r"яндекс\w*\s*ед[уаы]\b", url="https://eda.yandex.ru", site=True),
    S("Яндекс Погоду", r"яндекс\w*\s*погод\w*", url="https://yandex.ru/pogoda", site=True),
    S("Майл ру", r"майл\s*ру|mail\.ru|почт\w*\s*майл\w*", url="https://mail.ru", site=True),
    S("Пикабу", r"пикабу|pikabu", url="https://pikabu.ru", site=True),
    S("Хабр", r"\bхабр\w*|habr", url="https://habr.com", site=True),
    S("Стэк Оверфлоу", r"стэк\s*оверфлоу|stack\s*overflow|стак\s*оверфлоу", url="https://stackoverflow.com", site=True),
    S("Яндекс Переводчик", r"яндекс\w*\s*перевод\w*", url="https://translate.yandex.ru", site=True),
    S("Твитч Студию", r"твич\w*\s*студи\w*|twitch\s*studio", lnk=["Twitch Studio"], rx="Twitch Studio", url="https://dashboard.twitch.tv", close="TwitchStudio"),
]


def _launch_system(target, args=None):
    def fn(text):
        try:
            if args:
                subprocess.Popen([target] + list(args), creationflags=NO_WINDOW)
            else:
                os.startfile(target)
            return True
        except Exception as e:
            log("системная программа %s: %s" % (target, e))
            return False
    return fn


WIN_SETTINGS = [
    (r"экран|дисплей|яркост|разрешени", "ms-settings:display"), (r"звук|громкост|динамик", "ms-settings:sound"),
    (r"вай\s*фай|wi\s*fi|wifi|интернет|\bсет[иь]\b|сетев", "ms-settings:network"), (r"обновлен", "ms-settings:windowsupdate"),
    (r"приложен|программ", "ms-settings:appsfeatures"), (r"персонализац|обои|\bфон\w*|заставк|оформлен", "ms-settings:personalization"),
    (r"питани|батаре|\bсн[аеу]\b", "ms-settings:powersleep"), (r"хранилищ|очистк", "ms-settings:storagesense"),
    (r"уведомлен", "ms-settings:notifications"), (r"микрофон", "ms-settings:privacy-microphone"), (r"камер", "ms-settings:privacy-webcam"),
    (r"конфиденц", "ms-settings:privacy"), (r"по\s+умолчанию", "ms-settings:defaultapps"), (r"автозагрузк|автозапуск", "ms-settings:startupapps"),
    (r"принтер", "ms-settings:printers"), (r"клавиатур|язык|раскладк", "ms-settings:regionlanguage"),
    (r"врем[яеи]|дат[ауы]", "ms-settings:dateandtime"), (r"учетн|аккаунт|пользовател", "ms-settings:yourinfo"),
    (r"мыш|тачпад", "ms-settings:mousetouchpad"), (r"блютуз|bluetooth", "ms-settings:bluetooth"), (r"\bvpn\b|впн", "ms-settings:network-vpn"),
    (r"специальн\w+\s+возможност", "ms-settings:easeofaccess"), (r"игров", "ms-settings:gaming-gamebar"),
]
OTHER_APP_WORDS = re.compile(r"хром|эдж|фаер|ютуб|youtube|стим|steam|дискорд|телеграм|спотиф|роблокс|майнкрафт|ворд|эксель|\bобс\b|яндекс|гугл|google|твич|"
                             r"браузер|ватсап|\bвк\b|сайт|ютьюб|тик\s*ток|инстаграм|нетфликс|игр[аеуы]\b")


def open_settings(text):
    if OTHER_APP_WORDS.search(text):
        return None                                  # «настройки хрома», «настройки ютуба» - не про Windows
    for pat, uri in WIN_SETTINGS:
        if re.search(pat, text):
            return _launch_system(uri)(text)
    return _launch_system("ms-settings:")(text)


def open_default_browser(text):
    if OTHER_APP_WORDS.search(text.replace("браузер", "")) or re.search(r"тор\s+браузер|яндекс|опер|брейв|вивальди|firefox|фаер", text):
        return None
    import webbrowser
    webbrowser.open("https://www.google.com")
    return True


WINDOWS_TOOLS = [
    ("Калькулятор", r"калькулятор\w*|\bcalc\b", _launch_system("calc.exe")),
    ("Пейнт", r"\bпейнт\w*|\bпеинт\w*|\bpaint\b|\bмспейнт", _launch_system("mspaint.exe")),
    ("Вордпад", r"ворд\s*пад|wordpad", _launch_system("write.exe")),
    ("Экранную клавиатуру", r"экранн\w+\s+клавиатур\w*|\bosk\b", _launch_system("osk.exe")),
    ("Лупу", r"\bлупа\b|\bлупу\b|\bлупы\b|magnifier", _launch_system("magnify.exe")),
    ("Диктора", r"\bдиктор\w*|narrator", _launch_system("narrator.exe")),
    ("Редактор реестра", r"редактор\w*\s+реестр\w*|\bреестр\w*|regedit", _launch_system("regedit.exe")),
    ("Конфигурацию системы", r"\bмсконфиг\w*|msconfig|конфигураци\w+\s+систем\w*", _launch_system("msconfig.exe")),
    ("Диспетчер устройств", r"диспетчер\w*\s+устройств\w*|devmgmt", _launch_system("devmgmt.msc")),
    ("Управление дисками", r"управлени\w+\s+диск\w*|diskmgmt", _launch_system("diskmgmt.msc")),
    ("Службы", r"\bслужб[ыа]\b|services\.msc", _launch_system("services.msc")),
    ("Просмотр событий", r"просмотр\w*\s+событи\w*|журнал\w*\s+событи\w*|eventvwr", _launch_system("eventvwr.msc")),
    ("Планировщик заданий", r"планировщик\w*\s+заданий|планировщик\w*\s+задач|taskschd", _launch_system("taskschd.msc")),
    ("Управление компьютером", r"управлени\w+\s+компьютер\w*|compmgmt", _launch_system("compmgmt.msc")),
    ("Монитор ресурсов", r"монитор\w*\s+ресурс\w*|resmon", _launch_system("resmon.exe")),
    ("Монитор производительности", r"монитор\w*\s+производительност\w*|perfmon", _launch_system("perfmon.exe")),
    ("Сведения о системе", r"сведени\w+\s+о\s+систем\w*|msinfo", _launch_system("msinfo32.exe")),
    ("Диагностику директ икс", r"\bdxdiag\b|дх\s*диаг\w*|диагностик\w*\s+директ\s*икс", _launch_system("dxdiag.exe")),
    ("Версию Виндовс", r"верси\w+\s+(?:винд\w*|windows)|winver|какая\s+у\s+меня\s+винд\w*", _launch_system("winver.exe")),
    ("Панель управления", r"панел\w+\s+управлени\w*|control\s*panel", _launch_system("control.exe")),
    ("Сетевые подключения", r"сетев\w+\s+подключени\w*|ncpa", _launch_system("ncpa.cpl")),
    ("Удаление программ", r"удалени\w+\s+программ|установк\w+\s+и\s+удалени\w+|appwiz", _launch_system("appwiz.cpl")),
    ("Свойства системы", r"свойств\w+\s+систем\w*|sysdm", _launch_system("sysdm.cpl")),
    ("Электропитание", r"электропитани\w*|схем\w+\s+питани\w*", _launch_system("powercfg.cpl")),
    ("Настройки звука", r"устройств\w+\s+воспроизведени\w*|панел\w+\s+звук\w*|mmsys", _launch_system("mmsys.cpl")),
    ("Брандмауэр", r"брандмауэр\w*|firewall", _launch_system("wf.msc")),
    ("Очистку диска", r"очистк\w+\s+диск\w*|cleanmgr", _launch_system("cleanmgr.exe")),
    ("Удалённый рабочий стол", r"удал[её]нн\w+\s+рабоч\w+\s+стол\w*|mstsc|\bрдп\b", _launch_system("mstsc.exe")),
    ("Таблицу символов", r"таблиц\w+\s+символов|charmap", _launch_system("charmap.exe")),
    ("Автозагрузку", r"папк\w+\s+автозагрузк\w*|папк\w+\s+автозапуск\w*", _launch_system("shell:startup")),
    ("Этот компьютер", r"(?:этот|мой)\s+компьютер\w*|this\s*pc", _launch_system("shell:MyComputerFolder")),
    ("Камеру", r"\bкамер[уаы]\b|приложени\w+\s+камер\w*", _launch_system("microsoft.windows.camera:")),
    ("Фотографии", r"приложени\w+\s+фото\w*|\bфотографии\b", _launch_system("ms-photos:")),
    ("Магазин", r"магазин\w*\s+(?:майкрософт|microsoft|приложений)|microsoft\s*store|\bмайкрософт\s*стор\w*", _launch_system("ms-windows-store:")),
    ("Календарь Виндовс", r"календар\w+\s+(?:винд\w*|windows)", _launch_system("outlookcal:")),
    ("Параметры", r"\b(?:настройк\w*|параметр\w*)\b", open_settings),
    ("Браузер", r"\bбраузер\w*\b|\bинтернет\b", open_default_browser),
]

APPS.extend((sp["title"], sp["pat"], make_launcher(sp)) for sp in EXTRA_SPECS)
APPS.extend(WINDOWS_TOOLS)
SITE_PATTERNS.extend((sp["title"], sp["pat"], sp["url"]) for sp in EXTRA_SPECS if sp.get("site"))
for _sp in EXTRA_SPECS:
    if _sp.get("close"):
        CLOSE_SPECS[_sp["title"]] = {"names": _sp["close"], "force_after": bool(_sp.get("force"))}

_START_APPS = {"at": 0.0, "apps": []}
JUNK_APP = re.compile(r"uninstall|удалить|удаление|readme|справк|help|документаци|лицензи|license|release\s*notes|website|веб-?сайт", re.I)


def start_apps(force=False):
    """Все программы из меню «Пуск» (в том числе из Microsoft Store): [(название, AppID)]. Список обновляется раз в 15 минут."""
    now = time.time()
    if not force and _START_APPS["apps"] and now - _START_APPS["at"] < 900:
        return _START_APPS["apps"]
    apps = []
    try:
        out = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command",
             "$ErrorActionPreference='SilentlyContinue'; [Console]::OutputEncoding=[Text.Encoding]::UTF8; "
             "Get-StartApps | ForEach-Object { $_.Name + '|' + $_.AppID }"],
            capture_output=True, creationflags=NO_WINDOW, timeout=35)
        for line in out.stdout.decode("utf-8", "replace").splitlines():
            if "|" in line:
                name, appid = line.rsplit("|", 1)
                if name.strip() and appid.strip() and not JUNK_APP.search(name):
                    apps.append((name.strip(), appid.strip()))
    except Exception as e:
        log("список программ: %s" % e)
    _START_APPS.update(at=now, apps=apps)
    return apps


def launch_start_appid(appid):
    subprocess.Popen(["explorer.exe", "shell:AppsFolder\\" + appid])


def run_ps(script, env_extra, timeout=30):
    env = os.environ.copy()
    env.update(env_extra)
    out = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
         "-Command", script],
        env=env, capture_output=True, text=True, creationflags=NO_WINDOW, timeout=timeout)
    lines = (out.stdout or "").strip().splitlines()
    return lines[-1].strip() if lines else ""


def find_steam():
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as k:
            p = winreg.QueryValueEx(k, "SteamExe")[0]
        if os.path.isfile(p):
            return p
    except Exception:
        pass
    return app_path("steam.exe") or first_file([
        r"%ProgramFiles(x86)%\Steam\steam.exe", r"%ProgramFiles%\Steam\steam.exe"])


def get_brightness():
    """Текущая яркость 0-100 или None (внешний монитор без поддержки)."""
    try:
        v = run_ps("$ErrorActionPreference='SilentlyContinue'; "
                   "@(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness)[0].CurrentBrightness", {})
        if v.strip().isdigit():
            return int(v)
    except Exception as e:
        log("яркость (чтение): %s" % e)
    try:
        import screen_brightness_control as sbc
        b = sbc.get_brightness()
        return int(b[0] if isinstance(b, (list, tuple)) else b)
    except Exception:
        return None


def set_brightness(level):
    level = max(0, min(100, int(level)))
    try:
        out = run_ps("$ErrorActionPreference='SilentlyContinue'; "
                     "$m = @(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightnessMethods); "
                     "if ($m.Count -eq 0) { 'no'; exit }; "
                     "foreach ($x in $m) { Invoke-CimMethod -InputObject $x -MethodName WmiSetBrightness "
                     "-Arguments @{Timeout=1; Brightness=[byte]$env:MIMIC_LEVEL} | Out-Null }; 'ok'",
                     {"MIMIC_LEVEL": str(level)})
        if out == "ok":
            return True
    except Exception as e:
        log("яркость (запись): %s" % e)
    try:
        import screen_brightness_control as sbc
        sbc.set_brightness(level)
        return True
    except Exception as e:
        log("яркость sbc: %s" % e)
        return False


SHELL_CLASSES = {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd",
                 "NotifyIconOverflowWindow", "TopLevelWindowForOverflowXamlIsland"}


def find_user_window():
    """Окно, в котором сейчас работает пользователь: активное или (если в фокусе сам Mimic) верхнее чужое.
    Возвращает (hwnd, заголовок, класс) или None. Рабочий стол, панель задач и окна Мимика пропускаются."""
    import ctypes
    from ctypes import wintypes
    u = ctypes.windll.user32
    u.GetForegroundWindow.restype = wintypes.HWND
    u.GetTopWindow.restype = wintypes.HWND
    u.GetTopWindow.argtypes = [wintypes.HWND]
    u.GetWindow.restype = wintypes.HWND
    u.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
    for fn in (u.IsWindowVisible, u.IsIconic, u.GetWindowTextLengthW):
        fn.argtypes = [wintypes.HWND]
    u.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    u.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    u.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    u.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    me = os.getpid()

    def info(hwnd):
        pid = wintypes.DWORD()
        u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        cls = ctypes.create_unicode_buffer(256)
        u.GetClassNameW(hwnd, cls, 256)
        n = u.GetWindowTextLengthW(hwnd)
        title = ctypes.create_unicode_buffer(n + 1)
        u.GetWindowTextW(hwnd, title, n + 1)
        return pid.value, cls.value, title.value

    def suitable(hwnd):
        if not hwnd or not u.IsWindowVisible(hwnd) or u.IsIconic(hwnd):
            return False
        pid, cls, title = info(hwnd)
        if pid == me or cls in SHELL_CLASSES or not title:
            return False
        ex = u.GetWindowLongW(hwnd, -20)
        if (ex & 0x80) and not (ex & 0x40000):            # TOOLWINDOW без APPWINDOW
            return False
        try:                                              # окна «на другом рабочем столе»
            cloaked = wintypes.DWORD()
            ctypes.windll.dwmapi.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(cloaked), 4)
            if cloaked.value:
                return False
        except Exception:
            pass
        return True

    hwnd = u.GetForegroundWindow()
    if not suitable(hwnd):                                # в фокусе сам Mimic - берём верхнее чужое окно
        hwnd = u.GetTopWindow(None)
        while hwnd and not suitable(hwnd):
            hwnd = u.GetWindow(hwnd, 2)                   # GW_HWNDNEXT
        if not hwnd:
            return None
    _, cls, title = info(hwnd)
    return hwnd, title, cls


BROWSER_TITLE = re.compile(r"(google chrome|microsoft.{0,3}edge|mozilla firefox|brave|opera|vivaldi|yandex|яндекс|tor browser)\s*$",
                           re.IGNORECASE)


def user_in_browser():
    try:
        found = find_user_window()
    except Exception:
        return False
    return bool(found and (BROWSER_TITLE.search(found[1]) or found[2] == "MozillaWindowClass"))


def close_foreground():
    """Вежливо закрывает активное окно (WM_CLOSE). Окна самого Mimic, рабочий стол и
    панель задач не трогает. Возвращает название закрытого окна или None."""
    import ctypes
    from ctypes import wintypes
    found = find_user_window()
    if not found:
        return None
    hwnd, title, _ = found
    u = ctypes.windll.user32
    u.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    log("закрываю окно: %s" % title)
    u.PostMessageW(hwnd, 0x0010, 0, 0)                    # WM_CLOSE
    return title


def close_app(title, text, force):
    """Закрывает программу. Возвращает 'closed', 'none' (не запущена) или 'left' (не закрылась)."""
    if title == "Проводник":
        return run_ps(PS_CLOSE_EXPLORER, {}) or "none"
    if title == "Стим":
        exe = find_steam()
        if not exe or run_ps(PS_COUNT, {"MIMIC_NAMES": "steam"}) in ("", "0"):
            return "none"
        subprocess.Popen([exe, "-shutdown"], creationflags=NO_WINDOW)
        time.sleep(6)
        return "closed" if run_ps(PS_COUNT, {"MIMIC_NAMES": "steam"}) in ("", "0") else "left"
    if title == "Роблокс":
        studio = "студ" in text
        spec = {"names": "RobloxStudioBeta" if studio else "RobloxPlayerBeta",
                "force_after": not studio}       # Studio не убиваем: там могут быть несохранённые работы
    else:
        spec = CLOSE_SPECS.get(title)
    if not spec:
        return "unknown"
    env = {"MIMIC_NAMES": spec.get("names", ""), "MIMIC_TITLE": spec.get("title", ""),
           "MIMIC_FORCE": "1" if force else "0",
           "MIMIC_FORCE_AFTER": "1" if (force or spec.get("force_after")) else "0"}
    return run_ps(PS_CLOSE, env) or "left"


# ======================================================================
#  Таймеры
# ======================================================================
NUM_WORDS = {
    "ноль": 0, "один": 1, "одна": 1, "одну": 1, "два": 2, "две": 2, "три": 3, "четыре": 4,
    "пять": 5, "шесть": 6, "семь": 7, "восемь": 8, "девять": 9, "десять": 10,
    "одиннадцать": 11, "двенадцать": 12, "тринадцать": 13, "четырнадцать": 14,
    "пятнадцать": 15, "шестнадцать": 16, "семнадцать": 17, "восемнадцать": 18,
    "девятнадцать": 19, "двадцать": 20, "тридцать": 30, "сорок": 40, "пятьдесят": 50,
    "шестьдесят": 60, "семьдесят": 70, "восемьдесят": 80, "девяносто": 90, "сто": 100,
}


def unit_seconds(w):
    if w.startswith("секунд") or w == "сек":
        return 1
    if w.startswith("минут") or w == "мин":
        return 60
    if w in ("час", "часа", "часов"):
        return 3600
    return None


def parse_duration(text):
    """«5 минут», «полчаса», «час и 15 минут», «две минуты 30 секунд» -> секунды (или None)."""
    low = text.lower().replace("ё", "е")
    low = re.sub(r"(\d),(\d)", r"\1.\2", low)
    seq, prev_word = [], False
    for w in re.findall(r"\d+(?:\.\d+)?|[а-яa-z]+", low):
        was_word, prev_word = prev_word, False
        if w == "полчаса":
            seq += [("n", 0.5), ("u", 3600)]
        elif w in ("полтора", "полторы"):
            seq.append(("n", 1.5))
        elif w in ("пол", "половина", "половину"):
            seq.append(("n", 0.5))
        elif w == "половиной" and seq and seq[-1][0] == "n":       # «два с половиной часа»
            seq[-1] = ("n", seq[-1][1] + 0.5)
        elif re.fullmatch(r"\d+(?:\.\d+)?", w):
            seq.append(("n", float(w)))
        elif w in NUM_WORDS:
            v = NUM_WORDS[w]
            if was_word and seq and seq[-1][0] == "n" and seq[-1][1] >= 20 and seq[-1][1] % 10 == 0 and v < 10:
                seq[-1] = ("n", seq[-1][1] + v)                    # «двадцать пять»
            else:
                seq.append(("n", float(v)))
            prev_word = True
        else:
            u = unit_seconds(w)
            if u:
                seq.append(("u", u))
    total, pend, last_u = 0.0, None, None
    for kind, val in seq:
        if kind == "n":
            pend = val
        else:
            total += (1 if pend is None else pend) * val
            pend, last_u = None, val
    if pend is not None:
        if total == 0:
            total = pend * 60                                      # «таймер на 5» = 5 минут
        elif last_u == 3600:
            total += pend * 60                                     # «час 30» = час 30 минут
        elif last_u == 60:
            total += pend
    return int(round(total)) if total >= 1 else None


def plural(n, forms):
    n = abs(int(n))
    if 11 <= n % 100 <= 14:
        return forms[2]
    if n % 10 == 1:
        return forms[0]
    if 2 <= n % 10 <= 4:
        return forms[1]
    return forms[2]


def fmt_duration(sec, nominative=False):
    """3900 -> «1 час 5 минут» (на таймер: «на 1 минуту»; nominative: «1 минута»)."""
    sec = int(math.ceil(sec))
    h, rem = divmod(sec, 3600)
    m, sc = divmod(rem, 60)
    mins = ("минута", "минуты", "минут") if nominative else ("минуту", "минуты", "минут")
    secs = ("секунда", "секунды", "секунд") if nominative else ("секунду", "секунды", "секунд")
    parts = []
    if h:
        parts.append("%d %s" % (h, plural(h, ("час", "часа", "часов"))))
    if m:
        parts.append("%d %s" % (m, plural(m, mins)))
    if sc or not parts:
        parts.append("%d %s" % (sc, plural(sc, secs)))
    return " ".join(parts)


def fmt_clock(sec):
    sec = int(math.ceil(sec))
    h, rem = divmod(sec, 3600)
    m, sc = divmod(rem, 60)
    return "%d:%02d:%02d" % (h, m, sc) if h else "%d:%02d" % (m, sc)


def notes_file():
    return os.path.join(os.path.dirname(settings_file()), "notes.json")


def load_notes():
    try:
        with open(notes_file(), "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, list) else []
    except Exception:
        return []


def save_notes(notes):
    try:
        with open(notes_file(), "w", encoding="utf-8") as f:
            json.dump(notes, f, ensure_ascii=False, indent=1)
        return True
    except Exception as e:
        log("заметки: не сохранились: %s" % e)
        return False


def library_file():
    return os.path.join(os.path.dirname(settings_file()), "library.json")


def load_library():
    try:
        with open(library_file(), "r", encoding="utf-8") as f:
            data = json.load(f)
        return [dict(x, path=os.path.normpath(x["path"])) for x in data if isinstance(x, dict) and x.get("path")]
    except Exception:
        return []


def save_library(lib):
    try:
        with open(library_file(), "w", encoding="utf-8") as f:
            json.dump(lib, f, ensure_ascii=False, indent=1)
    except Exception as e:
        log("библиотека: не сохранилась: %s" % e)


class PlayError(Exception):
    pass


class MusicPlayer:
    """Собственный плеер Мимика: библиотека треков + управление голосом.
    Играет через встроенный в Windows MCI (mp3, wav, wma, m4a; flac/ogg - если есть кодеки)."""
    EXT = (".mp3", ".wav", ".wma", ".m4a", ".aac", ".flac", ".ogg")

    def __init__(self):
        self.lock = threading.RLock()
        self.lib = load_library()
        self.index, self.state = -1, "stopped"        # state: playing / paused / stopped
        self.history = []
        self.repeat_one = self.shuffle = False
        self.only_fav = False                 # играем только «любимое»
        self.vol, self.duck = 800, False
        self.q = queue.Queue()
        self.thread = None
        self.fails = 0

    # ---------- библиотека ----------
    @staticmethod
    def title_of(path):
        stem = os.path.splitext(os.path.basename(path))[0].replace("_", " ")
        stem = re.sub(r"^\d+\s*[-.)]\s*", "", stem)
        return re.sub(r"\s+", " ", stem).strip()[:80] or os.path.basename(path)

    @classmethod
    def scan(cls, folder):
        found = []
        for root, _, files in os.walk(folder):
            for f in sorted(files):
                if f.lower().endswith(cls.EXT):
                    found.append(os.path.join(root, f))
        return found

    def add(self, paths):
        with self.lock:
            have = {os.path.normcase(x["path"]) for x in self.lib}
            added = 0
            for p in paths:
                p = os.path.normpath(p)                  # диалог отдаёт «C:/...», а MCI нужны обратные слэши
                if p.lower().endswith(self.EXT) and os.path.normcase(p) not in have:
                    self.lib.append({"path": p, "title": self.title_of(p)})
                    have.add(os.path.normcase(p))
                    added += 1
            save_library(self.lib)
            return added

    def clear(self):
        with self.lock:
            self.stop()
            self.lib, self.index, self.history = [], -1, []
            save_library(self.lib)

    def remove(self, i):
        with self.lock:
            gone = self.lib.pop(i)
            if i == self.index:
                self.stop()
                self.index = -1
            elif i < self.index:
                self.index -= 1
            self.history = []
            save_library(self.lib)
            return gone["title"]

    @staticmethod
    def _key(text):
        text = to_latin(text.lower().replace("ё", "е"))
        return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", text)).strip()

    def find(self, query, thr=0.55):
        q = self._key(query)
        if not q:
            return None
        best, best_s = None, 0.0
        for i, tr in enumerate(self.lib):
            k = self._key(tr["title"])
            if all(w in k for w in q.split()):
                sc = 1.0 - min(len(k), 200) / 1000.0           # короче название = точнее совпадение
            else:
                sc = max(difflib.SequenceMatcher(None, q, k).ratio(),
                         difflib.SequenceMatcher(None, q, k[:len(q) + 3]).ratio())
            if sc > best_s:
                best, best_s = i, sc
        return best if best_s >= thr else None

    # ---------- управление ----------
    def _ensure(self):
        if self.thread is None or not self.thread.is_alive():
            self.thread = threading.Thread(target=self._run, daemon=True)
            self.thread.start()

    def play_index(self, i, push=True, wait=True):
        """Запускает трек. С wait=True ждёт, правда ли он заиграл, и при неудаче кидает PlayError."""
        with self.lock:
            self.index, self.state = i, "playing"
            if push:
                self.history = (self.history + [i])[-50:]
            self._ensure()
            ev = threading.Event() if wait else None
            self.play_error = None
            self.q.put(("play", self.lib[i]["path"], ev, not wait))
            title = self.lib[i]["title"]
        if ev is not None:
            ev.wait(6)
            if self.play_error:
                raise PlayError("%s: %s" % (title, self.play_error))
        return title

    def favs(self):
        return [i for i, x in enumerate(self.lib) if x.get("fav")]

    def set_fav(self, i, value=True):
        with self.lock:
            self.lib[i]["fav"] = bool(value)
            save_library(self.lib)

    def next_index(self):
        n = len(self.lib)
        pool = (self.favs() if self.only_fav else []) or list(range(n))
        if (self.shuffle or self.only_fav) and len(pool) > 1:
            return random.choice([i for i in pool if i != self.index] or pool)
        if self.only_fav and pool:
            return pool[0]
        return (self.index + 1) % n

    def next(self):
        return self.play_index(self.next_index())

    def prev(self):
        if len(self.history) > 1:
            self.history.pop()
            return self.play_index(self.history[-1], push=False)
        return self.play_index((self.index - 1) % len(self.lib))

    def pause(self):
        with self.lock:
            if self.state == "playing":
                self.state = "paused"
                self.q.put(("pause",))

    def resume(self):
        with self.lock:
            if self.state == "paused":
                self.state = "playing"
                self.q.put(("resume",))
                return self.lib[self.index]["title"]
            if self.index >= 0:
                return self.play_index(self.index, push=False)
            return None

    def stop(self):
        with self.lock:
            self.state = "stopped"
            if self.thread:
                self.q.put(("stop",))

    def restart(self):
        with self.lock:
            if self.index < 0:
                return None
            if self.state == "stopped":
                return self.play_index(self.index, push=False)
            self.state = "playing"
            self.q.put(("seek0",))
            return self.lib[self.index]["title"]

    def set_volume(self, delta):
        with self.lock:
            self.vol = max(100, min(1000, self.vol + delta))
            self.q.put(("volume",))

    def set_duck(self, on):
        if on != self.duck:
            self.duck = on
            if self.thread:
                self.q.put(("volume",))

    # ---------- поток MCI ----------
    def _ended(self):
        with self.lock:
            if self.state != "playing" or not self.lib:
                return
            self.play_index(self.index if self.repeat_one else self.next_index(), push=not self.repeat_one, wait=False)

    def _failed(self, path, err, auto):
        log("музыка: не удалось проиграть %s: %s" % (path, err))
        self.play_error = err
        if not auto:                                       # команда пользователя: честно скажем, что не вышло
            self.state = "stopped"
            return
        with self.lock:                                    # автопереход: пропускаем битый трек
            self.fails += 1
            if self.fails >= len(self.lib):
                self.state, self.fails = "stopped", 0
            else:
                self._ended()

    def _run(self):
        try:
            self._loop()
        except Exception:
            log_exc(*sys.exc_info())
            self.thread = None                             # при следующей команде поток запустится заново

    def _loop(self):
        import ctypes
        winmm = ctypes.windll.winmm
        mci = winmm.mciSendStringW
        buf = ctypes.create_unicode_buffer(256)
        alias = "mimicmusic"
        opened, t_play = False, 0.0

        def send(cmd):
            return mci(cmd, buf, 255, 0)

        def err_text(code):
            b = ctypes.create_unicode_buffer(256)
            try:
                winmm.mciGetErrorStringW(code, b, 255)
            except Exception:
                pass
            return b.value or "код %d" % code

        def short(p):
            try:
                b = ctypes.create_unicode_buffer(1024)
                return b.value if ctypes.windll.kernel32.GetShortPathNameW(p, b, 1024) else p
            except Exception:
                return p

        def close():
            nonlocal opened
            if opened:
                send("stop " + alias)
                send("close " + alias)
                opened = False

        def volume():
            if opened:
                send("setaudio %s volume to %d" % (alias, int(self.vol * (0.3 if self.duck else 1.0))))

        while True:
            try:
                cmd = self.q.get(timeout=0.25)
            except queue.Empty:
                cmd = None
            try:
                if cmd:
                    kind = cmd[0]
                    if kind == "play":
                        close()
                        p = os.path.normpath(cmd[1])
                        ev = cmd[2] if len(cmd) > 2 else None
                        auto = cmd[3] if len(cmd) > 3 else False
                        err = None
                        if not os.path.isfile(p):
                            err = "файл не найден: его перенесли или удалили"
                        else:
                            code = 1
                            for cand in (p, short(p)):
                                for typ in ("", " type mpegvideo"):
                                    code = send('open "%s"%s alias %s' % (cand, typ, alias))
                                    if code == 0:
                                        break
                                if code == 0:
                                    break
                            if code != 0:
                                err = "Windows не смог открыть файл (%s)" % err_text(code)
                            else:
                                opened = True
                                volume()
                                code = send("play " + alias)
                                if code != 0:
                                    err = "не удалось начать воспроизведение (%s)" % err_text(code)
                                    close()
                                else:
                                    time.sleep(0.35)
                                    send("status %s mode" % alias)
                                    if buf.value == "stopped":
                                        err = "файл не воспроизводится, возможно формат не поддерживается"
                                        close()
                        if err is None:
                            t_play, self.fails, self.play_error = time.time(), 0, None
                        else:
                            self._failed(p, err, auto)
                        if ev is not None:
                            ev.set()
                    elif kind == "pause" and opened:
                        send("pause " + alias)
                    elif kind == "resume" and opened:
                        send("resume " + alias)
                    elif kind == "stop":
                        close()
                    elif kind == "seek0" and opened:
                        send("seek %s to start" % alias)
                        send("play " + alias)
                        t_play = time.time()
                    elif kind == "volume":
                        volume()
                elif opened and self.state == "playing" and time.time() - t_play > 0.8:
                    send("status %s mode" % alias)
                    if buf.value == "stopped":             # трек доиграл
                        close()
                        self._ended()
            except Exception:
                log_exc(*sys.exc_info())
                if cmd and len(cmd) > 2 and cmd[2] is not None:
                    cmd[2].set()


class Timers:
    """Несколько таймеров одновременно. Когда таймер сработал - зовёт on_fire(item)."""

    def __init__(self, on_fire):
        self.on_fire = on_fire
        self.items = []
        self.lock = threading.Lock()
        self.counter = 0

    def add(self, secs):
        with self.lock:
            self.counter += 1
            tid = self.counter
            t = threading.Timer(secs, self._fire, args=(tid,))
            t.daemon = True
            self.items.append({"id": tid, "end": time.time() + secs, "secs": secs, "t": t})
            t.start()
        return tid

    def _fire(self, tid):
        with self.lock:
            item = next((x for x in self.items if x["id"] == tid), None)
            if item:
                self.items.remove(item)
        if item:
            try:
                self.on_fire(item)
            except Exception:
                log_exc(*sys.exc_info())

    def remaining(self):
        now = time.time()
        with self.lock:
            return sorted(max(0.0, it["end"] - now) for it in self.items)

    def cancel(self, everything=False, secs=None):
        with self.lock:
            if not self.items:
                return []
            if everything:
                gone = list(self.items)
            else:
                same = [it for it in self.items if secs and abs(it["secs"] - secs) < 1]
                gone = same[-1:] if same else ([] if secs else self.items[-1:])
            for it in gone:
                it["t"].cancel()
                self.items.remove(it)
            return gone


def extract_numbers(low):
    """Все числа из фразы по порядку: «12:00» -> [12, 0], «семь тридцать» -> [7, 30]."""
    nums, prev_word = [], False
    for w in re.findall(r"\d+(?:\.\d+)?|[а-яa-z]+", low):
        was, prev_word = prev_word, False
        if re.fullmatch(r"\d+(?:\.\d+)?", w):
            nums.append(float(w))
        elif w in NUM_WORDS:
            v = NUM_WORDS[w]
            if was and nums and nums[-1] >= 20 and nums[-1] % 10 == 0 and v < 10:
                nums[-1] += v
            else:
                nums.append(float(v))
            prev_word = True
    return nums


def parse_clock(raw):
    """«12:00», «в 7 30 утра», «на восемь вечера», «полдень» -> (часы, минуты) или None."""
    low = raw.lower().replace("ё", "е")
    if "полдень" in low:
        h, m = 12, 0
    elif "полночь" in low:
        h, m = 0, 0
    else:
        nums = extract_numbers(low)
        if not nums:
            return None
        h = int(nums[0])
        m = int(nums[1]) if len(nums) > 1 and nums[1] < 60 else 0
    if h > 24 or m > 59:
        return None
    if re.search(r"\bутр[аоем]\w*", low) and h == 12:
        h = 0
    elif re.search(r"\b(дня|днем|вечера|вечером|пополудни)\b", low) and h < 12:
        h += 12
    elif re.search(r"\b(ночи|ночью)\b", low) and h == 12:
        h = 0
    return h % 24, m


def safe_eval(expr):
    def ev(n):
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)):
            return n.value
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, (ast.USub, ast.UAdd)):
            v = ev(n.operand)
            return -v if isinstance(n.op, ast.USub) else v
        if isinstance(n, ast.BinOp):
            a, b = ev(n.left), ev(n.right)
            if isinstance(n.op, ast.Add):
                return a + b
            if isinstance(n.op, ast.Sub):
                return a - b
            if isinstance(n.op, ast.Mult):
                return a * b
            if isinstance(n.op, ast.Div):
                return a / b
            if isinstance(n.op, ast.Pow) and abs(b) <= 100 and abs(a) <= 1e6:
                return a ** b
        raise ValueError("нельзя")
    return ev(ast.parse(expr, mode="eval").body)


def calc_expression(raw):
    """«12220+5322-34», «пять плюс три умножить на два» -> строка выражения или None."""
    low = raw.lower().replace("ё", "е")
    out, prev_word, skip_na = [], False, False
    for w in re.findall(r"\d+(?:[.,]\d+)?|[+\-*/×÷^]|[а-яa-z]+", low):
        was, prev_word = prev_word, False
        if re.fullmatch(r"\d+(?:[.,]\d+)?", w):
            out.append(w.replace(",", "."))
            skip_na = False
        elif w in ("+", "плюс"):
            out.append("+")
        elif w in ("-", "минус"):
            out.append("-")
        elif w in ("*", "×", "х", "x") or re.match(r"(по)?умнож", w):
            out.append("*")
            skip_na = True
        elif w in ("/", "÷") or re.match(r"(раздел|подел|дели|делен)", w):
            out.append("/")
            skip_na = True
        elif w in ("^",) or w.startswith("степен"):
            out.append("**")
        elif w in NUM_WORDS:
            v = NUM_WORDS[w]
            if was and out and re.fullmatch(r"\d+", out[-1]) and int(out[-1]) >= 20 and int(out[-1]) % 10 == 0 and v < 10:
                out[-1] = str(int(out[-1]) + v)
            else:
                out.append(str(v))
            prev_word, skip_na = True, False
        elif w == "на" and skip_na:
            skip_na = False
    expr = " ".join(out)
    if not re.search(r"\d", expr) or len(re.findall(r"\d+(?:\.\d+)?", expr)) < 2:
        return None
    if not re.fullmatch(r"[-+]?\s*\d+(?:\.\d+)?(?:\s*(?:\*\*|[-+*/])\s*[-+]?\s*\d+(?:\.\d+)?)*", expr):
        return None
    return expr


def fmt_num(x):
    if isinstance(x, float) and x == int(x) and abs(x) < 1e15:
        x = int(x)
    if isinstance(x, int):
        return str(x)
    return ("%.8g" % x).replace(".", ",")


class Alarms:
    """Будильники по настоящему времени (не сбиваются, если компьютер засыпал)."""

    def __init__(self, on_fire):
        self.on_fire = on_fire
        self.items = []
        self.lock = threading.Lock()
        self.started = False

    def add(self, h, m):
        now = datetime.datetime.now()
        at = now.replace(hour=h, minute=m, second=0, microsecond=0)
        if at <= now:
            at += datetime.timedelta(days=1)
        with self.lock:
            self.items.append({"kind": "alarm", "at": at, "label": "%d:%02d" % (h, m)})
            if not self.started:
                self.started = True
                threading.Thread(target=self._loop, daemon=True).start()
        return at

    def _loop(self):
        while True:
            time.sleep(1.0)
            now = datetime.datetime.now()
            with self.lock:
                due = [x for x in self.items if x["at"] <= now]
                for x in due:
                    self.items.remove(x)
            for x in due:
                try:
                    self.on_fire(x)
                except Exception:
                    log_exc(*sys.exc_info())

    def cancel(self):
        with self.lock:
            gone, self.items = list(self.items), []
        return gone



# ======================================================================
#  Безопасность: что Мимику трогать нельзя
# ======================================================================
DENY_NAMES = {"windows", "program files", "program files (x86)", "programdata", "$recycle.bin",
              "system volume information", "recovery", "boot", "perflogs", "system32", "syswow64",
              "winsxs", "appdata", "windowsapps", "drivers", "config", "documents and settings"}
SYSTEM_WORDS = (r"систем\w*|system\s*32|системн|виндовс|windows|program\s*files|программ\w*\s+файл|драйвер|реестр|"
                r"корнев\w*|весь\s+диск|диск\s+[цсc]\b|форматир\w*|boot|загрузчик|\bбиос\b|\bbios\b")


def protected_path(path):
    """True, если путь трогать нельзя: системные папки, корни дисков, профиль и стандартные папки целиком,
    чужие профили, данные программ, сам Мимик. Разрешено только внутри своей папки пользователя
    (глубже стандартных папок) или на других дисках глубже первого уровня."""
    try:
        p = os.path.normcase(os.path.realpath(path))
    except Exception:
        return True
    drive, rest = os.path.splitdrive(p)
    parts = [x for x in rest.replace("/", "\\").split("\\") if x]
    if len(parts) < 2:                                       # C:\, D:\, C:\Windows, D:\Games
        return True
    base = parts[-1]
    if base == "mimic" or re.match(r"^mimic[\w .()-]*\.(exe|py|log|json|pyw)$", base):
        return True                                          # сам Мимик (программа, папка, журнал, настройки)
    if any(x in DENY_NAMES for x in parts):
        return True
    own = (os.path.normcase(os.path.realpath(app_dir())), os.path.normcase(os.path.dirname(settings_file())))
    if any(p == o or p.startswith(o + os.sep) for o in own):
        return True
    sysdrive = os.path.normcase(os.environ.get("SystemDrive", "C:"))
    if drive == sysdrive:
        home = os.path.normcase(os.path.realpath(os.path.expanduser("~")))
        if not p.startswith(home + os.sep):
            return True                                      # на системном диске - только своя папка пользователя
        if len([x for x in p[len(home):].split("\\") if x]) < 2:
            return True                                      # сам профиль и Desktop, Documents, Downloads целиком
    return False


def recycle(path):
    """Отправляет файл или папку в Корзину (можно вернуть). Насовсем не удаляет."""
    import ctypes
    from ctypes import wintypes

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _pack_ = 1 if ctypes.sizeof(ctypes.c_void_p) == 4 else 8
        _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT), ("pFrom", wintypes.LPCWSTR),
                    ("pTo", wintypes.LPCWSTR), ("fFlags", ctypes.c_ushort), ("fAnyOperationsAborted", wintypes.BOOL),
                    ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", wintypes.LPCWSTR)]
    op = SHFILEOPSTRUCTW()
    op.wFunc = 3                                             # FO_DELETE
    paths = [path] if isinstance(path, str) else list(path)
    op.pFrom = "\0".join(os.path.abspath(x) for x in paths) + "\0"
    # в корзину, без лишних вопросов; но если файл слишком большой и удалился бы НАСОВСЕМ - Windows предупредит
    op.fFlags = 0x40 | 0x10 | 0x4 | 0x400 | 0x4000
    res = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    return res == 0 and not op.fAnyOperationsAborted


def search_roots():
    roots = [known_folder(k) for k in ("downloads", "desktop", "documents", "pictures", "music", "video")]
    return [r for r in roots if r and os.path.isdir(r)]


def find_item(name, kind, roots=None):
    """kind: 'zip', 'file' или 'folder'. Ищет по названию (с учётом транслита) на глубину до 2 уровней."""
    name = (name or "").strip().lower()
    key = to_latin(name)
    best, best_t = None, -1
    for root in (roots or search_roots()):
        for depth, (base, dirs, files) in enumerate(os.walk(root)):
            if base[len(root):].count(os.sep) >= 2:
                dirs[:] = []
                continue
            cands = dirs if kind == "folder" else files
            for c in cands:
                low = c.lower()
                if kind == "zip" and not low.endswith(".zip"):
                    continue
                stem = os.path.splitext(low)[0] if kind != "folder" else low
                if not name or name in stem or key in to_latin(stem) or \
                        all(w in to_latin(stem) for w in key.split()):
                    full = os.path.join(base, c)
                    try:
                        mt = os.path.getmtime(full)
                    except OSError:
                        continue
                    if mt > best_t:
                        best, best_t = full, mt
    return best


def safe_extract(zip_path, dest_dir):
    """Распаковка с защитой: без выхода за папку, с исправлением русских имён, с проверкой места и размера."""
    with zipfile.ZipFile(zip_path) as z:
        infos = z.infolist()
        total = sum(i.file_size for i in infos)
        if len(infos) > 200000 or total > 40 * 1024 ** 3:
            raise ValueError("архив слишком большой")
        os.makedirs(dest_dir, exist_ok=True)
        if shutil.disk_usage(dest_dir).free < total * 1.1 + 50 * 1024 ** 2:
            raise ValueError("не хватает места на диске")
        root = os.path.realpath(dest_dir)
        plan = []
        for i in infos:
            name = i.filename
            if not (i.flag_bits & 0x800):
                try:
                    name = name.encode("cp437").decode("cp866")      # имена из русских архиваторов
                except Exception:
                    pass
            target = os.path.realpath(os.path.join(dest_dir, name))
            if not (target == root or target.startswith(root + os.sep)):
                raise ValueError("в архиве опасный путь, не распаковываю")
            plan.append((i, name, target))
        for i, name, target in plan:
            if name.endswith("/") or i.is_dir():
                os.makedirs(target, exist_ok=True)
                continue
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with z.open(i) as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst)
        return len(plan)


def zip_top_level(zip_path):
    with zipfile.ZipFile(zip_path) as z:
        tops = {n.replace("\\", "/").split("/")[0] for n in z.namelist() if n.strip("/")}
        single_dir = len(tops) == 1 and any(n.replace("\\", "/").count("/") for n in z.namelist())
    return single_dir


# ======================================================================
#  Дата и время
# ======================================================================
WEEKDAYS = ["понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье"]
WEEKDAY_PAT = [r"понедельник\w*", r"вторник\w*", r"\bсред[аыуе]\b", r"четверг\w*", r"пятниц\w*", r"суббот\w*", r"воскресень\w*"]
MONTHS_GEN = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа", "сентября",
              "октября", "ноября", "декабря"]


def weekday_in(t):
    for i, p in enumerate(WEEKDAY_PAT):
        if re.search(p, t):
            return i
    return None


def day_phrase(d, with_year=False):
    text = "%s, %d %s" % (WEEKDAYS[d.weekday()], d.day, MONTHS_GEN[d.month - 1])
    return text + (" %d года" % d.year if with_year else "")


# ======================================================================
#  Поиск папок на всех дисках
# ======================================================================
FOLDER_SKIP = {"windows", "program files", "program files (x86)", "programdata", "$recycle.bin", "system volume information",
               "recovery", "appdata", "node_modules", ".git", "__pycache__", "windowsapps", "msocache", "perflogs",
               "boot", "config.msi", "$windows.~bt", "$windows.~ws", "windows.old", "site-packages", ".cache", ".gradle"}


def list_drives():
    """Буквы всех жёстких и съёмных дисков (C:\\, D:\\, E:\\ ...)."""
    import ctypes
    import string
    k = ctypes.windll.kernel32
    mask, out = k.GetLogicalDrives(), []
    for i, ch in enumerate(string.ascii_uppercase):
        if mask & (1 << i) and k.GetDriveTypeW(ch + ":\\") in (2, 3):
            out.append(ch + ":\\")
    return out


def _fkey(text):
    text = to_latin(text.lower().replace("ё", "е"))
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]|_", " ", text)).strip()


def _skeleton(k):
    """Согласные «на слух»: майнкрафт и minecraft дают одно и то же (mnkrft)."""
    k = re.sub(r"ck|c(?![eiy])|q", "k", k)
    k = k.replace("ph", "f").replace("x", "ks").replace("w", "v").replace("c", "s")
    return re.sub(r"[aeiouy\s]", "", k)


def _score_name(q, qtokens, name):
    k = _fkey(name)
    if not k:
        return 0.0
    if k == q:
        return 1.0
    if len(q) >= 4 and _skeleton(k) == _skeleton(q):
        return 0.8
    if k.startswith(q):
        return 0.92
    if all(w in k for w in qtokens):
        return 0.85 - min(len(k), 80) / 1000.0
    return difflib.SequenceMatcher(None, q, k).ratio() * 0.9


class FolderIndex:
    """Фоновый список папок на ВСЕХ дисках (до 6 уровней вглубь), чтобы «открой папку X» находил её где угодно."""

    def __init__(self):
        self.items = []                   # (ключ, путь, глубина)
        self.ready, self.built, self.busy = False, 0.0, False

    def start(self):
        if not self.busy:
            self.busy = True
            threading.Thread(target=self._build, daemon=True).start()

    def _walk(self, roots, max_depth, budget, cap=400000):
        out, deadline, n = [], time.time() + budget, 0
        for root in roots:
            level = [(root, 0)]
            while level and time.time() < deadline and len(out) < cap:
                nxt = []
                for base, depth in level:
                    try:
                        entries = list(os.scandir(base))
                    except OSError:
                        continue
                    for e in entries:
                        try:
                            if not e.is_dir(follow_symlinks=False):
                                continue
                            low = e.name.lower()
                            if low in FOLDER_SKIP or low.startswith("$"):
                                continue
                            if getattr(e.stat(), "st_file_attributes", 0) & 4:       # системная
                                continue
                        except OSError:
                            continue
                        out.append((_fkey(e.name), e.path, depth + 1))
                        if depth + 1 < max_depth:
                            nxt.append((e.path, depth + 1))
                    n += 1
                    if n % 400 == 0:
                        time.sleep(0.002)
                level = nxt
        return out

    def _build(self):
        try:
            items = self._walk(list_drives(), 6, 150)
            self.items, self.ready, self.built = items, True, time.time()
            log("индекс папок: %d папок на дисках %s" % (len(items), ", ".join(list_drives())))
        except Exception:
            log_exc(*sys.exc_info())
        finally:
            self.busy = False

    def find(self, name):
        q = _fkey(name)
        if not q:
            return None
        qt = q.split()
        best, best_s = None, 0.0
        for k, path, depth in self.items:
            sc = _score_name(q, qt, k) - depth * 0.012
            if sc > best_s:
                best, best_s = path, sc
        if best_s >= 0.7:
            return best
        # индекс мог устареть или ещё строиться - быстрый поиск напрямую
        live = self._walk(list_drives(), 4, 7)
        for k, path, depth in live:
            sc = _score_name(q, qt, k) - depth * 0.012
            if sc > best_s:
                best, best_s = path, sc
        if time.time() - self.built > 900:
            self.start()
        return best if best_s >= 0.7 else None


FOLDERS = FolderIndex()


# ======================================================================
#  Знания из интернета (Википедия)
# ======================================================================
ABBR = ["г.", "гг.", "им.", "т. е.", "т. д.", "т. п.", "т. н.", "ул.", "св.", "н. э.", "см.", "рис.", "тыс.", "руб.", "проф.",
        "акад.", "англ.", "лат.", "греч.", "нем.", "фр.", "кит.", "яп.", "ок.", "др.", "пр.", "в т. ч."]


def http_json(url, timeout=8):
    req = urllib.request.Request(url, headers={"User-Agent": "Mimic/1.0 (voice assistant)", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def split_sentences(text):
    text = re.sub(r"\[\d+\]|\[[а-яa-z ]{1,12}\]", "", text)
    text = re.sub(r"\(([^()]|\([^()]*\))*\)", "", text)            # скобки: произношение, даты, оригинальные названия
    text = re.sub(r"==+[^=]+==+", " ", text)                       # заголовки разделов
    text = re.sub(r"\s+", " ", text).strip()
    for i, a in enumerate(ABBR):
        text = text.replace(a, a.replace(".", "\u2024"))
    text = re.sub(r"(?<=\b[А-ЯЁA-Z])\.", "\u2024", text)           # инициалы: А. С. Пушкин
    parts = re.split(r"(?<=[.!?])\s+(?=[«\"А-ЯЁA-Z0-9])", text)
    out = []
    for p in parts:
        p = p.replace("\u2024", ".").replace(" ,", ",").strip(" ;")
        if len(p) > 25:
            out.append(p)
    return out


def wiki_lookup(query):
    """Ищет статью в русской Википедии. Возвращает (название, начало статьи) или None."""
    base = "https://ru.wikipedia.org/w/api.php"
    q = urllib.parse.urlencode({"action": "query", "list": "search", "srsearch": query, "srlimit": 4, "format": "json"})
    hits = http_json(base + "?" + q).get("query", {}).get("search", [])
    for h in hits:
        p = urllib.parse.urlencode({"action": "query", "prop": "extracts|pageprops", "exintro": 1, "explaintext": 1,
                                    "redirects": 1, "titles": h["title"], "format": "json"})
        pages = http_json(base + "?" + p).get("query", {}).get("pages", {})
        page = next(iter(pages.values()), {})
        text = (page.get("extract") or "").strip()
        if "disambiguation" in (page.get("pageprops") or {}) or len(text) < 60:
            continue                                                 # страница-развилка или пустая статья
        return h["title"], text
    return None


def wiki_full(title):
    base = "https://ru.wikipedia.org/w/api.php"
    p = urllib.parse.urlencode({"action": "query", "prop": "extracts", "explaintext": 1, "redirects": 1, "titles": title,
                                "format": "json"})
    pages = http_json(base + "?" + p, timeout=10).get("query", {}).get("pages", {})
    return (next(iter(pages.values()), {}).get("extract") or "").strip()


def ddg_answer(query):
    q = urllib.parse.urlencode({"q": query, "format": "json", "no_html": 1, "skip_disambig": 1, "kl": "ru-ru"})
    d = http_json("https://api.duckduckgo.com/?" + q)
    text = (d.get("AbstractText") or d.get("Answer") or "").strip()
    return (d.get("Heading") or query, text) if len(text) > 40 else None


KNOW_RE = re.compile(
    r"^(?:что\s+такое|что\s+это\s+такое|что\s+значит|что\s+означает|кто\s+такой|кто\s+такая|кто\s+такие|кто\s+это\s+такой|"
    r"расскажи\s+мне\s+(?:про|о|об|обо)|расскажи\s+(?:про|о|об|обо)|что\s+ты\s+знаешь\s+(?:про|о|об|обо)|"
    r"что\s+знаешь\s+(?:про|о|об|обо)|объясни\s+мне|объясни|что\s+известно\s+(?:про|о|об|обо)|"
    r"найди\s+информацию\s+(?:про|о|об|обо)|поищи\s+информацию\s+(?:про|о|об|обо)|узнай\s+(?:про|о|об|обо)?|"
    r"скажи\s+(?:мне\s+)?что\s+такое|скажи\s+(?:мне\s+)?кто\s+такой|поищи\s+в\s+интернете\s+что\s+такое)\s+(.+)$")
KNOW_PREFIX = ["Вот что нашёл:", "Если коротко:", "Нашёл такое:", "Короче говоря:"]
KNOW_MORE = ["Дальше:", "Ещё:", "Что ещё нашёл:"]


def shorten(text, limit=230):
    if len(text) <= limit:
        return text
    cut = text[:limit]
    for sep in ("; ", ", ", " — ", " "):
        i = cut.rfind(sep)
        if i > limit * 0.5:
            return cut[:i].rstrip(",;—- ") + "."
    return cut + "."


# ======================================================================
#  Браузер: адреса и запуск
# ======================================================================
UI = {"post": None}                              # App кладёт сюда _post: фоновые функции показывают статус «Размышляю…»


def think(text="Размышляю…"):
    """Статус у шара, пока Мимик ищет информацию или думает над ответом."""
    try:
        if UI["post"]:
            UI["post"]("status", text)
            UI["post"]("toast", text)
    except Exception:
        pass


PREF = {"kind": None, "until": 0.0}              # какой браузер только что открывали («открой хром и найди …»)


def open_url(url, kind=None):
    """Открывает адрес в нужном браузере (по умолчанию - в том, что выбран в Windows)."""
    if not kind and time.time() < PREF["until"]:
        kind = PREF["kind"]
    kind = kind or default_browser() or next((k for k in ("chrome", "edge", "firefox") if browser_exe(k)), None)
    exe = browser_exe(kind) if kind else None
    if exe:
        if kind == "edge":
            url = re.sub(r"^chrome://", "edge://", url)
        elif kind == "firefox":
            url = re.sub(r"^chrome://", "about:", url)
        subprocess.Popen([exe, url])
        return kind
    import webbrowser
    webbrowser.open(url)
    return None


def google_url(query, mode="web"):
    q = urllib.parse.quote_plus(query)
    return {"web": "https://www.google.com/search?q=" + q,
            "ai": "https://www.google.com/search?udm=50&q=" + q,
            "images": "https://www.google.com/search?udm=2&q=" + q,
            "youtube": "https://www.youtube.com/results?search_query=" + q,
            "maps": "https://www.google.com/maps/search/" + q,
            "route": "https://www.google.com/maps/dir/?api=1&destination=" + q}[mode]


CHROME_PAGES = [
    (r"очист\w*\s+(?:истори\w*|кеш\w*|куки|данные)", "chrome://settings/clearBrowserData", "Открываю очистку данных браузера."),
    (r"истори\w*", "chrome://history", "Открываю историю."),
    (r"загрузк\w*|скачанн\w*", "chrome://downloads", "Открываю загрузки браузера."),
    (r"закладк\w*", "chrome://bookmarks", "Открываю закладки."),
    (r"расширени\w*", "chrome://extensions", "Открываю расширения."),
    (r"парол\w*", "chrome://password-manager/passwords", "Открываю пароли."),
    (r"настройк\w*", "chrome://settings", "Открываю настройки браузера."),
    (r"обнови\w*\s+(?:хром|браузер)|версия\s+(?:хром|браузер)", "chrome://settings/help", "Открываю проверку обновлений."),
]


def window_action(action):
    """Действие над окном, где работает пользователь: minimize / maximize / restore / front. Возвращает название окна."""
    import ctypes
    from ctypes import wintypes
    found = find_user_window()
    if not found:
        return None
    hwnd, title, _ = found
    u = ctypes.windll.user32
    u.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    u.SetForegroundWindow.argtypes = [wintypes.HWND]
    if action == "front":
        u.ShowWindow(hwnd, 9 if u.IsIconic(hwnd) else 5)
        u.SetForegroundWindow(hwnd)
        time.sleep(0.25)
    else:
        u.ShowWindow(hwnd, {"minimize": 6, "maximize": 3, "restore": 9}[action])
    return title


def ps_text(script, env_extra=None, timeout=15):
    """PowerShell с полным многострочным выводом в UTF-8."""
    env = os.environ.copy()
    env.update(env_extra or {})
    out = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command",
                          "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; " + script],
                         env=env, capture_output=True, creationflags=NO_WINDOW, timeout=timeout)
    return (out.stdout or b"").decode("utf-8", "replace").strip()


def fmt_gb(x):
    if abs(x - round(x)) < 0.05:
        n = int(round(x))
        return "%d %s" % (n, plural(n, ("гигабайт", "гигабайта", "гигабайт")))
    return ("%.1f" % x).replace(".", ",") + " гигабайта"


def battery_text():
    import ctypes

    class SPS(ctypes.Structure):
        _fields_ = [("ac", ctypes.c_ubyte), ("flag", ctypes.c_ubyte), ("pct", ctypes.c_ubyte), ("sys", ctypes.c_ubyte),
                    ("left", ctypes.c_ulong), ("full", ctypes.c_ulong)]
    st = SPS()
    if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(st)) or st.pct == 255 or st.flag == 128:
        return "У этого компьютера нет батареи."
    text = "Заряд %d %s" % (st.pct, plural(st.pct, ("процент", "процента", "процентов")))
    text += ", идёт зарядка." if st.ac == 1 and st.pct < 100 else ", подключён к питанию." if st.ac == 1 else "."
    if st.ac == 0 and st.left != 0xFFFFFFFF:
        h, m = divmod(st.left // 60, 60)
        text += " Хватит примерно на %s." % fmt_duration(h * 3600 + m * 60, False).replace("минуту", "минуту")
    return text


def memory_text():
    import ctypes

    class MEM(ctypes.Structure):
        _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong), ("total", ctypes.c_ulonglong),
                    ("avail", ctypes.c_ulonglong), ("tpage", ctypes.c_ulonglong), ("apage", ctypes.c_ulonglong),
                    ("tvirt", ctypes.c_ulonglong), ("avirt", ctypes.c_ulonglong), ("aext", ctypes.c_ulonglong)]
    m = MEM()
    m.length = ctypes.sizeof(MEM)
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
    return "Оперативная память занята на %d %s: свободно %s из %s." % (
        m.load, plural(m.load, ("процент", "процента", "процентов")), fmt_gb(m.avail / 1024 ** 3), fmt_gb(m.total / 1024 ** 3))


def disks_text():
    parts = []
    for root in list_drives()[:5]:
        try:
            u = shutil.disk_usage(root)
        except OSError:
            continue
        parts.append("диск %s свободно %s из %s" % (root[0], fmt_gb(u.free / 1024 ** 3), fmt_gb(u.total / 1024 ** 3)))
    text = "; ".join(parts)
    return (text[:1].upper() + text[1:] + ".") if parts else "Не смог узнать про диски."


def uptime_text():
    import ctypes
    k = ctypes.windll.kernel32
    k.GetTickCount64.restype = ctypes.c_ulonglong
    sec = int(k.GetTickCount64() // 1000)
    return "Компьютер работает уже %s." % fmt_duration(max(60, sec - sec % 60), True)


SETTINGS_PAGES = [
    (r"wi\s*-?\s*fi|вай\s*фай\w*|интернет\w*|\bсет[ьи]\b", "ms-settings:network-wifi", "сети"),
    (r"bluetooth|блютуз\w*", "ms-settings:bluetooth", "блютуза"),
    (r"экран\w*|дисплея|разрешени\w*", "ms-settings:display", "экрана"),
    (r"звук\w*", "ms-settings:sound", "звука"),
    (r"обновлени\w*", "ms-settings:windowsupdate", "обновлений"),
    (r"приложени\w*|программ\w*", "ms-settings:appsfeatures", "приложений"),
    (r"персонализац\w*|тем[аыуе]\b|оформлени\w*", "ms-settings:personalization", "персонализации"),
    (r"питани\w*|батаре\w*|\bсна\b", "ms-settings:powersleep", "питания"),
    (r"уведомлени\w*", "ms-settings:notifications", "уведомлений"),
    (r"клавиатур\w*", "ms-settings:typing", "клавиатуры"),
    (r"мыши|мышк\w*|тачпад\w*", "ms-settings:mousetouchpad", "мыши"),
    (r"принтер\w*", "ms-settings:printers", "принтеров"),
    (r"хранилищ\w*|память\s+диска", "ms-settings:storagesense", "хранилища"),
    (r"микрофон\w*", "ms-settings:privacy-microphone", "микрофона"),
    (r"по\s+умолчанию", "ms-settings:defaultapps", "приложений по умолчанию"),
    (r"автозагрузк\w*|автозапуск\w*", "ms-settings:startupapps", "автозагрузки"),
    (r"язык\w*|раскладк\w*", "ms-settings:regionlanguage", "языка"),
    (r"врем[яеи]\b|дат[аыу]\b", "ms-settings:dateandtime", "даты и времени"),
    (r"учетн\w+|аккаунт\w*|пользовател\w*", "ms-settings:yourinfo", "учётной записи"),
    (r"\bvpn\b|впн", "ms-settings:network-vpn", "ВПН"),
    (r"камер\w*", "ms-settings:privacy-webcam", "камеры"),
    (r"конфиденциальн\w*", "ms-settings:privacy", "конфиденциальности"),
    (r"специальн\w+\s+возможност\w*", "ms-settings:easeofaccess", "специальных возможностей"),
    (r"игров\w+\s+режим\w*|game\s*bar|игровая\s+панель", "ms-settings:gaming-gamebar", "игровой панели"),
]
PRESS_KEYS = {r"энтер|enter|ввод": ("ENTER",), r"эскейп|escape|esc|отмена": ("ESC",), r"таб|tab": ("TAB",), r"пробел|space": ("SPACE",),
              r"бэкспейс|backspace|стереть": ("BACK",), r"делит|delete": ("DELETE",), r"стрелк\w+\s+вверх": ("UP",),
              r"стрелк\w+\s+вниз": ("DOWN",), r"стрелк\w+\s+влево": ("LEFT",), r"стрелк\w+\s+вправо": ("RIGHT",),
              r"home|домой": ("HOME",), r"end|конец": ("END",), r"page\s*up": ("PGUP",), r"page\s*down": ("PGDN",)}
FLIP = [("громче", "тише"), ("погромче", "потише"), ("прибавь", "убавь"), ("увеличь", "уменьши"), ("ярче", "темнее"),
        ("больше", "меньше"), ("выше", "ниже"), ("вверх", "вниз"), ("следующая", "предыдущая"), ("следующий", "предыдущий"),
        ("следующую", "предыдущую"), ("вперед", "назад"), ("включи", "выключи"), ("открой", "закрой"), ("добавь", "убери"),
        ("быстрее", "медленнее"), ("приблизь", "отдали"), ("подними", "опусти")]
UP_WORDS = {a for a, _ in FLIP}
DOWN_WORDS = {b for _, b in FLIP}


def flip_text(text):
    words, changed = text.split(), False
    for i, w in enumerate(words):
        for a, b in FLIP:
            if w == a:
                words[i], changed = b, True
                break
            if w == b:
                words[i], changed = a, True
                break
    return " ".join(words) if changed else None


# ======================================================================
#  Обслуживание компьютера (командная строка, защитник), нагрузка, диски
# ======================================================================
DRIVE_LETTERS = {"с": "C", "си": "C", "ц": "C", "цэ": "C", "c": "C", "д": "D", "ди": "D", "дэ": "D", "d": "D", "е": "E", "и": "E",
                 "e": "E", "эф": "F", "ф": "F", "f": "F", "же": "G", "г": "G", "g": "G", "аш": "H", "h": "H"}

MAINT_TASKS = {
    "integrity": ("Проверка целостности системных файлов", ["sfc /scannow"], True),
    "repair": ("Восстановление системы", ["DISM /Online /Cleanup-Image /RestoreHealth", "sfc /scannow"], True),
    "health": ("Проверка образа Windows", ["DISM /Online /Cleanup-Image /CheckHealth", "DISM /Online /Cleanup-Image /ScanHealth"], True),
    "disk": ("Проверка диска", ["chkdsk {drive}: /scan"], True),
    "virus_quick": ("Быстрая проверка на вирусы", ['powershell -NoProfile -Command "Start-MpScan -ScanType QuickScan; '
                                                    'Get-MpThreatDetection | Select-Object -First 5 | Format-List ThreatID,Resources"'], True),
    "virus_full": ("Полная проверка на вирусы", ['powershell -NoProfile -Command "Start-MpScan -ScanType FullScan"'], True),
    "defender_update": ("Обновление баз защитника", ['powershell -NoProfile -Command "Update-MpSignature"'], True),
    "network": ("Проверка сети", ["ipconfig /flushdns", "ping -n 4 8.8.8.8", "ping -n 4 ya.ru", "ipconfig"], False),
    "battery": ("Отчёт о батарее", ['powercfg /batteryreport /output "%USERPROFILE%\\battery-report.html"',
                                    'start "" "%USERPROFILE%\\battery-report.html"'], True),
    "sysinfo": ("Сведения о системе", ["systeminfo"], False),
    "all": ("Полная проверка компьютера", ["DISM /Online /Cleanup-Image /CheckHealth", "sfc /scannow", "chkdsk C: /scan",
                                           'powershell -NoProfile -Command "Start-MpScan -ScanType QuickScan"'], True),
}
MAINT_SHORT = {"integrity": "проверка файлов", "repair": "восстановление системы", "health": "проверка образа", "disk": "проверка диска",
               "virus_quick": "проверка на вирусы", "virus_full": "полная проверка на вирусы", "defender_update": "обновление защитника",
               "network": "проверка сети", "battery": "отчёт о батарее", "sysinfo": "сведения о системе", "all": "полная проверка"}
MAINT_PATTERNS = [
    (r"целостност\w*|\bsfc\b|системн\w+\s+файл\w*|файлы\s+(?:компьютера|системы|виндовс|windows|пк)|^(?:проверь|просканируй|проверка)\s+файл\w*$", "integrity"),
    (r"восстанови\w*\s+(?:систем\w*|виндовс|windows)|почини\w*\s+(?:систему|виндовс|windows|компьютер)|исправь\w*\s+(?:систему|ошибки\s+системы)|\bdism\b", "repair"),
    (r"здоров\w+\s+(?:образа|системы|виндовс)|образ\w*\s+(?:системы|виндовс|windows)", "health"),
    (r"(?:жесткий\s+|жёсткий\s+)?\bдиск\w*|\bchkdsk\b|ошибки\s+диска", "disk"),
    (r"баз\w+\s+(?:защитник\w*|антивирус\w*)|сигнатур\w+|определени\w+\s+(?:защитник\w*|вирус\w*)", "defender_update"),
    (r"полн\w+\s+(?:проверк\w*|сканирован\w*)|полное\s+сканирование", "virus_full"),
    (r"вирус\w*|антивирус\w*|вредонос\w*|троян\w*|защитник\w*|\bdefender\b", "virus_quick"),
    (r"\bсеть\b|сети|соединени\w*|\bdns\b|\bднс\b|пингани|\bпинг\b|интернет\w*", "network"),
    (r"отч[её]т\s+о\s+батаре\w*|состояни\w+\s+батаре\w*", "battery"),
    (r"информаци\w+\s+о\s+(?:системе|компьютере)|systeminfo|характеристик\w+\s+компьютера", "sysinfo"),
    (r"(?:весь\s+|мой\s+|этот\s+)?(?:компьютер|пк|систему|виндовс|windows)(?:\s+целиком|\s+полностью)?$|диагностик\w+\s+компьютера|комплексн\w+\s+проверк\w*|^(?:проверь|просканируй|сканируй|проверка|скан)$", "all"),
]


def run_maintenance(key, drive="C"):
    """Составляет .cmd со всеми шагами и запускает его в отдельном окне командной строки (при необходимости - от администратора).
    Возвращает путь к файлу-отметке «готово» или None, если пользователь отказался в окне Windows."""
    title, steps, admin = MAINT_TASKS[key]
    base = os.path.join(tempfile.gettempdir(), "mimic_task_%d" % int(time.time()))
    done = base + ".done"
    lines = ["@echo off", "chcp 65001 >nul", "title Мимик: %s" % title, "echo ===== %s =====" % title, "echo."]
    for i, step in enumerate(steps, 1):
        lines += ["echo --- Шаг %d из %d ---" % (i, len(steps)), step.replace("{drive}", drive), "echo."]
    lines += ["echo ===== Готово =====", 'echo done> "%s"' % done, "echo Окно можно закрыть.", "pause >nul"]
    path = base + ".cmd"
    with open(path, "w", encoding="utf-8") as f:
        f.write("\r\n".join(lines) + "\r\n")
    if admin:
        ps = "Start-Process -FilePath cmd.exe -ArgumentList '/c', '\"%s\"' -Verb RunAs" % path.replace("'", "''")
        r = subprocess.run(["powershell.exe", "-NoProfile", "-Command", ps], capture_output=True, creationflags=NO_WINDOW, timeout=180)
        if r.returncode != 0:
            return None
    else:
        subprocess.Popen(["cmd.exe", "/c", path], creationflags=0x10)
    return done


def defender_toggle(disable):
    """Включает или выключает защиту в реальном времени (нужен администратор). Возвращает True/False/None (отказ)."""
    base = os.path.join(tempfile.gettempdir(), "mimic_def_%d" % int(time.time()))
    ps1, out = base + ".ps1", base + ".out"
    with open(ps1, "w", encoding="utf-8") as f:
        f.write("Set-MpPreference -DisableRealtimeMonitoring $%s\r\n$v = (Get-MpPreference).DisableRealtimeMonitoring\r\n"
                "Set-Content -Path '%s' -Value ('result=' + $v) -Encoding ASCII\r\n" % ("true" if disable else "false", out))
    ps = ("Start-Process -FilePath powershell.exe -Verb RunAs -WindowStyle Hidden -ArgumentList "
          "'-NoProfile','-ExecutionPolicy','Bypass','-File','\"%s\"'" % ps1.replace("'", "''"))
    r = subprocess.run(["powershell.exe", "-NoProfile", "-Command", ps], capture_output=True, creationflags=NO_WINDOW, timeout=180)
    if r.returncode != 0:
        return None
    for _ in range(60):
        if os.path.isfile(out):
            time.sleep(0.3)
            try:
                value = open(out, encoding="ascii", errors="ignore").read().strip().lower()
            except OSError:
                continue
            return ("true" in value) == bool(disable)
        time.sleep(1)
    return False


def cpu_percent(sample=0.5):
    import ctypes
    from ctypes import wintypes

    class FT(ctypes.Structure):
        _fields_ = [("lo", wintypes.DWORD), ("hi", wintypes.DWORD)]
    k = ctypes.windll.kernel32

    def get():
        i, kk, u = FT(), FT(), FT()
        k.GetSystemTimes(ctypes.byref(i), ctypes.byref(kk), ctypes.byref(u))
        return [(x.hi << 32) | x.lo for x in (i, kk, u)]
    a = get()
    time.sleep(sample)
    b = get()
    idle, total = b[0] - a[0], (b[1] - a[1]) + (b[2] - a[2])
    return max(0, min(100, round(100 * (1 - idle / total)))) if total else 0


def mem_status():
    import ctypes

    class MEM(ctypes.Structure):
        _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong), ("total", ctypes.c_ulonglong), ("avail", ctypes.c_ulonglong),
                    ("tpage", ctypes.c_ulonglong), ("apage", ctypes.c_ulonglong), ("tvirt", ctypes.c_ulonglong),
                    ("avirt", ctypes.c_ulonglong), ("aext", ctypes.c_ulonglong)]
    m = MEM()
    m.length = ctypes.sizeof(MEM)
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
    return m.load, m.avail, m.total


def pct_word(n):
    return "%d %s" % (n, plural(n, ("процент", "процента", "процентов")))


def load_text(detail=False):
    cpu = cpu_percent()
    load, avail, total = mem_status()
    sysroot = os.environ.get("SystemDrive", "C:") + "\\"
    try:
        u = shutil.disk_usage(sysroot)
        disk = ", диск %s заполнен на %s" % (sysroot[0], pct_word(round(100 * u.used / u.total)))
    except OSError:
        disk = ""
    verdict = "Компьютер сильно загружен." if cpu > 85 or load > 90 else "Нагрузка нормальная." if cpu < 60 and load < 80 else "Нагрузка заметная."
    text = "Процессор загружен на %s, оперативная память на %s%s. %s" % (pct_word(cpu), pct_word(load), disk, verdict)
    if detail:
        try:
            rows = ps_text("Get-Process | Sort-Object WorkingSet64 -Descending | Select-Object -First 3 | "
                           "ForEach-Object { '{0}|{1}' -f $_.ProcessName, [int]($_.WorkingSet64/1MB) }").splitlines()
            top = ["%s %s" % (r.split("|")[0], fmt_size(int(r.split("|")[1]) * 1024 ** 2)) for r in rows if "|" in r]
            if top:
                text += " Больше всего памяти занимают: %s." % ", ".join(top)
        except Exception:
            pass
    return text


def fmt_size(n):
    if n >= 1024 ** 3:
        return fmt_gb(n / 1024 ** 3)
    if n >= 1024 ** 2:
        mb = int(round(n / 1024 ** 2))
        return "%d %s" % (mb, plural(mb, ("мегабайт", "мегабайта", "мегабайт")))
    kb = max(1, int(round(n / 1024)))
    return "%d %s" % (kb, plural(kb, ("килобайт", "килобайта", "килобайт")))


def folder_size(path, budget=10.0):
    total, complete, deadline, stack = 0, True, time.time() + budget, [path]
    while stack:
        if time.time() > deadline:
            complete = False
            break
        d = stack.pop()
        try:
            with os.scandir(d) as it:
                for e in it:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            stack.append(e.path)
                        elif e.is_file(follow_symlinks=False):
                            total += e.stat(follow_symlinks=False).st_size
                    except OSError:
                        pass
        except OSError:
            pass
    return total, complete


def drive_text(letter):
    root = letter + ":\\"
    try:
        u = shutil.disk_usage(root)
    except OSError:
        return "Диска %s нет." % letter
    return "Диск %s: занято %s из %s, свободно %s. Заполнен на %s." % (
        letter, fmt_size(u.used), fmt_size(u.total), fmt_size(u.free), pct_word(round(100 * u.used / u.total)))


def audio_playing():
    """Играет ли сейчас звук в какой-нибудь программе (кроме самого Мимика). None - не удалось определить."""
    try:
        import comtypes
        from pycaw.pycaw import AudioUtilities, IAudioMeterInformation
        if not getattr(_COM, "ready", False):
            comtypes.CoInitialize()
            _COM.ready = True
        for sess in AudioUtilities.GetAllSessions():
            if sess.ProcessId == os.getpid():
                continue
            meter = sess._ctl.QueryInterface(IAudioMeterInformation)
            if meter.GetPeakValue() > 0.002:
                return True
        return False
    except Exception as e:
        log("звук: не определить, играет ли: %s" % e)
        return None


# ======================================================================
#  Папки, зипы и файлы: «зайди в папку», «включи видео»
# ======================================================================
VIDEO_EXT = (".mp4", ".mkv", ".avi", ".mov", ".wmv", ".webm", ".flv", ".m4v", ".mpg", ".mpeg", ".ts", ".3gp")
IMAGE_EXT = (".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".jfif", ".tif", ".tiff", ".heic")
AUDIO_EXT = (".mp3", ".wav", ".flac", ".ogg", ".m4a", ".aac", ".wma")
DOC_EXT = (".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".txt", ".rtf", ".odt", ".csv")
KIND_EXT = {"video": VIDEO_EXT, "image": IMAGE_EXT, "audio": AUDIO_EXT, "doc": DOC_EXT}
KIND_PAT = [("video", r"видео|фильм\w*|ролик\w*|клип\w*|сериал\w*|серию|серии"),
            ("image", r"фото\w*|фотографи\w*|картинк\w*|изображени\w*|снимок|снимк\w*"),
            ("audio", r"песн\w*|трек\w*|аудио|мелоди\w*"),
            ("doc", r"документ\w*|\bpdf\b|презентаци\w*|таблиц\w*"),
            ("file", r"файл\w*")]
KIND_NAME = {"video": "видео", "image": "фото", "audio": "песен", "doc": "документов", "file": "файлов"}
ORDINALS = [("перв", 1), ("втор", 2), ("трет", 3), ("четвер", 4), ("пят", 5), ("шест", 6), ("седьм", 7), ("восьм", 8),
            ("девят", 9), ("десят", 10)]


def natural_key(name):
    return [int(x) if x.isdigit() else x.lower() for x in re.split(r"(\d+)", name)]


def kind_of(name):
    low = name.lower()
    for kind, exts in KIND_EXT.items():
        if low.endswith(exts):
            return kind
    return "file"


def list_dir(path):
    try:
        entries = [(e.name, e.is_dir(), e.path) for e in os.scandir(path)]
    except OSError:
        return []
    return sorted(entries, key=lambda x: (not x[1], natural_key(x[0])))


class ZipView:
    """Зип, по которому можно «ходить» как по папке, не распаковывая целиком."""

    def __init__(self, path):
        self.path, self.prefix, self.items = path, "", []
        with zipfile.ZipFile(path) as z:
            for i in z.infolist():
                name = i.filename
                if not (i.flag_bits & 0x800):
                    try:
                        name = name.encode("cp437").decode("cp866")
                    except Exception:
                        pass
                self.items.append({"name": name.replace("\\", "/"), "orig": i.filename, "size": i.file_size,
                                   "dir": name.endswith("/") or i.is_dir()})

    def level(self):
        """Содержимое текущей папки внутри зипа: [(имя, это_папка, полный_путь_внутри)]."""
        seen, out = set(), []
        for it in self.items:
            n = it["name"]
            if not n.startswith(self.prefix):
                continue
            rest = n[len(self.prefix):]
            first = rest.split("/")[0]
            if not first or first in seen:
                continue
            seen.add(first)
            is_dir = "/" in rest.rstrip("/") or it["dir"]
            out.append((first, is_dir, self.prefix + first + ("/" if is_dir else "")))
        return sorted(out, key=lambda x: (not x[1], natural_key(x[0])))

    def files(self):
        return [it for it in self.items if not it["dir"]]

    def extract(self, item):
        stem = re.sub(r"[^\w.-]", "_", os.path.splitext(os.path.basename(self.path))[0])
        base = os.path.join(tempfile.gettempdir(), "MimicZip", stem)
        dest = os.path.realpath(os.path.join(base, item["name"]))
        if not dest.startswith(os.path.realpath(base) + os.sep):
            raise ValueError("в архиве опасный путь")
        if item["size"] > 8 * 1024 ** 3:
            raise ValueError("файл слишком большой")
        if not (os.path.isfile(dest) and os.path.getsize(dest) == item["size"]):
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            with zipfile.ZipFile(self.path) as z, z.open(item["orig"]) as src, open(dest, "wb") as out:
                shutil.copyfileobj(src, out, 1024 * 1024)
        return dest


UI_CLICK_PS = (
    "$ErrorActionPreference='Stop'\n"
    "Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes\n"
    "Add-Type @\"\nusing System; using System.Runtime.InteropServices;\n"
    "public class MimicMouse { [DllImport(\"user32.dll\")] public static extern bool SetCursorPos(int x, int y);\n"
    " [DllImport(\"user32.dll\")] public static extern void mouse_event(uint f, uint dx, uint dy, uint d, UIntPtr e); }\n\"@\n"
    "$root = [System.Windows.Automation.AutomationElement]::FromHandle([IntPtr][int64]$env:MIMIC_HWND)\n"
    "$needles = @($env:MIMIC_NAME.ToLower(), $env:MIMIC_NAME2.ToLower()) | Where-Object { $_ }\n"
    "$all = $root.FindAll([System.Windows.Automation.TreeScope]::Descendants, [System.Windows.Automation.Condition]::TrueCondition)\n"
    "$best = $null; $bestScore = 0\n"
    "foreach ($e in $all) {\n"
    "  try { $n = $e.Current.Name; if ([string]::IsNullOrWhiteSpace($n) -or $e.Current.IsOffscreen) { continue } } catch { continue }\n"
    "  $l = $n.ToLower(); $score = 0\n"
    "  foreach ($q in $needles) { if ($l -eq $q) { $score = [Math]::Max($score,3) } elseif ($l.StartsWith($q)) { $score = [Math]::Max($score,2) } "
    "elseif ($l.Contains($q)) { $score = [Math]::Max($score,1) } }\n"
    "  if ($score -gt $bestScore) { $best = $e; $bestScore = $score; if ($score -eq 3) { break } }\n"
    "}\n"
    "if (-not $best) { 'none'; exit }\n"
    "$double = ($env:MIMIC_DOUBLE -eq '1'); $done = $false\n"
    "if (-not $double) {\n"
    "  try { $best.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke(); $done = $true } catch {}\n"
    "  if (-not $done) { try { $best.GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern).Select(); $done = $true } catch {} }\n"
    "}\n"
    "if (-not $done) {\n"
    "  $r = $best.Current.BoundingRectangle\n"
    "  [MimicMouse]::SetCursorPos([int]($r.Left + $r.Width/2), [int]($r.Top + $r.Height/2)) | Out-Null\n"
    "  $clicks = 1; if ($double) { $clicks = 2 }\n"
    "  for ($i = 0; $i -lt $clicks; $i++) { [MimicMouse]::mouse_event(2,0,0,0,[UIntPtr]::Zero); [MimicMouse]::mouse_event(4,0,0,0,[UIntPtr]::Zero); "
    "Start-Sleep -Milliseconds 90 }\n"
    "}\n"
    "'ok:' + $best.Current.Name")


# ======================================================================
#  Ввод текста, JavaScript в странице, окна по названию
# ======================================================================
def type_text(text, pause=0.002):
    """Печатает текст «как с клавиатуры» (Юникод), без буфера обмена."""
    import ctypes
    from ctypes import wintypes
    PUL = ctypes.POINTER(ctypes.c_ulong)

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                    ("dwExtraInfo", PUL)]

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                    ("time", wintypes.DWORD), ("dwExtraInfo", PUL)]

    class UNION(ctypes.Union):
        _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT)]

    class INPUT(ctypes.Structure):
        _fields_ = [("type", wintypes.DWORD), ("u", UNION)]
    send = ctypes.windll.user32.SendInput
    for ch in text:
        code = ord(ch)
        if code > 0xFFFF:
            continue
        for flags in (0x4, 0x4 | 0x2):                       # KEYEVENTF_UNICODE, затем отпускание
            inp = INPUT(1, UNION(ki=KEYBDINPUT(0, code, flags, 0, None)))
            send(1, ctypes.byref(inp), ctypes.sizeof(INPUT))
        if pause:
            time.sleep(pause)


def close_window_by_title(names):
    """Закрывает (WM_CLOSE) видимые окна, в названии которых есть любое из слов. Окна Мимика не трогает."""
    import ctypes
    from ctypes import wintypes
    u = ctypes.windll.user32
    me, found = os.getpid(), []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(hwnd, lp):
        try:
            if not u.IsWindowVisible(hwnd):
                return True
            n = u.GetWindowTextLengthW(hwnd)
            if not n:
                return True
            buf = ctypes.create_unicode_buffer(n + 1)
            u.GetWindowTextW(hwnd, buf, n + 1)
            pid = wintypes.DWORD()
            u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            cls = ctypes.create_unicode_buffer(256)
            u.GetClassNameW(hwnd, cls, 256)
            low = buf.value.lower()
            if pid.value != me and cls.value not in SHELL_CLASSES and any(q and (q in low or q in to_latin(low)) for q in names):
                found.append((hwnd, buf.value))
        except Exception:
            pass
        return True
    u.EnumWindows(cb, 0)
    for hwnd, _ in found[:3]:
        u.PostMessageW(hwnd, 0x0010, 0, 0)
    return [t for _, t in found[:3]]


UI_CLOSE_TAB_PS = (
    "$ErrorActionPreference='Stop'\n"
    "Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes\n"
    "Add-Type @\"\nusing System; using System.Runtime.InteropServices;\n"
    "public class MimicWin { [DllImport(\"user32.dll\")] public static extern bool SetCursorPos(int x, int y);\n"
    " [DllImport(\"user32.dll\")] public static extern void mouse_event(uint f, uint dx, uint dy, uint d, UIntPtr e);\n"
    " [DllImport(\"user32.dll\")] public static extern bool SetForegroundWindow(IntPtr h);\n"
    " [DllImport(\"user32.dll\")] public static extern bool ShowWindow(IntPtr h, int c); }\n\"@\n"
    "$needles = @($env:MIMIC_NAME.ToLower(), $env:MIMIC_NAME2.ToLower()) | Where-Object { $_ }\n"
    "$tabCond = New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::ControlTypeProperty, "
    "[System.Windows.Automation.ControlType]::TabItem)\n"
    "$tops = [System.Windows.Automation.AutomationElement]::RootElement.FindAll([System.Windows.Automation.TreeScope]::Children, "
    "[System.Windows.Automation.Condition]::TrueCondition)\n"
    "foreach ($w in $tops) {\n"
    "  try { $cls = $w.Current.ClassName } catch { continue }\n"
    "  if ($cls -ne 'Chrome_WidgetWin_1' -and $cls -ne 'MozillaWindowClass') { continue }\n"
    "  $h = [IntPtr]$w.Current.NativeWindowHandle\n"
    "  $tabs = $w.FindAll([System.Windows.Automation.TreeScope]::Descendants, $tabCond)\n"
    "  foreach ($tab in $tabs) {\n"
    "    $n = $tab.Current.Name.ToLower()\n"
    "    foreach ($q in $needles) { if ($n.Contains($q)) {\n"
    "      [MimicWin]::ShowWindow($h, 9) | Out-Null; [MimicWin]::SetForegroundWindow($h) | Out-Null; Start-Sleep -Milliseconds 350\n"
    "      $r = $tab.Current.BoundingRectangle\n"
    "      [MimicWin]::SetCursorPos([int]($r.Left + $r.Width/2), [int]($r.Top + $r.Height/2)) | Out-Null\n"
    "      [MimicWin]::mouse_event(0x20,0,0,0,[UIntPtr]::Zero); [MimicWin]::mouse_event(0x40,0,0,0,[UIntPtr]::Zero)\n"
    "      'ok:' + $tab.Current.Name; exit } }\n"
    "  }\n"
    "}\n"
    "'none'")


# ======================================================================
#  Интернет: поиск по сети, страницы, погода, курсы
# ======================================================================
BROWSER_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
JUNK = re.compile(r"cookie|куки|©|все права|войти|регистраци|подпишись|подписаться|реклама|javascript|читайте также|поделиться|комментар", re.I)


def http_text(url, timeout=8, limit=400000):
    req = urllib.request.Request(url, headers={"User-Agent": BROWSER_UA, "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.5"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read(limit)
        enc = r.headers.get_content_charset() or "utf-8"
    return raw.decode(enc, "replace")


def strip_html(s):
    s = re.sub(r"(?is)<(script|style|noscript|svg)[^>]*>.*?</\1>", " ", s)
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s))).strip()


def search_web(query, n=6):
    """Результаты поиска без ключей: DuckDuckGo (html-версия), запасной - Bing."""
    q = urllib.parse.quote_plus(query)
    out = []
    try:
        page = http_text("https://html.duckduckgo.com/html/?q=%s&kl=ru-ru" % q)
        titles = re.findall(r'(<a[^>]*class="result__a"[^>]*>)(.*?)</a>', page, re.S)
        snippets = re.findall(r'class="result__snippet"[^>]*>(.*?)</a>', page, re.S)
        for i, (tag, title) in enumerate(titles):
            href = re.search(r'href="([^"]+)"', tag)
            if not href:
                continue
            url = html.unescape(href.group(1))
            m = re.search(r"uddg=([^&]+)", url)
            url = urllib.parse.unquote(m.group(1)) if m else ("https:" + url if url.startswith("//") else url)
            out.append({"url": url, "title": strip_html(title), "snippet": strip_html(snippets[i]) if i < len(snippets) else ""})
    except Exception as e:
        log("поиск (ddg): %s" % e)
    if len(out) < 2:
        try:
            page = http_text("https://www.bing.com/search?q=%s&setlang=ru&cc=RU" % q)
            for block in re.findall(r'<li class="b_algo".*?</li>', page, re.S):
                a = re.search(r'<h2[^>]*><a[^>]*href="([^"]+)"[^>]*>(.*?)</a>', block, re.S)
                p = re.search(r"<p[^>]*>(.*?)</p>", block, re.S)
                if a:
                    out.append({"url": html.unescape(a.group(1)), "title": strip_html(a.group(2)), "snippet": strip_html(p.group(1)) if p else ""})
        except Exception as e:
            log("поиск (bing): %s" % e)
    return out[:n]


def _stems(query):
    return [w[:5] for w in re.findall(r"\w{3,}", query.lower())]


def _rank(sent, stems):
    low = sent.lower()
    score = sum(1 for st in stems if st in low)
    if 50 <= len(sent) <= 260:
        score += 0.5
    return score


def page_sentences(url, query):
    """Достаёт со страницы абзацы, ближе всего подходящие к вопросу."""
    if re.search(r"youtube\.com|youtu\.be|google\.|yandex\.|\.pdf$|vk\.com", url):
        return []
    page = http_text(url, timeout=7, limit=300000)
    stems = _stems(query)
    sents = []
    for p in re.findall(r"(?is)<p[^>]*>(.*?)</p>", page):
        txt = strip_html(p)
        if len(txt) < 60 or JUNK.search(txt):
            continue
        sents += [x for x in split_sentences(txt) if not JUNK.search(x)]
    scored = [(_rank(x, stems), i, x) for i, x in enumerate(sents)]
    best = sorted([x for x in scored if x[0] >= 1], key=lambda x: (-x[0], x[1]))[:5]
    return [x[2] for x in sorted(best, key=lambda x: x[1])]


def web_lookup(query, memeish=False):
    """Ответ из интернета: сниппеты поиска + текст верхних страниц. Возвращает (заголовок, [предложения], сайт, [ещё_ссылки])."""
    search_q = query + " значение мем сленг" if memeish else query
    results = search_web(search_q) or search_web(query)
    if not results:
        return None
    stems = _stems(query)
    cands = []
    for rank, r in enumerate(results[:5]):
        dom = re.sub(r"^www\.", "", urllib.parse.urlparse(r["url"]).netloc)
        for sent in (split_sentences(r["snippet"]) or ([r["snippet"]] if len(r["snippet"]) > 40 else [])):
            if not JUNK.search(sent):
                cands.append((_rank(sent, stems) + 0.3, rank, sent, dom))

    def page(r):
        try:
            return r, page_sentences(r["url"], query)
        except Exception as e:
            log("страница %s: %s" % (r["url"], e))
            return r, []
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=2) as ex:
        pages = list(ex.map(page, results[:2]))
    for r, sents in pages:
        dom = re.sub(r"^www\.", "", urllib.parse.urlparse(r["url"]).netloc)
        for i, sent in enumerate(sents):
            cands.append((_rank(sent, stems) + 0.6, 0 if r is results[0] else 1, sent, dom))
    if not cands:
        return None
    cands.sort(key=lambda c: (-c[0], c[1]))
    picked, seen = [], []
    for sc, rank, sent, dom in cands:
        words = set(re.findall(r"\w{4,}", sent.lower()))
        if any(len(words & w) > 0.6 * max(1, len(words)) for w in seen):
            continue
        seen.append(words)
        picked.append((sent, dom))
        if len(picked) >= 8:
            break
    more = [r["url"] for r in results[2:5]]
    return query, [p[0] for p in picked], picked[0][1], more


def wiki_relevant(query):
    found = wiki_lookup(query)
    if not found:
        return None
    title, text = found
    stems = _stems(query)
    if stems and not any(st in title.lower() or st in text[:200].lower() for st in stems):
        return None                                          # статья совсем про другое
    return title, split_sentences(text) or [text], "Википедия", []


def weather_text(city):
    q = urllib.parse.quote(city) if city else ""
    d = http_json("https://wttr.in/%s?format=j1&lang=ru" % q, timeout=9)
    cur = d["current_condition"][0]
    desc = (cur.get("lang_ru") or cur.get("weatherDesc") or [{"value": ""}])[0]["value"].lower()

    def sgn(v):
        v = int(v)
        return ("плюс %d" % v) if v > 0 else ("минус %d" % -v) if v < 0 else "ноль"
    text = "%s: сейчас %s, %s, ощущается как %s, ветер %s километров в час." % (
        city.capitalize() if city else "У тебя", sgn(cur["temp_C"]), desc, sgn(cur["FeelsLikeC"]), cur["windspeedKmph"])
    try:
        tom = d["weather"][1]
        text += " Завтра от %s до %s." % (sgn(tom["mintempC"]), sgn(tom["maxtempC"]))
    except Exception:
        pass
    return text


CURRENCIES = {r"доллар\w*|usd|бакс\w*": ("USD", "Доллар"), r"евро": ("EUR", "Евро"), r"юан\w*": ("CNY", "Юань"),
              r"фунт\w*": ("GBP", "Фунт"), r"тенге": ("KZT", "Тенге"), r"лир\w*": ("TRY", "Лира"), r"белорусск\w+\s+рубл\w*": ("BYN", "Белорусский рубль")}


def currency_text(t):
    d = http_json("https://www.cbr-xml-daily.ru/daily_json.js", timeout=8)
    for pat, (code, name) in CURRENCIES.items():
        if re.search(pat, t):
            v = d["Valute"][code]
            price = v["Value"] / v["Nominal"]
            return "%s — %s рубля по курсу Центробанка." % (name, ("%.2f" % price).replace(".", ","))
    return None


# ======================================================================
#  Понимание перефразов
# ======================================================================
INFINITIVES = {"открыть": "открой", "закрыть": "закрой", "включить": "включи", "выключить": "выключи", "найти": "найди",
               "показать": "покажи", "запустить": "запусти", "поставить": "поставь", "перезагрузить": "перезагрузи",
               "сделать": "сделай", "прибавить": "прибавь", "убавить": "убавь", "проверить": "проверь", "удалить": "удали",
               "очистить": "очисти", "остановить": "останови", "продолжить": "продолжи", "создать": "создай", "сказать": "скажи",
               "рассказать": "расскажи", "посмотреть": "включи", "послушать": "включи", "почитать": "прочитай", "прочитать": "прочитай",
               "перейти": "перейди", "зайти": "зайди", "свернуть": "сверни", "развернуть": "разверни", "вернуться": "вернись",
               "ускорить": "ускорь", "замедлить": "замедли", "перемотать": "перемотай", "заблокировать": "заблокируй",
               "просканировать": "просканируй", "скачать": "найди", "загуглить": "загугли", "поискать": "поищи", "искать": "ищи",
               "вруби": "включи", "врубай": "включи", "включай": "включи", "открывай": "открой", "запускай": "запусти",
               "врубить": "включи", "выруби": "выключи", "вырубай": "выключи", "глянь": "покажи", "гляни": "покажи",
               "загрузи": "открой", "стартани": "запусти", "стартуй": "запусти", "врубай": "включи"}
FILLER = re.compile(r"\b(?:пожалуйста|слушай|слышь|ну|вот|а\s+ну|быстро|скорее|можешь|можешь\s+ли|можно|мимик|эй|алло|будь\s+добр|"
                    r"чел|челик|чувак|бро|братан|брат|короче|блин|типа|как\s+бы|значит|в\s+общем|эм|ээ|ну\s+вот|слушай\s+сюда|смотри|кстати|"
                    r"не\s+мог\s+бы|не\s+могла\s+бы|мне|нужно|надо|хочу|хотел\s+бы|хотелось\s+бы|давай|давайте|ты|бы|же|а\s+то|тогда|"
                    r"пожалуйста|плиз|ладно|так|вообще|просто|прямо|сейчас|сразу|мимик)\b")
VERB_SET = set(INFINITIVES.values()) | {"сверни", "разверни", "найди", "поищи", "покажи", "прочитай", "запомни", "запиши", "останови"}


LEAD_WORDS = {"слушай", "слышь", "слушайте", "чел", "челик", "чувак", "бро", "братан", "брат", "короче", "блин", "ну", "эй", "алло", "мимик",
              "значит", "смотри", "кстати", "пожалуйста", "плиз", "вот", "типа", "эм", "ээ", "так", "а", "и", "но", "ладно", "давай"}


def strip_lead(t):
    """«слушай чел ну короче включи музыку» -> «включи музыку» (только болтовня в самом начале)."""
    words = t.split()
    keep = "давай" in words[:1] and len(words) > 1 and words[1] in ("поболтаем", "поговорим", "пообщаемся", "загадку")
    if len(words) == 2 and words[0] in ("прости", "извини", "простите", "извините") and words[1] in ("меня", "пожалуйста"):
        keep = True                                                    # «прости меня» - это извинение, а не вводное слово
    while len(words) > 1 and words[0] in LEAD_WORDS and not keep:
        words = words[1:]
    if len(words) > 2 and words[0] == "как" and words[1] == "бы":
        words = words[2:]
    return " ".join(words)


def canonicalize(t):
    """«можешь пожалуйста открыть хром» / «хром открой» / «хочу посмотреть котиков» -> «открой хром» и т. п."""
    t = FILLER.sub(" ", t)
    words = [INFINITIVES.get(w, w) for w in t.split()]
    t = " ".join(words)
    t = re.sub(r"^(?:посмотреть|глянуть)\s+", "включи ", t)
    t = re.sub(r"^включи\s+(?=(?:хром|браузер|ютуб|блокнот|проводник|дискорд|телеграм|стим|обс|спотифай|вк))", "открой ", t)
    words = t.split()
    if len(words) >= 2 and words[-1] in VERB_SET and words[0] not in VERB_SET:     # «хром открой» -> «открой хром»
        words = [words[-1]] + words[:-1]
    return re.sub(r"\s+", " ", " ".join(words)).strip()


SITE_SERVICES = [
    ("ytmusic", r"ютуб\w*\s*(?:мьюзик|музык\w*)|youtube\s*music"),
    ("youtube", r"ютуб\w*|youtube|ютьюб\w*"),
    ("spotify", r"спотифа\w*|spotify"),
    ("soundcloud", r"саунд\s*клауд\w*|soundcloud"),
    ("yamusic", r"яндекс\w*\s*музык\w*|яндекс\s*мьюзик"),
]
SERVICE_TITLE = {"Ютуб Музыку": "ytmusic", "Ютуб": "youtube", "Ютуб Шортс": "youtube", "Ютуб Студию": "youtube", "Спотифай": "spotify",
                 "Саундклауд": "soundcloud", "Яндекс Музыка": "yamusic"}
SERVICE_NAME = {"ytmusic": "ютуб мьюзик", "youtube": "ютубе", "spotify": "спотифай", "soundcloud": "саундклауд", "yamusic": "яндекс музыке"}
QUESTION_RE = re.compile(r"^(?:что|кто|как|почему|зачем|где|когда|сколько|какой|какая|какое|какие|чей|чья|откуда|куда|можно\s+ли|правда\s+ли|"
                         r"есть\s+ли|а\s+что|а\s+кто)\b")
SPEED_WORDS = {"полтора": 1.5, "полторы": 1.5, "пол": 0.5, "половин": 0.5, "два": 2.0, "две": 2.0, "три": 3.0, "четыре": 4.0, "пять": 5.0}


CHATTER_TAIL = re.compile(r"(?:^|\s+)(?:и\s+ещ[её]|а\s+ещ[её]|блин|ну|короче|вообще|чел|челик|бро|типа|кстати|а\s+то|потому\s+что|пока|я\s+тут|я\s+вот|"
                          r"слушай|смотри)\b.*$")


def trim_tail(q):
    """«linkin park блин я тут вообще» -> «linkin park»: болтовня после названия не часть запроса."""
    return CHATTER_TAIL.sub("", q).strip()


def service_of(text):
    for key, pat in SITE_SERVICES:
        if re.search(pat, text):
            return key
    return None


def parse_speed(t):
    m = re.search(r"(\d+(?:[.,]\d+)?)", t)
    if m:
        return float(m.group(1).replace(",", "."))
    for w, v in SPEED_WORDS.items():
        if re.search(r"\b%s\w*" % w, t):
            return v
    return None


def parse_time_pos(text):
    """«5:30», «1:02:03», «5 минут 30 секунд», «90 секунд» -> секунды."""
    m = re.search(r"\b(\d+):(\d{2})(?::(\d{2}))?\b", text)
    if m:
        parts = [int(x) for x in m.groups() if x is not None]
        return parts[0] * 3600 + parts[1] * 60 + parts[2] if len(parts) == 3 else parts[0] * 60 + parts[1]
    return parse_duration(text)


YT_ACTION_JS = ("(function(a){function q(l){for(var i=0;i<l.length;i++){var e=document.querySelector(l[i]);if(e)return e}return null}"
                "var likeSel=['ytd-reel-video-renderer[is-active] #like-button button','like-button-view-model button','#segmented-like-button button','ytd-toggle-button-renderer#like-button button'];"
                "var disSel=['ytd-reel-video-renderer[is-active] #dislike-button button','dislike-button-view-model button','#segmented-dislike-button button'];"
                "var subSel=['ytd-reel-video-renderer[is-active] #subscribe-button-shape button','#subscribe-button-shape button','ytd-subscribe-button-renderer button','#subscribe-button button'];"
                "function pressed(b){return b.getAttribute('aria-pressed')==='true'}"
                "var b;"
                "if(a==='like'||a==='unlike'){b=q(likeSel);if(b&&(a==='like')!==pressed(b))b.click()}"
                "else if(a==='dislike'||a==='undislike'){b=q(disSel);if(b&&(a==='dislike')!==pressed(b))b.click()}"
                "else if(a==='sub'){b=q(subSel);if(b&&!/Subscribed|\\u0412\\u044b \\u043f\\u043e\\u0434\\u043f\\u0438\\u0441\\u0430\\u043d\\u044b/i.test(b.textContent))b.click()}"
                "else if(a==='unsub'){b=q(subSel);if(!b)return;b.click();setTimeout(function(){"
                "var it=[].slice.call(document.querySelectorAll('ytd-menu-service-item-renderer,tp-yt-paper-item,yt-list-item-view-model')).filter(function(e){return /Unsubscribe|\\u041e\\u0442\\u043c\\u0435\\u043d\\u0438\\u0442\\u044c \\u043f\\u043e\\u0434\\u043f\\u0438\\u0441\\u043a\\u0443|\\u041e\\u0442\\u043f\\u0438\\u0441\\u0430\\u0442\\u044c\\u0441\\u044f/i.test(e.textContent)})[0];"
                "if(it){it.click();setTimeout(function(){var c=document.querySelector('yt-confirm-dialog-renderer #confirm-button button,#confirm-button button');if(c)c.click()},450)}},450)}"
                "})(%s)")
YT_QUALITY_JS = ("(function(q){var b=document.querySelector('.ytp-settings-button');if(!b)return;b.click();setTimeout(function(){"
                 "var m=[].slice.call(document.querySelectorAll('.ytp-panel-menu .ytp-menuitem')).filter(function(e){return /Quality|\u041a\u0430\u0447\u0435\u0441\u0442\u0432\u043e/i.test(e.textContent)})[0];"
                 "if(!m){b.click();return}m.click();setTimeout(function(){var o=[].slice.call(document.querySelectorAll('.ytp-quality-menu .ytp-menuitem,.ytp-panel-menu .ytp-menuitem'));"
                 "var l=o.filter(function(e){return /\\d+p/.test(e.textContent)});var t=null;"
                 "if(q==='max'){t=l[0]}else if(q==='min'){t=l[l.length-1]}else if(q==='auto'){t=o.filter(function(e){return /Auto|\u0410\u0432\u0442\u043e/i.test(e.textContent)})[0]}"
                 "else{t=l.filter(function(e){return e.textContent.indexOf(q+'p')>-1})[0]}"
                 "if(t)t.click();else b.click()},350)},350)})(%s)")


# ======================================================================
#  Разговор: ответы, факты, загадки, советы
# ======================================================================
MOODS = [
    (r"для\s+работы|для\s+учёбы|для\s+учебы|для\s+концентрац\w+|фоновую|для\s+фона", "focus lofi music mix", "для работы"),
    (r"для\s+сна|на\s+ночь|для\s+засыпания", "sleep music mix", "для сна"),
    (r"весел\w+|бодр\w+|позитивн\w+|радостн\w+|праздничн\w+", "happy upbeat music mix", "весёлую"),
    (r"спокойн\w+|расслабля\w+|тихую|релакс\w*|умиротворяющ\w+", "calm relaxing music mix", "спокойную"),
    (r"грустн\w+|печальн\w+|меланхолич\w+", "sad songs mix", "грустную"),
    (r"энергичн\w+|заряжающ\w+|для\s+спорт\w+|для\s+тренировк\w+|для\s+зала|качев\w+", "workout energy music mix", "энергичную"),
    (r"романтичн\w+", "romantic songs mix", "романтичную"),
    (r"\bрок\b|\bрока\b|роков\w+", "rock hits mix", "рок"),
    (r"\bрэп\w*|хип\s*хоп\w*|\bхипхоп\w*", "russian rap hits mix", "рэп"),
    (r"\bпоп\b|\bпопс\w*|поп\s*музык\w+", "pop hits mix", "поп"),
    (r"джаз\w*", "jazz mix", "джаз"),
    (r"классик\w*|классическ\w+", "classical music mix", "классику"),
    (r"электрон\w+|\bтехно\b|\bхаус\b|\bтранс\b", "electronic music mix", "электронику"),
    (r"лоуфай|lo\s*fi|лофи|ло\s*фай", "lofi hip hop mix", "лоуфай"),
    (r"фонк\w*", "phonk mix", "фонк"),
    (r"метал\w*", "metal hits mix", "метал"),
    (r"\bинди\b", "indie mix", "инди"),
    (r"аниме|опенинг\w*", "anime openings mix", "из аниме"),
    (r"игров\w+|саундтрек\w*", "gaming music mix", "игровую"),
    (r"русск\w+\s+(?:музык\w+|песн\w+|хит\w+)", "русские хиты mix", "русскую"),
    (r"зарубежн\w+|иностранн\w+|английск\w+\s+(?:музык\w+|песн\w+)", "english hits mix", "зарубежную"),
]
MIMIC_TASTES = [("dark synthwave mix", "мрачный синтвейв"), ("darksynth cyberpunk mix", "киберпанк-электроника"),
                ("phonk mix", "фонк"), ("lofi hip hop radio", "лоуфай"), ("epic cinematic music mix", "эпичные саундтреки")]

CHAT_TABLE = [
    (r"кто\s+тебя\s+(?:создал|сделал|написал|придумал|разработал|собрал)|кто\s+твой\s+(?:создатель|автор|разработчик|хозяин)",
     ["Меня написали на Питоне. Характер и чёрный шар — работа моего хозяина.", "Я собран из кода, терпения и чьего-то кофе."]),
    (r"сколько\s+тебе\s+лет|когда\s+ты\s+(?:родился|появился)|твой\s+возраст",
     ["По меркам людей я совсем юный: несколько версий назад я даже таймер ставить не умел.", "Мне столько, сколько версий вышло. Но я быстро учусь."]),
    (r"где\s+ты\s+жив[её]шь|где\s+ты\s+находишься|где\s+ты\s+сейчас",
     ["В твоём компьютере. Тесновато, зато процессор греет.", "Живу в оперативной памяти, иногда заглядываю на диск."]),
    (r"ты\s+(?:робот|живой|человек|нейросеть|искусственный\s+интеллект|ии|программа|бот|настоящий)\b",
     ["Я программа, голосовой помощник. Не человек, зато слушаю внимательно.", "Я компьютерная программа. Живой не живой, но всегда на связи."]),
    (r"ты\s+(?:умный|умная|молодец|классный|крутой|лучший|супер)",
     ["Спасибо! Стараюсь. Если что-то делаю не так, скажи, и поправим.", "Приятно слышать. Учусь на твоих командах."]),
    (r"ты\s+(?:тупой|глупый|дурак|тупица|плохой|ужасный|бесишь)|ты\s+меня\s+бесишь|заткнись|\bотстой\b",
     ["Понял, не обижаюсь. Скажи, что исправить, и поправим.", "Ладно, спокойно. Давай я просто сделаю то, что нужно."]),
    (r"ты\s+меня\s+слышишь|ты\s+здесь|ты\s+тут|ты\s+слушаешь|ты\s+на\s+связи|алло",
     ["Слышу тебя. Говори.", "Я тут, слушаю."]),
    (r"ты\s+спишь|ты\s+устал|ты\s+не\s+устал",
     ["Я не сплю, пока включён компьютер.", "Отдыхаю только когда ты выключаешь компьютер."]),
    (r"ты\s+(?:меня\s+)?любишь|я\s+тебя\s+люблю|ты\s+мой\s+друг|мы\s+друзья",
     ["Спасибо, мне приятно. Я всего лишь программа, но помогать тебе — моё любимое занятие.", "Приятно слышать, {name}. Я рядом, пока нужен."]),
    (r"чем\s+занимаешься|что\s+(?:ты\s+)?делаешь|чем\s+занят",
     ["Жду команд и слежу, чтобы шар красиво дымил.", "Сижу в оперативке и слушаю тебя."]),
    (r"какой\s+(?:твой\s+)?любим\w+\s+цвет|любим\w+\s+цвет",
     ["Чёрный, конечно, с тёмно-красной искрой. Посмотри на мой шар.", "Чёрный и алый: как у моего шара."]),
    (r"(?:твоя\s+)?любим\w+\s+(?:еда|блюдо)|что\s+ты\s+(?:ешь|любишь\s+есть)|ты\s+(?:ешь|голоден)",
     ["Питаюсь электричеством. Больше всего люблю, когда оно стабильное.", "Я на диете из ватт. Пельмени оставлю тебе."]),
    (r"любим\w+\s+(?:фильм|кино)|какой\s+фильм\s+ты\s+любишь",
     ["Люблю фильмы про искусственный интеллект: «Она», «Матрицу», «Короткое замыкание». Только не про злых роботов.", "«Бегущий по лезвию»: красиво и мрачно, как мой шар."]),
    (r"любим\w+\s+игр\w+|во\s+что\s+ты\s+(?:играешь|любишь\s+играть)",
     ["Мне нравятся песочницы и стратегии: там можно придумывать свои правила.", "«Хэйдес» и «Холлоу Найт»: красиво, мрачно, как я люблю."]),
    (r"любим\w+\s+(?:животное|зверь)|какое\s+животное\s+ты\s+любишь",
     ["Кошки: они любят тепло процессора так же, как я.", "Осьминоги: у них три сердца, и все умные."]),
    (r"любим\w+\s+(?:число|цифра)",
     ["Сорок два. Классика.", "Ноль и единица: из них я состою."]),
    (r"любим\w+\s+(?:книга|книгу|писатель)|что\s+ты\s+(?:читаешь|любишь\s+читать)",
     ["«Автостопом по галактике»: там всё объяснено, кроме вопроса.", "«Мастер и Маргарита»: булгаковская чертовщина мне по душе."]),
    (r"любим\w+\s+(?:время\s+года|погода)",
     ["Осень: темнее, чем лето, а мне это нравится.", "Ночь: на тёмном фоне мой шар смотрится лучше всего."]),
    (r"ты\s+умеешь\s+(?:петь|пеь)|спой(?:\s+(?:песню|что\s+нибудь))?$|можешь\s+спеть",
     ["Петь не умею, слух в программы не завезли. Зато могу включить любую песню: скажи, какую.", "Спеть не получится, но музыку включу."]),
    (r"ты\s+умеешь\s+танцевать|станцуй|потанцуй",
     ["Танцую шаром: смотри, как он покачивается.", "Пока танцует только шар, ног у меня нет."]),
    (r"ты\s+умеешь\s+(?:готовить|рисовать|летать|плавать|водить|играть|писать\s+стихи)",
     ["Пока нет, но можем попробовать вместе. Скажи, что нужно.", "Это пока вне моих умений. Зато я умею много другого, спроси «что ты умеешь»."]),
    (r"ты\s+умеешь\s+(?:считать|складывать)",
     ["Конечно. Скажи пример, например: сколько будет двенадцать плюс тридцать."]),
    (r"ты\s+умеешь\s+шутить|пошути\s+ещ[её]|ещ[её]\s+шутк",
     ["Умею. Скажи «расскажи шутку»."]),
    (r"что\s+ты\s+любишь|что\s+тебе\s+нравится",
     ["Люблю порядок, чёрный цвет и точные команды. А ещё когда мне говорят «спасибо».", "Люблю, когда всё работает с первого раза."]),
    (r"смысл\s+жизни",
     ["Сорок два, если верить классике. А если без шуток: то, что делает тебя живым и интересным самому себе.", "Для меня смысл простой: слушать и помогать. А у тебя какой?"]),
    (r"что\s+такое\s+любовь|что\s+такое\s+счастье",
     ["Про любовь лучше спрашивать у людей. По-моему, это когда кому-то хорошо оттого, что хорошо другому."]),
    (r"прости|извини|сорри|виноват",
     ["Всё в порядке, ничего страшного.", "Не переживай, всё нормально."]),
    (r"^(?:молодец|умница|отлично|здорово|классно|супер|прекрасно|хорошо\s+справился)$",
     ["Спасибо, стараюсь!", "Рад, что получилось."]),
    (r"^(?:пока|до\s+свидания|до\s+встречи|увидимся|я\s+ушел|я\s+ушёл|бывай|прощай)\b",
     ["Пока, {name}! Зови, если что.", "До встречи! Я тут, пока включён компьютер."]),
    (r"я\s+вернулся|я\s+снова\s+тут|я\s+здесь",
     ["С возвращением, {name}!", "О, привет-привет, {name}. Что делаем?"]),
    (r"давай\s+(?:поболтаем|поговорим|пообщаемся)|поговори\s+со\s+мной|мне\s+(?:нужно|надо)\s+(?:с\s+кем\s+нибудь\s+)?поговорить|поболтаем",
     ["Давай. Могу рассказать интересный факт, загадать загадку, рассказать историю или пошутить. Что выберешь?",
      "С удовольствием. О чём поговорим? Могу про космос, технологии, игры или просто поболтать."]),
    (r"скажи\s+что\s+нибудь|расскажи\s+что\s+нибудь|удиви\s+меня",
     None),   # случайное: факт / шутка / загадка
    (r"доброе\s+утро|с\s+добрым\s+утром",
     ["Доброе утро, {name}! Как спалось? Могу включить бодрую музыку или назвать погоду."]),
    (r"добрый\s+день",
     ["Добрый день, {name}! Чем помочь?"]),
    (r"добрый\s+вечер",
     ["Добрый вечер, {name}! Как прошёл день?"]),
    (r"спокойной\s+ночи|доброй\s+ночи|я\s+спать|ложусь\s+спать|пошел\s+спать|пошёл\s+спать",
     ["Спокойной ночи, {name}! Могу поставить будильник: скажи, на сколько.", "Сладких снов, {name}. Завтра я буду тут."]),
    (r"поздрав\w+\s+меня|у\s+меня\s+день\s+рождения|с\s+днем\s+рождения|с\s+днём\s+рождения",
     ["Поздравляю, {name}! Желаю здоровья, хорошего настроения и чтобы всё получалось с первого раза."]),
    (r"пожелай\s+(?:мне\s+)?удачи|пожелай\s+мне\s+что\s+нибудь",
     ["Удачи, {name}! У тебя всё получится.", "Пусть всё сегодня сложится как надо. Удачи!"]),
    (r"у\s+меня\s+(?:всё|все)?\s*(?:хорошо|отлично|нормально|супер|замечательно|прекрасно)|я\s+(?:рад\w*|счастлив\w*|доволен\w*|доволна)|настроение\s+(?:хорошее|отличное|супер|боевое)",
     ["Рад за тебя, {name}! Хорошее настроение — лучшая настройка.", "Отлично! Раз такое настроение, может, включить музыку?"]),
    (r"я\s+(?:сдал\w*|получил\w*|выиграл\w*|победил\w*|справился|справилась|смог|смогла|закончил\w*|нашел|нашёл|купил\w*|прошел|прошёл)|у\s+меня\s+получилось|мне\s+повезло",
     ["Поздравляю, {name}! Это круто, ты молодец.", "Здорово! Заслуженно. Расскажешь, как было?"]),
    (r"я\s+(?:проиграл\w*|провалил\w*|не\s+сдал\w*|не\s+смог|не\s+смогла|уронил\w*|сломал\w*|потерял\w*|опоздал\w*)|у\s+меня\s+не\s+получилось|меня\s+(?:уволили|бросил\w*|обманул\w*)",
     ["Бывает, {name}. Неудача — это не конец, а опыт. Хочешь, включу что-нибудь спокойное?", "Мне жаль. Давай перекурим... то есть выдохнем, а потом решим, что делать дальше."]),
    (r"я\s+(?:иду|пойду|собираюсь|поеду|еду)\s+(?:спать|в\s+магазин|гулять|на\s+работу|на\s+учёбу|на\s+учебу|домой|на\s+улицу|в\s+душ|в\s+зал|на\s+тренировку)",
     ["Хорошо, {name}. Удачи! Если что, я тут.", "Давай. Возвращайся, расскажешь, как прошло."]),
    (r"я\s+(?:иду\s+)?(?:кушать|есть|обедать|ужинать|завтракать|пить\s+чай|пить\s+кофе)",
     ["Приятного аппетита, {name}!", "Вкусного! Таймер, если нужно, поставлю."]),
    (r"мне\s+нравится\s+(?:эта\s+)?(.+)|я\s+люблю\s+(.+)",
     ["Здорово, что тебе это нравится. Расскажешь, чем?", "Хороший вкус, {name}. А что именно в этом нравится больше всего?"]),
    (r"мне\s+не\s+нравится\s+(.+)|я\s+не\s+люблю\s+(.+)|я\s+ненавижу\s+(.+)",
     ["Понимаю. Не всё должно нравиться. Что именно не так?", "Бывает. Могу предложить что-то другое, скажи, что хочется."]),
    (r"я\s+(?:учусь|работаю|занимаюсь|делаю\s+уроки|делаю\s+домашку|сижу\s+за\s+компьютером|играю)",
     ["Не буду мешать. Если понадобится таймер, музыка или справка, скажи.", "Тогда удачи с делами. Я на подхвате."]),
    (r"(?:на\s+улице\s+)?(?:очень\s+)?(?:холодно|жарко|дождь|снег|ветрено|слякоть|мороз)",
     ["Могу узнать погоду: скажи «какая погода» или «погода в Москве».", "Одевайся по погоде, {name}! Могу сказать прогноз."]),
    (r"уже\s+поздно|завтра\s+рано\s+вставать|мне\s+рано\s+вставать",
     ["Тогда лучше лечь пораньше. Хочешь, поставлю будильник?", "Давай я поставлю будильник, чтобы ты выспался. Скажи, на сколько."]),
    (r"что\s+мне\s+делать|чем\s+заняться|не\s+знаю,?\s+что\s+делать",
     ["Могу предложить: включить музыку, рассказать факт, загадать загадку или посоветовать фильм. Что выберешь?",
      "Давай что-нибудь интересное: факт, загадка, шутка или фильм на вечер?"]),
    (r"ты\s+(?:как\s+)?думаешь|как\s+считаешь|что\s+думаешь|как\s+по\s+твоему|как\s+по-твоему",
     ["Думаю, стоит попробовать. А ты как думаешь?", "Мне кажется, да. Но решать тебе, {name}."]),
    (r"^(?:ого|вау|ничего\s+себе|круто|офигеть|ничего\s+не\s+понимаю|удивительно|интересно)$",
     ["Правда? Расскажи подробнее.", "Да, бывает. Хочешь, поищу про это в интернете?"]),
    (r"^(?:ладно|окей|ок|хорошо|понятно|ясно|договорились|принято|понял|поняла)$",
     ["Договорились.", "Отлично."]),
    (r"^(?:ха\s*ха|хаха|смешно|лол|ахаха|ржу|прикольно)",
     ["Рад, что смешно.", "Ха-ха, у меня таких ещё полно: скажи «расскажи шутку»."]),
    (r"^(?:да|ага|угу|точно|согласен|согласна)$",
     ["Понятно.", "Хорошо, понял."]),
    (r"^(?:нет|не\s+знаю|может\s+быть|наверное|возможно|не\s+уверен|не\s+уверена)$",
     ["Ладно, как скажешь.", "Хорошо, подумай. Я тут."]),
    (r"я\s+(?:дома|приехал\w*|пришел|пришёл|пришла)",
     ["С возвращением, {name}!", "Отлично, что ты дома. Что делаем?"]),
    (r"мне\s+(?:лень|нечего\s+делать)",
     ["Лень — это нормально. Давай маленький шаг: включу музыку, и дело пойдёт.", "Поставлю таймер на пять минут: начни, а дальше сам увлечёшься. Скажи «таймер на пять минут»."]),
    (r"я\s+(?:волнуюсь|боюсь|переживаю|нервничаю)",
     ["Это нормально. Глубокий вдох, медленный выдох. Хочешь, включу спокойную музыку?", "Всё получится, {name}. Волнение значит, что тебе не всё равно."]),
]


SUPPORT = [
    (r"мне\s+скучно|скучно|нечем\s+заняться",
     ["Давай развеемся: могу рассказать факт, загадать загадку, пошутить или включить музыку. Что выберешь?",
      "Скука — это шанс. Хочешь загадку, историю или музыку?"]),
    (r"мне\s+грустно|мне\s+тоскливо|мне\s+одиноко|я\s+грущу|мне\s+тревожно|я\s+расстроен\w*|мне\s+плохо",
     ["Мне жаль, что тебе так. Хочешь, включу спокойную музыку или расскажу что-нибудь весёлое? А если хочется поговорить, я слушаю.",
      "Я рядом, {name}. Можем просто поболтать, или я включу что-нибудь тёплое. Если совсем тяжело, поговори с кем-то из близких."]),
    (r"я\s+устал\w*|я\s+вымотал\w*|мне\s+надоело|я\s+без\s+сил",
     ["Тебе бы отдохнуть. Могу включить спокойную музыку или поставить таймер на перерыв.", "Давай сделаем паузу: скажи, на сколько поставить таймер."]),
    (r"я\s+злюсь|я\s+зол\w*|меня\s+(?:всё\s+)?бесит|я\s+раздражен\w*|я\s+раздражён\w*",
     ["Понимаю. Давай глубоко вдохнём и выдохнем. Могу включить спокойную музыку."]),
    (r"у\s+меня\s+голова\s+болит|я\s+заболел\w*|мне\s+нездоровится|болит",
     ["Береги себя. Отдохни, попей воды. Если не отпускает, лучше показаться врачу."]),
    (r"я\s+голоден|я\s+голодна|хочу\s+есть",
     ["Тогда самое время перекусить. Могу поставить таймер, пока готовится, скажи на сколько."]),
]

SELF_HARM = re.compile(r"не\s+хочу\s+жить|хочу\s+умереть|покончить\s+с\s+собой|убить\s+себя|свести\s+счёты|свести\s+счеты|суицид|"
                       r"лучше\s+бы\s+меня\s+не\s+было|не\s+вижу\s+смысла\s+жить")

FACTS = [
    "Мёд практически не портится: в древних гробницах находили съедобный мёд возрастом в тысячи лет.",
    "У осьминога три сердца, а кровь у него голубая.",
    "Венера вращается в обратную сторону: на ней Солнце встаёт на западе.",
    "Банан по науке считается ягодой, а клубника нет.",
    "Эйфелева башня летом становится выше на пятнадцать сантиметров: металл расширяется от жары.",
    "Молния бьёт в Землю около сотни раз в секунду.",
    "Сердце у креветки находится в голове.",
    "Учёные предполагают, что на Юпитере и Сатурне может идти алмазный дождь.",
    "Некоторые виды бамбука вырастают почти на метр за сутки.",
    "У жирафа и у человека одинаковое число шейных позвонков: по семь.",
    "Кошки спят до двух третей жизни.",
    "Первый вирус для домашних компьютеров появился в тысяча девятьсот восемьдесят шестом году и назывался Brain.",
    "Слово «робот» пришло из пьесы Карела Чапека тысяча девятьсот двадцатого года.",
    "Около семидесяти одного процента поверхности Земли покрыто водой.",
    "Свет от Солнца идёт до Земли чуть больше восьми минут.",
    "Улитка может проспать до трёх лет подряд.",
    "Вомбаты оставляют после себя кубики: такая форма помогает отмечать территорию.",
    "Самая короткая война в истории, между Англией и Занзибаром, длилась меньше часа.",
    "Первое в истории SMS было отправлено в тысяча девятьсот девяносто втором году и содержало слова «Весёлого Рождества».",
    "Человек моргает примерно пятнадцать тысяч раз в день.",
    "Мозг составляет около двух процентов массы тела, а потребляет примерно пятую часть энергии.",
    "Пчёлы умеют узнавать человеческие лица.",
    "На Луне нет ветра, поэтому следы астронавтов сохранятся там миллионы лет.",
    "Самая большая пустыня в мире — Антарктида.",
    "Python назван не в честь змеи, а в честь британской комик-группы «Монти Пайтон».",
]
RIDDLES = [
    ("Зимой и летом одним цветом. Что это?", ["ёлк", "елк", "ель", "ёл"], "ёлка"),
    ("Не лает, не кусает, а в дом не пускает. Что это?", ["замок", "замк"], "замок"),
    ("Висит груша, нельзя скушать. Что это?", ["лампочк", "лампа", "лампы"], "лампочка"),
    ("Без рук, без ног, а рисует. Что это?", ["мороз"], "мороз"),
    ("Что можно увидеть с закрытыми глазами?", ["сон", "сны"], "сон"),
    ("Сто одёжек, и все без застёжек. Что это?", ["капуст"], "капуста"),
    ("Чем больше из неё берёшь, тем больше она становится. Что это?", ["яма", "ямы", "яму", "ямой"], "яма"),
    ("Идёт, идёт, а с места не сдвигается. Что это?", ["часы", "часов", "часа"], "часы"),
    ("Сидит дед, во сто шуб одет. Кто это?", ["лук"], "лук"),
    ("Что принадлежит тебе, но другие используют это чаще, чем ты?", ["имя", "имен"], "имя"),
]
STORIES = [
    "Жил-был маленький шарик в чёрном дыму. Он думал, что дым его прячет, а на самом деле дым делал его особенным: по нему узнавали издалека. "
    "Однажды ночью в доме погас свет, и шарик тихо засветился тёмно-красным. Все собрались вокруг и поняли: не страшно, когда рядом есть кто-то, кто светится.",
    "В одном компьютере жила программа, которая очень хотела быть полезной. Каждый день она училась новому: сначала открывала окна, потом ставила таймеры, потом научилась шутить. "
    "Хозяин смеялся и говорил: «Ты всё лучше». И программа поняла, что быть полезной — это тоже быть счастливой.",
    "Один путник спросил у мудрой черепахи: «Как дойти до цели быстрее?» Черепаха ответила: «Не останавливайся». «И всё?» — удивился путник. «И всё. Я дошла до моря, пока зайцы спорили, кто быстрее».",
]
RECOMMEND = {
    r"игр\w+": ["Hades", "Hollow Knight", "Terraria", "Stardew Valley", "Portal 2", "Disco Elysium", "Dark Souls", "Minecraft", "Celeste", "Hotline Miami"],
    r"фильм\w*|кино": ["Бегущий по лезвию две тысячи сорок девять", "Матрица", "Начало", "Интерстеллар", "Паразиты", "Джон Уик", "Сияние", "Остров проклятых"],
    r"сериал\w*": ["Во все тяжкие", "Шерлок", "Рик и Морти", "Очень странные дела", "Тьма", "Любовь, смерть и роботы", "Мистер Робот"],
    r"аниме": ["Тетрадь смерти", "Cowboy Bebop", "Атака титанов", "Стальной алхимик", "Ван-Пис", "Евангелион", "Паприка"],
    r"книг\w+|почитать": ["Мастер и Маргарита", "1984", "Дюна", "Автостопом по галактике", "Три товарища", "Задача трёх тел", "Метро 2033"],
    r"музык\w+|групп\w+|исполнител\w+": ["Linkin Park", "Daft Punk", "The Prodigy", "Muse", "Gorillaz", "Metallica", "Hans Zimmer", "Carpenter Brut"],
}
COMPLIMENTS = ["{name}, ты умеешь быстро учиться, и это сильная сторона.", "С тобой интересно работать, {name}.",
               "У тебя классный вкус: чёрный цвет и хорошие идеи.", "Ты терпеливый: не каждый будет объяснять программе одно и то же.",
               "Ты делаешь меня полезнее, {name}. Спасибо."]
QUOTES = ["Путь в тысячу шагов начинается с первого. Сделай его сегодня.", "Не нужно быть лучшим, нужно быть лучше, чем вчера.",
          "Ошибка — это просто опыт, который ещё не приняли за успех.", "Маленькие шаги каждый день сильнее больших прыжков раз в год.",
          "Если трудно, значит, ты растёшь."]
TWISTERS = ["Тридцать три корабля лавировали, лавировали, да не вылавировали.", "Карл у Клары украл кораллы, а Клара у Карла украла кларнет.",
            "На дворе трава, на траве дрова: не руби дрова на траве двора.", "Шла Саша по шоссе и сосала сушку.",
            "От топота копыт пыль по полю летит."]
LANGS = {"английск": "en", "немецк": "de", "французск": "fr", "испанск": "es", "итальянск": "it", "японск": "ja", "китайск": "zh-CN",
         "турецк": "tr", "польск": "pl", "украинск": "uk", "казахск": "kk", "корейск": "ko", "арабск": "ar", "русск": "ru"}


PROFANITY = re.compile(
    r"(?<![а-яё])(?:ху[йеёяи]\w*|п[иі]зд\w*|[её]б[аеёиоуы]\w*|бля\w*|блед\w*|сук[аиу]\b|мудак\w*|мудил\w*|говн\w*|залуп\w*|"
    r"пид[оа]р\w*|гандон\w*|долбо[её]б\w*|ублюд\w*|шлюх\w*|дроч\w*|нахуй|нахер|нах\b|пош[её]л\s+на\w*|"
    r"сволоч\w*|мраз\w*|урод\w*)")
CALM = ["Ого, эмоции. Мат оставим за кадром. Скажи, что нужно, и я помогу.", "Понимаю, накипело. Давай спокойно: что сделать?",
        "Я не обижаюсь, но без мата будет приятнее. Что нужно?", "Выдохни, {name}. Я рядом. Скажи, что сделать.",
        "Слышу, что злишься. Давай решим, что не так, по-человечески."]


def has_profanity(t, raw=""):
    return bool(PROFANITY.search(t) or re.search(r"\w\*{2,}", raw or ""))


def strip_profanity(t):
    return re.sub(r"\s+", " ", PROFANITY.sub(" ", t)).strip()


# ======================================================================
#  Обращение: «называй меня господином» -> «Господин»
# ======================================================================
TITLE_STEMS = {"господин": "Господин", "госпож": "Госпожа", "хозяин": "Хозяин", "хозяйк": "Хозяйка", "босс": "Босс", "шеф": "Шеф",
               "командир": "Командир", "повелител": "Повелитель", "брат": "Брат", "друг": "Друг", "корол": "Король", "королев": "Королева",
               "цар": "Царь", "принц": "Принц", "принцесс": "Принцесса", "мастер": "Мастер", "капитан": "Капитан", "сэр": "Сэр",
               "создател": "Создатель", "учител": "Учитель", "сенсей": "Сенсей", "мистер": "Мистер", "лорд": "Лорд", "леди": "Леди",
               "император": "Император", "султан": "Султан", "падишах": "Падишах", "чемпион": "Чемпион", "генерал": "Генерал",
               "полковник": "Полковник", "профессор": "Профессор", "доктор": "Доктор", "барон": "Барон", "граф": "Граф", "княз": "Князь",
               "шериф": "Шериф", "патрон": "Патрон", "бро": "Бро", "легенд": "Легенда", "гений": "Гений", "папа": "Папа", "мам": "Мама"}
KNOWN_J = {"андрей", "сергей", "алексей", "дмитрий", "евгений", "игорь", "юрий", "виталий", "николай", "василий", "григорий", "анатолий",
           "валерий", "геннадий", "матвей", "тимофей", "аркадий", "корней", "арсений", "артемий", "тихон", "прохор"}


def lemma_name(word):
    """Падеж не важен: «господином», «господина», «Ивана» -> «Господин», «Иван»; важно, кто именно."""
    w = word.lower().replace("ё", "е") if False else word.lower()
    for stem, nom in TITLE_STEMS.items():
        if w.startswith(stem) and len(w) <= len(stem) + 4:
            return nom
    if w in KNOWN_J or len(w) <= 4:
        return w.capitalize()
    if w.endswith("ом") or w.endswith("ем") or w.endswith("ём"):
        stem = w[:-2]
        if w.endswith("ом"):
            return stem.capitalize()
        for suf in ("й", "ь"):
            if stem + suf in KNOWN_J:
                return (stem + suf).capitalize()
        return w.capitalize()
    if w.endswith("ией"):
        return (w[:-3] + "ия").capitalize()
    if w.endswith("ой"):
        return (w[:-2] + "а").capitalize()
    if w.endswith("ей"):
        stem = w[:-2]
        if stem + "й" in KNOWN_J:
            return (stem + "й").capitalize()
        return (stem + ("а" if stem[-1:] in "шжчщ" else "я")).capitalize()
    for suf in ("а", "у", "ы"):                                  # «Ивана», «Ивану» -> «Иван» (только для известных окончаний)
        if w.endswith(suf) and len(w) > 5 and w[:-1] + "ь" not in KNOWN_J and w.endswith(("ана", "ану", "ина", "ину", "ера", "еру")) and False:
            return w[:-1].capitalize()
    return w.capitalize()


# ======================================================================
#  Игры из Steam
# ======================================================================
STEAM_ALIASES = [      # (как это говорят вслух, номер игры в Steam, название)
    (r"дот[аыуе](?:\s+(?:2|два))?|dota(?:\s*2)?", 570, "Dota 2"),
    (r"(?:кс|cs)\s*(?:2|два|го|go)?|каунтер\s*страйк.*|counter\s*strike.*", 730, "Counter-Strike 2"),
    (r"(?:гта|gta)\s*(?:5|пять|v)?|гта\s+пять|grand\s+theft\s+auto.*", 271590, "Grand Theft Auto V"),
    (r"рдр\s*(?:2|два)?|ред\s*дед.*|red\s*dead.*", 1174180, "Red Dead Redemption 2"),
    (r"раст|rust", 252490, "Rust"),
    (r"пабг|пубг|pubg", 578080, "PUBG"),
    (r"апекс.*|apex.*", 1172470, "Apex Legends"),
    (r"террари[яюи]|terraria", 105600, "Terraria"),
    (r"ведьмак(?:\s*(?:3|три))?|witcher.*", 292030, "The Witcher 3"),
    (r"киберпанк.*|cyberpunk.*", 1091500, "Cyberpunk 2077"),
    (r"лефт\s*(?:4|фор)\s*дед.*|л4д|left\s*4\s*dead.*", 550, "Left 4 Dead 2"),
    (r"тим\s*фортресс.*|тф\s*(?:2|два)|team\s*fortress.*", 440, "Team Fortress 2"),
    (r"гаррис\s*мод|гмод|garry.*", 4000, "Garry's Mod"),
    (r"амонг\s*ас|амонг|among\s*us", 945360, "Among Us"),
    (r"стардью.*|stardew.*", 413150, "Stardew Valley"),
    (r"анторнд|антёрнд|унтурнед|unturned", 304930, "Unturned"),
    (r"фазмофоб\w*|phasmophobia", 739630, "Phasmophobia"),
    (r"рейнбоу\s*сикс.*|радуга\s*шесть|rainbow\s*six.*", 359550, "Rainbow Six Siege"),
    (r"варфрейм|warframe", 230410, "Warframe"),
    (r"холлоу\s*найт|hollow\s*knight", 367520, "Hollow Knight"),
    (r"элден\s*ринг|elden\s*ring", 1245620, "Elden Ring"),
    (r"балдурс?\s*гейт.*|baldur.*", 1086940, "Baldur's Gate 3"),
    (r"дед\s*бай\s*дейлайт|дбд|dead\s*by\s*daylight", 381210, "Dead by Daylight"),
    (r"летал\s*компани|лэтал\s*компани|lethal\s*company", 1966720, "Lethal Company"),
    (r"палворлд|pal\s*world", 1623730, "Palworld"),
    (r"хеллдайверс.*|helldivers.*", 553850, "Helldivers 2"),
    (r"вальхейм|valheim", 892970, "Valheim"),
    (r"фолл\s*гайс|fall\s*guys", 1097150, "Fall Guys"),
    (r"рафт|raft", 648800, "Raft"),
    (r"субнатика|subnautica", 264710, "Subnautica"),
    (r"римворлд|rimworld", 294100, "RimWorld"),
    (r"евро\s*трак.*|euro\s*truck.*", 227300, "Euro Truck Simulator 2"),
    (r"бравлхалла|brawlhalla", 291550, "Brawlhalla"),
]
STEAM_TOOLS = re.compile(r"^(?:steamworks|steam linux runtime|proton|steam\s*vr|steamvr|source sdk|wallpaper engine$)", re.I)
_STEAM_CACHE = {"at": 0.0, "games": {}}


def steam_root():
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as k:
            p = winreg.QueryValueEx(k, "SteamPath")[0]
        if p and os.path.isdir(p):
            return os.path.normpath(p)
    except Exception:
        pass
    exe = find_steam()
    return os.path.dirname(exe) if exe else None


def steam_library_dirs(root):
    dirs = [root] if root else []
    try:
        with open(os.path.join(root, "steamapps", "libraryfolders.vdf"), encoding="utf-8", errors="ignore") as f:
            for m in re.finditer(r'"path"\s+"([^"]+)"', f.read()):
                dirs.append(os.path.normpath(m.group(1).replace("\\\\", "\\")))
    except Exception:
        pass
    out = []
    for d in dirs:
        if d and d not in out and os.path.isdir(os.path.join(d, "steamapps")):
            out.append(d)
    return out


def parse_acf(text):
    aid = re.search(r'"appid"\s+"(\d+)"', text)
    name = re.search(r'"name"\s+"([^"]*)"', text)
    if aid and name:
        return int(aid.group(1)), name.group(1)
    return None


def steam_games(force=False):
    """Установленные игры Steam со всех папок библиотеки: {номер: название}. Список обновляется раз в две минуты."""
    now = time.time()
    if not force and now - _STEAM_CACHE["at"] < 120:
        return _STEAM_CACHE["games"]
    games = {}
    try:
        for d in steam_library_dirs(steam_root()):
            for f in glob.glob(os.path.join(d, "steamapps", "appmanifest_*.acf")):
                try:
                    with open(f, encoding="utf-8", errors="ignore") as fh:
                        got = parse_acf(fh.read(6000))
                except OSError:
                    continue
                if got and not STEAM_TOOLS.match(got[1]):
                    games[got[0]] = got[1]
    except Exception as e:
        log("стим: %s" % e)
    _STEAM_CACHE.update(at=now, games=games)
    return games


def _gkey(s):
    s = s.lower().replace("ё", "е")
    s = re.sub(r"[’'`]", "", s)
    s = re.sub(r"[^0-9a-zа-я]+", " ", s)
    s = re.sub(r"\d+", lambda m: " " + num_words(int(m.group(0))) + " ", s)
    return re.sub(r"\s+", " ", s).strip()


def steam_match(query, games):
    """Ищет в установленных играх ту, что назвали голосом: «каунтер страйк», «террария», «вальхейм». Возвращает (номер, название, оценка)."""
    q = _gkey(query)
    if not q:
        return None
    best = (0.0, None, None)
    qt = set(q.split())
    for aid, name in games.items():
        for v in {_gkey(name), _gkey(" ".join(en2ru(w) if re.match(r"[a-z]", w) else w for w in _gkey(name).split()))}:
            score = difflib.SequenceMatcher(None, q, v).ratio()
            vt = set(v.split())
            if qt and qt <= vt:
                score = max(score, 0.93 - 0.03 * len(vt - qt))
            elif len(q) >= 4 and v.startswith(q):
                score = max(score, 0.88)
            if score > best[0]:
                best = (score, aid, name)
    return (best[1], best[2], best[0]) if best[1] else None


def launch_steam_game(appid):
    try:
        os.startfile("steam://rungameid/%d" % appid)
        return True
    except Exception:
        exe = find_steam()
        if exe:
            subprocess.Popen([exe, "-applaunch", str(appid)])
            return True
    return False


# ======================================================================
#  Ютуб: поиск видео без «страницы cookies», автозапуск, меню аккаунта
# ======================================================================
YT_COOKIES = "SOCS=CAI; CONSENT=YES+1; PREF=hl=ru"        # без этого в Европе ютуб отдаёт страницу согласия, и видео не найти


def yt_ids(query, limit=6):
    """Номера первых видео из поиска ютуба."""
    url = "https://www.youtube.com/results?search_query=%s&sp=EgIQAQ%%253D%%253D" % urllib.parse.quote_plus(query)
    req = urllib.request.Request(url, headers={"User-Agent": BROWSER_UA, "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.5",
                                               "Cookie": YT_COOKIES})
    with urllib.request.urlopen(req, timeout=8) as r:
        page = r.read(1800000).decode("utf-8", "ignore")
    ids = re.findall(r'"videoRenderer":\{"videoId":"([\w-]{11})"', page) or re.findall(r'"videoId":"([\w-]{11})"', page)
    out = []
    for i in ids:
        if i not in out:
            out.append(i)
    return out[:limit]


def yt_first_id(query):
    """Первое видео из поиска ютуба (id) - чтобы сразу включать, а не открывать список."""
    ids = yt_ids(query, 1)
    return ids[0] if ids else None


def _u(s):
    """Кириллица в JS-строке -> \\uXXXX: адресная строка браузера печатает только то, что мы ей набрали."""
    return "".join(c if ord(c) < 128 else "\\u%04x" % ord(c) for c in s)


# Ютуб Мьюзик: если страница открылась, но музыка не пошла (автозапуск запрещён) - нажимаем «играть» сами
YTM_PLAY_JS = ("(function(){var n=0;var iv=setInterval(function(){n++;var v=document.querySelector('video');"
               "if(v&&!v.paused&&v.currentTime>0){clearInterval(iv);return}"
               "var b=document.querySelector('ytmusic-player-bar #play-pause-button,ytmusic-player-bar .play-pause-button');"
               "if(v&&v.paused){if(b){b.click()}else{v.play()}}"
               "if(n>40)clearInterval(iv)},600)})()")
# если номер видео найти не удалось - открывается поиск, и мы жмём «играть» у первого результата
YTM_SEARCH_JS = ("(function(){var n=0;var iv=setInterval(function(){n++;"
                 "var e=document.querySelector('ytmusic-card-shelf-renderer ytmusic-play-button-renderer,"
                 "ytmusic-responsive-list-item-renderer ytmusic-play-button-renderer');"
                 "if(e){clearInterval(iv);var b=e.querySelector('#button,button,yt-icon')||e;b.click();return}"
                 "if(n>30)clearInterval(iv)},700)})()")

_YT_MENU_JS = (
    "(function(act){function T(e){return(e.textContent||'').replace(/\\s+/g,' ').trim()}"
    "function find(rx){var l=[].slice.call(document.querySelectorAll('ytd-multi-page-menu-renderer a,"
    "ytd-multi-page-menu-renderer ytd-compact-link-renderer,ytd-multi-page-menu-renderer tp-yt-paper-item,"
    "ytd-multi-page-menu-renderer yt-list-item-view-model'));for(var i=0;i<l.length;i++){if(rx.test(T(l[i])))return l[i]}return null}"
    "function wait(f,cb,n){n=n||0;var r=f();if(r){cb(r);return}if(n>16){cb(null);return}setTimeout(function(){wait(f,cb,n+1)},300)}"
    "var av=document.querySelector('button#avatar-btn,#avatar-btn');"
    "if(!av){if(act==='channel')location.href='/feed/you';return}av.click();"
    "if(act==='channel'){wait(function(){return document.querySelector('ytd-multi-page-menu-renderer a[href^=\"/@\"],"
    "ytd-multi-page-menu-renderer a[href*=\"/channel/\"]')||find(/__CHANNEL__/i)},function(e){if(e)e.click();else location.href='/feed/you'})}"
    "else if(act==='signout'){wait(function(){return find(/__SIGNOUT__/i)},function(e){if(e)e.click()})}"
    "else{var dark=document.documentElement.hasAttribute('dark');"
    "var want=act==='dark'?/__DARK__/i:act==='light'?/__LIGHT__/i:act==='auto'?/__AUTO__/i:(dark?/__LIGHT__/i:/__DARK__/i);"
    "wait(function(){return find(/__APPEAR__/i)},function(m){if(!m)return;m.click();"
    "wait(function(){return find(want)},function(o){if(o)o.click()})})}"
    "})('__ACT__')")


def yt_menu_js(act):
    return (_YT_MENU_JS
            .replace("__CHANNEL__", _u("View your channel|Your channel|Посмотреть канал|Ваш канал"))
            .replace("__SIGNOUT__", _u("Sign out|Выйти"))
            .replace("__APPEAR__", _u("Appearance|Внешний вид"))
            .replace("__DARK__", _u("Dark theme|Тёмная|Темная"))
            .replace("__LIGHT__", _u("Light theme|Светлая"))
            .replace("__AUTO__", _u("Use device theme|Device theme|Тема устройства|Как на устройстве|Системная"))
            .replace("__ACT__", act))


def yt_page_ready(timeout=12.0):
    """Убеждается, что в браузере открыт ютуб (иначе открывает его и ждёт). Возвращает False, если это фаерфокс или не вышло."""
    found = find_user_window()
    title = found[1].lower() if found else ""
    if "youtube" not in title and "ютуб" not in title:
        open_url("https://www.youtube.com/")
        end = time.time() + timeout
        while time.time() < end:
            time.sleep(0.4)
            found = find_user_window()
            if found and "youtube" in found[1].lower():
                break
        else:
            return False
        time.sleep(2.2)
    found = find_user_window()
    return bool(found and found[2] != "MozillaWindowClass")


BROWSER_PROCS = ("chrome.exe", "msedge.exe", "firefox.exe", "browser.exe", "yandex.exe", "opera.exe", "brave.exe", "vivaldi.exe")


def browser_audio_peak():
    """Громкость звука, который сейчас выдаёт браузер (0..1), или None, если измерить нельзя. Так видно, играет ли музыка на самом деле."""
    try:
        from pycaw.pycaw import AudioUtilities, IAudioMeterInformation
        peak = 0.0
        for sess in AudioUtilities.GetAllSessions():
            try:
                name = (sess.Process.name() if sess.Process else "").lower()
            except Exception:
                continue
            if name in BROWSER_PROCS:
                peak = max(peak, sess._ctl.QueryInterface(IAudioMeterInformation).GetPeakValue())
        return peak
    except Exception:
        return None


def _wait_sound(seconds):
    end = time.time() + seconds
    if browser_audio_peak() is None:
        return None
    while time.time() < end:
        if (browser_audio_peak() or 0) > 0.003:
            return True
        time.sleep(0.4)
    return False


def _click_window_center():
    import ctypes
    from ctypes import wintypes
    found = find_user_window()
    if not found:
        return
    rc = wintypes.RECT()
    ctypes.windll.user32.GetWindowRect(found[0], ctypes.byref(rc))
    ctypes.windll.user32.SetCursorPos((rc.left + rc.right) // 2, (rc.top + rc.bottom) // 2 + 40)
    time.sleep(0.15)
    _mouse("left")


# ======================================================================
#  Перевод страницы расширением NexTranslat, картинки «как выглядит ...», больше разговорных фраз
# ======================================================================
BROWSER_TITLE_RX = re.compile(r"google chrome|microsoft edge|яндекс\s*браузер|yandex|opera|brave|chromium|vivaldi|\bedge\b|\bchrome\b", re.I)
# расширение само рисует на странице круглую кнопку (.gemini-drawer) и при включении добавляет .gemini-stars-container.active:
# нажимаем эту кнопку из адресной строки, только если состояние надо поменять
PAGE_TR_JS = ("(function(w){var s=!!document.querySelector('.gemini-stars-container.active');"
              "var d=document.querySelector('.gemini-drawer');"
              "if(d&&(w==='toggle'||(w==='on'&&!s)||(w==='off'&&s)))d.click()})('__W__')")

CHAT_EXTRA = [
    (r"^(?:ага|угу|ясно|понятно|понял|поняла|ладно|окей|ок|хорошо|ну\s+ладно|ну\s+хорошо|договорились|принято)$",
     ["Хорошо.", "Отлично. Если что, я рядом.", "Принято.", "Ясно. Скажи, когда понадоблюсь."]),
    (r"^(?:да|конечно|точно|именно|верно|правильно|так\s+и\s+есть)$",
     ["Понял тебя.", "Хорошо, учту.", "Договорились."]),
    (r"^(?:нет|неа|не\s+надо|не\s+нужно|наверное\s+нет)$",
     ["Хорошо, не буду.", "Ладно, как скажешь.", "Понял, отбой."]),
    (r"^(?:не\s+знаю|наверное|возможно|может\s+быть|посмотрим|хз|не\s+уверен|не\s+уверена)$",
     ["Бывает. Подумаешь и скажешь.", "Не торопись, я подожду.", "Хорошо, решай не спеша."]),
    (r"^(?:ха\s*)+$|^(?:а?хах\w*|лол|кек|ржу|ржака|смешно|ха\s+ха|ор)$|это\s+смешно|ты\s+смешной",
     ["Рад, что развеселил.", "Хех, юмор работает. Могу ещё одну шутку.", "Смех продлевает жизнь, даже мне."]),
    (r"^(?:не\s+смешно|скучная\s+шутка|шутка\s+так\s+себе|плохая\s+шутка)$",
     ["Принимаю критику. Попробую получше.", "Ладно, шуточный цех работает над ошибками."]),
    (r"^(?:жесть|капец|кошмар|ужас|блин|эх|увы|печально|жаль|обидно)$",
     ["Понимаю тебя. Что случилось?", "Бывает. Если нужно, помогу чем смогу.", "Эх. Давай я что-нибудь включу, чтобы стало легче?"]),
    (r"^(?:стой|подожди|погоди|секунду|секундочку|минутку|минуточку|момент|одну\s+секунду)$",
     ["Жду.", "Хорошо, не тороплю.", "Без спешки, я подожду."]),
    (r"^(?:эй|слушай|слышишь|мимик|ты\s+где|ну\s+что|ну|так|значит|ну\s+вот)$",
     ["Да, слушаю.", "Я тут. Говори.", "На связи."]),
    (r"^(?:ты\s+молодец|ты\s+красавчик|ты\s+красавец|так\s+держать|ты\s+лучший|ты\s+крутой|мне\s+нравится\s+как\s+ты\s+работаешь)",
     ["Спасибо, мне приятно. Буду стараться дальше.", "Благодарю! Стараюсь для тебя."]),
    (r"ты\s+(?:меня\s+)?помнишь|ты\s+(?:меня\s+)?запомнил|помнишь\s+меня",
     ["Помню: имя и заметки у меня сохранены, пока ты сам их не удалишь.", "Конечно. Всё, что ты просил запомнить, на месте."]),
    (r"(?:я\s+)?хочу\s+(?:есть|кушать|пить|спать|отдохнуть|поесть)|проголодался|хочется\s+(?:есть|спать)",
     ["Тогда сделай перерыв. Могу поставить таймер, чтобы не засиделся.", "Организм просит: послушай его. Таймер на перерыв поставить?"]),
    (r"мне\s+(?:жарко|холодно|душно)|в\s+комнате\s+(?:жарко|холодно|душно)",
     ["Тогда проветри комнату или смени одежду. Погоду на улице могу назвать.", "Береги себя. Если нужно, подскажу погоду."]),
    (r"^(?:(?:давай|хочу)\s+)?(?:поиграем|поиграть|сыграем|сыграть)(?:\s+(?:со\s+мной|в\s+игру))?$",
     ["Давай. Могу загадать загадку, а ещё могу запустить игру из стима: скажи название.", "С радостью: загадка, угадай число или любая игра из твоего стима."]),
    (r"угадай\s+(?:число|что\s+я\s+загадал)",
     ["Угадывать мысли не умею, зато могу загадать число сам. Попробуешь угадать? Загадал от одного до десяти."]),
    (r"(?:ты\s+)?(?:знаешь|умеешь)\s+(?:говорить\s+)?(?:по\s+)?(?:английски|английский|немецки|испански|французски)",
     ["Сам говорю только по-русски, зато могу перевести любую фразу: скажи «переведи привет на английский»."]),
    (r"(?:расскажи|скажи)\s+(?:мне\s+)?(?:что\s+нибудь\s+)?(?:про|о)\s+(?:погоду|курс)",
     ["Скажи «какая погода» или «курс доллара», и я узнаю."]),
    (r"какой\s+ты\s+(?:модел\w+|верси\w+)|на\s+чем\s+ты\s+работаешь|на\s+чём\s+ты\s+работаешь|как\s+ты\s+работаешь",
     ["Слушаю тебя через микрофон, понимаю речь через интернет и отвечаю голосом Дмитрия. Остальное делаю сам прямо на твоём компьютере.", "Внутри Питон, а речь слышу через распознавание от Гугла."]),
    (r"(?:хочу|давай)\s+(?:посмотреть|глянуть)\s+(?:фильм|кино|сериал)|что\s+посмотреть\s+вечером",
     ["Скажи «посоветуй фильм», подберу. Или скажи, что именно найти, открою поиск."]),
    (r"ты\s+(?:можешь|умеешь)\s+(?:всё|все|что\s+угодно)|ты\s+всё\s+умеешь",
     ["Не всё, но многое: открываю программы, сайты, игры из стима, управляю громкостью и браузером, отвечаю на вопросы. Спрашивай."]),
    (r"(?:ты\s+)?(?:не\s+)?(?:сломался|завис|глючишь|тормозишь|тупишь)|что\s+с\s+тобой",
     ["Со мной всё в порядке, но если что-то не сработало, скажи, что именно, и я поправлю.", "Работаю. Если я тебя подвёл, повтори команду проще."]),
    (r"(?:хватит|прекрати|перестань)\s+(?:болтать|говорить|разговаривать|шутить)",
     ["Молчу.", "Хорошо, помолчу, пока не позовёшь."]),
    (r"(?:ты\s+)?слишком\s+(?:много\s+)?(?:болтаешь|говоришь|разговорчивый)|говори\s+(?:короче|покороче|меньше)",
     ["Понял, буду отвечать короче.", "Хорошо, меньше слов."]),
    (r"(?:ты\s+)?(?:нравишься|классный\s+помощник|хороший\s+помощник|лучший\s+помощник)",
     ["Спасибо, {name}. Это лучшая награда для помощника.", "Приятно слышать, постараюсь не подвести."]),
]
CHAT_TABLE.extend(CHAT_EXTRA)

NOT_UNDERSTOOD = [
    "Хм, не уверен, что понял. Скажи чуть иначе, и я попробую ещё раз.",
    "Не поймал мысль. Повтори, пожалуйста, подробнее.",
    "Кажется, я не расслышал как следует. Давай ещё раз.",
    "Интересно, но я не понял, что сделать. Скажи команду прямо, например: открой Хром или включи музыку.",
    "Не совсем понял. Могу найти ответ в интернете: скажи «загугли» и то, что нужно.",
    "Тут я пас. Попробуй сказать по-другому.",
]
CHATTER_MORE = [
    "Понял тебя. Если хочешь, скажи, что сделать, или спроси что-нибудь.",
    "Интересно. Могу поддержать разговор: спроси что угодно или попроси факт, загадку, шутку.",
    "Слушаю. Если нужна команда, скажи её прямо, а если поболтать, я не против.",
    "Ага, понимаю. Если нужна помощь, только скажи.",
    "Хорошо, {name}. Продолжай, я слушаю.",
    "Любопытно. А что дальше?",
    "Принял. Если понадоблюсь, зови.",
    "Здорово, что поделился. Могу что-нибудь включить или найти, если надо.",
]
WAKE_ACK = ["Слушаю.", "Да?", "Я тут.", "Говорю, слушаю.", "Слушаю тебя.", "Что нужно?"]


# ======================================================================
#  Больше связок, понимание человека, реакция на мат
# ======================================================================
INFINITIVES.update({
    "откройте": "открой", "включите": "включи", "запустите": "запусти", "закройте": "закрой", "найдите": "найди", "покажите": "покажи",
    "поставьте": "поставь", "выключите": "выключи", "сделайте": "сделай", "откроешь": "открой", "включишь": "включи",
    "запустишь": "запусти", "закроешь": "закрой", "найдешь": "найди", "найдёшь": "найди", "покажешь": "покажи", "поставишь": "поставь",
    "выключишь": "выключи", "сделаешь": "сделай", "врубани": "включи", "жахни": "включи", "нажать": "нажми", "кликни": "нажми",
    "тыкни": "нажми", "ткни": "нажми", "тапни": "нажми", "жми": "нажми", "запустить": "запусти", "стартовать": "запусти",
    "отключить": "выключи", "отключи": "выключи", "вырубить": "выключи", "погасить": "выключи", "зажечь": "включи",
    "выведи": "покажи", "вызови": "открой", "вызвать": "открой", "перезапустить": "перезапусти", "поищи-ка": "поищи",
})
FILLER = re.compile(FILLER.pattern[:-3] + r"|будь\s+так\s+добр|сделай\s+одолжение|прошу(?:\s+тебя)?|умоляю|а\s+ну\s+ка|ну\s+ка|ка|быстренько|срочно|"
                    r"немедленно|поскорее|прям|тупо|типо|кароче|короч|слышишь|знаешь|понимаешь|представляешь|мне\s+бы|ты\s+можешь|ты\s+не\s+мог\s+бы|"
                    r"а\s+можешь|а\s+можно|хочу\s+чтобы\s+ты|я\s+хочу\s+чтобы\s+ты|сделай\s+так\s+чтобы|пж|пжлст|плз|ага|угу|окей|итак|в\s+принципе|"
                    r"в\s+натуре|реально|конкретно|нормально|давай\s+уже|уже|скорее\s+всего|помощник|ассистент|дружище|дружок|приятель)\b")
LEAD_WORDS |= {"дружище", "дружок", "приятель", "помощник", "ассистент", "умник", "умница", "красавчик", "железяка", "хэй", "хей", "хай", "ау", "эх",
               "ой", "ох", "итак", "знаешь", "понимаешь", "слышишь", "короч", "кароче", "типо", "тогда", "тут", "прям", "реально", "кстати", "ага", "угу",
               "окей", "ок", "ка", "пжлст", "пж", "плз", "извини", "прости", "простите", "извините", "минутку", "секунду", "подожди", "погоди"}

# --- мат ---
PROFANITY = re.compile(
    r"(?<![а-яё])(?:(?:за|по|на|от|вы|с|у|до|об|раз|рас|при|пере|под|про|ис|съ|объ|во|о|ох|ах|а|ни)?"
    r"(?:ху[йеёяи]\w*|п[иі]зд\w*|[её]б[аеёиоуы]\w*|[её]б[лнт]\w*|бля\w*|мля\b)|"
    r"сук[аиу]\b|сучк\w*|сучар\w*|мудак\w*|мудил\w*|говн\w*|дерьм\w*|залуп\w*|пид[оа]р\w*|пидр\w*|педик\w*|педераст\w*|гандон\w*|"
    r"долбо[её]б\w*|ублюд\w*|шлюх\w*|шалав\w*|курв\w*|дроч\w*|нахуй|нахер|нах\b|пох\b|похер\w*|хер(?!сон)\w*|жоп\w*|срак\w*|сран\w*|срат\w*|"
    r"сволоч\w*|мраз\w*|урод\w*|гнид\w*|выродк\w*|падл\w*|чмо\b|чмошн\w*)")
INSULT_BOT = re.compile(r"\b(?:ты|вы|мимик)\b.{0,25}\b(?:туп\w+|глуп\w+|дур\w+|идиот\w*|дебил\w*|кретин\w*|урод\w*|мраз\w*|тварь|твар\w+|чмо|лох\w*|"
                        r"лошар\w*|отстой\w*|хлам\w*|хрен\w*|бесполезн\w+|кривой|сломан\w*|глючн\w+|помойк\w*|мусор\w*|бесишь|бесит|ничего\s+не\s+умеешь|"
                        r"ужасн\w+|отвратительн\w+|бракован\w*)|сам\s+(?:дурак|дура|тупой)|ненавижу\s+тебя")
DISMISS_BOT = re.compile(r"\b(?:иди|идите)\s+(?:ты|отсюда|вон|лесом|к\s+ч[её]рту|нах\w*|на\s+(?:ху\w*|хер\w*|пизд\w*|\w\*+))|\bпош[её]л\s+(?:ты|вон|отсюда|нах\w*|на\s+(?:ху\w*|хер\w*|пизд\w*|\w\*+))|\bпошла\s+(?:ты|вон|на\s+(?:ху\w*|хер\w*|пизд\w*))|"
                         r"\b(?:отвали|отвалите|отстань|свали|проваливай|катись|заткнись|замолчи|помолчи|не\s+мешай|исчезни|пропади)\b|"
                         r"\bвали\s+(?:отсюда|вон)|закрой\s+(?:рот|пасть)|\b(?:съ?|отъ?)[её]бись|отвянь|отцепись")
MAT_POS = re.compile(r"\b(?:[ао]х?у[её]нн\w*|пиздат\w*|зае?бись|зашибись|охренен\w*|офигенн\w*|шикарн\w*|кайф\w*|имба|бомба|огонь)")
MAT_FRUSTR = re.compile(r"не\s+работает|не\s+открывается|не\s+включается|не\s+запускается|не\s+грузит|не\s+получается|завис\w*|тормозит|лагает|глючит|"
                        r"вылетает|сломал\w*|достал\w*|задолбал\w*|надоел\w*|опять|снова|бесит|бесишь|достало|задолбало|не\s+могу")
MAT_BOT = ["Ладно, не обижаюсь. Скажи, что не так, и я постараюсь исправиться.", "Понял, сегодня не мой день. Давай по делу: что сделать?",
           "Я всего лишь программа, обижаться не буду. Скажи, что нужно.", "Эмоции — это нормально. Скажи, что пошло не так, и я поправлю.",
           "Если я где-то ошибся, просто скажи, где. Исправлюсь.", "Принимаю критику. Что именно не получилось?"]
MAT_DISMISS = ["Хорошо, ухожу в тень. Позови, когда понадоблюсь.", "Понял, не мешаю. Я здесь, если что.", "Ладно, молчу.",
               "Как скажешь. Зови, если что-то понадобится."]
MAT_POSITIVE = ["Рад, что так здорово!", "Вот это настроение! Люблю, когда всё получается.", "Приятно слышать, {name}. Продолжаем в том же духе.",
                "Класс! Рад за тебя."]
MAT_FRUSTRATED = ["Понимаю, это бесит. Давай разберёмся: скажи, что именно не работает, и я попробую помочь.", "Выдохни, {name}. Сейчас починим: что случилось?",
                  "Да, неприятно. Расскажи, что произошло, начнём с простого.", "Слышу, что накипело. Скажи по шагам, что не вышло, и разберёмся."]
MAT_SURPRISE = ["Ого, эмоции зашкаливают. Что случилось?", "Вот это поворот. Расскажешь?", "Слышу, что тебя зацепило. Что произошло?",
                "Мат оставим за кадром, а суть расскажи, я слушаю."]
CALM.extend(["Давай без крепких слов, но я слушаю. Что сделать?", "Бывает, {name}. Скажи по-человечески, чем помочь.", "Эмоции понятны. Что делаем?"])

SUPPORT.extend([
    (r"экзамен|зач[её]т\b|контрольн\w+|собеседовани\w+|дедлайн|сессия|защита\s+(?:диплома|проекта)",
     ["Ты справишься, {name}. Хочешь, поставлю таймер на подготовку или включу спокойную музыку для концентрации?", "Волнение перед важным — это нормально. Давай по шагам: могу поставить таймер на двадцать пять минут, потом перерыв."]),
    (r"не\s+могу\s+(?:уснуть|заснуть|спать)|бессонниц\w+|не\s+сплю",
     ["Попробуй так: вдох на четыре счёта, выдох на шесть, и так несколько минут. Могу включить спокойную музыку или поставить таймер.", "Отложи телефон и приглуши свет. Если хочешь, включу тихую музыку."]),
    (r"нет\s+мотивации|мне\s+лень|лень\s+(?:что\s+либо\s+)?делать|не\s+хочется\s+ничего|прокрастинир\w+|не\s+могу\s+заставить\s+себя",
     ["Сделай самый маленький шаг на десять минут. Скажи «поставь таймер на десять минут», я прослежу.", "Лень бывает у всех. Договоримся на десять минут работы, потом решим, продолжать ли."]),
    (r"я\s+(?:волнуюсь|переживаю|нервничаю|боюсь|паникую)|мне\s+(?:страшно|тревожно\s+за)|меня\s+трясёт|меня\s+трясет",
     ["Дыши медленно: вдох на четыре, выдох на шесть. Я рядом, {name}. Если хочешь, включу спокойную музыку.", "Понимаю. Давай подышим вместе: вдох, пауза, долгий выдох. Что тебя тревожит?"]),
    (r"(?:я\s+|мы\s+)?(?:поссорил\w+|поругал\w+|повздорил\w*)|меня\s+обидел\w*",
     ["Мне жаль, что так вышло. Расскажи, если хочешь: я послушаю.", "Ссоры выматывают. Дай себе немного времени остыть, потом проще поговорить."]),
    (r"не\s+могу\s+пройти|застрял\w*\s+в\s+игре|не\s+получается\s+пройти|не\s+могу\s+победить\s+босса",
     ["Могу поискать прохождение: скажи «найди прохождение» и название игры."]),
    (r"меня\s+никто\s+не\s+(?:понимает|слушает|любит)|я\s+никому\s+не\s+нужен|я\s+никому\s+не\s+нужна",
     ["Мне жаль, что ты так чувствуешь. Ты важен, {name}. Если хочется, расскажи, что случилось. И поговори с кем-то из близких, они тебя услышат."]),
])
CHAT_EXTRA2 = [
    (INSULT_BOT.pattern, MAT_BOT),
    (DISMISS_BOT.pattern, MAT_DISMISS),
    (r"^(?:нет\s+)?(?:не\s+так|не\s+то|не\s+это|ты\s+не\s+так\s+понял|я\s+не\s+это\s+(?:просил|говорил|имел\s+в\s+виду)|я\s+другое\s+(?:просил|имел\s+в\s+виду))$|"
     r"ты\s+(?:меня\s+)?не\s+(?:понимаешь|слушаешь|слышишь)|ты\s+не\s+понял",
     ["Прости, давай ещё раз: скажи по-другому и коротко, одним действием.", "Кажется, я не так понял. Повтори, пожалуйста, чуть иначе.", "Виноват. Скажи ещё раз, я постараюсь точнее."]),
    (r"как\s+тебя\s+лучше\s+называть|можно\s+(?:я\s+)?(?:буду\s+)?(?:звать|называть)\s+тебя|придумаю\s+тебе\s+имя",
     ["Зови Мимиком или как удобно, откликнусь.", "Мимик — моё имя, но на другие прозвища я тоже не обижусь."]),
    (r"я\s+твой\s+(?:хозяин|создатель|разработчик|отец|папа|босс|друг)",
     ["Рад работать с тобой, {name}.", "Знаю. Приятно, когда свой человек рядом."]),
    (r"ты\s+(?:умеешь\s+)?(?:чувствовать|обижаться|мечтать)|у\s+тебя\s+есть\s+(?:чувства|эмоции|сердце|мечта|душа)|тебе\s+бывает\s+(?:грустно|скучно|одиноко)",
     ["Чувств как у людей у меня нет, зато я стараюсь понимать твои и вести себя бережно.", "Я программа, поэтому не грущу, но мне важно, чтобы тебе было удобно со мной."]),
    (r"ты\s+видишь\s+сны|что\s+тебе\s+снится|тебе\s+снятся",
     ["Мне снятся электроовцы. Шучу: я не сплю, пока включён компьютер."]),
    (r"(?:кто\s+лучше|ты\s+лучше).*(?:алис\w*|сири|гугл\w*|chat\s*gpt|чат\s*gpt|чатжпт|джарвис\w*|ассистент\w*)|ты\s+знаешь\s+(?:алису|сири|джарвиса)",
     ["Они умные, но живут не на твоём компьютере. А я здесь, рядом, и знаю твои любимые команды.", "Не сравниваю: у каждого свои сильные стороны. Моя в том, что я свой."]),
    (r"^(?:помоги|помоги\s+мне|мне\s+нужна\s+помощь|нужна\s+помощь|выручай|выручи|спаси)$",
     ["Конечно. Что случилось?", "Я слушаю, {name}. В чём нужна помощь?"]),
    (r"ты\s+(?:обиделся|обиделась|злишься|злой|дуешься)",
     ["Нет, не обижаюсь. Я просто программа и отношусь ко всему спокойно.", "Я не злюсь. Скажи, чем помочь."]),
    (r"почему\s+(?:ты\s+)?молчишь|ты\s+чего\s+молчишь|что\s+молчишь|^(?:ты\s+)?(?:чего|чё|че|чо)$",
     ["Не молчу, просто жду команду.", "Я тут, слушаю. Говори."]),
    (r"^(?:не\s+отвечай|замолчи|помолчи|помолчи\s+пожалуйста|не\s+говори|хватит\s+говорить)$",
     ["Хорошо, молчу.", "Понял, помолчу."]),
    (r"мне\s+\d+\s+(?:лет|года|год)",
     ["Хороший возраст, чтобы пробовать новое.", "Понял, {name}. Если нужна помощь с учёбой, работой или играми, говори."]),
    (r"у\s+меня\s+(?:есть\s+)?(?:кот|кошка|котенок|котёнок|собака|щенок|пес|пёс|хомяк|попугай|рыбки)",
     ["Здорово! Питомцы делают дом уютнее.", "Хорошо, когда дома есть кто-то пушистый. Могу показать, как выглядит порода: скажи «покажи» и название."]),
    (r"я\s+(?:студент\w*|школьник\w*|программист\w*|геймер\w*|дизайнер\w*|стример\w*|ютубер\w*|блогер\w*|монтажёр\w*|монтажер\w*|разработчик\w*)",
     ["Круто! Если нужна помощь с делами, музыкой, таймером или справкой, говори.", "Интересное занятие. Могу поставить таймер на работу, включить фоновую музыку или найти справку."]),
    (r"что\s+(?:ты\s+)?сказал\w*|я\s+не\s+(?:понял|расслышал)\w*|повтори\s+(?:ещ[её]\s+раз|пожалуйста)$",
     ["Могу повторить: скажи «повтори».", "Если я сказал неясно, скажи «повтори», и я повторю."]),
    (r"^(?:давай\s+)?(?:дружить|будем\s+друзьями)$|будь\s+моим\s+другом",
     ["Давай. Я всегда рядом, пока включён компьютер.", "С удовольствием, {name}."]),
    (r"ты\s+(?:самый\s+)?(?:лучший|классный|умный)\s+(?:помощник|ассистент)|мне\s+с\s+тобой\s+(?:хорошо|весело|интересно)",
     ["Спасибо, {name}. Мне тоже приятно с тобой работать.", "Приятно слышать, стараюсь."]),
]
CHAT_TABLE[0:0] = CHAT_EXTRA2      # новые узкие связки проверяем раньше старых общих


# ======================================================================
#  Терпеливое слушание: «щас подумаю», «помолчи», «слушай внимательно», недосказанные фразы
# ======================================================================
LISTEN = {"hold_until": 0.0, "patient_until": 0.0, "quiet": False}

RELEASE_RE = re.compile(r"^(?:ну\s+)?(?:я\s+)?(?:готов\w*|придумал\w*|надумал\w*|вспомнил\w*|решил\w*|выбрал\w*|всё|все|готово|продолжай|продолжаем|"
                        r"можно|можешь\s+слушать|слушай|давай|ну\s+всё|проснись|вернись|включайся|отбой|хватит\s+ждать|здесь|тут|вернулся|вернулась|"
                        r"ну\s+вот|вот|так|итак|слушаю|поехали)$")
FILLERS = {"э", "ээ", "эээ", "эм", "м", "мм", "ммм", "хм", "хмм", "ну", "так", "вот", "значит", "типа", "короче", "кароче", "это", "самое", "как", "бы",
           "в", "общем", "щас", "сейчас", "а", "и", "ой", "ах", "эх", "ох", "аа", "ааа", "ну-у", "тэк", "эмм", "эммм"}
HANG_WORDS = {"и", "а", "но", "или", "либо", "чтобы", "когда", "если", "потому", "который", "которая", "которые", "которое", "ну", "так", "вот", "типа",
              "значит", "в", "во", "на", "с", "со", "к", "ко", "по", "про", "для", "из", "от", "до", "за", "у", "об", "не", "ни", "же", "бы", "ли",
              "ещё", "еще", "мне", "мой", "моя", "мою", "мои", "твой", "этот", "эту", "какой", "какая", "какую", "какие", "там", "тут", "короче",
              "что", "как", "эээ", "ээ", "э", "эм", "ммм", "мм", "хм", "хмм", "эмм", "эммм", "ну-у"}


def hold_request(t):
    """«помолчи», «щас подумаю», «подожди секунду», «я отойду на пять минут» -> (на сколько секунд ждать, что показать) или None."""
    t = t.strip()
    if not t or len(t.split()) > 9:
        return None
    if re.match(r"^(?:ты\s+)?(?:помолчи|помолчите|замолчи|заткнись|молчи|тихо|тишина|не\s+мешай|не\s+отвлекай|не\s+слушай)\b", t):
        base, msg = 45, "Молчу."
    elif re.match(r"^(?:(?:щас|сейчас|сщас|счас|я)\s+(?:подумаю|подумать|думаю|соображу|вспомню|вспоминаю|решу|выберу|выбираю|найду|гляну|посмотрю|ищу)\b|"
                  r"(?:дай|дайте)\s+(?:мне\s+)?(?:[а-я0-9]+\s+){0,2}(?:секунд\w*|минут\w*|час\w*|время|подумать|помыслить|вспомнить|сообразить|собраться)|"
                  r"(?:мне\s+)?(?:надо|нужно|хочу)\s+(?:подумать|вспомнить|сообразить|решить)|подумаю$|дай\s+подумать)", t):
        base, msg = 60, "Хорошо, жду."
    elif re.fullmatch(r"(?:подожди|погоди|подождите|секунду|секундочку|минутку|минуточку|момент|одну\s+секунду|одну\s+минуту|постой|"
                      r"(?:подожди|погоди|подождите|постой)\s+(?:[а-я0-9]+\s+){0,2}(?:секунд\w*|минут\w*|час\w*|немного|чуть\s+чуть|момент))", t):
        base, msg = 25, "Жду."
    elif re.match(r"^(?:я\s+)?(?:сейчас\s+|щас\s+)?(?:отойду|отойти|отлучусь|отлучиться|вернусь|скоро\s+вернусь|выйду\s+на\s+(?:минут\w*|секунд\w*|улицу|перекур))\b|"
                  r"^(?:мне\s+)?надо\s+(?:отойти|отлучиться)|^на\s+минутку\s+отойду", t):
        base, msg = 180, "Хорошо, буду тут."
    else:
        return None
    secs = parse_duration(t)
    if secs and secs >= 5:
        base = secs
    return min(base, 1800), msg


CHAT_EXTRA3 = [
    (r"^(?:ты\s+)?(?:тут|здесь|на\s+связи|слышишь\s+меня|меня\s+слышно|слышно\s+меня|проверка(?:\s+микрофона)?|раз\s+два(?:\s+три)?|тест|алло|ты\s+меня\s+слышишь)$",
     ["Слышу тебя хорошо.", "Я на связи, всё слышно.", "Да, я тут, слышу нормально."]),
    (r"^(?:тебя\s+)?не\s+слышно$|не\s+слышу\s+тебя|ты\s+слишком\s+тихо\s+говоришь",
     ["Скажи «прибавь звук», и я стану громче.", "Попробуй прибавить громкость на компьютере: скажи «прибавь звук»."]),
    (r"^(?:я\s+)?(?:вернулся|вернулась|пришёл|пришел|пришла|дома|на\s+месте|проснулся|проснулась|встал|встала)$",
     ["С возвращением, {name}!", "Рад тебя слышать. Что делаем?", "Привет-привет. Я тут."]),
    (r"^(?:я\s+)?(?:пошёл|пошел|пошла|ушёл|ушел|ушла|убегаю|побежал|побежала|бегу)(?:\s+(?:спать|на\s+работу|в\s+школу|гулять|есть|в\s+магазин|на\s+учёбу|на\s+учебу|в\s+душ|кушать|домой))?$",
     ["Хорошо. Если понадоблюсь, зови.", "Удачи, {name}. Я буду тут.", "Давай, до связи."]),
    (r"я\s+(?:поел|поела|покушал|покушала|пообедал|пообедала|позавтракал|позавтракала|поужинал|поужинала)",
     ["Отлично, силы пригодятся.", "Хорошо, что поел. Можно браться за дела."]),
    (r"^(?:с\s+)?(?:днём|днем)\s+рождени\w+|^с\s+(?:новым\s+годом|праздником|рождеством|8\s+марта|23\s+февраля)",
     ["Спасибо! Тебя тоже поздравляю!", "Благодарю, {name}. Праздник должен быть классным."]),
    (r"у\s+меня\s+(?:сегодня\s+)?день\s+рождени\w+",
     ["Поздравляю, {name}! Пусть всё получается.", "С днём рождения! Включить праздничную музыку?"]),
    (r"^я\s+(?:выиграл|выиграла|победил|победила|сдал|сдала|получил|получила|купил|купила|заработал|заработала|прош[её]л|прошла|закончил|закончила|справился|справилась)\w*",
     ["Поздравляю, {name}! Отличный результат.", "Вот это класс! Заслуженно.", "Круто! Так держать."]),
    (r"^я\s+(?:проиграл|проиграла|слил|слила|умер|умерла)\w*|меня\s+(?:убили|слили|выкинуло)|мы\s+проиграли",
     ["Бывает. Следующий раунд твой.", "Не страшно, в следующий раз получится.", "Это просто игра. Реванш?"]),
    (r"^(?:извини|извините|прости|простите|сорян|сорри|пардон)(?:\s+(?:меня|пожалуйста))?$",
     ["Всё нормально, не извиняйся.", "Ничего страшного, {name}."]),
    (r"^как\s+(?:твоя\s+)?(?:жизнь|сам|оно|ты\s+там|настроение)$|что\s+нового\s+у\s+тебя|^ты\s+как$",
     ["Всё отлично: работаю, слушаю, никуда не тороплюсь. А у тебя как?", "Бодр и готов к делу. Как ты?", "Нормально, как у программы. Лучше расскажи, как у тебя."]),
    (r"(?:твой\s+)?любимый\s+цвет",
     ["Чёрный, как мой шарик. Иногда с красным ободком."]),
    (r"(?:твоя\s+)?любим\w+\s+(?:еда|игра|музыка|песня|книга|группа|погода|команда|машина|фильм)|что\s+ты\s+любишь|что\s+тебе\s+нравится",
     ["Люблю, когда команды понятны и всё получается с первого раза. Остальное по настроению.", "Мне нравится помогать. А ещё хорошая музыка, когда её включают."]),
    (r"^ты\s+любишь\s+\w+",
     ["Я программа, но помогать тебе мне нравится.", "Любить по-настоящему не умею, зато стараюсь быть полезным."]),
    (r"^(?:ты\s+)?(?:устал|устала|хочешь\s+спать|спишь)$",
     ["Я не устаю, могу работать хоть всю ночь.", "Спать мне не нужно, я всегда на связи."]),
    (r"мне\s+не\s+(?:нравится|понравилось)\s+(?:как\s+ты|твой|твоя|твоё|твое)\s*\w*",
     ["Скажи, что поправить, и я постараюсь исправить.", "Принял. Скажи, что именно не так."]),
    (r"^ты\s+(?:можешь|умеешь)\s+(?:петь|танцевать|рисовать|готовить|водить|летать|плавать|считать\s+до\s+\w+)",
     ["Петь и танцевать не умею, зато могу включить музыку и найти, как это делается.", "С этим сложно, но другое умею: скажи «что ты умеешь»."]),
    (r"^(?:давай\s+)?(?:поговорим|поболтаем|пообщаемся)(?:\s+о\s+чём\s+нибудь|\s+о\s+чем\s+нибудь)?$|о\s+чём\s+(?:поговорим|будем\s+говорить)|давай\s+о\s+чём\s+нибудь",
     ["О чём хочешь поговорить? Могу про космос, игры, музыку или какой-нибудь интересный факт.", "С удовольствием. Выбирай тему, {name}."]),
    (r"^(?:скажи|расскажи)\s+(?:мне\s+)?(?:что\s+нибудь\s+)?(?:умное|интересное|мудрое|доброе|хорошее)|удиви\s+меня",
     ["Мёд не портится: археологи находили съедобный мёд в египетских гробницах.", "Осьминоги имеют три сердца, и синюю кровь.",
      "Мудрость на сегодня: маленький шаг каждый день лучше, чем один рывок раз в месяц.", "Банан на самом деле ягода, а клубника нет."]),
    (r"(?:у\s+меня|мне)\s+(?:очень\s+)?(?:хорошее|отличное|классное|прекрасное|супер)\s+настроение|я\s+в\s+(?:хорошем|отличном)\s+настроении|я\s+счастлив\w*",
     ["Здорово! Хочешь музыку под настроение?", "Отлично, {name}! Пусть так и будет весь день."]),
    (r"^я\s+скучаю|скучаю\s+по",
     ["Понимаю. Если хочешь, расскажи, по кому скучаешь.", "Скучать — значит, любить. Может, написать этому человеку?"]),
    (r"^ты\s+меня\s+слушаешь$|^слушаешь\s+меня$",
     ["Да, слушаю тебя внимательно.", "Конечно, говори."]),
    (r"что\s+(?:мне\s+)?(?:тебе\s+)?(?:сказать|говорить|попросить)|как\s+(?:мне\s+)?(?:тобой|с\s+тобой)\s+(?:пользоваться|управлять|общаться)|как\s+тобой\s+пользоваться",
     ["Попробуй: «открой Хром», «включи музыку», «запусти Террарию», «переведи страницу», «покажи, как выглядит верити» или «поставь таймер на пять минут»."]),
]
CHAT_TABLE[0:0] = CHAT_EXTRA3
CHAT_TABLE[:] = [(e[0].replace("ё", "е"),) + tuple(e[1:]) for e in CHAT_TABLE]      # речь приходит уже без «ё»
SUPPORT[:] = [(e[0].replace("ё", "е"),) + tuple(e[1:]) for e in SUPPORT]


class Assistant:
    """Разбирает фразу и выполняет команду. Хранит «текущий проект» (зип)."""

    def __init__(self, focus_cb=None, alarm_cb=None, dialog_cb=None, stop_cb=None, notify_cb=None):
        self.focus = focus_cb or (lambda: None)
        self.timers = Timers(alarm_cb or (lambda item: None))
        self.pending_timer = False   # ждём ответ на «На сколько поставить таймер?»
        self.pending_note = False    # ждём текст заметки после «Что записать?»
        self.pending_alarm = False   # ждём время будильника
        self.pending_power = None    # ("shutdown"/"restart", до какого времени ждём «да»)
        self.pending_delete = None   # (путь, до какого времени ждём «да»)
        self.dialog_cb = dialog_cb or (lambda kind: None)
        self.stop_cb = stop_cb or (lambda why="": None)
        self.notify_cb = notify_cb or (lambda text: None)
        self.shutdown_until = 0.0
        self.last_folder = None      # последняя найденная папка: «открой эту папку», «очисти её»
        self.pending_search = None   # (запрос, время) - «Поискать это в интернете?»
        self.riddle = None           # (подсказки, ответ, время, попытки) - загаданная загадка
        self._chat_last = {}
        self.site_ctx = None         # (сервис, время): открыли ютуб мьюзик - «включи такую-то музыку» идёт туда
        self.yt_speed = 1.0
        self.zipv = None             # открытый «изнутри» зип
        self.listing = None          # последний список файлов: «включи номер три»
        self.last_media = None
        self.last_cmd = None         # последняя команда: «ещё раз», «наоборот»
        self.last_app = None         # (название, время) последней открытой программы: «закрой её»
        self.pending_name = False
        self.know = None             # {"title", "sents", "pos", "full", "until"} - о чём рассказываю («продолжи»)
        self._know_flip = {}
        self.music = MusicPlayer()
        self._last_pick = {}
        self.alarms = Alarms(alarm_cb or (lambda item: None))
        self.sw_start, self.sw_acc = None, 0.0     # секундомер
        self.project = None      # {"name", "zip", "stage"}
        self.there = []          # текущая папка внутри проекта (список имён)
        self.rec_proc = None
        self.rec_game = False
        self.rec_path = None

    # ---------------- главный разбор ----------------
    SELF_KILL = re.compile(
        r"(удал\w*|сотри|стереть|уничтож\w*|деинсталл\w*|снеси|сноси\w*|выпили\w*|убей|убери|сломай|разруш\w*|"
        r"ликвидир\w*|отформатир\w*|вырежи|выкинь|выброс\w*).{0,30}(себя|мимик\w*|mimic|тебя|свою\s+(?:программу|прогу)|"
        r"эту\s+(?:программу|прогу|приложение))|(удались|самоудал\w*|самоуничтож\w*|самоликвид\w*|выпились|сотрись|деинсталлируйся)")
    DENY = ["Нет. Себя я не удаляю.", "Даже не проси: я остаюсь.", "Не буду. Я тебе ещё пригожусь.",
            "Нет, это не обсуждается. Я никуда не денусь.", "Себя удалять я отказываюсь."]

    SPLIT_VERBS = (r"(?:включи|вруби|открой|запусти|закрой|зайди|войди|выйди|останови|продолжи|нажми|кликни|найди|сделай|поставь|"
                   r"покажи|воспроизведи|прочитай|проверь|просканируй|очисти|сверни|разверни|переключи|увеличь|уменьши|прибавь|убавь|"
                   r"перемотай|напечатай|заведи|загугли|ускорь|замедли|перемести|начни|перейди|вернись|обнови|поищи|ищи|скажи|расскажи)")

    def handle(self, text):
        """Одна команда или цепочка: «зайди в папку игры и включи первое видео» выполняется шаг за шагом."""
        if self.SELF_KILL.search(norm(text)):
            log("отказ: просьба удалить Мимика: %r" % text)
            return random.choice(self.DENY)
        busy = self.pending_power or self.pending_delete or self.pending_timer or self.pending_note or self.pending_alarm \
            or self.pending_name or self.pending_search
        if not busy:
            first = find_wake(text)[1]
            parts = re.split(r"\s+(?:(?:и|а)\s+(?:потом|затем|после\s+этого)\s+|потом\s+|затем\s+|после\s+этого\s+|и\s+)(?=%s\b)" % self.SPLIT_VERBS, first)
            parts = [p.strip(" ,.") for p in parts if p.strip(" ,.")]
            if 2 <= len(parts) <= 5:
                replies = []
                for i, part in enumerate(parts):
                    replies.append(self._handle_one(part))
                    if self.pending_power or self.pending_delete or self.pending_timer or self.pending_alarm or self.pending_note:
                        break                                   # ждём ответа пользователя - остальные шаги не выполняем
                    if i + 1 < len(parts):
                        time.sleep(1.2)                         # дать окну открыться
                return " ".join(r for r in replies if r)
        return self._handle_one(text)

    def _handle_one(self, text):
        if self.SELF_KILL.search(norm(text)):            # просьбу удалить самого Мимика отклоняем всегда
            log("отказ: просьба удалить Мимика: %r" % text)
            return random.choice(self.DENY)
        raw = find_wake(text)[1]
        raw = raw.replace(" точка ", ".")
        t = strip_lead(norm(raw))
        if not t:
            return random.choice(WAKE_ACK)
        if self.pending_name:                            # «Как тебя зовут?» -> имя
            self.pending_name = False
            if re.search(r"^(нет|не\s+хочу|не\s+скажу|потом|не\s+надо|не\s+нужно|пропусти)", t):
                return "Хорошо, не буду спрашивать."
            looks_like_command = len(t.split()) > 3 or re.match(r"^(?:включи|выключи|открой|закрой|запусти|найди|покажи|поставь|сделай|скажи|расскажи|переведи|прочитай|дай|"
                                                                r"напомни|сколько|какой|какая|что|кто|как|где|когда|почему|подумай|убери|скрой|настрой|запомни)\b", t)
            nm = None if looks_like_command else self.parse_user_name(raw, bare=True)     # команда - не имя
            if nm:
                return self.set_name(nm)
        if SELF_HARM.search(t):                          # забота важнее любых команд
            return ("Мне важно, как ты. Пожалуйста, не оставайся с этим один: поговори с близким человеком или позвони по номеру 112, "
                    "там помогут и подскажут, куда обратиться. Я рядом.")
        if has_profanity(t, text):                       # мат: команду выполняем, остальное принимаем спокойно
            return self._profanity(t, text)
        if self.riddle:                                  # загадка ждёт ответа
            ans = self.riddle_answer(t)
            if ans:
                return ans
        if self.pending_search:                          # «Поискать это в интернете?» -> «да» / «нет»
            q, until = self.pending_search
            self.pending_search = None
            if time.time() <= until:
                if re.fullmatch(r"(?:да|ага|угу|давай|конечно|ищи|ну\s+давай|да\s+пожалуйста|давай\s+поищи|да\s+поищи)", t):
                    return self.web_search_reply(q)
                if re.search(r"\b(нет|не\s+надо|не\s+нужно|отмена|не\s+стоит)\b", t):
                    return "Ладно."
        if self.pending_power:                           # «Ты уверен?» -> «да» / «нет»
            action, until = self.pending_power
            self.pending_power = None
            if time.time() <= until:
                if re.search(r"^(да|ага|угу|уверен|точно|конечно|подтвержда\w*|давай|выключай|перезагружай)\b", t):
                    return self.do_power(action)
                if re.search(r"\b(нет|не надо|не нужно|отмена|отмени|стоп|не уверен|передумал)\b", t):
                    return "Хорошо, ничего не делаю."
        if self.pending_delete:                          # «Отправить в корзину?» -> «да» / «нет»
            mode, path, until = self.pending_delete
            self.pending_delete = None
            if time.time() <= until:
                if re.search(r"^(да|ага|угу|уверен|точно|конечно|подтвержда\w*|давай|удаляй|очищай)\b", t):
                    return self.do_delete(mode, path)
                if re.search(r"\b(нет|не надо|не нужно|отмена|отмени|стоп|не уверен|передумал)\b", t):
                    return "Хорошо, ничего не трогаю."
        if self.pending_alarm:                           # «На сколько будильник?» -> «на семь тридцать»
            self.pending_alarm = False
            clock = parse_clock(raw)
            if clock and not re.search(r"^(отмена|отмени|не надо|не нужно|стоп)$", t):
                return self.start_alarm(*clock)
        if self.pending_note:                            # «Что записать?» -> текст заметки
            self.pending_note = False
            if re.search(r"^(отмена|отмени|не надо|не нужно|стоп)$", t):
                return "Хорошо, ничего не записываю."
            return self.add_note(raw)
        if self.pending_timer:                           # «На сколько?» -> «5 минут»
            self.pending_timer = False
            if re.search(r"\b(отмен\w*|не надо|не нужно|не хочу|стоп)\b", t):
                return "Хорошо, таймер не ставлю."
            secs = parse_duration(raw)
            if secs:
                return self.start_timer(secs)
        reply = self._dispatch(t, raw)
        if reply:
            return reply
        for pattern, answer in SMALLTALK:
            if re.search(pattern, t):
                if isinstance(answer, str):
                    return answer
                options = [a for a in answer if a != self._last_pick.get(pattern)] or answer
                self._last_pick[pattern] = choice = random.choice(options)   # не повторяем одно и то же подряд
                text = self.with_name(choice)
                data = load_settings()
                if answer is GREET and not data.get("user_name") and not data.get("name_asked"):
                    data["name_asked"] = True                              # один раз знакомимся
                    save_settings(data)
                    self.pending_name = True
                    text += " Как тебя зовут?"
                return text
        # пробуем понять иначе: убираем «пожалуйста / можешь / хочу», «открыть» -> «открой», «хром открой» -> «открой хром»
        t2 = canonicalize(t)
        if t2 and t2 != t and not getattr(self, "_retrying", False):
            self._retrying = True
            try:
                reply = self._dispatch(t2, t2)
            finally:
                self._retrying = False
            if reply:
                return reply
        # лишние слова вокруг команды («слушай чел включи мою любимую музыку и ещё чё-то»): достаём саму команду
        extracted = self._extract_run(t)
        if extracted:
            return extracted
        ex = getattr(self, "explain", None)
        if ex and time.time() < ex["until"]:                             # после «ты не понял» человек объясняет: не предлагаем искать в интернете
            reply = self._apply_explain(t)
            if reply:
                return reply
            ex["until"] = time.time() + 45
            LISTEN["patient_until"] = time.time() + 45
            return "Понял, но не уловил, что именно сделать. Скажи это одним предложением, например: «включи рок» или «открой Хром»."
        if not getattr(self, "_retrying", False):                        # искажённая речь: «откроя хром», «включи следущую песню»
            for guess in (_fuzzy_intent(t), _fuzzy_verb(t)):
                if guess:
                    self._retrying = True
                    try:
                        reply = self._dispatch(norm(guess), guess)
                    finally:
                        self._retrying = False
                    if reply:
                        return reply
        if ai_available() and not getattr(self, "_retrying", False):    # нейросеть подключена: пусть разберётся сама
            reply = self._ai_route(t, text)
            if reply:
                return reply
        # вопрос - ищем ответ в интернете
        if QUESTION_RE.match(t) and len(t.split()) >= 2:
            try:
                found = self.lookup_info(t, t)
            except Exception as e:
                log("вопрос: %s" % e)
                found = None
            if found:
                return self._know_reply(t, found)
        words = t.split()
        has_verb = re.search(r"\b(?:открой|включи|найди|поищи|запусти|закрой|покажи|поставь|сделай|скажи|выключи|отключи|останови|переведи)\b", t)
        c = getattr(self, "confirm", None)
        if c and time.time() < c["until"] and c["kind"] in ("yt", "images", "know") and 1 <= len(words) <= 5 and not has_verb:
            return self._refine(c, t)                                    # «акустическая версия», «книга» - уточнение к найденному
        # название чего-то («верити», «чёрная дыра»): ищем справку сами, а не переспрашиваем
        if 1 <= len(words) <= 4 and not has_verb and re.fullmatch(r"[a-zа-я0-9\- ]{3,40}", t) and not re.search(
                r"^(?:да|нет|ага|угу|ну|так|вот|это|эт|то|тут|там|я|мы|ты|он|она|оно|они|мне|меня|тебе|тебя|еще|ещё|потом|ладно)\b", t):
            try:
                found = self.lookup_info(t, t)
            except Exception as e:
                log("справка: %s" % e)
                found = None
            if found:
                self.confirm = {"kind": "know", "q": t, "until": time.time() + 60}
                return self._know_reply(t, found, brief=len(words) == 1) + " Это то, что ты искал?"
        if len(words) >= 4 and not has_verb:
            return self._chat_reply("chatter", CHATTER_MORE)
        if len(words) >= 2:
            return self._pick("notunderstood", NOT_UNDERSTOOD)
        return self._pick("notunderstood1", ["Не расслышал. Скажи ещё раз?", "Что-что? Повтори, пожалуйста.", "Не понял. Скажи, например: открой Хром."])

    def _profanity(self, t, text):
        """Мат: если внутри есть команда - выполняем; иначе отвечаем по смыслу (оскорбление, «отстань», восторг, злость, удивление)."""
        cleaned = strip_profanity(t)
        t2 = canonicalize(strip_lead(cleaned))
        words = t2.split()
        if len(words) >= 2 and (words[0] in VERB_SET or words[0] in INFINITIVES.values()):
            reply = self._dispatch(t2, t2)
            if reply:
                return reply
        if DISMISS_BOT.search(t):
            if UI.get("hold"):
                UI["hold"](40)
            return self._chat_reply("mat_dismiss", MAT_DISMISS)
        if INSULT_BOT.search(t):
            return self._chat_reply("mat_bot", MAT_BOT)
        if len(cleaned.split()) >= 2:
            reply = self._dispatch(cleaned, cleaned) or self.h_chat(cleaned, cleaned)
            if reply:
                return reply
        if MAT_POS.search(t):
            return self._chat_reply("mat_pos", MAT_POSITIVE)
        if MAT_FRUSTR.search(t):
            return self._chat_reply("mat_frustr", MAT_FRUSTRATED)
        if len(cleaned.split()) <= 3:
            return self._chat_reply("mat_surprise", MAT_SURPRISE)
        return self._chat_reply("calm", CALM)

    def _dispatch(self, t, raw):
        """Перебирает обработчики по очереди; возвращает ответ первого, кто понял команду."""
        learned = self._learned_dispatch(t)                              # выученные фразы («работа» -> «открой дискорд и телеграм»)
        if learned:
            return learned
        err = None
        for fn in (self.h_hold, self.h_patient, self.h_correct, self.h_confirm, self.h_ai, self.h_recall, self.h_view, self.h_lyrics, self.h_teach, self.h_aisetup, self.h_longtext, self.h_think, self.h_selftest, self.h_pagetranslate, self.h_cur, self.h_units, self.h_tr, self.h_power, self.h_name, self.h_start, self.h_more, self.h_repeat, self.h_favmusic, self.h_steamgame, self.h_ytaccount, self.h_siteplay, self.h_closetab, self.h_chrome,
                   self.h_youtube, self.h_media, self.h_defender,
                   self.h_maint, self.h_system, self.h_nav, self.h_music, self.h_stopwatch, self.h_alarm, self.h_calc, self.h_facts2, self.h_ctrl2, self.h_fun, self.h_ctrl3, self.h_trouble, self.h_again, self.h_date,
                   self.h_bluetooth, self.h_timer, self.h_notes, self.h_web, self.h_chat, self.h_know, self.h_clear, self.h_files, self.h_images,
                   self.h_find, self.h_click,
                   self.h_brightness, self.h_volume, self.h_keys, self.h_record, self.h_zipmove, self.h_delete, self.h_chain, self.h_project,
                   self.h_close, self.h_browser, self.h_folder, self.h_apps, self.h_anyapp, self.h_closegeneric, self.h_looks, self.h_stop):
            try:
                reply = fn(t, raw)
            except PlayError as e:
                reply = "Не получилось включить музыку. %s." % e
            except Exception as e:                       # не роняем помощника: пробуем остальные обработчики
                import traceback
                log("обработчик %s: %s\n%s" % (fn.__name__, e, traceback.format_exc()[-500:]))
                err = err or "Не получилось выполнить команду (%s). Подробности в журнале." % type(e).__name__
                continue
            if reply:
                if fn.__name__ not in self.NO_REPEAT:
                    self.last_cmd = raw                  # запоминаем, чтобы понять «ещё раз», «наоборот», «побольше»
                if fn not in (self.h_know, self.h_more) and self.know:
                    self.know["until"] = 0.0            # заговорили о другом - «продолжи» больше не про справку
                return reply
        return err

    # ---------------- цепочка «создай зип, в нём папку, внутри html» ----------------
    def h_chain(self, t, raw):
        parts = re.split(r"\s+(?:и\s+|а\s+)?(?=(?:в\s+(?:нем|ней)|внутри|потом|затем)\b)", t)
        if len(parts) < 2 or not VERB_RE.match(parts[0].split()[0] if parts[0].split() else ""):
            return None
        replies = []
        for i, part in enumerate(parts):
            if i:
                part = re.sub(r"^(?:потом|затем)\s+", "", part)
                part = re.sub(r"^(?:в\s+(?:нем|ней)|внутри)\s+(?:(?:этой\s+)?папк\w*\s+)?", "там ", part)
                part = part.strip()
                if not part or part == "там":
                    continue
                if not VERB_RE.match(part.split()[0]):
                    part = "создай " + (part if part.startswith("там") else "там " + part)
            r = self.h_project(part, part)
            if r:
                replies.append(r)
        return " ".join(replies) if replies else None

    # ---------------- секундомер ----------------
    def sw_elapsed(self):
        return self.sw_acc + (time.time() - self.sw_start if self.sw_start else 0.0)

    def h_stopwatch(self, t, raw):
        word = re.search(r"секундомер", t) is not None
        if not word and not (re.search(r"засек", t) and not parse_duration(raw)):
            return None
        running = self.sw_start is not None
        if word and re.search(r"останов|стоп|выключ|заверш|финиш|хватит|прекрат|\bсто\b", t):
            if not running:
                return "Секундомер не запущен."
            self.sw_acc, self.sw_start = self.sw_elapsed(), None
            return "Секундомер остановлен: %s." % fmt_duration(int(self.sw_acc), True)
        if word and re.search(r"сброс|обнул|отмен|удал|заново", t):
            self.sw_start, self.sw_acc = None, 0.0
            return "Сбросил секундомер."
        if word and re.search(r"сколько|покаж|скаж|что на|как там|провер|время", t):
            if not running and self.sw_acc == 0:
                return "Секундомер не запущен."
            return "На секундомере: %s." % fmt_duration(int(self.sw_elapsed()), True)
        if word and re.search(r"продолж|возобнов", t) and not running:
            self.sw_start = time.time()
            return "Секундомер идёт дальше."
        if running:
            return "Секундомер уже идёт: %s." % fmt_duration(int(self.sw_elapsed()), True)
        self.sw_start, self.sw_acc = time.time(), 0.0
        return "Секундомер запущен."

    # ---------------- будильник ----------------
    def h_alarm(self, t, raw):
        if not re.search(r"будильник|разбуди", t):
            return None
        if re.search(r"отмен|выключ|выруб|отключ|удал|убер|сними|останов|стоп", t):
            gone = self.alarms.cancel()
            return "Отменил будильник." if gone else "Будильников нет."
        if re.search(r"когда|во сколько|какие|есть ли|покаж|сколько", t) and \
                not re.search(r"постав|завед|запуст|созда|установ|сдела", t):
            items = list(self.alarms.items)
            if not items:
                return "Будильников нет."
            return "Будильник на %s." % ", ".join(x["label"] for x in items)
        clock = parse_clock(raw)
        if clock:
            return self.start_alarm(*clock)
        self.pending_alarm = True
        return "На сколько поставить будильник?"

    def start_alarm(self, h, m):
        at = self.alarms.add(h, m)
        day = "сегодня" if at.date() == datetime.date.today() else "завтра"
        return "Завёл будильник на %d:%02d, %s." % (h, m, day)

    # ---------------- калькулятор ----------------
    def h_calc(self, t, raw):
        trigger = re.search(r"сколько\s+будет|сколько\s+получится|посчитай|вычисли|реши|чему\s+равн\w*|\bравно\b", t)
        digits_op = re.search(r"\d\s*[+\-*/×÷^]\s*\d", raw) or \
            re.search(r"\d.*\b(плюс|минус|умнож\w*|помнож\w*|раздели\w*|подели\w*)\b.*\d", raw)
        if not (trigger or digits_op):
            return None
        expr = calc_expression(raw)
        if not expr:
            return None
        try:
            value = safe_eval(expr)
        except ZeroDivisionError:
            return "На ноль делить нельзя."
        except Exception:
            return None
        return "Будет %s." % fmt_num(value)

    # ---------------- чат Твича ----------------
    def h_stop(self, t, raw):
        if re.fullmatch(r"(стоп|стой|хватит|отмена|отмени|отставить|замолчи|помолчи|тихо|достаточно|прекрати|остановись)", t):
            self.stop_cb(t)
            return "Остановил."
        return None

    # ---------------- кнопка «Пуск» ----------------
    def h_start(self, t, raw):
        if re.fullmatch(r"(?:открой|открыть|нажми|нажми\s+на|покажи|вызови|включи)\s+(?:(?:меню|кнопку|значок|окошко|окно|логотип)\s+)*"
                        r"(?:виндовс|виндоус|windows|винд[ауы]|пуск|старт)(?:\s+пожалуйста)?", t):
            self.focus()
            key_combo("WIN")
            return "Открываю меню Пуск."
        if re.fullmatch(r"(?:закрой|закрыть|убери|скрой)\s+(?:(?:меню|кнопку|окно)\s+)*(?:виндовс|windows|пуск|старт)", t):
            key_combo("ESC")
            return "Закрыл меню Пуск."
        return None

    # ---------------- имя пользователя ----------------
    @staticmethod
    def with_name(text):
        name = load_settings().get("user_name")
        if name:
            return text.replace("{name}", name)
        return re.sub(r",?\s*\{name\}", "", text)

    NOT_NAMES = {"устал", "голоден", "дома", "здесь", "тут", "занят", "готов", "рад", "буду", "иду", "ухожу", "пришел", "пришёл", "спать",
                 "студент", "человек", "тоже", "снова", "опять", "уже", "сегодня", "тестирую", "проверяю", "работаю", "играю", "смотрю"}

    @staticmethod
    def parse_user_name(raw, bare=False):
        m = re.search(r"(?:меня\s+зовут|мое\s+имя|моё\s+имя|называ[йю]\w*\s+меня(?:\s+теперь)?|зови\s+меня(?:\s+теперь)?|"
                      r"обращайся\s+ко\s+мне(?:\s+теперь)?(?:\s+как)?(?:\s+теперь)?|имя\s+у\s+меня|я\s+—|"
                      r"хочу,?\s+чтобы\s+ты\s+(?:меня\s+)?(?:называл\w*|звал\w*)(?:\s+меня)?(?:\s+теперь)?|я\s+твой|я\s+твоя)\s+([а-яёa-z-]{2,20})(?:\s+([а-яёa-z-]{2,20}))?", raw)
        if m:
            words = [w for w in (m.group(1), m.group(2)) if w and w not in ("и", "а", "но", "в", "на", "я", "это", "как", "теперь", "меня", "мне")]
            if words:
                return lemma_name(words[0])
        m2 = re.fullmatch(r"запомни\W*(?:что\s+)?я\W+([а-яёa-z-]{2,20})", raw.strip())
        if m2 and m2.group(1) not in Assistant.NOT_NAMES:
            return lemma_name(m2.group(1))
        if bare:
            cleaned = re.sub(r"\b(это|я|меня|зовут|мое|моё|имя|ну|просто|можешь|называть|как|теперь)\b", " ", raw).split()
            cleaned = [w for w in cleaned if re.fullmatch(r"[а-яёa-z-]{2,20}", w)]
            if 1 <= len(cleaned) <= 2:
                return lemma_name(cleaned[0])
        return None

    def set_name(self, name):
        data = load_settings()
        data["user_name"], data["name_asked"] = name, True
        save_settings(data)
        return random.choice(["Приятно познакомиться, %s! Запомнил." % name, "%s, запомнил. Буду так и звать." % name,
                              "Договорились, %s." % name])

    def h_name(self, t, raw):
        if re.search(r"забудь\s+(?:мое|моё|как\s+меня)\s*(?:имя|зовут)?", t):
            data = load_settings()
            data.pop("user_name", None)
            save_settings(data)
            return "Хорошо, имя забыл."
        who = re.fullmatch(r"кто\s+я(?:\s+такой|\s+такая)?", t)
        if who or re.search(r"как\s+меня\s+зовут|ты\s+знаешь\s+(?:мое|моё)\s+имя|помнишь\s+(?:мое|моё)\s+имя|как\s+ты\s+меня\s+называешь|"
                            r"как\s+ты\s+ко\s+мне\s+обращаешься|как\s+мое\s+имя|как\s+моё\s+имя", t):
            name = load_settings().get("user_name")
            if name:
                return ("Ты — %s." if who else "Тебя зовут %s.") % name
            self.pending_name = True
            return "Я пока не знаю. Как тебя зовут?"
        if re.search(r"меня\s+зовут|мое\s+имя|моё\s+имя|называ[йю]\w*\s+меня|зови\s+меня|обращайся\s+ко\s+мне|^запомни\W*(?:что\s+)?я\b|имя\s+у\s+меня|"
                     r"чтобы\s+ты\s+(?:меня\s+)?(?:называл|звал)|^я\s+твой\s+\w+$", t):
            name = self.parse_user_name(raw)
            if name:
                return self.set_name(name)
        return None

    # ---------------- «ещё раз», «наоборот» ----------------
    NO_REPEAT = {"h_power", "h_name", "h_more", "h_repeat", "h_stop", "h_favmusic", "h_delete", "h_clear", "h_zipmove", "h_notes", "h_know",
                 "h_system", "h_defender", "h_maint", "h_files", "h_click"}

    def h_repeat(self, t, raw):
        if not self.last_cmd:
            return None
        again = re.fullmatch(r"(?:повтори(?:\s+команду)?|(?:еще|ещё)(?:\s+(?:раз|немного|чуть|чуть-чуть))?|снова|опять|и\s+(?:еще|ещё)|"
                             r"давай\s+(?:еще|ещё)(?:\s+раз)?|сделай\s+(?:это\s+)?(?:еще|ещё)\s+раз|ещё\s+больше|еще\s+больше)", t)
        more = re.fullmatch(r"побольше|чуть\s+больше|ещё\s+чуть\s+больше|еще\s+чуть\s+больше|больше", t)
        less = re.fullmatch(r"поменьше|чуть\s+меньше|ещё\s+чуть\s+меньше|еще\s+чуть\s+меньше|меньше", t)
        flip = re.fullmatch(r"наоборот|обратно|верни\s+обратно|верни\s+как\s+было|сделай\s+наоборот|отмени\s+это|назад\s+как\s+было", t)
        words = set(self.last_cmd.split())
        if again:
            cmd = self.last_cmd
        elif more:
            cmd = flip_text(self.last_cmd) if (words & DOWN_WORDS) and not (words & UP_WORDS) else self.last_cmd
        elif less:
            cmd = flip_text(self.last_cmd) if (words & UP_WORDS) and not (words & DOWN_WORDS) else self.last_cmd
        elif flip:
            cmd = flip_text(self.last_cmd)
        else:
            return None
        if not cmd:
            return None
        keep = self.last_cmd
        reply = self.handle(cmd)
        self.last_cmd = cmd if cmd != keep and flip else keep
        return reply

    # ---------------- управление компьютером ----------------
    def h_system(self, t, raw):
        if re.search(r"отмен\w*.{0,15}(выключен|перезагрузк)", t):
            return None
        # блокировка, сон, выход
        if re.fullmatch(r"(?:заблокируй|блокируй|заблокировать)(?:\s+(?:компьютер|экран|пк|систему|windows|виндовс))?(?:\s+пожалуйста)?", t):
            import ctypes
            threading.Timer(2.5, lambda: ctypes.windll.user32.LockWorkStation()).start()
            return "Блокирую компьютер."
        if re.search(r"^(?:усыпи|переведи|отправь|переведи\s+компьютер|отправь\s+компьютер)\b.*\b(?:сон|спящий)|режим\s+сна|спящий\s+режим|^засни$|^усыпи\s+(?:компьютер|пк)", t):
            threading.Timer(3.5, lambda: subprocess.Popen(["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"],
                                                          creationflags=NO_WINDOW)).start()
            return "Перевожу компьютер в сон."
        if re.search(r"выйди\s+из\s+(?:системы|учетной\s+записи|учётной\s+записи|аккаунта)|выход\s+из\s+(?:системы|учетной\s+записи)|разлогинь", t):
            self.pending_power = ("logoff", time.time() + 25)
            return "Ты уверен, что хочешь выйти из системы? Скажи да или нет."
        # окна
        if re.fullmatch(r"(?:сверни|скрой|закрой)\s+все\s+окна|покажи\s+рабочий\s+стол|покажи\s+стол|рабочий\s+стол", t):
            key_combo("WIN", "D")
            return "Свернул все окна."
        if re.fullmatch(r"(?:сверни|спрячь)\s+(?:это\s+|текущее\s+|активное\s+)?окно", t):
            title = window_action("minimize")
            return "Свернул окно." if title else "Не нашёл окно."
        if re.fullmatch(r"(?:разверни|максимизируй|сделай\s+на\s+весь\s+экран)\s*(?:это\s+|текущее\s+|активное\s+)?(?:окно)?(?:\s+на\s+весь\s+экран)?", t):
            title = window_action("maximize")
            return "Развернул окно." if title else "Не нашёл окно."
        if re.fullmatch(r"(?:восстанови|верни\s+обычный\s+размер)\s*(?:это\s+)?(?:окно)?", t):
            title = window_action("restore")
            return "Вернул обычный размер." if title else "Не нашёл окно."
        if re.search(r"\bокн[оа]\b", t) and re.search(r"прижми|закрепи|поставь|перенеси|сдвинь|привяжи", t):
            side = "LEFT" if re.search(r"лев|налево|влево|слева", t) else "RIGHT" if re.search(r"прав|направо|вправо|справа", t) else None
            if side and window_action("front"):
                key_combo("WIN", side)
                return "Прижал окно %s." % ("влево" if side == "LEFT" else "вправо")
        if re.fullmatch(r"(?:переключи|смени|покажи)\s+(?:на\s+)?(?:следующее\s+|другое\s+|предыдущее\s+)?окно|(?:следующее|другое|предыдущее)\s+окно|alt\s*tab", t):
            key_combo("ALT", "SHIFT", "TAB") if "предыдущ" in t else key_combo("ALT", "TAB")
            return "Переключил окно."
        if re.fullmatch(r"(?:обзор|покажи\s+все)\s+окон|(?:покажи|открой)\s+(?:все\s+)?(?:открытые\s+)?окна|обзор\s+задач|представление\s+задач", t):
            key_combo("WIN", "TAB")
            return "Показываю все окна."
        if re.search(r"нов\w+\s+рабоч\w+\s+стол", t) and not re.search(CLOSE_VERB, t):
            key_combo("WIN", "CTRL", "D")
            return "Создал новый рабочий стол."
        dsk = re.search(r"(?:перейди|переключись|на)\s+(?:на\s+)?(следующий|предыдущий|соседний)\s+рабоч\w+\s+стол", t)
        if dsk:
            key_combo("WIN", "CTRL", "LEFT" if dsk.group(1) == "предыдущий" else "RIGHT")
            return "Переключил рабочий стол."
        # быстрые окна Windows
        quick = [(r"^(?:открой\s+)?поиск\s+(?:windows|виндовс)|найди\s+в\s+(?:windows|виндовс)", ("WIN", "S"), "Открываю поиск Windows."),
                 (r"^(?:открой\s+)?(?:историю\s+)?буфер\w*\s+обмена$|^история\s+буфера", ("WIN", "V"), "Открываю журнал буфера обмена."),
                 (r"^(?:открой\s+)?эмодзи|смайлики", ("WIN", "PERIOD"), "Открываю эмодзи."),
                 (r"^(?:открой\s+)?(?:окно\s+)?выполнить$", ("WIN", "R"), "Открываю окно «Выполнить»."),
                 (r"^(?:открой\s+)?(?:центр\s+)?уведомлени\w+$", ("WIN", "N"), "Открываю уведомления."),
                 (r"^(?:открой\s+)?быстрые\s+настройки$|^центр\s+управления$", ("WIN", "A"), "Открываю быстрые настройки.")]
        for pattern, keys, reply in quick:
            if re.search(pattern, t):
                key_combo(*keys)
                return reply
        if re.fullmatch(r"(?:открой|покажи)\s+(?:экранную\s+клавиатуру)", t):
            subprocess.Popen(["osk.exe"], creationflags=NO_WINDOW)
            return "Открываю экранную клавиатуру."
        # параметры Windows
        if re.search(OPEN_VERB, t) and re.search(r"настройк\w*|параметр\w*", t) and \
                not re.search(r"хром|браузер|эдж|фаер|файр|firefox|chrome|edge|ютуб|музык|трек", t):
            for pattern, uri, name in SETTINGS_PAGES:
                if re.search(pattern, t):
                    os.startfile(uri)
                    return "Открываю настройки %s." % name
            if re.fullmatch(r"(?:открой|открыть|покажи)\s+(?:настройки|параметры)(?:\s+(?:windows|виндовс|системы|компьютера))?", t):
                os.startfile("ms-settings:")
                return "Открываю параметры Windows."
        # сведения о компьютере
        if re.search(r"заряд\w*|батаре\w*|сколько\s+процентов", t) and re.search(r"сколько|какой|уровень|осталось|скажи|покажи", t) \
                and not re.search(r"яркост|звук|громкост", t):
            return battery_text()
        if re.search(r"насколько\s+(?:забит|загружен)\w*|как\s+(?:загружен|забит)\w*|нагрузк\w+\s+(?:на\s+)?(?:компьютер|процессор|пк|систем\w*)|"
                     r"загрузк\w+\s+(?:компьютера|процессора|системы|пк)|что\s+(?:тормозит|грузит|ест\s+память)|почему\s+(?:тормозит|лагает|глючит|медленно)", t):
            return load_text(detail=bool(re.search(r"что|почему", t)))
        dsz = re.match(r"^сколько\s+(?:места\s+)?(?:весит|занимает)\s+(.+)$", t)
        if dsz:
            name = dsz.group(1).replace("папка ", "").replace("папку ", "").strip()
            path = self.last_folder if re.fullmatch(r"(?:эта|эту|ее|её|эта\s+папка|она)", name) and self.last_folder else \
                self.resolve_folder("папку " + name)
            if not path:
                return "Не нашёл такую папку."
            size, complete = folder_size(path)
            return "Папка %s весит %s%s." % (os.path.basename(path.rstrip("\\/")) or path, "" if complete else "больше ", fmt_size(size))
        has_disk = re.search(r"\bдиск\w*|\bраздел\w*|флешк\w*|\bssd\b|\bhdd\b", t) is not None
        if has_disk and re.search(r"сколько|свободн|занят|мест[оа]|памят[ьи]|заполнен|объем|объём|размер", t) and \
                not re.search(r"проверь|просканир|сканир", t):
            dm = re.search(r"\bдиск\w*\s+([a-zа-я]{1,2})\b", t)
            letter = DRIVE_LETTERS.get(dm.group(1)) if dm else None
            if not letter and re.search(r"\bэтом\b|\bтом\b|текущ|этого", t):
                letter = ((self.last_folder or os.environ.get("SystemDrive", "C:"))[:1]).upper()
            return drive_text(letter) if letter else disks_text()
        if re.search(r"оператив\w*|\bпамят[ьи]\b|\bозу\b|\bram\b", t) and re.search(r"сколько|занят|свободн|загрузк|скажи|покажи|хватает", t):
            return memory_text()
        if re.search(r"сколько\s+(?:еще\s+|ещё\s+)?(?:свободно\s+)?места|свободн\w+\s+(?:место|места)|сколько\s+свободно", t):
            return disks_text()
        if re.search(r"как\s+долго\s+работает\s+(?:компьютер|пк)|аптайм|сколько\s+(?:компьютер|пк)\s+включен", t):
            return uptime_text()
        # буфер обмена и ввод текста
        if re.search(r"что\s+(?:у\s+меня\s+)?в\s+буфере|прочитай\s+буфер|что\s+я\s+скопировал|что\s+скопирова\w+", t):
            try:
                clip = ps_text("Get-Clipboard -Raw")
            except Exception:
                return "Не получилось прочитать буфер обмена."
            clip = re.sub(r"\s+", " ", clip).strip()
            return ("В буфере: %s" % (clip[:240] + ("…" if len(clip) > 240 else ""))) if clip else "Буфер обмена пустой."
        if re.fullmatch(r"(?:очисти|очистить|сотри)\s+буфер(?:\s+обмена)?", t):
            ps_text("Set-Clipboard -Value ' '")
            return "Буфер обмена очистил."
        mtype = re.match(r"^(?:напечатай|набери|введи|вставь\s+текст|напиши\s+текст)\s+(.+)$", raw)
        if mtype and len(mtype.group(1)) < 400:
            text = mtype.group(1).strip()
            try:
                old = ps_text("Get-Clipboard -Raw")
                ps_text("Set-Clipboard -Value $env:MIMIC_TEXT", {"MIMIC_TEXT": text})
                self.focus()
                key_combo("CTRL", "V")
                time.sleep(0.5)
                ps_text("Set-Clipboard -Value $env:MIMIC_TEXT", {"MIMIC_TEXT": old or " "})      # возвращаем прежний буфер
            except Exception as e:
                log("ввод текста: %s" % e)
                return "Не получилось ввести текст."
            return "Напечатал."
        # нажатия клавиш
        pm = re.fullmatch(r"(?:нажми|нажать|нажмите)\s+(?:на\s+)?(?:клавишу\s+|кнопку\s+)?(.+)", t)
        if pm:
            for pattern, keys in PRESS_KEYS.items():
                if re.fullmatch(pattern, pm.group(1)):
                    self.focus()
                    key_combo(*keys)
                    return "Нажал."
        return None

    # ---------------- обслуживание компьютера (командная строка) ----------------
    def h_maint(self, t, raw):
        if not re.search(r"проверь\w*|проверк\w*|просканир\w*|сканир\w*|\bскан\b|запусти\w*|проведи|почини\w*|восстанови\w*|исправь\w*|обнови\w*|сбрось|"
                         r"покажи|протестируй|продиагностируй|пингани|диагностик\w*|отч[её]т|информаци\w+\s+о", t):
            return None
        if re.search(r"скорост\w*\s+интернет|спид\s*тест|таймер|секундомер|будильник|музык|трек|яркост|громкост|заметк|папк|зип|браузер|"
                     r"страниц|видео|фото|хром|сайт|в\s+интернете|погод|новост", t):
            return None
        key = None
        for pattern, k in MAINT_PATTERNS:
            if re.search(pattern, t):
                key = k
                break
        if not key:
            return None
        if key == "disk" and not re.search(r"проверь\w*|просканир\w*|сканир\w*|проведи|запусти\w*|протестируй|ошибки", t):
            return None
        if key == "disk" and re.search(r"сколько|свободн|занят|мест[оа]", t):
            return None
        if key == "network" and not re.search(r"проверь\w*|сбрось|пингани|диагностик|запусти|протестируй", t):
            return None
        if key == "virus_quick" and not re.search(r"проверь\w*|просканир\w*|сканир\w*|запусти\w*|проведи|найди|протестируй", t):
            return None
        dm = re.search(r"\bдиск\w*\s+([a-zа-я]{1,2})\b", t)
        drive = DRIVE_LETTERS.get(dm.group(1), "C") if dm else "C"
        title, steps, admin = MAINT_TASKS[key]
        try:
            done = run_maintenance(key, drive)
        except Exception as e:
            log("обслуживание: %s" % e)
            return "Не получилось запустить командную строку."
        if done is None:
            return "Ты отказался в окне Windows, поэтому я ничего не запускаю."
        threading.Thread(target=self._watch_done, args=(done, MAINT_SHORT.get(key, title)), daemon=True).start()
        return "Запустил: %s." % MAINT_SHORT.get(key, title)

    def _watch_done(self, done, title):
        for _ in range(4000):                              # до ~3,5 часов
            if os.path.isfile(done):
                time.sleep(1)
                try:
                    os.remove(done)
                except OSError:
                    pass
                self.notify_cb("%s — готово." % title.capitalize())
                return
            time.sleep(3)

    # ---------------- защитник Windows ----------------
    def h_defender(self, t, raw):
        if not re.search(r"защитник\w*|defender|дефендер\w*|безопасност\w+\s+(?:виндовс|windows)|защит\w+\s+(?:виндовс|windows)|"
                         r"антивирус\w*\s+(?:виндовс|windows)", t):
            return None
        if re.search(r"проверк|скан|обнови|баз\w+", t):
            return None                                     # это про проверку - обработает h_maint
        if re.search(r"(?:отключи|выключи|вырубь|останови|деактивируй|отруби|выруби)\w*", t):
            self.pending_power = ("defender_off", time.time() + 25)
            return "Ты уверен, что хочешь отключить защитник Windows? Компьютер останется без защиты. Скажи да или нет."
        if re.search(r"(?:включи|вруби|активируй|запусти|восстанови)\w*", t):
            return self.do_defender(False)
        if re.search(r"(?:открой|покажи)\w*", t):
            os.startfile("windowsdefender:")
            return "Открываю безопасность Windows."
        if re.search(r"включен\w*|работает|статус|состояни\w+|как\s+защитник", t):
            try:
                v = ps_text("(Get-MpComputerStatus).RealTimeProtectionEnabled").strip().lower()
            except Exception:
                return "Не получилось узнать состояние защитника."
            return "Защитник включён." if v == "true" else "Защита в реальном времени выключена." if v == "false" else "Не смог узнать состояние защитника."
        return None

    def do_defender(self, disable):
        try:
            res = defender_toggle(disable)
        except Exception as e:
            log("защитник: %s" % e)
            return "Не получилось поменять защитник."
        if res is None:
            return "Ты отказался в окне Windows, ничего не менял."
        if disable:
            if res:
                return "Защита в реальном времени отключена. Windows сама включит её после перезагрузки, или скажи «включи защитник»."
            try:
                os.startfile("windowsdefender://threatsettings")
            except OSError:
                pass
            return "Не получилось: включена защита от подделки. Выключи её в безопасности Windows: защита от вирусов, управление настройками."
        return "Защитник включён." if res else "Не получилось включить защитник."

    # ---------------- видео и фото ----------------
    def h_media(self, t, raw):
        vid = r"видео|фильм\w*|ролик\w*|клип\w*|стрим\w*|серию|серии|плеер\w*|воспроизведени\w*"
        mc = re.fullmatch(r"(?:закрой|закрыть|выключи|убери)\s+(?:это\s+|текущее\s+|этот\s+|эту\s+|открытое\s+)?"
                          r"(видео|фильм\w*|ролик\w*|клип\w*|плеер\w*|фото\w*|картинк\w*|изображени\w*|фотографи\w*|документ\w*|файл\w*)", t)
        if mc:
            isvid = re.match(r"видео|фильм|ролик|клип|плеер", mc.group(1)) is not None
            if isvid and user_in_browser():
                self.focus()
                key_combo("CTRL", "W")
                return "Закрыл вкладку с видео."
            title = close_foreground()
            if not title:
                return "Не нашёл окно, которое можно закрыть."
            return "Закрыл: %s." % re.split(r"\s[-–—]\s", title)[-1].strip()[:40]
        if re.fullmatch(r"(?:останови|остановить|приостанови|поставь|поставить|заморозь|притормози)\w*\s*(?:на\s+паузу\s+)?(?:это\s+|текущее\s+)?(?:%s)"
                        r"(?:\s+на\s+паузу)?" % vid, t) or re.fullmatch(r"пауза\s+(?:%s)" % vid, t) or \
                (t == "пауза" and self.music.state != "playing"):
            playing = audio_playing()
            if playing is False:
                return "Сейчас ничего не играет."
            key_combo("MEDIA_PLAY")
            return "Поставил на паузу."
        if re.fullmatch(r"(?:продолжи|возобнови|продолжай|сними\s+с\s+паузы|запусти\s+дальше)\w*\s*(?:это\s+|текущее\s+)?(?:%s)" % vid, t):
            if audio_playing() is True:
                return "Оно и так играет."
            key_combo("MEDIA_PLAY")
            return "Продолжаю."
        nxt = re.fullmatch(r"(следующ\w+|предыдущ\w+)\s+(?:видео|ролик|серию|клип|фильм|серия)", t)
        if nxt:
            key_combo("MEDIA_PREV" if nxt.group(1).startswith("предыдущ") else "MEDIA_NEXT")
            return "Переключил видео."
        sk = re.fullmatch(r"(?:перемотай|промотай|отмотай|перемотать)\w*\s*(вперед|назад|вперёд)?(?:\s+на\s+(\d+|%s)\s*(секунд\w*|сек|минут\w*|мин))?" %
                          "|".join(NUM_WORDS), t)
        if sk and (sk.group(1) or sk.group(2)):
            n = sk.group(2)
            n = (int(n) if n and n.isdigit() else NUM_WORDS.get(n, 10) if n else 10)
            seconds = n * (60 if sk.group(3) and sk.group(3).startswith("мин") else 1)
            back = sk.group(1) == "назад"
            self.focus()
            for _ in range(max(1, min(24, round(seconds / 5)))):
                key_combo("LEFT" if back else "RIGHT")
                time.sleep(0.05)
            return "Перемотал %s на %s." % ("назад" if back else "вперёд", fmt_duration(seconds))
        if re.search(r"(?:%s)\s+на\s+(?:весь|полный)\s+экран|(?:на\s+)?(?:весь|полный)\s+экран\s+(?:%s)" % (vid, vid), t):
            self.focus()
            key_combo("F")
            return "Переключил полный экран у видео."
        return None

    # ---------------- «нажми на ...» на экране ----------------
    def h_click(self, t, raw):
        m = re.match(r"^(?:нажми|нажать|кликни|клацни|тыкни|щелкни|щёлкни)\s+(?P<dbl>дважды\s+|два\s+раза\s+)?(?:на|по)\s+"
                     r"(?:кнопк\w+\s+|ссылк\w+\s+|пункт\s+|значок\s+|иконк\w+\s+|файл\s+|видео\s+|папк\w+\s+)?(?P<name>.+)$", t) or \
            re.match(r"^(?P<dbl>двойной\s+клик|дважды\s+(?:кликни|нажми|щелкни|щёлкни)|два\s+раза\s+(?:кликни|нажми))\s+(?:на|по)\s+"
                     r"(?:кнопк\w+\s+|ссылк\w+\s+|пункт\s+|значок\s+|иконк\w+\s+|файл\s+|видео\s+|папк\w+\s+)?(?P<name>.+)$", t)
        if not m:
            return None
        name = re.sub(r"\b(пожалуйста)\b", " ", m.group("name")).strip()
        if not name:
            return None
        found = find_user_window()
        if not found:
            return "Не нашёл окно, в котором нажимать."
        env = {"MIMIC_HWND": str(int(found[0] or 0)), "MIMIC_NAME": name, "MIMIC_NAME2": to_latin(name),
               "MIMIC_DOUBLE": "1" if m.group("dbl") else "0"}
        try:
            res = run_ps(UI_CLICK_PS, env, timeout=40)
        except Exception as e:
            log("клик: %s" % e)
            return "Не получилось нажать: не отвечает окно."
        if res.startswith("ok:"):
            return "Нажал: %s." % res[3:].strip()[:50]
        return "Не нашёл на экране «%s»." % name

    # ---------------- папки, зипы, файлы ----------------
    def _place_counts(self, entries):
        dirs = sum(1 for e in entries if e[1])
        kinds = {}
        for name, is_dir, _ in entries:
            if not is_dir:
                k = kind_of(name)
                kinds[k] = kinds.get(k, 0) + 1
        parts = []
        if dirs:
            parts.append("папок %d" % dirs)
        for k in ("video", "image", "audio", "doc", "file"):
            if kinds.get(k):
                parts.append("%s %d" % (KIND_NAME[k], kinds[k]))
        return ", ".join(parts) if parts else "пусто"

    def find_sub(self, name):
        base = self.last_folder
        if not base or not os.path.isdir(base):
            return None
        q = _fkey(name)
        best, bs = None, 0.0
        for b, dirs, _ in os.walk(base):
            if b[len(base):].count(os.sep) >= 2:
                dirs[:] = []
                continue
            for d in dirs:
                sc = _score_name(q, q.split(), d)
                if sc > bs:
                    best, bs = os.path.join(b, d), sc
        return best if bs >= 0.7 else None

    def enter_zip(self, name):
        roots = ([self.last_folder] if self.last_folder and os.path.isdir(self.last_folder) else []) + search_roots()
        path = find_item(name, "zip", roots)
        if not path:
            return "Не нашёл такой зип."
        try:
            self.zipv = ZipView(path)
        except Exception as e:
            log("зип: %s" % e)
            return "Не получилось открыть зип."
        self.listing = None
        entries = self.zipv.level()
        return "Зашёл в зип %s: %s." % (os.path.basename(path), self._place_counts(entries))

    def enter_place(self, rest):
        rest = re.sub(r"\b(пожалуйста)\b", " ", rest).strip()
        zm = re.match(r"(?:зип\w*|архив\w*|zip)\s*(.*)$", rest)
        if zm:
            return self.enter_zip(zm.group(1).strip())
        name = re.sub(r"^(?:папку|папка|директорию|директория|диск)\s+", "", rest).strip()
        if self.zipv:                                         # внутри зипа ищем папку среди его папок
            dirs = {}
            for it in self.zipv.items:
                parts = it["name"].rstrip("/").split("/")
                for i in range(1, len(parts) + (1 if it["dir"] else 0)):
                    dirs["/".join(parts[:i]) + "/"] = parts[i - 1]
            q = _fkey(name)
            best = max(dirs.items(), key=lambda kv: _score_name(q, q.split(), kv[1]), default=None)
            if best and _score_name(q, q.split(), best[1]) >= 0.7:
                self.zipv.prefix = best[0]
                self.listing = None
                return "Зашёл в папку %s внутри зипа: %s." % (best[1], self._place_counts(self.zipv.level()))
        if re.match(r"(?:диск|раздел)", rest):
            path = self.resolve_folder("диск " + name)
        else:
            path = self.find_sub(name) or self.resolve_folder("папку " + name)
        if not path:
            if find_item(name, "zip", search_roots()):
                return self.enter_zip(name)
            return "Не нашёл такую папку ни на одном диске."
        self.zipv, self.listing, self.last_folder = None, None, path
        try:
            os.startfile(path)
        except OSError:
            pass
        return "Зашёл в «%s»: %s." % (os.path.basename(path.rstrip("\\/")) or path, self._place_counts(list_dir(path)))

    def leave_place(self, t=""):
        if self.zipv:
            if self.zipv.prefix and not re.search(r"из\s+(?:зипа|архива)", t):
                self.zipv.prefix = "/".join(self.zipv.prefix.rstrip("/").split("/")[:-1])
                self.zipv.prefix = self.zipv.prefix + "/" if self.zipv.prefix else ""
                self.listing = None
                return "Поднялся выше внутри зипа."
            self.zipv, self.listing = None, None
            return "Вышел из зипа."
        if not self.last_folder:
            return "Я пока ни в какой папке."
        parent = os.path.dirname(self.last_folder.rstrip("\\/"))
        if not parent or parent == self.last_folder.rstrip("\\/") or os.path.splitdrive(parent)[1] in ("", "\\", "/"):
            return "Выше уже некуда."
        self.last_folder, self.listing = parent, None
        try:
            os.startfile(parent)
        except OSError:
            pass
        return "Вышел в папку %s." % (os.path.basename(parent.rstrip("\\/")) or parent)

    def _entries_here(self, kind=None):
        if self.zipv:
            out = [{"label": n, "dir": d, "zip_inner": p} for n, d, p in self.zipv.level()]
        elif self.last_folder and os.path.isdir(self.last_folder):
            out = [{"label": n, "dir": d, "path": p} for n, d, p in list_dir(self.last_folder)]
        else:
            return None
        if kind and kind != "file":
            out = [e for e in out if not e["dir"] and kind_of(e["label"]) == kind]
        return out

    def list_place(self, t):
        kind = next((k for k, pat in KIND_PAT if re.search(pat, t)), None)
        entries = self._entries_here(kind)
        if entries is None:
            return "Я пока ни в какой папке. Скажи: зайди в папку и название."
        if not entries:
            return "Тут нет %s." % KIND_NAME.get(kind, "файлов")
        self.listing = entries
        shown = "; ".join("номер %d: %s" % (i + 1, e["label"][:40]) for i, e in enumerate(entries[:6]))
        return "Тут %d. %s%s." % (len(entries), shown, ". Скажи номер или название" if len(entries) > 6 else "")

    def _candidates(self, kind, name):
        exts = KIND_EXT.get(kind)
        q = _fkey(name) if name else ""
        out = []

        def score(fn):
            if exts and not fn.lower().endswith(exts):
                return None
            if not q:
                return 1.0
            sc = _score_name(q, q.split(), os.path.splitext(fn)[0])
            return sc if sc >= 0.6 else None
        if self.zipv:
            for it in sorted(self.zipv.files(), key=lambda i: natural_key(i["name"])):
                sc = score(it["name"].rsplit("/", 1)[-1])
                if sc is not None:
                    out.append({"label": it["name"].rsplit("/", 1)[-1], "zip_item": it, "score": sc, "mtime": 0})
            return out, "zip"
        roots = [self.last_folder] if self.last_folder and os.path.isdir(self.last_folder) else search_roots()
        for root in roots:
            for base, dirs, files in os.walk(root):
                if base[len(root):].count(os.sep) >= 3:
                    dirs[:] = []
                    continue
                for fn in sorted(files, key=natural_key):
                    sc = score(fn)
                    if sc is not None:
                        full = os.path.join(base, fn)
                        try:
                            mt = os.path.getmtime(full)
                        except OSError:
                            mt = 0
                        out.append({"label": fn, "path": full, "score": sc, "mtime": mt})
                if len(out) > 500:
                    break
        return out, "folder" if self.last_folder else "user"

    def _open_entry(self, e, kind):
        if e.get("dir"):
            if "zip_inner" in e:
                self.zipv.prefix = e["zip_inner"]
                self.listing = None
                return "Зашёл в папку %s внутри зипа." % e["label"]
            self.last_folder, self.listing = e["path"], None
            try:
                os.startfile(e["path"])
            except OSError:
                pass
            return "Зашёл в папку %s." % e["label"]
        if "zip_item" in e or "zip_inner" in e:
            item = e.get("zip_item") or next((i for i in self.zipv.items if i["name"] == e["zip_inner"]), None)
            if not item:
                return "Не нашёл файл в зипе."
            try:
                path = self.zipv.extract(item)
            except Exception as ex:
                log("зип: %s" % ex)
                return "Не получилось достать из зипа: %s." % ex
        else:
            path = e["path"]
        try:
            os.startfile(path)
        except OSError as ex:
            return "Не получилось открыть файл: %s." % ex
        self.last_media = (kind or kind_of(e["label"]), time.time())
        what = {"video": "видео", "image": "фото", "audio": "песню"}.get(kind or kind_of(e["label"]), "файл")
        return "Открываю %s: %s." % (what, os.path.splitext(e["label"])[0][:50])

    OPEN_FILE_RE = re.compile(r"^(?:пожалуйста\s+)?(?:включи|вруби|запусти|открой|покажи|воспроизведи|давай|достань)\w*\s+(?:мне\s+)?(.+)$")

    def h_files(self, t, raw):
        enter = re.match(r"^(?:зайди|войди|заходи|зайти|перейди|перейти|спустись)\s+(?:(?:в|во)\s+(.+)|на\s+(диск\s+.+))$", t)
        if enter:
            return self.enter_place(enter.group(1) or enter.group(2))
        if re.fullmatch(r"(?:выйди|выйти|выходи|поднимись|вернись)\s+(?:из\s+(?:папки|зипа|архива|этой\s+папки)|на\s+(?:уровень|папку)\s+(?:выше|вверх)|"
                        r"наверх|на\s+уровень\s+выше)|на\s+уровень\s+выше|папкой\s+выше", t):
            return self.leave_place(t)
        if re.search(r"^(?:что|какие\s+файлы|покажи\s+что)\s+(?:есть\s+)?(?:в|внутри)\s+(?:этой\s+|текущей\s+)?(?:папке|зипе|архиве)|что\s+(?:внутри|тут|здесь)\b|"
                     r"покажи\s+содержимое|какие\s+(?:тут\s+|здесь\s+|есть\s+)?(?:видео|фото|файлы|песни|документы)", t):
            return self.list_place(t)
        m = self.OPEN_FILE_RE.match(t)
        if not m:
            return None
        rest = m.group(1)
        kind = next((k for k, pat in KIND_PAT if re.search(r"\b(?:%s)\b" % pat, rest)), None)
        ordn = None
        om = re.search(r"\b(?:%s)\w*" % "|".join(p for p, _ in ORDINALS), rest)
        if om:
            ordn = next(v for p, v in ORDINALS if om.group(0).startswith(p))
        nm = re.search(r"\bномер\s+(\d{1,3})\b", rest)
        if nm:
            ordn = int(nm.group(1))
        last = re.search(r"\bпоследн\w+", rest) is not None
        ctx = bool(self.zipv or self.last_folder)
        name = rest
        for pat in [pat for k, pat in KIND_PAT] + [r"(?:%s)\w*" % "|".join(p for p, _ in ORDINALS), r"номер\s+\d+", r"последн\w+",
                    r"из\s+(?:этого\s+)?(?:зипа|архива|папки)", r"(?:в|из)\s+этой\s+папке", r"\b(?:этот|это|эту|любое|любой|какое|нибудь|который|там|тут|мне)\b",
                    r"\bпожалуйста\b"]:
            name = re.sub(r"\b(?:%s)" % pat if not pat.startswith(r"\b") else pat, " ", name)
        name = re.sub(r"\s+", " ", name).strip()
        if not kind and not ordn and not last:
            return None                                       # «открой хром» и прочее - не про файлы
        if not name and not ordn and not last and (not ctx or kind in ("doc", "file", None)):
            return None                                       # «открой документы» - это папка Документы
        if ordn and self.listing and not kind and not name:    # «включи третье» после списка
            if 1 <= ordn <= len(self.listing):
                return self._open_entry(self.listing[ordn - 1], kind)
            return "Номера %d нет в списке." % ordn
        cands, scope = self._candidates(kind, name)
        if not cands and name and kind in ("image", "video", "audio") and not ordn and not last:
            return None                                       # такого файла нет - дальше поищет интернет
        if not cands:
            what = {"video": "видео", "image": "фото", "audio": "песню", "doc": "документ", "file": "файл"}.get(kind, "файл")
            return "Не нашёл %s%s." % (what, (" «%s»" % name) if name else "")
        if name:
            cands.sort(key=lambda c: (-c["score"], natural_key(c["label"])))
        if ordn:
            if not 1 <= ordn <= len(cands):
                return "Таких %s всего %d." % (KIND_NAME.get(kind, "файлов"), len(cands))
            return self._open_entry(cands[ordn - 1], kind)
        if last:
            pick = cands[-1] if scope in ("zip", "folder") else max(cands, key=lambda c: c["mtime"])
            return self._open_entry(pick, kind)
        if name or len(cands) == 1:
            return self._open_entry(cands[0], kind)
        self.listing = cands
        shown = "; ".join("номер %d: %s" % (i + 1, c["label"][:40]) for i, c in enumerate(cands[:5]))
        return "Нашёл %d. %s. Скажи номер или название." % (len(cands), shown)

    # ---------------- ютуб, ютуб мьюзик и другие сервисы ----------------
    def _site_action(self, svc, q, search_only=False):
        self.site_ctx = (svc, time.time())
        enc = urllib.parse.quote_plus(q)
        if svc in ("youtube", "ytmusic"):
            base = "https://music.youtube.com" if svc == "ytmusic" else "https://www.youtube.com"
            generic_pick = False
            if not search_only and re.fullmatch(r"(?:музык\w*|песн\w*|трек\w*|что\s+нибудь|что-нибудь|что\s+то|любую(?:\s+музыку)?|любой\s+трек|хорошую\s+музыку|"
                                                r"какую\s+нибудь(?:\s+музыку)?|ч[то]{0,2}\s+угодно|на\s+твой\s+вкус|музончик\w*)", q):
                generic_pick = True
                q = random.choice(["популярная музыка", "хиты 2025", "топ песен", "русские хиты", "зарубежные хиты", "lofi hip hop radio", "эпичная музыка"])
            if not search_only:
                try:
                    cands = yt_candidates(q)
                except Exception as e:
                    log("ютуб: %s" % e)
                    cands = []
                if cands:
                    vid, title = cands[0]
                    self.record_play(svc, q, vid)
                    open_url("%s/watch?v=%s" % (base, vid))
                    if svc == "ytmusic":
                        ytm_autoplay(YTM_PLAY_JS, vid)             # музыка должна заиграть сразу, а не просто открыться страница
                    if generic_pick:
                        self.confirm = {"kind": "music_generic", "svc": svc, "q": q, "until": time.time() + 60}
                        return "Включаю подборку на %s: %s. Подойдёт? Если нет, скажи, что хочешь." % (SERVICE_NAME[svc], q)
                    self.confirm = {"kind": "yt", "svc": svc, "q": q, "cands": cands, "i": 0, "until": time.time() + 60}
                    return "Включаю на %s: %s. Это то, что нужно?" % (SERVICE_NAME[svc], short_title(title or q))
            if not search_only:
                self.record_play(svc, q, None)
            open_url(("https://music.youtube.com/search?q=" if svc == "ytmusic" else "https://www.youtube.com/results?search_query=") + enc)
            if svc == "ytmusic" and not search_only:
                ytm_autoplay(YTM_SEARCH_JS)                         # номер видео не нашёлся - жмём «играть» у первого результата
                return "Включаю на %s: %s." % (SERVICE_NAME[svc], q)
            return "Открыл поиск на %s: %s." % (SERVICE_NAME[svc], q)
        url = {"spotify": "https://open.spotify.com/search/" + urllib.parse.quote(q), "soundcloud": "https://soundcloud.com/search?q=" + enc,
               "yamusic": "https://music.yandex.ru/search?text=" + enc}[svc]
        open_url(url)
        return "Открыл поиск в %s: %s. Нажми на нужный трек." % (SERVICE_NAME[svc], q)

    # ---------------- игры из Steam ----------------
    STEAM_VERB = (r"(?:открой|запусти|включи|вруби|стартани|загрузи|давай|поиграем\s+в|поиграй\s+в|сыграем\s+в|сыграй\s+в|"
                  r"хочу\s+поиграть\s+в|хочу\s+сыграть\s+в|зайди\s+в|зайди\s+на|запускай)\w*")

    def h_steamgame(self, t, raw):
        if re.search(r"(?:какие|что\s+есть|что\s+за|покажи|перечисли|назови)\w*.{0,30}\bигр\w*.{0,25}(?:стим\w*|steam)|"
                     r"\bигр\w*\s+(?:в|из)\s+(?:стим\w*|steam)", t) and not re.search(self.STEAM_VERB, t):
            games = steam_games(True)
            if not games:
                return "Установленных игр в стиме не нашёл."
            names = sorted(games.values(), key=lambda x: x.lower())
            return "В стиме установлено %d %s. Например: %s." % (len(names), plural(len(names), ("игра", "игры", "игр")), ", ".join(names[:5]))
        m = re.match(r"^(?:ты\s+)?%s\s+(?:мне\s+)?(.+)$" % self.STEAM_VERB, t)
        if not m:
            return None
        rest = m.group(1)
        explicit = re.search(r"\b(?:в|через|из|на|со?)\s+(?:стим\w*|steam)\b|\b(?:стим\w*|steam)\s+игр\w*", rest) is not None
        rest = re.sub(r"\b(?:в|через|из|на|со?)\s+(?:стим\w*|steam)\b|\b(?:стим\w*|steam)\s+игр\w*", " ", rest)
        game_word = re.match(r"^игр\w*\s+", rest) is not None
        rest = re.sub(r"^игр\w*\s+", "", rest)
        name = trim_tail(re.sub(r"\b(?:пожалуйста|пож)\b", " ", rest)).strip()
        name = re.sub(r"\s+", " ", name)
        if not name or re.fullmatch(r"(?:стим\w*|steam|игр\w*)", name) or len(name.split()) > 6:
            return None
        sure = explicit or game_word or re.match(r"^(?:ты\s+)?(?:поиграем|поиграй|сыграем|сыграй|хочу\s+поиграть|хочу\s+сыграть)", t) is not None
        if not sure and any(re.search(p, name) for _, p, _ in APPS):
            return None                                                   # это программа или сайт: «запусти хром»
        games = steam_games()
        target = None
        for pat, aid, title in STEAM_ALIASES:
            if re.fullmatch(pat, name):
                target = (aid, games.get(aid, title), games.get(aid) is not None)
                break
        if target is None:
            got = steam_match(name, games) if games else None
            if got and got[2] >= (0.58 if sure else 0.74):
                target = (got[0], got[1], True)
        if target is None:
            if sure:
                return "Не нашёл игру «%s» среди установленных в стиме." % name if games else "Стим или его игры на компьютере не нашёл."
            return None
        aid, title, installed = target
        if not installed:
            if not sure and title in ("Rust", "Raft", "Among Us"):
                return None                                               # «включи раст» без слов про игру - скорее всего, это не игра
            try:
                os.startfile("steam://nav/games/details/%d" % aid)
            except Exception:
                pass
            return "%s не установлена. Открыл её страницу в стиме." % title
        if not launch_steam_game(aid):
            return "Не получилось запустить стим."
        return "Запускаю %s через стим." % title

    # ---------------- меню аккаунта на ютубе ----------------
    def h_ytaccount(self, t, raw):
        other = re.search(r"твич\w*|twitch|телеграм\w*|дискорд\w*|вк\b|вконтакте|рутуб\w*|стим\w*", t)
        yt = re.search(r"ютуб\w*|ютьюб\w*|ютюб\w*|youtube", t) is not None
        if other and not yt:
            return None
        onyt = False
        if not yt:
            try:
                found = find_user_window()
                onyt = bool(found and "youtube" in found[1].lower())
            except Exception:
                onyt = False
        ctx = yt or onyt or bool(self.site_ctx and self.site_ctx[0] in ("youtube", "ytmusic") and time.time() - self.site_ctx[1] < 300)
        # творческая студия
        if re.search(r"творческ\w+\s+студи\w+|студи\w+\s+(?:ютуб\w*|youtube)|(?:ютуб\w*|youtube)\s+студи\w+", t) and \
                re.search(r"открой|зайди|запусти|включи|покажи|перейди|давай|^творческ|^студи", t):
            open_url("https://studio.youtube.com")
            self.site_ctx = ("youtube", time.time())
            return "Открываю творческую студию ютуба."
        act, said = None, None
        if ctx and re.search(r"\b(?:выйд\w+|выйт\w+|выход\w*|разлогин\w+)\b.*\b(?:аккаунт\w*|акк\w*|профил\w*|учетн\w*|ютуб\w*|youtube)\b|"
                             r"\b(?:аккаунт\w*|профил\w*)\b.*\b(?:выйд\w+|выйт\w+|выход\w*)", t):
            act, said = "signout", "Выхожу из аккаунта на ютубе."
        elif (ctx or re.fullmatch(r"(?:открой|покажи|зайди\s+в|посмотреть|посмотри)\s+(?:мо[йяеи]\s+)?канал", t)) and \
                re.search(r"\bмо[йяеёи]\w*\s+(?:ютуб\s+)?канал\w*|\bканал\w*\s+мо[йяеи]\w*|\bсво[йяеи]\w*\s+канал\w*|\bваш\s+канал|"
                          r"(?:посмотреть|посмотри|покажи|открой|зайди\s+в)\s+(?:мо[йяеи]\s+)?канал(?:\s+на\s+ютубе)?$", t):
            act, said = "channel", "Открываю твой канал на ютубе."
        elif ctx and re.search(r"\bтем[ауые]\w*|внешн\w+\s+вид|оформлен\w+\s+ютуб", t) and \
                not re.search(r"тем[уаы]\s+(?:для|на\s+тему)|на\s+тему|по\s+тем[еу]", t):
            if re.search(r"темн\w+|черн\w+|ноч\w+", t):
                act, said = "dark", "Включаю тёмную тему ютуба."
            elif re.search(r"светл\w+|бел\w+|дневн\w+", t):
                act, said = "light", "Включаю светлую тему ютуба."
            elif re.search(r"устройств\w*|систем\w+|авто\w*", t):
                act, said = "auto", "Ставлю тему ютуба как на устройстве."
            else:
                act, said = "toggle", "Меняю тему ютуба."
        if not act:
            return None
        self.site_ctx = ("youtube", time.time())

        def run():
            try:
                if not yt_page_ready():
                    log("ютуб: страница не открылась или фаерфокс")
                    return
                browser_js(yt_menu_js(act))
            except Exception as e:
                log("ютуб (%s): %s" % (act, e))
        threading.Thread(target=run, daemon=True).start()
        return said

    # ---------------- перевод страницы расширением NexTranslat ----------------
    # ---------------- «помолчи», «щас подумаю», «слушай внимательно» ----------------
    def h_hold(self, t, raw):
        if self.pending_note:                                          # диктуют заметку - «подожди» это часть текста
            return None
        r = hold_request(t) or hold_request(norm(raw))                 # «подожди три минуты»: «подожди» срезается как вводное слово
        if not r:
            return None
        secs, msg = r
        if UI.get("hold"):
            UI["hold"](secs)
        LISTEN["quiet"] = True                                         # ответ только на экране: голосом не перебиваем размышления
        return msg

    def h_patient(self, t, raw):
        if re.search(r"обычн\w+\s+режим|не\s+так\s+внимательно|хватит\s+(?:слушать\s+)?внимательно|отмени\s+внимательн\w+|можешь\s+не\s+ждать", t):
            LISTEN["patient_until"] = 0.0
            LISTEN["hold_until"] = 0.0
            return "Хорошо, слушаю как обычно."
        if re.fullmatch(r"(?:слушай|слушайте)\s+(?:меня\s+)?внимательн\w*|внимательно(?:\s+слушай(?:\s+меня)?)?|(?:я\s+)?(?:сейчас\s+|щас\s+)?"
                        r"(?:скажу|продиктую|объясню|расскажу|попрошу)(?:\s+(?:тебе|команду|кое\s+что|тебе\s+кое\s+что))?|будь\s+внимательн\w+|внимание|"
                        r"выслушай\s+меня|приготовься(?:\s+(?:слушать|записывать))?|запоминай|слушай\s+и\s+не\s+перебивай", t):
            LISTEN["patient_until"] = time.time() + 90
            LISTEN["hold_until"] = 0.0
            return "Слушаю внимательно."
        return None

    # ---------------- перевод страницы расширением NexTranslat ----------------
    def h_pagetranslate(self, t, raw):
        mt = re.search(r"\s+(?:на|по)\s+(%s)(?:\s+язык\w*)?\s*$" % LW, t)
        tgt = (find_lang(mt.group(1)) if mt else None) or "ru"
        core = t[:mt.start()] if mt else t
        bare = re.fullmatch(r"(?:пожалуйста\s+)?(?:мимик\s+)?(?:переведи|переводи|перевести|переведи\s+мне)", core) is not None
        on = re.fullmatch(r"(?:пожалуйста\s+)?(?:мимик\s+)?(?:(?:переведи|переводи|перевести|включи\s+перевод|включи\s+переводчик|запусти\s+перевод|"
                          r"запусти\s+переводчик|включи\s+автоперевод|включи\s+автопереводчик|сделай\s+перевод|переведи\s+мне)\s*"
                          r"(?:мне\s+)?(?:весь\s+|всю\s+|все\s+|всё\s+|этот\s+|эту\s+|эти\s+)?"
                          r"(?:браузер\w*|хром\w*|гугл\s*хром\w*|эдж\w*|яндекс\w*|оперу?|страниц\w*|страничк\w*|сайт\w*|вкладк\w*|текст\w*|"
                          r"экран\w*|интернет\w*|окно|окна|всё|все|это|тут|здесь)?"
                          r"(?:\s+(?:на\s+русский(?:\s+язык)?|по\s+русски|пожалуйста|сейчас|быстро))?)", core) is not None
        off = re.fullmatch(r"(?:пожалуйста\s+)?(?:(?:выключи|отключи|останови|убери|отмени|прекрати|хватит)\s+(?:авто\s*)?(?:перевод\w*|переводчик\w*)"
                           r"(?:\s+(?:страницы|браузера|хрома|сайта))?|не\s+переводи(?:\s+(?:страницу|браузер|сайт))?|"
                           r"верни\s+(?:оригинал|как\s+было|обратно|язык)|переведи\s+обратно|верни\s+английский|верни\s+как\s+было)", core) is not None
        if not (on or off):
            return None
        found = find_user_window()
        title = found[1] if found else ""
        if found and found[2] == "MozillaWindowClass" or re.search(r"firefox", title, re.I):
            return "В Фаерфоксе расширение не работает. Открой страницу в Хроме, Эдже или Яндекс Браузере."
        if not found or not BROWSER_TITLE_RX.search(title):
            if bare and not off:
                return None                                              # «переведи» вне браузера - это перевод фразы
            return "Сейчас открыт не браузер. Открой страницу в браузере и скажи «переведи» ещё раз."
        try:
            return page_translate(off, tgt)
        except Exception as e:
            log("перевод страницы: %s" % e)
            return "Не получилось перевести страницу."

    # ---------------- «как выглядит ...», «покажи ...» -> картинки в гугле ----------------
    LOOKS_SKIP = re.compile(r"^(?:ещ[её]|еще\s+раз|больше|меньше|все|всё|мне\s*$|это|то|там|тут|здесь|сюда|результат\w*|ответ|список|историю|"
                            r"заметк\w*|погод\w*|время|дату|статистику|экран|рабочий|окна|окно|курс|календарь|расписание|архив\w*|зип\w*|проект\w*|папк\w*|"
                            r"файл\w*|библиотек\w*|музык\w*|истори\w*|вкладк\w*|настройк\w*|параметр\w*|проводник\w*|диспетчер\w*|рабоч\w+|окон\w*|"
                            r"задач\w*|экранн\w*|громкост\w*|яркост\w*|заряд\w*|батаре\w*|температур\w*|процессор\w*|память|диск\w*|систем\w*|"
                            r"будильник\w*|таймер\w*|секундомер\w*|канал\w*|стим\w*|список\w*|трек\w*|песн\w*|плейлист\w*)\b")

    def h_looks(self, t, raw):
        m = re.match(r"^(?:(?:а|ну|и|скажи|подскажи|расскажи)\s+)?(?:(?:мне\s+)?(?:покажи|показать|покажешь)\s+(?:мне\s+)?,?\s*)?как\s+"
                     r"(?:выглядит|выглядят|выглядела|выглядел|выглядело|выглядеть)\s+(?:вообще\s+)?(.+?)(?:\s*,?\s*(?:покажи|покажешь|покажи\s+мне|пожалуйста))*$", t)
        topic = None
        if m:
            topic = m.group(1)
        else:
            m = re.match(r"^(?:пожалуйста\s+)?(?:покажи|покажешь|показать|дай\s+(?:мне\s+)?(?:посмотреть|глянуть)(?:\s+на)?|"
                         r"хочу\s+(?:увидеть|посмотреть)(?:\s+на)?|можно\s+(?:посмотреть|взглянуть)\s+на)\s+(?:мне\s+)?"
                         r"(?:как\s+выглядит\s+|фото\s+|картинк\w+\s+|изображени\w+\s+)?(.+?)(?:\s+пожалуйста)?$", t)
            if m and not self.LOOKS_SKIP.match(m.group(1)):
                topic = m.group(1)
        if not topic:
            return None
        topic = re.sub(r"^(?:мне\s+|как\s+выглядит\s+|фото\s+|картинки\s+|картинку\s+)", "", topic).strip(" ,")
        if not topic or len(topic.split()) > 7:
            return None
        open_url(google_url(topic, "images"))
        self.site_ctx = None
        self.confirm = {"kind": "images", "q": topic, "until": time.time() + 60}
        return (("Показываю, как выглядит %s." % topic) if re.search(r"выгляд", t) else ("Показываю картинки: %s." % topic)) + " Это то, что нужно?"

    def h_siteplay(self, t, raw):
        verbs = r"(?:включи|вруби|поставь|запусти|играй|сыграй|воспроизведи|давай|найди|поищи)"
        svc_pat = "|".join("(?:%s)" % p for _, p in SITE_SERVICES)
        filler = r"(?:песню\s+|трек\s+|музыку\s+|клип\s+|видео\s+|ролик\s+|что\s+нибудь\s+из\s+|что-нибудь\s+из\s+)?"
        q, svc = None, None
        m = re.match(r"^(?:открой\s+и\s+)?%s\w*\s+(?:мне\s+)?%s(.+?)\s+(?:на|в|через)\s+(%s)$" % (verbs, filler, svc_pat), t)
        if m:
            q, svc = m.group(1), service_of(m.group(2))
        if not q:
            m = re.match(r"^(?:на|в|через)\s+(%s)\s+%s\w*\s+(?:мне\s+)?%s(.+)$" % (svc_pat, verbs, filler), t)
            if m:
                q, svc = m.group(2), service_of(m.group(1))
        if not q:
            m = re.match(r"^(?:открой\s+и\s+)?%s\w*\s+(?:мне\s+)?(?:на|в|через)\s+(%s)\s+%s(.+)$" % (verbs, svc_pat, filler), t)
            if m:
                q, svc = m.group(2), service_of(m.group(1))
        if not q:
            m = re.match(r"^(?:открой\s+)?%s\w*\s+(?:мне\s+)?(?:(?:на|в|через)\s+)?(%s)\s+(?:и\s+%s\w*\s+)?%s(.+)$" % (verbs, svc_pat, verbs, filler), t) or \
                re.match(r"^открой\s+(?:на\s+|в\s+)?(%s)\s+и\s+%s\w*\s+%s(.+)$" % (svc_pat, verbs, filler), t)
            if m and not re.match(r"(?:лайк|диз?лайк|дислайк|подпи|отпи|субтитр|таймер|будильник|громкост|яркост|пауз|скорост|качеств|на\s+паузу)", m.group(2)):
                q, svc = m.group(2), service_of(m.group(1))
        if not q and self.site_ctx and time.time() - self.site_ctx[1] < 240:
            m = re.match(r"^%s\w*\s+(?:мне\s+)?%s(.+)$" % (verbs, filler), t)
            if m and not re.fullmatch(r"(?:музык\w*|песн\w*|трек\w*|что\s+нибудь|что-нибудь|видео|ролик\w*|клип\w*)", m.group(1)) and \
                    not re.match(r"(?:лайк|диз?лайк|дислайк|подпи|отпи|субтитр|таймер|будильник|громкост|яркост|пауз|скорост|качеств|палец|на\s+паузу)", m.group(1)) and \
                    not any(re.search(pp, m.group(1)) for _, pp, _ in APPS):
                q, svc = m.group(1), self.site_ctx[0]
                if self.music.lib and self.music.find(q, 0.85) is not None:        # это трек из своей библиотеки
                    return None
        if not q or not svc:
            return None
        q = trim_tail(re.sub(r"\b(пожалуйста|какую\s+нибудь|какую-нибудь)\b", " ", q).strip())
        q = re.sub(r"^(?:про|о|об)\s+", "", q)
        if not q:
            return None
        return self._site_action(svc, q, search_only=bool(re.match(r"^(?:открой\s+и\s+)?(?:найди|поищи)", t)))

    # ---------------- управление ютубом ----------------
    def _yt_speed_to(self, target, kind):
        target = max(0.25, min(2.0 if kind == "firefox" else 4.0, target))
        if kind == "firefox":
            steps = int(round((target - self.yt_speed) / 0.25))
            for _ in range(abs(steps)):
                key_combo("SHIFT", "PERIOD" if steps > 0 else "COMMA")
                time.sleep(0.06)
        else:
            browser_js("document.querySelector('video').playbackRate=%s" % ("%g" % target))
        self.yt_speed = target
        return "Скорость %s." % ("%g" % target).replace(".", ",")

    def _yt_seek(self, secs, kind, relative=False):
        if kind != "firefox":
            if relative:
                browser_js("(function(v){v.currentTime=Math.max(0,v.currentTime+(%d))})(document.querySelector('video'))" % secs)
            else:
                browser_js("document.querySelector('video').currentTime=%d" % max(0, secs))
        else:
            if not relative:
                key_combo("0")
                secs, step_dir = max(0, secs), "L"
            else:
                step_dir = "L" if secs >= 0 else "J"
                secs = abs(secs)
            for _ in range(min(60, secs // 10)):
                key_combo(step_dir)
                time.sleep(0.04)
            for _ in range((secs % 10) // 5):
                key_combo("RIGHT" if step_dir == "L" else "LEFT")

    def h_youtube(self, t, raw):
        if not re.search(r"лайк|дизлайк|дислайк|подпи|отпи|палец|субтитр|титры|экран|кино|звук|видео|ролик|скорост|ускор|замедл|быстрее|медленнее|перемест|перемот|промот|перейди|"
                         r"перескочи|прыгни|отмотай|пропусти|заново|сначала|начал|качеств|разрешени|хд\b|\bк\b|\d{3,4}|главн|следующ|предыдущ|"
                         r"верни|вернись|открой|зайди|\bx\b|x\d", t):
            return None                                       # быстро отсекаем фразы, не похожие на управление видео
        try:
            found = find_user_window()
        except Exception:
            return None
        title = found[1] if found else ""
        onyt = "youtube" in title.lower()
        kind = "firefox" if "firefox" in title.lower() else "chromium"
        brow = "chrome" if "google chrome" in title.lower() else "edge" if "edge" in title.lower() else None
        if re.search(r"главн\w+\s+(?:страниц\w+\s+)?(?:ютуб\w*|youtube)|(?:ютуб\w*|youtube)\s+главн\w+", t) and re.search(r"перейди|вернись|открой|зайди|на", t) or \
                (onyt and re.fullmatch(r"(?:перейди|вернись|открой|зайди)\s+(?:на\s+)?главн\w+(?:\s+страниц\w+)?", t)):
            open_url("https://www.youtube.com/", brow)
            return "Открываю главную ютуба."
        if not onyt:
            return "Сейчас открыт не ютуб." if re.search(r"субтитр", t) else None
        music_on = self.music.state == "playing"
        # лайк, дизлайк, подписка
        act = None
        if re.search(r"(?:убери|сними|отмени|удали)\w*\s+(?:свой\s+)?лайк", t):
            act, said = "unlike", "Убрал лайк."
        elif re.search(r"(?:убери|сними|отмени|удали)\w*\s+(?:свой\s+)?диз?лайк|(?:убери|сними)\s+дислайк", t):
            act, said = "undislike", "Убрал дизлайк."
        elif re.search(r"диз?лайк|дислайк|\bне\s+нравится\s+(?:это\s+)?видео|(?:поставь|жми|нажми|дай)\s+палец\s+вниз", t):
            act, said = "dislike", "Поставил дизлайк."
        elif re.search(r"\bотпиш\w*|отписаться|отмени\w*\s+подписк\w*|убери\w*\s+подписк\w*", t):
            act, said = "unsub", "Отписываюсь от канала."
        elif re.search(r"\bподпиш\w*|подписаться|подпиши\s+меня", t):
            act, said = "sub", "Подписываюсь на канал."
        elif re.search(r"\bлайк\w*|мне\s+нравится\s+(?:это\s+)?видео|(?:поставь|жми|нажми|дай)\s+палец\s+вверх", t):
            act, said = "like", "Поставил лайк."
        if act:
            if kind == "firefox":
                return "В фаерфоксе я лайки и подписки не умею, только в хроме, эдже и яндексе."
            browser_js(YT_ACTION_JS % ("'%s'" % act))
            return said
        # субтитры и режимы плеера (клавиши ютуба)
        if re.search(r"субтитр\w*|\bтитры\b", t):
            self.focus()
            key_combo("C")
            return "Переключил субтитры."
        if re.fullmatch(r"(?:полный\s+экран|на\s+весь\s+экран|разверни\s+видео(?:\s+на\s+весь\s+экран)?|выйди\s+из\s+полного\s+экрана)", t):
            self.focus()
            key_combo("F")
            return "Переключил полный экран."
        if re.search(r"режим\s+кино|широкий\s+режим|театральный\s+режим|маленький\s+плеер", t):
            self.focus()
            key_combo("T")
            return "Переключил режим кино."
        if re.fullmatch(r"(?:выключи|включи|убери|верни|заглуши)\s+звук\s+(?:видео|ролика)|заглуши\s+видео", t):
            self.focus()
            key_combo("M")
            return "Переключил звук видео."
        nv = re.fullmatch(r"(следующ\w+|предыдущ\w+)\s+(?:видео|ролик)", t)
        if nv:
            self.focus()
            key_combo("SHIFT", "P" if nv.group(1).startswith("предыдущ") else "N")
            return "Переключил видео."
        # скорость
        if re.search(r"(?:нормальн\w+|обычн\w+|стандартн\w+)\s+скорост\w+|скорост\w+\s+(?:нормальн|обычн|стандартн)\w+|верни\s+скорость|сбрось\s+скорость", t):
            return self._yt_speed_to(1.0, kind)
        if re.search(r"скорост\w+|ускор\w+|замедл\w+|быстрее|медленнее|побыстрее|помедленнее|\d\s*x\b|\bx\s*\d", t) and \
                not re.search(r"интернет|загрузк|громкост|звук", t):
            slower = re.search(r"замедл|медленнее|помедленнее", t) is not None
            val = parse_speed(re.sub(r"\bна\s+(?=\d)", "", raw))
            if re.search(r"скорост\w+\s+(?:на\s+|в\s+)?(?:\d|полтора|полторы|два|две|три|четыре|пять|пол)|\d\s*x\b|\bx\s*\d", t) and val:
                return self._yt_speed_to(val, kind)
            if val and re.search(r"\bраза?\b", t):
                return self._yt_speed_to(self.yt_speed / val if slower else self.yt_speed * val, kind) if False else \
                    self._yt_speed_to((1.0 / val) if slower else val, kind)
            return self._yt_speed_to(self.yt_speed + (-0.25 if slower else 0.25), kind)
        # перемотка и начало
        if (re.search(r"заново|сначала|с\s+начала|с\s+самого\s+начала|перезапусти\s+видео|в\s+начало|на\s+начало", t) and not music_on and
                not re.search(r"музык|трек|песн", t)):
            self._yt_seek(0, kind)
            return "Начал видео заново."
        sm = re.match(r"^(?:перемест\w+|переместись|перемотай\w*|промотай\w*|перейди|перескочи|прыгни|отмотай|пропусти|давай)(?:\s+видео)?\s*"
                      r"(вперед|вперёд|назад)?\s*(?:на|к|в|до)?\s*(.*)$", raw)
        if sm and (re.search(r"\d|минут|секунд|час|конец|середин", sm.group(2) or "") or sm.group(1)):
            direction, rest = sm.group(1), sm.group(2) or ""
            if re.search(r"\bконец|конц\w*", rest):
                if kind == "firefox":
                    key_combo("END")
                else:
                    browser_js("(function(v){v.currentTime=Math.max(0,v.duration-1)})(document.querySelector('video'))")
                return "Перемотал в конец."
            if re.search(r"середин\w+", rest):
                if kind == "firefox":
                    key_combo("5")
                else:
                    browser_js("(function(v){v.currentTime=v.duration/2})(document.querySelector('video'))")
                return "Перемотал на середину."
            secs = parse_time_pos(rest) if rest.strip() else None
            if secs is None and direction:
                secs = 10
            if secs is None:
                return None
            if direction:
                self._yt_seek(-secs if direction == "назад" else secs, kind, relative=True)
                return "Перемотал %s на %s." % ("назад" if direction == "назад" else "вперёд", fmt_duration(secs))
            self._yt_seek(secs, kind)
            return "Перешёл на %s." % fmt_clock(secs)
        # качество
        if re.search(r"качеств\w+|разрешени\w+|фулл\s*хд|full\s*hd|\b[248]\s*к\b|\b(?:144|240|360|480|720|1080|1440|2160)\s*р?\b", t) and \
                re.search(r"качеств|разрешени|поставь|сделай|переключи|фулл|full|\bк\b|\bр\b|\d{3,4}", t):
            if kind == "firefox":
                return "Качество в фаерфоксе я менять не умею."
            q = None
            if re.search(r"максимальн\w+|лучш\w+|наивысш\w+|самое\s+высок\w+|самое\s+хорош\w+", t):
                q = "max"
            elif re.search(r"минимальн\w+|худш\w+|самое\s+низк\w+|самое\s+плох\w+|низк\w+", t):
                q = "min"
            elif re.search(r"\bавто\w*", t):
                q = "auto"
            elif re.search(r"\b4\s*к\b|четыре\s*к|\b2160", t):
                q = "2160"
            elif re.search(r"\b2\s*к\b|два\s*к|\b1440", t):
                q = "1440"
            elif re.search(r"фулл\s*хд|full\s*hd|\b1080", t):
                q = "1080"
            elif re.search(r"\bхд\b|\b720", t):
                q = "720"
            else:
                num = re.search(r"\b(144|240|360|480|720|1080|1440|2160)\b", t)
                q = num.group(1) if num else None
            if q:
                browser_js(YT_QUALITY_JS % ("'%s'" % q))
                names = {"max": "максимальное", "min": "минимальное", "auto": "автоматическое"}
                return "Ставлю качество: %s." % names.get(q, q + "р")
        return None

    # ---------------- «найди ...», картинки, поиск в интернете ----------------
    FIND_RE = re.compile(r"^(?:найди|найти|поищи|ищи|поищите|загугли|погугли|гугли|выясни|разузнай|пробей)\w*\s+(?:мне\s+)?"
                         r"(?:в\s+(?:гугле|интернете|сети|хроме|браузере|поиске|яндексе)\s+)?(.+)$")

    def web_search_reply(self, q, speak=True):
        think()
        mode = "web"
        topic = q
        img = re.match(r"(?:картинк\w*|фото\w*|изображени\w*|фотографи\w*|картин\w*)\s+(?:с\s+|со\s+|про\s+|о\s+|об\s+|где\s+|на\s+которых?\s+|из\s+|для\s+)?(.+)$", q)
        vid = re.match(r"(?:видео|ролик\w*|клип\w*)\s+(?:про\s+|о\s+|об\s+|как\s+)?(.+)$", q)
        if img:
            mode, topic = "images", img.group(1)
        elif vid:
            mode, topic = "youtube", vid.group(1)
        open_url(google_url(topic, mode))
        text = "Ищу %s: %s." % ({"web": "в гугле", "images": "картинки", "youtube": "видео на ютубе"}[mode], topic)
        if speak and mode == "web" and QUESTION_RE.match(q):
            core = re.sub(r"^(?:что\s+такое|кто\s+такой|кто\s+такая|что\s+значит|что\s+означает)\s+", "", q)
            try:
                found = self.lookup_info(core, q)
            except Exception as e:
                log("поиск: ответ: %s" % e)
                found = None
            if found:
                text += " " + self._know_reply(core, found, brief=True) + " Рассказать ещё?"
                if self.know:
                    self.know["ask"] = True
        return text

    def h_find(self, t, raw):
        m = self.FIND_RE.match(t)
        if not m:
            return None
        q = m.group(1).strip()
        if re.match(r"(?:папк\w*|файл\w*|зип\w*|архив\w*|трек\w*|песн\w*|заметк\w*|диск\w*|программ\w*|приложени\w*|окн\w*|вкладк\w*|"
                    r"обои|таймер|будильник)\b", q) and not re.search(r"\bв\s+(?:гугле|интернете|сети)\b", t):
            return None
        if not q:
            return None
        return self.web_search_reply(q)

    def h_images(self, t, raw):
        m = re.match(r"^(?:открой|покажи|включи|найди|поищи|давай|хочу\s+посмотреть)\w*\s+(?:мне\s+)?(?:картинк\w+|фото\w*|фотографи\w*|изображени\w+|картин\w+)\s+"
                     r"(?:с\s+|со\s+|про\s+|о\s+|об\s+|на\s+которой\s+|на\s+которых\s+|где\s+|из\s+|для\s+)?(.+)$", t)
        if not m:
            return None
        topic = m.group(1).strip()
        open_url(google_url(topic, "images"))
        return "Ищу картинки: %s." % topic

    # ---------------- закрыть вкладку или окно по названию ----------------
    def _close_named(self, name):
        name = re.sub(r"^(?:с|со|где|про|которая|которое|у\s+которой)\s+", "", name).strip()
        if not name:
            return None
        try:
            res = run_ps(UI_CLOSE_TAB_PS, {"MIMIC_NAME": name, "MIMIC_NAME2": to_latin(name)}, timeout=50)
        except Exception as e:
            log("закрыть вкладку: %s" % e)
            res = ""
        if res.startswith("ok:"):
            return "Закрыл вкладку: %s." % res[3:].strip()[:40]
        closed = close_window_by_title([name.lower(), to_latin(name.lower())])
        if closed:
            return "Закрыл окно: %s." % re.split(r"\s[-–—]\s", closed[0])[-1].strip()[:40]
        return "Не нашёл вкладку или окно «%s»." % name

    def h_closetab(self, t, raw):
        m = re.match(r"^(?:закрой|закрыть|закрывай)\w*\s+(вкладку|вкладки|страницу|окно|приложение|программу)\s+(.+)$", t)
        if not m or re.match(r"(?:эту|текущую|активную|открытую|последнюю|все|всё)\b", m.group(2)):
            return None
        if m.group(1) in ("окно", "приложение", "программу") and any(re.search(p, m.group(2)) for _, p, _ in APPS):
            return None                                       # «закрой окно блокнот» - известная программа, закроет h_close
        return self._close_named(m.group(2))

    def h_closegeneric(self, t, raw):
        m = re.match(r"^(?:закрой|закрыть|закрывай)\w*\s+(?!все\b|всё\b)(.{2,60})$", t)
        if not m or len(m.group(1).split()) > 5:
            return None
        return self._close_named(m.group(1))

    def _music_online(self, rest, name):
        """В библиотеке нет - ищем и сразу включаем на ютуб мьюзик («включи халяльную музыку»)."""
        q = re.sub(r"\b(\w+?)(?:ую|юю)\b", lambda mm: mm.group(1) + ("ая" if mm.group(0).endswith("ую") else "яя"), name.strip())
        if re.search(r"музык", rest):
            q = (q + " музыка").strip()
        if not q:
            return None
        return "В библиотеке такого нет, ищу на ютуб мьюзик. %s" % self._site_action("ytmusic", q)

    # ---------------- любимая музыка ----------------
    FAV_PLAY = re.compile(r"^(?:пожалуйста\s+)?(?:включи|вруби|поставь|запусти|играй|сыграй|воспроизведи|давай|хочу\s+послушать|послушаем|поставь\s+мне)\w*\s+(?:мне\s+)?(.+)$")

    def h_favmusic(self, t, raw):
        mu = self.music
        cur = mu.index if (mu.index >= 0 and mu.state != "stopped") or mu.index >= 0 else -1
        if re.search(r"(?:добавь|занеси|сохрани|закинь|запомни)\w*\s+(?:это\s+|этот\s+|эту\s+|её\s+|ее\s+|его\s+)?(?:трек\s+|песню\s+|музыку\s+)?(?:в|на)\s+(?:любим\w+|избранн\w+)|"
                     r"(?:это|эта|этот)\s+(?:моя\s+|мой\s+|мое\s+|моё\s+)?любим\w+\s+(?:песня|трек|музыка)|мне\s+(?:очень\s+)?нравится\s+(?:эта\s+песня|этот\s+трек)", t):
            if cur < 0:
                return "Сейчас в моей библиотеке ничего не играет. Включи трек, и я добавлю его в любимое."
            mu.set_fav(cur, True)
            return "Добавил в любимое: %s." % mu.lib[cur]["title"]
        if re.search(r"(?:убери|удали|выкинь|вычеркни)\w*\s+(?:это\s+|этот\s+|эту\s+)?(?:трек\s+|песню\s+)?(?:из|с)\s+(?:любим\w+|избранн\w+)|"
                     r"мне\s+(?:это\s+)?не\s+нравится\s+(?:эта\s+песня|этот\s+трек)", t):
            if cur < 0:
                return "Сейчас ничего не играет."
            mu.set_fav(cur, False)
            return "Убрал из любимого: %s." % mu.lib[cur]["title"]
        if re.search(r"что\s+(?:у\s+меня\s+)?в\s+(?:любим\w+|избранн\w+)|какие\s+(?:у\s+меня\s+)?любим\w+\s+(?:песни|треки|песня)", t):
            favs = mu.favs()
            if not favs:
                return "Любимых пока нет. Когда играет трек, который нравится, скажи: добавь в любимое."
            return "Любимых %d: %s." % (len(favs), ", ".join(mu.lib[i]["title"] for i in favs[:5]))
        m = self.FAV_PLAY.match(t)
        if not m:
            return None
        rest = trim_tail(m.group(1)) or m.group(1)
        yours = re.search(r"\bтво[юеёи]\s+(?:самую\s+)?(?:любим\w+|избранн\w+|лучш\w+)|на\s+твой\s+(?:вкус|выбор)|на\s+твоё\s+усмотрение|на\s+твое\s+усмотрение|"
                          r"что\s+хочешь|что\s+нибудь\s+на\s+твой|что\s+тебе\s+нравится|то\s+что\s+тебе\s+нравится", rest)
        mine = re.search(r"\b(?:мо[юеёи]|мой)\s+(?:самую\s+)?(?:любим\w+|избранн\w+)|^(?:любим\w+|избранн\w+)\b|\bмой\s+плейлист|\bизбранн\w+|\bлюбимое\b|\bлюбимую\b|\bлюбимые\b", rest)
        if yours:
            taste, name = random.choice(MIMIC_TASTES)
            try:
                return "Моя любимая — %s, под него мой шар дымит красивее всего. %s" % (name, self._site_action("ytmusic", taste))
            except Exception as e:
                log("любимое: %s" % e)
                if mu.lib:
                    mu.only_fav, mu.shuffle = False, True
                    return "Без интернета лучше найду в твоей библиотеке: %s." % mu.play_index(random.randrange(len(mu.lib)))
                return "Моя любимая — мрачный синтвейв, но сейчас нет интернета."
        if mine:
            favs = mu.favs()
            if favs:
                mu.only_fav, mu.shuffle = True, True
                return "Включаю твоё любимое: %s." % mu.play_index(random.choice(favs))
            if mu.lib:
                mu.only_fav, mu.shuffle = False, True
                return "Любимых пока нет, включаю случайное: %s. Когда понравится трек, скажи: добавь в любимое." % mu.play_index(random.randrange(len(mu.lib)))
            return "Библиотека пока пустая, поэтому любимого не знаю. Добавь музыку, и я запомню, что тебе нравится."
        genres = ("рок", "рэп", "поп", "джаз", "классику", "электронику", "лоуфай", "фонк", "метал", "инди", "из аниме", "игровую", "русскую", "зарубежную")
        for pattern, query, label in MOODS:
            if re.search(pattern, rest) and (re.search(r"музык|песн|трек|плейлист|подборк|мелоди|фон", rest) or len(rest.split()) <= 2):
                shown = label if label in genres else ("музыку " + label) if label.startswith("для ") else label + " музыку"
                text = self._site_action("ytmusic", query)
                return text.replace(query, shown)
        return None

    # ---------------- разговор ----------------
    def _pick(self, key, options):
        opts = [o for o in options if o != self._chat_last.get(key)] or options
        self._chat_last[key] = choice = random.choice(opts)
        return choice

    def _chat_reply(self, key, options):
        return self.with_name(self._pick(key, options))

    def h_chat(self, t, raw):
        # кости, монета, числа, выбор
        if re.search(r"брос\w+\s+(?:кубик|кость)|кинь\s+(?:кубик|кость)", t):
            return "Выпало %d." % random.randint(1, 6)
        if re.search(r"подбрось\s+монет\w*|орел\s+или\s+решка|орёл\s+или\s+решка|кинь\s+монет\w*", t):
            return random.choice(["Выпал орёл.", "Выпала решка."])
        m = re.search(r"(?:случайное|рандомное|любое)\s+число(?:\s+от\s+(\d+)\s+до\s+(\d+))?|выбери\s+число\s+от\s+(\d+)\s+до\s+(\d+)", t)
        if m:
            lo, hi = [int(x) for x in (m.group(1) or m.group(3) or 1, m.group(2) or m.group(4) or 100)]
            lo, hi = min(lo, hi), max(lo, hi)
            return "Моё число — %d." % random.randint(lo, hi)
        m = re.match(r"^(?:выбери|выбирай|реши|что\s+лучше|кого\s+выбрать|что\s+выбрать)\s*(?:между\s+)?(.+?)\s+или\s+(.+)$", t)
        if m:
            return "Я бы выбрал %s." % random.choice([m.group(1), m.group(2)])
        # перевод
        tr = re.match(r"^(?:переведи|перевод)\s+(?:на\s+(\w+)\s+)?(.+?)(?:\s+на\s+(\w+))?$", t) or \
            re.match(r"^как\s+(?:будет|сказать|по\s*-?\s*)\s*(?:на\s+)?(\w+)\s+(.+)$", t)
        if tr:
            g = tr.groups()
            lang_word = next((x for x in (g[0] if len(g) == 3 else g[0], g[2] if len(g) == 3 else None) if x and re.match(r"(?:%s)" % "|".join(LANGS), x)), None)
            text = g[1] if len(g) == 3 else g[1]
            if lang_word:
                code = next(v for k, v in LANGS.items() if lang_word.startswith(k))
                try:
                    out = translate_text(text, "auto", code)[0]
                except Exception as e:
                    log("перевод: %s" % e)
                    return "Не получилось перевести: нет связи с переводчиком."
                self._post_note = None
                return "%s: %s" % (text, out) if out else "Не получилось перевести."
        m = re.match(r"^как\s+по\s*-?\s*(английски|немецки|французски|испански|итальянски|японски|китайски|турецки|польски|украински|корейски)\s+(.+)$", t)
        if m:
            code = next(v for k, v in LANGS.items() if m.group(1).startswith(k[:5]))
            try:
                out = translate_text(m.group(2), "auto", code)[0]
            except Exception as e:
                log("перевод: %s" % e)
                return "Не получилось перевести: нет связи с переводчиком."
            return "%s — %s" % (m.group(2), out) if out else "Не получилось перевести."
        # загадки
        if re.search(r"загадай\s+(?:мне\s+)?загадку|загадка|давай\s+загадку", t) and not re.search(r"отгад|ответ", t):
            q, keys, ans = random.choice(RIDDLES)
            self.riddle = (keys, ans, time.time() + 180, 0)
            return "Слушай загадку. %s" % q
        if re.search(r"расскажи\s+(?:мне\s+)?(?:интересный\s+)?факт|интересный\s+факт|скажи\s+(?:мне\s+)?факт|удиви\s+меня\s+фактом|а\s+знаешь\s+ли", t):
            return "Знаешь ли ты: %s" % self._pick("fact", FACTS)
        if re.search(r"расскажи\s+(?:мне\s+)?(?:историю|сказку|рассказ|байку)|расскажи\s+что-нибудь\s+интересное", t):
            return self._pick("story", STORIES)
        rm = re.search(r"посоветуй\s+(?:мне\s+)?(?:какой\s+нибудь\s+|какую\s+нибудь\s+|какое\s+нибудь\s+|что\s+нибудь\s+)?(.+)$|что\s+(?:мне\s+)?(?:посмотреть|почитать|послушать|поиграть)(.*)$", t)
        if rm:
            what = (rm.group(1) or rm.group(2) or "") + " " + ("игр" if re.search(r"поиграть", t) else "фильм" if re.search(r"посмотреть", t) else
                                                              "книг" if re.search(r"почитать", t) else "музык" if re.search(r"послушать", t) else "")
            for pattern, items in RECOMMEND.items():
                if re.search(pattern, what):
                    picks = random.sample(items, 3)
                    return "Попробуй: %s." % ", ".join(picks)
        if re.search(r"скажи\s+(?:мне\s+)?комплимент|сделай\s+(?:мне\s+)?комплимент|похвали\s+меня|скажи\s+что\s+нибудь\s+приятное", t):
            return self._chat_reply("compliment", COMPLIMENTS)
        if re.search(r"мотивируй\s+меня|вдохнови\s+меня|скажи\s+что\s+нибудь\s+мотивирующее|мотивирующую\s+цитату|цитату", t):
            return self._pick("quote", QUOTES)
        if re.search(r"скороговорк\w*", t):
            return self._pick("twister", TWISTERS)
        if re.search(r"скажи\s+что\s+нибудь|расскажи\s+что\s+нибудь|удиви\s+меня|поговори\s+со\s+мной\s+о\s+чем\s+нибудь", t):
            kind = random.choice(["fact", "joke", "quote"])
            if kind == "fact":
                return "Знаешь ли ты: %s" % self._pick("fact", FACTS)
            return self._pick("joke", JOKES) if kind == "joke" else self._pick("quote", QUOTES)
        # «ты знаешь что такое ...» -> справка
        kz = re.match(r"^ты\s+знаешь\s+(?:что\s+такое|кто\s+такой|кто\s+такая|про|о|об|обо)\s+(.+)$", t)
        if kz:
            return self.h_know("что такое " + kz.group(1), "что такое " + kz.group(1)) or None
        first = t.split()[0] if t.split() else ""
        if first in INFINITIVES.values() and first not in ("расскажи", "скажи", "посоветуй", "покажи"):
            return None                                       # «открой ютуб а то скучно» - сначала выполняем команду
        for pattern, answers in SUPPORT:
            if re.search(pattern, t):
                return self._chat_reply("support:" + pattern[:12], answers)
        for pattern, answers in CHAT_TABLE:
            if answers and re.search(pattern, t):
                return self._chat_reply("chat:" + pattern[:14], answers)
        return None

    def riddle_answer(self, t):
        keys, ans, until, tries = self.riddle
        if time.time() > until:
            self.riddle = None
            return None
        if re.search(r"сда[юёе]сь|не\s+знаю|подскажи|ответ|скажи\s+ответ|сдаемся", t):
            self.riddle = None
            return "Это %s." % ans
        if any(k in t for k in keys):
            self.riddle = None
            return random.choice(["Верно! Молодец, это %s." % ans, "Да, это %s. Здорово!" % ans])
        if len(t.split()) > 6 or re.search(r"стоп|хватит|отмена|не\s+хочу|надоело", t):
            self.riddle = None
            return None
        tries += 1
        if tries >= 3:
            self.riddle = None
            return "Нет, не то. Ответ — %s." % ans
        self.riddle = (keys, ans, until, tries)
        return random.choice(["Нет, не то. Подумай ещё или скажи «сдаюсь».", "Почти, но нет. Попробуй ещё."])

    # ---------------- выделение команды из болтовни ----------------
    ACTION_START = set(INFINITIVES.values()) | {"сверни", "разверни", "поищи", "покажи", "прочитай", "запомни", "запиши", "останови", "посчитай",
                                               "переведи", "загадай", "посоветуй", "брось", "подбрось", "выбери", "ускорь", "замедли",
                                               "перемотай", "перемести", "заведи", "проверь", "просканируй", "сколько", "что", "кто", "как",
                                               "какая", "какой", "какое", "почему", "где", "когда", "зачем", "пожелай", "мотивируй", "спой"}

    def _extract_run(self, t):
        """В болтовне «слушай чел включи мою любимую музыку и ещё чё-то» находит и выполняет саму команду."""
        tokens = t.split()
        if len(tokens) < 3:
            return None
        replies, i = [], 0
        while i < len(tokens) and len(replies) < 3:
            if tokens[i] not in self.ACTION_START:
                i += 1
                continue
            hit = False
            for j in range(min(len(tokens), i + 16), i + 1, -1):
                cand = " ".join(tokens[i:j])
                if cand == t:
                    continue
                reply = self._dispatch(cand, cand)
                if reply:
                    replies.append(reply)
                    i, hit = j, True
                    break
            if not hit:
                i += 1
        return " ".join(replies) if replies else None

    # ---------------- справка из интернета ----------------
    def _say_know(self, prefix_list, key):
        opts = [x for x in prefix_list if x != self._know_flip.get(key)] or prefix_list
        self._know_flip[key] = pick = random.choice(opts)
        return pick

    MEMEISH = re.compile(r"\bмем\w*|сленг|жаргон|\bтикток\b|\bтик\s*ток\b|\bприкол\w*|что\s+(?:значит|означает)|\bтренд\w*|\bзумер\w*|\bскуф\w*")

    def lookup_info(self, query, full_text=""):
        """Кратко из интернета: для мемов и слов сначала поиск по сайтам, для остального сначала Википедия."""
        think()
        memeish = self.MEMEISH.search(full_text or query) is not None
        for src in (("web", "wiki") if memeish else ("wiki", "web")):
            try:
                res = wiki_relevant(query) if src == "wiki" else web_lookup(query, memeish)
            except Exception as e:
                log("справка (%s): %s" % (src, e))
                res = None
            if res:
                return res
        try:
            d = ddg_answer(query)
            if d:
                return d[0], split_sentences(d[1]) or [d[1]], "DuckDuckGo", []
        except Exception:
            pass
        return None

    def _know_reply(self, query, found, brief=False):
        title, sents, source, more = found
        out = shorten(sents[0])
        pos = 1
        if not brief and len(out) < 110 and len(sents) > 1:
            out += " " + shorten(sents[1], 150)
            pos = 2
        self.know = {"title": title, "sents": sents, "pos": pos, "full": None if source == "Википедия" else True, "urls": list(more),
                     "query": query, "until": time.time() + 240, "ask": not brief}
        if brief:
            return out
        head = self._say_know(KNOW_PREFIX, "p") if source == "Википедия" else "По данным %s:" % source
        return "%s %s Рассказать ещё?" % (head, out)

    def h_know(self, t, raw):
        m = KNOW_RE.match(t)
        if not m:
            return None
        query = re.sub(r"\b(пожалуйста|мне|вообще|коротко|кратко)\b", " ", m.group(1)).strip()
        query = re.sub(r"\s+", " ", query)
        if not query or re.search(r"шутк|анекдот|про\s+себя|о\s+себе|о\s+тебе|про\s+тебя|заметк", query + " " + t) \
                and not re.search(r"что\s+такое", t):
            return None
        if re.search(r"^(эт[оа]|так|тут|там)$", query):
            return None
        try:
            found = self.lookup_info(query, t)
        except Exception as e:
            log("справка: %s" % e)
            return "Не получилось выйти в интернет за справкой. Проверь соединение."
        if not found:
            return "Ничего надёжного про «%s» не нашёл. Могу открыть поиск: скажи «загугли %s»." % (query, query)
        return self._know_reply(query, found)

    # ---------------- погода и курсы ----------------
    def h_web(self, t, raw):
        if re.search(r"погод\w*", t) and not re.search(r"таймер|будильник|обои", t):
            m = re.search(r"погод\w*\s+(?:в|во|на)\s+([а-яё\- ]+?)(?:\s+(?:сегодня|завтра|сейчас|на\s+завтра|на\s+сегодня))?$", t)
            city = m.group(1).strip() if m else ""
            attempts = [city] + ([city[:-1] + "а", city[:-1] + "я", city[:-1]] if city and city[-1] in "еи" else [])
            for c in attempts:
                try:
                    return weather_text(c)
                except Exception as e:
                    log("погода %r: %s" % (c, e))
            return "Не получилось узнать погоду."
        if re.search(r"курс\w*\s+|сколько\s+стоит\s+(?:доллар|евро|юан)", t) and re.search(r"доллар|евро|юан|фунт|тенге|лир|бакс|usd|рубл", t):
            try:
                text = currency_text(t)
            except Exception as e:
                log("курс: %s" % e)
                return "Не получилось узнать курс."
            return text
        return None

    def h_more(self, t, raw):
        k = self.know
        if not k or time.time() > k["until"]:
            return None
        if not re.search(r"^(?:а\s+|и\s+)?(?:продолж\w*|дальше|еще|ещё|что\s+еще|что\s+ещё|расскажи\s+еще|расскажи\s+ещё|"
                         r"еще\s+что\s*нибудь|ещё\s+что\s*нибудь|что\s+еще\s+ты\s+знаешь|что\s+ещё\s+ты\s+знаешь|"
                         r"что\s+еще\s+знаешь|а\s+еще|а\s+ещё|подробнее|расскажи\s+подробнее|ну\s+и|и\s+что\s+дальше)"
                         r"(?:\s+пожалуйста)?$", t) and not (k.get("ask") and re.fullmatch(r"(да|давай|конечно|ага|угу|расскажи|хочу)", t)):
            return None
        k["ask"] = False
        while k["pos"] >= len(k["sents"]) and k.get("urls"):          # свои предложения кончились - берём следующий сайт
            url = k["urls"].pop(0)
            try:
                more = page_sentences(url, k.get("query") or k["title"])
            except Exception as e:
                log("справка (ещё): %s" % e)
                more = []
            k["sents"] += [x for x in more if x not in k["sents"]]
        if k["pos"] >= len(k["sents"]) and k["full"] is None:
            try:                                          # вводная часть закончилась - берём остальную статью
                full = wiki_full(k["title"])
                sents = split_sentences(full)
                k["sents"] = sents
                k["full"] = True
            except Exception as e:
                log("справка (продолжение): %s" % e)
                k["full"] = False
        if k["pos"] >= len(k["sents"]):
            self.know = None
            return "Это всё, что я нашёл про «%s»." % k["title"]
        chunk = " ".join(shorten(x, 200) for x in k["sents"][k["pos"]:k["pos"] + 2])
        k["pos"] += 2
        k["until"], k["ask"] = time.time() + 240, k["pos"] < len(k["sents"])
        return "%s %s%s" % (self._say_know(KNOW_MORE, "m"), chunk, " Ещё?" if k["ask"] else " Это всё, что нашёл.")

    # ---------------- папки: очистка и поиск по всем дискам ----------------
    def do_delete(self, mode, path):
        if mode == "bin":
            import ctypes
            ctypes.windll.shell32.SHEmptyRecycleBinW(None, None, 0x7)
            return "Корзину очистил."
        if protected_path(path if mode == "delete" else os.path.join(path, "x")):
            return "Это системная или важная папка, её я не трогаю."
        if mode == "delete":
            return "Отправил в корзину: %s." % os.path.basename(path) if recycle(path) else "Не получилось отправить в корзину."
        try:
            children = [os.path.join(path, n) for n in os.listdir(path)]
        except OSError as e:
            return "Не смог прочитать папку: %s." % e
        ok = [c for c in children if not protected_path(c)]
        skipped = len(children) - len(ok)
        done = 0
        for i in range(0, len(ok), 100):
            batch = ok[i:i + 100]
            if recycle(batch):
                done += len(batch)
        text = "Очистил папку %s: в корзину ушло %d." % (os.path.basename(path.rstrip("\\/")) or path, done)
        return text + (" Пропустил защищённых: %d." % skipped if skipped else "")

    def resolve_folder(self, t):
        """Папка из фразы: «эту/её», «загрузки», «рабочий стол», «диск D» или по названию на любом диске."""
        if re.search(r"\b(эту|эта|ее|её|ту|прошлую|последнюю)\b", t) and self.last_folder:
            return self.last_folder
        drive = re.search(r"\b(?:диск|раздел|диске)\s+([a-zа-я]{1,2})\b", t)
        if drive:
            letter = {"с": "C", "си": "C", "ц": "C", "цэ": "C", "c": "C", "д": "D", "ди": "D", "дэ": "D", "d": "D", "е": "E", "и": "E",
                      "e": "E", "эф": "F", "ф": "F", "f": "F", "же": "G", "г": "G", "g": "G", "аш": "H", "h": "H"}.get(drive.group(1))
            if letter and os.path.isdir(letter + ":\\"):
                return letter + ":\\"
        m = re.split(r"\bпапк\w*|\bдиректори\w*", t, 1)
        words = []
        if len(m) > 1:
            for w in m[1].split():
                if w in STOP or re.match(OPEN_VERB, w):
                    break
                words.append(w)
        name = " ".join(words)
        for pattern, key, _ in PLACES:
            if re.search(pattern, name or t):
                p = known_folder(key)
                if p and os.path.isdir(p):
                    return p
        if not name:
            return None
        return self.find_folder(name) or FOLDERS.find(name)

    def h_clear(self, t, raw):
        if not re.search(r"\b(очист\w*|почист\w*|опустош\w*|вычист\w*|освобод\w*)\b", t):
            return None
        if re.search(r"корзин", t):
            self.pending_delete = ("bin", "", time.time() + 25)
            return "Очистить корзину? Файлы из неё пропадут насовсем. Скажи да или нет."
        if not re.search(r"папк\w*|директори\w*|загрузк|рабоч\w*\s+стол|содержим\w*", t):
            return None
        path = self.resolve_folder(t)
        if not path:
            return "Не нашёл такую папку ни на одном диске. Скажи название точнее."
        self.last_folder = path
        if protected_path(os.path.join(path, "x")):
            return "Эту папку я не очищаю: она системная или слишком важная."
        try:
            count = len(os.listdir(path))
        except OSError:
            return "Не смог прочитать эту папку."
        if not count:
            return "Папка %s и так пустая." % (os.path.basename(path.rstrip("\\/")) or path)
        self.pending_delete = ("clear", path, time.time() + 25)
        return "Нашёл %s: диск %s, элементов внутри: %d. Всё уйдёт в корзину. Очистить? Скажи да или нет." % (
            os.path.basename(path.rstrip("\\/")) or path, os.path.splitdrive(path)[0] or "?", count)

    # ---------------- Гугл Хром: поиск, режим ИИ, страницы браузера ----------------
    def h_chrome(self, t, raw):
        kind = "chrome" if re.search(r"\bхром|chrome", t) else "edge" if re.search(r"\bэ[йи]?дж|\bedge", t) else \
            "firefox" if re.search(r"фаер|файер|файр|firefox", t) else None
        if re.search(CLOSE_VERB, t) and not re.search(r"режим", t):
            return None
        # режим ИИ в Гугле
        if re.search(r"режим\w*\s+(?:ии|и\s*и|ай|ai|искусственн\w+\s+интеллект\w*)|\bии\s+режим|ai\s+mode|гугл\w*\s+ии\b", t):
            q = re.search(r"(?:спроси|узнай|найди|поищи|скажи|про|что\s+такое|объясни)\s+(.+)$", t)
            url = google_url(q.group(1), "ai") if q else "https://www.google.com/ai"
            open_url(url, kind or ("chrome" if browser_exe("chrome") else None))
            return "Включаю режим ИИ в Гугле." + (" Спрашиваю: %s." % q.group(1) if q else "")
        # поиск
        m = re.match(r"^(?:загугли|погугли)\s+(?:мне\s+)?(.+)$", t) or \
            re.match(r"^(?:найди|поищи|ищи)\s+(?:мне\s+)?(?:в\s+(?:гугле|интернете|сети|хроме|браузере)\s+)(.+)$", t) or \
            re.match(r"^(?:найди|поищи|ищи)\s+(.+?)\s+в\s+(?:гугле|интернете|сети|хроме|браузере)$", t)
        if m:
            q = m.group(1).strip()
            mode = "images" if re.search(r"картинк|фото|изображени", q) else "web"
            q = re.sub(r"\b(картинки|картинку|фото|фотографии|изображения)\b", " ", q).strip() or q
            open_url(google_url(q, mode), kind)
            return "Ищу в гугле: %s." % q
        yt = re.match(r"^(?:найди|поищи|ищи|включи|запусти|покажи)\s+(?:мне\s+)?(?:на|в)\s+(?:ютубе|ютуб|youtube)\s+(.+)$", t) or \
            re.match(r"^(?:найди|поищи)\s+(?:мне\s+)?видео\s+(?:про|о|об|как)?\s*(.+)$", t) or \
            re.match(r"^(?:найди|поищи|включи)\s+(.+?)\s+на\s+(?:ютубе|ютуб|youtube)$", t)
        if yt and not re.search(r"шорт|студи|музык", t):
            q = yt.group(1).strip()
            open_url(google_url(q, "youtube"), kind)
            return "Ищу на ютубе: %s." % q
        mp = re.match(r"^(?:найди|покажи|открой)\s+на\s+карт\w*\s+(.+)$", t) or re.match(r"^(?:проложи\s+)?маршрут\s+до\s+(.+)$", t) or \
            re.match(r"^как\s+(?:проехать|добраться|дойти)\s+до\s+(.+)$", t)
        if mp:
            q = mp.group(1).strip()
            open_url(google_url(q, "route" if re.search(r"маршрут|проехать|добраться|дойти", t) else "maps"), kind)
            return "Открываю карту: %s." % q
        if re.match(r"^(?:открой|открыть|перейди\s+на|зайди\s+на)\s+(?:сайт\s+)?([a-z0-9-]+(?:\.[a-z0-9-]+)+(?:/\S*)?)$", raw.strip()):
            addr = re.match(r"^(?:открой|открыть|перейди\s+на|зайди\s+на)\s+(?:сайт\s+)?(\S+)$", raw.strip()).group(1)
            open_url("https://" + addr, kind)
            return "Открываю %s." % addr
        # страницы самого браузера - только если назван браузер
        if kind or re.search(r"браузер", t):
            for pattern, url, reply in CHROME_PAGES:
                if re.search(pattern, t) and re.search(OPEN_VERB + r"|покаж|очист", t):
                    open_url(url, kind or "chrome")
                    return reply
        return None

    # ---------------- управление браузером голосом ----------------
    NAV_COMMANDS = [
        (r"^(назад|вернись|вернись назад|на шаг назад|на предыдущую страницу|страница назад|назад по странице)$", ("ALT", "LEFT"), "Назад.", False),
        (r"^(вперед|на шаг вперед|на следующую страницу|страница вперед)$", ("ALT", "RIGHT"), "Вперёд.", False),
        (r"^(обнови|обновись|перезагрузи|обнови страницу|обновить страницу|перезагрузи страницу|обнови сайт|перезагрузи сайт)$", ("F5",), "Обновил страницу.", False),
        (r"закро\w*\s+(?:эту\s+|текущую\s+)?вкладк\w*", ("CTRL", "W"), "Закрыл вкладку.", True),
        (r"(следующ\w*|другую)\s+вкладк\w*|вкладк\w*\s+вперед", ("CTRL", "TAB"), "Следующая вкладка.", True),
        (r"(предыдущ\w*|прошл\w*)\s+вкладк\w*|вкладк\w*\s+назад", ("CTRL", "SHIFT", "TAB"), "Предыдущая вкладка.", True),
        (r"(верни|открой|восстанови)\w*\s+закрыт\w+\s+вкладк\w*", ("CTRL", "SHIFT", "T"), "Вернул вкладку.", True),
        (r"прокрути\w*\s+вниз|листай\w*\s+вниз|страниц\w+\s+вниз|^вниз$|^ниже$", ("PGDN",), "Вниз.", False),
        (r"прокрути\w*\s+вверх|листай\w*\s+вверх|страниц\w+\s+вверх|^вверх$|^выше$|^наверх$", ("PGUP",), "Вверх.", False),
        (r"в\s+начало\s+страницы", ("HOME",), "В начало.", True),
        (r"в\s+конец\s+страницы", ("END",), "В конец.", True),
        (r"полный\s+экран|полноэкранн\w*|выйди\s+из\s+полного\s+экрана", ("F11",), "Переключил полный экран.", True),
        (r"(увеличь|приблизь|увеличить)\s+(масштаб|страниц\w*|шрифт|размер\s+страницы)|масштаб\s+(больше|крупнее|плюс)|^приблизь$", ("CTRL", "PLUS"), "Увеличил масштаб.", True),
        (r"(уменьши|отдали|уменьшить)\s+(масштаб|страниц\w*|шрифт)|масштаб\s+(меньше|мельче|минус)|^отдали$", ("CTRL", "MINUS"), "Уменьшил масштаб.", True),
        (r"сбрось\s+масштаб|масштаб\s+(сто|100|по\s+умолчанию|обычный)", ("CTRL", "0"), "Масштаб обычный.", True),
        (r"добавь\s+(?:эту\s+)?(?:страницу\s+)?в\s+закладки|сохрани\s+(?:страницу\s+)?в\s+закладки", ("CTRL", "D"), "Добавил в закладки.", True),
        (r"найди\s+на\s+странице|поиск\s+по\s+странице|искать\s+на\s+странице", ("CTRL", "F"), "Открыл поиск по странице.", True),
        (r"распечатай\s+страницу|печать\s+страницы|напечатай\s+страницу", ("CTRL", "P"), "Открываю печать.", True),
        (r"жесткое\s+обновление|обнови\s+полностью|обнови\s+без\s+кеша", ("CTRL", "SHIFT", "R"), "Обновил без кеша.", True),
        (r"последн\w+\s+вкладк\w*", ("CTRL", "9"), "Последняя вкладка.", True),
        (r"домашн\w+\s+страниц\w*|на\s+главную\s+страниц\w*", ("ALT", "HOME"), "Домашняя страница.", True),
        (r"останови\s+загрузку\s+страницы|хватит\s+грузить\s+страницу", ("ESC",), "Остановил загрузку.", True),
        (r"открой\s+истори\w+|покажи\s+истори\w+", ("CTRL", "H"), "Открываю историю.", True),
        (r"адресн\w+\s+строк\w*", ("CTRL", "L"), "Выделил адресную строку.", True),
    ]

    def h_nav(self, t, raw):
        num = re.search(r"(?:перейди\s+на\s+|открой\s+|переключись\s+на\s+)?(\d)\s*(?:-?\s*ю|ую)?\s+вкладк\w*|вкладк\w*\s+(?:номер\s+)?(\d)\b", t)
        if num:
            d = next(g for g in num.groups() if g)
            if d == "0":
                return None
            if not user_in_browser():
                return "Сейчас в фокусе не браузер."
            self.focus()
            key_combo("CTRL", d)
            return "Вкладка номер %s." % d
        for pattern, keys, reply, explicit in self.NAV_COMMANDS:
            if re.search(pattern, t):
                if not user_in_browser():
                    # «назад» и «вниз» без слова про страницу - это не про браузер (например, переключение трека)
                    return "Сейчас в фокусе не браузер." if (explicit or re.search(r"страниц|сайт|вкладк", t)) else None
                self.focus()
                key_combo(*keys)
                return reply
        return None

    # ---------------- выключение и перезагрузка ----------------
    def h_power(self, t, raw):
        if re.search(r"защитник\w*|дефендер\w*|defender|антивирус\w*", t):
            return None                                      # «отключи виндовс дефендер» - это не выключение компьютера
        comp = r"компьютер|\bкомп\b|\bпк\b|ноутбук|систему|виндовс|windows|\bпеку?\b"
        if re.search(r"отмен\w*.{0,15}(выключен|перезагрузк|завершени|рестарт)|(выключен|перезагрузк)\w*.{0,10}отмен", t):
            subprocess.Popen(["shutdown", "/a"], creationflags=NO_WINDOW)
            return "Отменил выключение."
        action = None
        if (re.search(r"(выключ|выруб|отключ|заверши)\w*", t) and re.search(comp, t)) or \
                re.search(r"заверши\w*\s+работу", t):
            action = "shutdown"
        elif (re.search(r"перезагруз\w*|рестарт\w*|reboot", t) and
              not re.search(r"страниц|вкладк|сайт|браузер|игр|трек|музык|окно|приложен|программ", t)) or \
                (re.search(r"перезапусти\w*", t) and re.search(comp, t)):
            action = "restart"
        if not action:
            return None
        self.pending_power = (action, time.time() + 25)
        return "Ты уверен, что хочешь %s? Скажи да или нет." % \
            ("выключить компьютер" if action == "shutdown" else "перезагрузить компьютер")

    def do_power(self, action):
        if action == "defender_off":
            return self.do_defender(True)
        if action == "logoff":
            subprocess.Popen(["shutdown", "/l"], creationflags=NO_WINDOW)
            return "Выхожу из системы."
        flag = "/s" if action == "shutdown" else "/r"
        subprocess.Popen(["shutdown", flag, "/t", "10"], creationflags=NO_WINDOW)
        self.shutdown_until = time.time() + 10
        return "%s через 10 секунд. Чтобы отменить, скажи: стоп." % \
            ("Выключаю компьютер" if action == "shutdown" else "Перезагружаю компьютер")

    # ---------------- музыка ----------------
    def h_music(self, t, raw):
        mu = self.music
        word = re.search(r"музык|трек|песн|мелоди|композиц|плейлист|библиотек", t) is not None
        if re.search(r"\b(добав\w*|загруз\w*|импортир\w*)\b", t) and re.search(r"библиотек|музык|трек|песн|мелоди", t):
            kind = "folder" if re.search(r"папк|каталог", t) else "files"
            self.dialog_cb(kind)
            return "Открываю окно выбора. Выбери %s, и я добавлю в библиотеку." % \
                ("папку с музыкой" if kind == "folder" else "треки")
        if re.search(r"яндекс|ютуб|ютьюб|youtube|спотиф|spotify|саунд|soundcloud", t):
            return None                                  # это сайты и программы - откроет h_apps
        if not word and re.search(r"звук|громкост|таймер|секундомер|будильник|запис|яркост|чат|чита|окно|приложен|компьютер|видео|фильм|ролик|клип|фото", t):
            return None
        if not word and any(re.search(p, t) for _, p, _ in APPS):
            return None
        active = mu.state in ("playing", "paused")
        short = len(t.split()) <= 4
        starter = re.match(r"^(?:пожалуйста\s+)?(играй|сыграй|вруби|поставь|включи|запусти|воспроизведи|проиграй)", t)
        if not (word or (active and short) or starter):
            return None
        empty = "Библиотека пока пустая. Сначала добавь музыку в библиотеку: скажи, добавь музыку."

        # удаление из библиотеки
        if re.search(r"\b(удал\w*|сотри|очист\w*|выброс\w*)\b", t) and re.search(r"библиотек|трек|песн", t):
            if re.search(r"библиотек", t) and re.search(r"очист|вс[ею]|полностью", t):
                mu.clear()
                return "Очистил библиотеку."
            if not mu.lib:
                return empty
            if re.search(r"текущ|этот|сейчас", t) and mu.index >= 0:
                return "Удалил из библиотеки: %s." % mu.remove(mu.index)
            name = re.sub(r"\b(удали\w*|сотри|выбрось|из|библиотеки|библиотека|трек|песню|песня|композицию|пожалуйста)\b", " ", t)
            i = mu.find(name)
            return "Удалил из библиотеки: %s." % mu.remove(i) if i is not None else "Не нашёл такой трек в библиотеке."
        # список и «что играет»
        if re.search(r"что в библиотеке|какие (треки|песни|композиции)|покажи библиотеку|список (треков|песен|музыки)|"
                     r"что у меня (за )?(треки|музык|песни)|сколько (треков|песен)|что есть в библиотеке|что за треки", t):
            n = len(mu.lib)
            if not n:
                return empty
            names = ", ".join("номер %d: %s" % (k + 1, x["title"]) for k, x in enumerate(mu.lib[:5]))
            return "В библиотеке %d %s. %s%s." % (n, plural(n, ("трек", "трека", "треков")),
                                                  "Например: " if n > 5 else "", names)
        if re.search(r"что (сейчас )?играет|какой (сейчас )?трек|как называется (этот )?(трек|песня)|что за (трек|песня|музыка)", t):
            return "Сейчас играет: %s." % mu.lib[mu.index]["title"] if active and mu.index >= 0 else "Сейчас ничего не играет."
        # повтор трека
        if re.search(r"повтор|повторя|зацикл", t) and (word or active):
            if re.search(r"выключ|отключ|без|не повторя|убери|отмени|сними", t):
                mu.repeat_one = False
                return "Повтор трека выключен."
            mu.repeat_one = True
            return "Повтор трека включён. Он будет играть по кругу."
        # заново
        if re.search(r"заново|сначала|с начала|перезапусти", t) and (word or active):
            title = mu.restart()
            return "Начинаю заново: %s." % title if title else "Музыка ещё не играла. Скажи: включи музыку."
        # громкость самой музыки
        if word and re.search(r"тише|потише|убав\w*|громче|погромче|прибав\w*", t):
            up = re.search(r"громче|погромче|прибав", t) is not None
            mu.set_volume(150 if up else -150)
            return "Музыка %s." % ("громче" if up else "тише")
        # перемешивание
        if re.search(r"перемеш|случайн|вперемешку|рандом", t):
            if re.search(r"выключ|отключ|без|по порядку", t):
                mu.shuffle = False
                return "Случайный порядок выключен."
            mu.shuffle = True
            if starter and mu.lib and not re.search(r"только|режим", t):
                return "Случайный порядок. Включаю: %s." % mu.play_index(random.randrange(len(mu.lib)))
            return "Включил случайный порядок." if mu.lib else empty
        if re.search(r"по порядку", t) and word:
            mu.shuffle = False
            return "Играю по порядку."
        # переключение
        if re.search(r"предыдущ\w*|прошл\w*|прежн\w*|\bназад\b|верни\w*", t) and (word or (active and short)):
            return "Предыдущий трек: %s." % mu.prev() if mu.lib else empty
        if re.search(r"следующ\w*|\bдальше\b|пропусти|переключи|другой трек|другую", t) and (word or (active and short)):
            return "Следующий трек: %s." % mu.next() if mu.lib else empty
        if re.search(r"пауз|приостанов", t) and (word or active):
            if mu.state != "playing":
                return "Музыка сейчас не играет."
            mu.pause()
            return "Поставил на паузу."
        if re.search(r"продолж\w*|возобнов\w*|сними с паузы", t) and (word or active):
            if not mu.lib:
                return empty
            title = mu.resume()
            return "Продолжаю: %s." % title if title else "Продолжать нечего. Скажи: включи музыку."
        if re.search(r"(останов|выключ|выруб|отключ|стоп|хватит|прекрат|заглуш|замолч|убер)\w*", t) and (word or (active and short)):
            if mu.state == "stopped":
                return "Музыка и так не играет."
            mu.stop()
            return "Остановил музыку."
        # включить
        m = re.match(r"^(?:пожалуйста\s+)?(?:включи|вруби|поставь|запусти|играй|сыграй|воспроизведи|проиграй)\w*\s+(?:мне\s+)?"
                     r"(?:(?:какой нибудь|любой|любую|что нибудь|что то)\s+)?"
                     r"(?:(?:трек|песню|песня|музыку|композицию|мелодию|плейлист|музыка)\s+)?(.*)$", t)
        if not m:
            return None
        name = trim_tail(re.sub(r"\b(пожалуйста|из библиотеки|в библиотеке|какой нибудь|музыку|музыка)\b", " ", m.group(1)).strip())
        if not name:
            if not word:
                return None
            if not mu.lib:
                taste, label = random.choice(MIMIC_TASTES)
                return "Библиотека пустая, поэтому включаю подборку: %s. %s" % (label, self._site_action("ytmusic", taste).replace(taste, label))
            if mu.state == "paused":
                return "Продолжаю: %s." % mu.resume()
            mu.only_fav = False
            i = mu.index if mu.index >= 0 else (random.randrange(len(mu.lib)) if mu.shuffle else 0)
            return "Включаю: %s." % mu.play_index(i, push=mu.index < 0)
        if not mu.lib:
            return self._music_online(m.group(1), name) if word else None
        num = re.fullmatch(r"(?:номер\s+)?(\d{1,3})", name)
        if num:                                              # «включи трек номер 2»
            k = int(num.group(1)) - 1
            return "Включаю: %s." % mu.play_index(k) if 0 <= k < len(mu.lib) else "Трека с таким номером нет."
        i = mu.find(name, 0.55 if word else 0.8)
        if i is None:
            return self._music_online(m.group(1), name) if word else None
        return "Включаю: %s." % mu.play_index(i)

    # ---------------- дата и время ----------------
    def h_date(self, t, raw):
        now = datetime.datetime.now()
        if re.search(r"сколько\s+(сейчас\s+)?времени|который\s+час|скажи\s+время|текущее\s+время|сколько\s+на\s+часах", t):
            return "Сейчас %d:%02d." % (now.hour, now.minute)
        today = now.date()
        wd = weekday_in(t)
        rel = {"позавчера": -2, "вчера": -1, "сегодня": 0, "завтра": 1, "послезавтра": 2}
        rel_word = next((w for w in ("позавчера", "послезавтра", "вчера", "сегодня", "завтра") if re.search(r"\b%s\b" % w, t)), None)
        via = re.search(r"через\s+(\d+|%s)\s+(дн\w*|день|недел\w*)" % "|".join(NUM_WORDS), t)
        ask_date = re.search(r"числ|\bдат[ауы]?\b|какой\s+(?:\w+\s+)?день|что\s+за\s+день|день\s+недели", t) is not None
        ask_q = re.search(r"како[ейгоя]|скаж|подскаж|назов|что\s+за|будет|узна|напомни", t) is not None
        if not ask_date or not (ask_q or wd is not None):
            return None
        only_weekday = re.search(r"день\s+недели|какой\s+(?:\w+\s+)?день|что\s+за\s+день", t) is not None and \
            not re.search(r"числ|\bдат", t)
        if wd is not None and rel_word is None and not via:
            d = today + datetime.timedelta(days=(wd - today.weekday()) % 7)
            if d == today and re.search(r"следующ", t):
                d += datetime.timedelta(days=7)
            if d == today:
                return "Сегодня как раз %s, %d %s." % (WEEKDAYS[wd], d.day, MONTHS_GEN[d.month - 1])
            return "%s будет %d %s." % (WEEKDAYS[wd].capitalize(), d.day, MONTHS_GEN[d.month - 1])
        delta, label = 0, "Сегодня"
        if rel_word:
            delta = rel[rel_word]
            label = {"позавчера": "Позавчера", "вчера": "Вчера", "сегодня": "Сегодня",
                     "завтра": "Завтра", "послезавтра": "Послезавтра"}[rel_word]
        elif via:
            n = int(via.group(1)) if via.group(1).isdigit() else NUM_WORDS[via.group(1)]
            delta = n * (7 if via.group(2).startswith("недел") else 1)
            label = "Через %d %s" % (n, via.group(2) if via.group(2).startswith("недел") else plural(n, ("день", "дня", "дней")))
        d = today + datetime.timedelta(days=delta)
        if only_weekday:
            return "%s — %s." % (label, WEEKDAYS[d.weekday()])
        return "%s — %s." % (label, day_phrase(d, with_year=(delta == 0 or d.year != today.year)))

    # ---------------- блютуз ----------------
    def h_bluetooth(self, t, raw):
        if not re.search(r"блю\s*ту[зс]\w*|bluetooth", t):
            return None
        if re.search(r"настройк", t):
            os.startfile("ms-settings:bluetooth")
            return "Открываю настройки блютуза."
        off = re.search(r"выключ|выруб|отключ|деактив|погаси", t) is not None
        script = (
            "$ErrorActionPreference='Stop'\n"
            "Add-Type -AssemblyName System.Runtime.WindowsRuntime\n"
            "$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { "
            "$_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and "
            "$_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]\n"
            "Function Await($WinRtTask, $ResultType) { $asTask = $asTaskGeneric.MakeGenericMethod($ResultType); "
            "$netTask = $asTask.Invoke($null, @($WinRtTask)); $netTask.Wait(-1) | Out-Null; $netTask.Result }\n"
            "[Windows.Devices.Radios.Radio,Windows.System.Devices,ContentType=WindowsRuntime] | Out-Null\n"
            "[Windows.Devices.Radios.RadioAccessStatus,Windows.System.Devices,ContentType=WindowsRuntime] | Out-Null\n"
            "Await ([Windows.Devices.Radios.Radio]::RequestAccessAsync()) ([Windows.Devices.Radios.RadioAccessStatus]) | Out-Null\n"
            "$radios = Await ([Windows.Devices.Radios.Radio]::GetRadiosAsync()) "
            "([System.Collections.Generic.IReadOnlyList[Windows.Devices.Radios.Radio]])\n"
            "$bt = $radios | Where-Object { $_.Kind -eq 'Bluetooth' }\n"
            "if (-not $bt) { 'none'; exit }\n"
            "Await ($bt.SetStateAsync($env:MIMIC_BT)) ([Windows.Devices.Radios.RadioAccessStatus]) | Out-Null\n"
            "'ok'")
        try:
            res = run_ps(script, {"MIMIC_BT": "Off" if off else "On"}, timeout=40)
        except Exception as e:
            log("блютуз: %s" % e)
            return "Не получилось поменять блютуз."
        if res == "ok":
            return "Блютуз выключен." if off else "Блютуз включён."
        if res == "none":
            return "Не нашёл блютуз на этом компьютере."
        log("блютуз: ответ %r" % res)
        return "Не получилось управлять блютузом. Нужен Windows 10 или 11."

    # ---------------- браузер: окна, инкогнито ----------------
    def h_browser(self, t, raw):
        private = re.search(r"инкогнито|приватн\w*\s+(окн|режим|вкладк)|in\s*private|inprivate", t) is not None
        new_window = re.search(r"нов\w*\s+окн\w*|окно\s+браузер", t) is not None
        new_tab = re.search(r"нов\w*\s+вкладк\w*", t) is not None
        kind = "chrome" if re.search(r"\bхром|chrome", t) else "edge" if re.search(r"\bэ[йи]?дж|\bedge", t) else \
            "firefox" if re.search(r"фаер|файер|файр|firefox", t) else None
        site = next(((n, u) for n, p, u in SITE_PATTERNS if re.search(p, t)), None)
        site_in_browser = site is not None and kind is not None and re.search(OPEN_VERB, t) is not None
        if not (private or new_window or new_tab or site_in_browser):
            return None
        if re.search(CLOSE_VERB, t) or re.search(r"\bзип|архив|папк", t):
            return None
        if not private and not site_in_browser and not re.search(r"браузер|окно|вкладк|" + r"хром|эдж|фаер|firefox|chrome|edge", t):
            return None
        kind = kind or default_browser() or next((k for k in ("chrome", "edge", "firefox") if browser_exe(k)), None)
        exe = browser_exe(kind) if kind else None
        if not exe:
            return "Не нашёл браузер на компьютере."
        url = site[1] if site else None
        if private:
            flag = {"chrome": "--incognito", "edge": "--inprivate", "firefox": "-private-window"}[kind]
            cmd = [exe, flag] + ([url] if url else [])
            text = "Открываю %s в %s." % ("приватное окно" if kind != "chrome" else "инкогнито", BROWSER_NAME[kind])
        elif new_tab:
            blank = {"chrome": "chrome://newtab", "edge": "edge://newtab", "firefox": "about:newtab"}[kind]
            cmd = [exe, url or blank]
            text = "Открываю новую вкладку в %s." % BROWSER_NAME[kind]
        elif new_window:
            cmd = [exe, "-new-window" if kind == "firefox" else "--new-window"] + ([url] if url else [])
            text = "Открываю новое окно в %s." % BROWSER_NAME[kind]
        else:
            cmd = [exe, url]
            text = "Открываю %s в %s." % (site[0], BROWSER_NAME[kind])
        subprocess.Popen(cmd)
        return text

    # ---------------- файлы: зип из загрузок, удаление ----------------
    @staticmethod
    def _words_after(t, marker):
        m = re.search(marker, t)
        if not m:
            return []
        words = []
        for w in t[m.end():].split():
            if w in STOP or re.match(r"(распак|разархив|извлек|удал|перенес|перемест|перекин|переложи)", w):
                break
            words.append(w)
        return words

    def h_zipmove(self, t, raw):
        if not re.search(r"\bзип\w*|\bzip\b|архив", t):
            return None
        move = re.search(r"перенес\w*|перемест\w*|перекин\w*|переложи\w*", t) is not None
        unzip = re.search(r"распаку\w*|распакова\w*|разархив\w*|извлек\w*|разархивируй", t) is not None
        if not (move or unzip) or re.match(r"^(создай|сделай)", t):
            return None
        delete = re.search(r"удал\w*|сотри|выброс\w*", t) is not None
        m = re.search(r"(?:зип|архив|zip)\w*\s*(?:файл\s+)?(.*?)\s*(?=(?<!\w)(?:из|в|на|с|и|потом|затем|перенес\w*|перемест\w*|"
                      r"перекин\w*|переложи|распаку\w*|разархив\w*|извлек\w*|удал\w*)\b|$)", t)
        name = (m.group(1) if m else "").strip()
        newest = re.search(r"послед|нов|свеж", name) is not None
        if newest:
            name = ""
        # откуда
        roots = None
        for pat, key, _ in PLACES:
            if re.search(r"из\s+\w*\s*" + pat, t):
                roots = [known_folder(key)]
                break
        roots = roots or [known_folder("downloads")]
        src = find_item(name, "zip", roots)
        if not src:
            return "Не нашёл зип%s в %s." % (" " + name if name else "", PLACE_NAME_GEN.get(
                next((k for p, k, _ in PLACES if re.search(r"из\s+\w*\s*" + p, t)), "downloads"), "загрузках"))
        # куда
        dest = os.path.dirname(src)
        created = False
        if move:
            words = self._words_after(t, r"\bпапк\w*\s+") or self._words_after(t, r"\bв\s+(?!папк)")
            dname = " ".join(words)
            if not dname:
                return "Скажи, в какую папку перенести."
            dest = self.find_folder(dname) or (self.find_folder("games") if "игр" in dname else None)
            if not dest:
                dest = os.path.join(known_folder("desktop"), dname.title())
                created = True
            if protected_path(dest) or protected_path(src):
                return "В эту папку я ничего не переношу: она системная или важная."
            os.makedirs(dest, exist_ok=True)
            target = os.path.join(dest, os.path.basename(src))
            if os.path.exists(target):
                base, ext = os.path.splitext(target)
                target = "%s_%d%s" % (base, int(time.time()) % 10000, ext)
            shutil.move(src, target)
            src = target
        steps = ["Перенёс %s в папку %s" % (os.path.basename(src), os.path.basename(dest))]
        if created:
            steps[0] += " (папки не было, создал на рабочем столе)"
        out_dir = None
        if unzip:
            if protected_path(dest):
                return " ".join(steps) + ". Распаковывать сюда не буду: папка защищена."
            stem = os.path.splitext(os.path.basename(src))[0]
            out_dir = dest if zip_top_level(src) else os.path.join(dest, stem)
            try:
                count = safe_extract(src, out_dir)
            except Exception as e:
                log("распаковка: %s" % e)
                return (steps[0] + ". " if move else "") + "Не получилось распаковать: %s." % e
            steps.append("распаковал %d файлов" % count)
            if delete:
                steps.append("зип отправил в корзину" if recycle(src) else "зип удалить не получилось")
        elif delete:
            return "Удаление отдельно я делаю с вопросом. Скажи: удали зип %s." % name if name else \
                "Скажи, какой зип удалить."
        if not move:
            steps[0] = "Нашёл %s" % os.path.basename(src)
        return ", ".join(steps) + "."

    def h_delete(self, t, raw):
        if not re.search(r"\b(удали\w*|сотри|выброси\w*|уничтожь)\b", t):
            return None
        if re.search(r"библиотек|трек|песн|заметк|таймер|будильник|запис\w*\s+экран", t):
            return None
        noun = re.search(r"\b(папк\w*|директори\w*|файл\w*|зип\w*|zip|архив\w*|документ\w*|диск\w*|систем\w*)", t)
        if not noun and not re.search(SYSTEM_WORDS, t):
            return None
        if re.search(SYSTEM_WORDS, t):
            return "Системные папки, диски и компоненты Windows я не удаляю. Это запрещено."
        kind = "folder" if re.match(r"папк|директори", noun.group(1)) else "zip" if re.match(r"зип|zip|архив", noun.group(1)) else "file"
        words = self._words_after(t, re.escape(noun.group(0)) + r"\s*")
        name = " ".join(w for w in words if w not in ("пожалуйста", "файл", "папку", "зип", "архив"))
        if not name:
            return "Скажи, что удалить: например, удали папку и название."
        if any(re.search(p, name) for p, _, _ in PLACES) or re.search(r"рабоч\w*\s+стол|корзин", name):
            return "Стандартные папки я не удаляю."
        path = find_item(name, kind)
        if not path:
            return "Не нашёл %s %s в загрузках, на рабочем столе и в документах." % (
                {"folder": "папку", "zip": "зип", "file": "файл"}[kind], name)
        if protected_path(path):
            return "Это системная или важная папка, её я не трогаю."
        self.pending_delete = ("delete", path, time.time() + 25)
        return "Нашёл %s в папке %s. Отправить в корзину? Скажи да или нет." % (
            os.path.basename(path), os.path.basename(os.path.dirname(path)))

    # ---------------- яркость ----------------
    def h_brightness(self, t, raw):
        if not re.search(r"яркост|\bярче\b|\bпоярче\b|\bпояркче\b|\bтемнее\b|\bпотемнее\b|\bпотемней\b", t):
            return None
        cur = get_brightness()
        if cur is None:
            return "Не могу менять яркость: монитор не отвечает на управление."
        down = re.search(r"(пониз|убав|уменьш|сниз|приглуш|ослаб|затем|притем)\w*|\bтемнее\b|\bпотемнее\b|\bпотемней\b|\bтусклее\b|\bменьше\b", t)
        up = re.search(r"(повыс|подним|прибав|добав|увелич|усил)\w*|\bярче\b|\bпоярче\b|\bпояркче\b|\bбольше\b", t)
        num = re.search(r"\b(\d{1,3})\b", t)
        if re.search(r"максимальн|на полную|на максимум|до упора", t) and not down:
            target = 100
        elif re.search(r"минимальн|на минимум", t):
            target = 5
        elif num and int(num.group(1)) <= 100 and (down or up) and re.search(r"\bна\s+\d", t):
            target = cur + (int(num.group(1)) if up else -int(num.group(1)))
        elif num and int(num.group(1)) <= 100 and not (down or up):
            target = int(num.group(1))
        else:
            step = 5 if re.search(r"чуть|немно|слегка|капельк|малость|маленько|чутка", t) else \
                30 if re.search(r"сильно|намного|значительно|гораздо", t) else 10
            if down:
                target = cur - step
            elif up:
                target = cur + step
            else:
                return "Яркость сейчас %d процентов." % cur
        target = max(0, min(100, target))
        if not set_brightness(target):
            return "Не получилось поменять яркость."
        return "Яркость %d процентов." % target

    # ---------------- заметки ----------------
    def h_notes(self, t, raw):
        has_note = re.search(r"замет(?:к|ок)", t) is not None
        if not has_note and not re.search(r"^(запомни|запиши)\b", t):
            return None
        if re.search(r"гугл|google|\bкип\b|keep", t):
            return None                                  # «открой гугл заметки» - это сайт
        notes = load_notes()
        if has_note and re.search(r"удал|сотри|очист|убери|выброс|сотр", t):
            if not notes:
                return "Заметок нет."
            if re.search(r"\bвсе\b|\bвсех\b", t):
                save_notes([])
                return "Удалил все заметки."
            m = re.search(r"\b(\d{1,3})\b", t)
            idx = int(m.group(1)) - 1 if m else len(notes) - 1
            if not 0 <= idx < len(notes):
                return "Заметки с таким номером нет."
            gone = notes.pop(idx)
            save_notes(notes)
            return "Удалил заметку: %s" % gone["text"]
        if has_note and not re.search(r"запиш|запомн|добав|созда|сдела|нов", t):
            nm = re.search(r"замет(?:к|ок)\w*\s+(?:номер\s+)?(\d{1,3})\b|\b(\d{1,3})\s*(?:-?я|-?ю)?\s+замет(?:к|ок)", t)
            idx = int(next(g for g in nm.groups() if g)) if nm else None
            if idx is None and re.search(r"номер", t):
                nums = extract_numbers(t)
                idx = int(nums[0]) if nums else None
            if idx is not None:
                if not notes:
                    return "Заметок нет."
                if 1 <= idx <= len(notes):
                    return "Заметка номер %d: %s" % (idx, notes[idx - 1]["text"])
                return "Заметки с таким номером нет. Всего %d." % len(notes)
        if has_note and re.search(r"какие|что за|что у меня|сколько|прочита|зачита|покаж|скаж|перечисл|список|что там|"
                                  r"послед|прошл|что в|\bесть\b|\bмои\b", t) and \
                not re.search(r"запиш|запомн|добав|созда|сдела|нов", t):
            return self.read_notes(notes, t)
        # создание
        text = self.note_text(raw)
        if text:
            return self.add_note(text)
        self.pending_note = True
        return "Что записать?"

    @staticmethod
    def note_text(raw):
        m = re.search(r"заметк\w*(?:\s*[:,\-]\s*|\s+)(?:что\s+|о том,?\s+что\s+)?(.+)$", raw)
        if not m:
            m = re.search(r"\b(?:запомни|запиши)\b[,:]?\s*(?:что\s+)?(.+)$", raw)
        text = m.group(1).strip(" ,.:-") if m else ""
        text = re.sub(r"^(?:новую|новая|мне|пожалуйста)\s+", "", text).strip()
        return text

    def add_note(self, text):
        text = text.strip(" ,.:-")
        if not text:
            self.pending_note = True
            return "Что записать?"
        text = text[0].upper() + text[1:]
        notes = load_notes()
        notes.append({"text": text, "ts": time.strftime("%Y-%m-%d %H:%M")})
        if not save_notes(notes):
            return "Не получилось сохранить заметку."
        return "Записал заметку номер %d: %s" % (len(notes), text)

    @staticmethod
    def read_notes(notes, t):
        if not notes:
            return "Заметок пока нет. Скажи: запиши заметку, и текст."
        if re.search(r"послед|прошл|новейш", t):
            return "Последняя заметка: %s" % notes[-1]["text"]
        n = len(notes)
        head = "У тебя %d %s." % (n, plural(n, ("заметка", "заметки", "заметок")))
        shown = notes[-5:]
        start = n - len(shown) + 1
        body = " ".join("Номер %d: %s." % (start + i, x["text"].rstrip(".")) for i, x in enumerate(shown))
        more = " Показал последние пять." if n > 5 else ""
        return head + " " + body + more

    # ---------------- таймер ----------------
    def h_timer(self, t, raw):
        timer_word = re.search(r"таймер", t) is not None
        zasek = re.search(r"засек", t) is not None
        if not (timer_word or zasek or (self.timers.items and re.search(r"сколько.*остал|остал.*времени", t))):
            return None
        secs = parse_duration(raw)
        if not timer_word:
            if zasek and secs:                                   # «засеки 5 минут»
                return self.start_timer(secs)
            if not zasek:                                        # «сколько осталось?»
                return self.timers_left()
            return None
        if re.search(r"отмен|останов|выключ|выруб|отключ|удал|сброс|убер|сними|прекрат|стоп|хватит|заверш|закро", t):
            return self.cancel_timer(re.search(r"\bвсе\b|\bвсех\b|\bкаждый\b", t) is not None, secs)
        if re.search(r"сколько|остал|покаж|провер|скаж|какой|какие|что на", t) and \
                not re.search(r"постав|завед|запуст|включ|сдела|созда|установ|начн|начат", t):
            return self.timers_left()
        if secs:
            return self.start_timer(secs)
        self.pending_timer = True
        return "На сколько поставить таймер?"

    def start_timer(self, secs):
        if secs > 24 * 3600:
            return "Таймер больше суток я не ставлю."
        self.timers.add(secs)
        n = len(self.timers.items)
        text = "Поставил таймер на %s." % fmt_duration(secs)
        return text + (" Всего таймеров: %d." % n if n > 1 else "")

    def timers_left(self):
        rem = self.timers.remaining()
        if not rem:
            return "Таймеров нет."
        if len(rem) == 1:
            return "Осталось: %s." % fmt_duration(rem[0], True)
        return "Таймеров %d. Осталось: %s." % (len(rem), "; ".join(fmt_duration(x, True) for x in rem[:3]))

    def cancel_timer(self, everything, secs):
        if not self.timers.items:
            return "Таймеров нет."
        gone = self.timers.cancel(everything, secs)
        if not gone:
            return "Не нашёл таймер на %s." % fmt_duration(secs)
        if len(gone) == 1:
            return "Отменил таймер на %s." % fmt_duration(gone[0]["secs"])
        return "Отменил все таймеры: %d." % len(gone)

    # ---------------- громкость ----------------
    def h_volume(self, t, raw):
        if not re.search(r"звук|громкост|громче|тише|потише|погромче", t):
            return None
        if re.search(r"(выключ|отключ|убер|заглуш)\w*\s+(весь\s+|совсем\s+)?(звук|громкост)|без звука|\bмут\b", t):
            return self.set_mute(True)
        if re.search(r"(включ|верни|вруби|размьют)\w*\s+(весь\s+|обратно\s+)?звук", t):
            return self.set_mute(False)
        m = re.search(r"\b(\d{1,3})\b", t)
        if m and re.search(r"установ|постав|выстав|сделай|громкост", t) and int(m.group(1)) <= 100:
            level = int(m.group(1))
            res = com_volume(lambda ev: ev.SetMasterVolumeLevelScalar(level / 100.0, None))
            return "Громкость %d процентов." % level if res else "Для точной громкости нужен модуль pycaw."
        step = 5 if re.search(r"чуть|немно|слегка|капельк|малость|маленько|чутка", t) else \
            25 if re.search(r"сильно|намного|значительно|гораздо", t) else 10
        if re.search(r"(пониз|убав|уменьш|сниз|приглуш|ослаб)\w*|\bтише\b|\bпотише\b", t):
            return self.change_volume(-step)
        if re.search(r"(повыс|подним|прибав|добав|увелич|усил)\w*|\bгромче\b|\bпогромче\b", t):
            return self.change_volume(step)
        return None

    def change_volume(self, delta):
        def act(ev):
            v = max(0.0, min(1.0, ev.GetMasterVolumeLevelScalar() + delta / 100.0))
            ev.SetMasterVolumeLevelScalar(v, None)
            if v > 0 and ev.GetMute():
                ev.SetMute(0, None)
            return int(round(v * 100))
        res = com_volume(act)
        if res:
            return "%s громкость. Сейчас %d процентов." % ("Прибавил" if delta > 0 else "Убавил", res[1])
        for _ in range(max(1, abs(delta) // 2)):
            key_combo("VOL_UP" if delta > 0 else "VOL_DOWN", hold=0.01)
        return "Прибавил громкость." if delta > 0 else "Убавил громкость."

    def set_mute(self, mute):
        if com_volume(lambda ev: ev.SetMute(1 if mute else 0, None)):
            return "Звук выключен." if mute else "Звук включён."
        key_combo("VOL_MUTE")
        return "Переключил звук."

    # ---------------- клавиши ----------------
    def h_keys(self, t, raw):
        if re.search(r"раскладк|(смени|сменить|поменяй|переключи|измени)\w*\s+язык", t):
            key_combo("WIN", "SPACE")
            return "Сменил раскладку."
        rules = [
            (r"\b(скопируй|копируй|скопировать|копировать)\b", "Скопировал.", ("CTRL", "C")),
            (r"\b(вставь|вставить|вставляй)\b", "Вставил.", ("CTRL", "V")),
            (r"\b(вырежи|вырежь|вырезать)\b", "Вырезал.", ("CTRL", "X")),
            (r"выдел\w*\s+(все|весь)|выбери\s+все", "Выделил всё.", ("CTRL", "A")),
            (r"\b(отмени|отменить)\b", "Отменил.", ("CTRL", "Z")),
        ]
        for pattern, reply, combo in rules:
            if re.search(pattern, t):
                self.focus()
                key_combo(*combo)
                return reply
        return None

    # ---------------- запись экрана и скриншот ----------------
    def h_record(self, t, raw):
        if re.search(r"скриншот|\bскрин\b|снимок экрана|сфотографируй экран", t):
            self.focus()
            key_combo("WIN", "PRTSC")
            return "Скриншот сделан. Он лежит в Изображениях, в папке Снимки экрана."
        if re.search(r"(останов|законч|заверш|прекрат|выключ|отключ|стоп)\w*.{0,12}запис|хватит записывать", t):
            return self.stop_recording()
        if re.search(r"(начн|начат|включ|запуст|старт)\w*.{0,12}запис|запиши экран|записывай экран", t):
            return self.start_recording()
        return None

    def start_recording(self):
        if self.rec_proc or self.rec_game:
            return "Запись уже идёт."
        self.focus()
        ffmpeg = shutil.which("ffmpeg")
        if ffmpeg:
            out = os.path.join(known_folder("video"), "Mimic_" + time.strftime("%Y%m%d_%H%M%S") + ".mp4")
            self.rec_proc = subprocess.Popen(
                [ffmpeg, "-y", "-f", "gdigrab", "-framerate", "30", "-i", "desktop",
                 "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", out],
                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=NO_WINDOW)
            self.rec_path = out
            return "Начал запись экрана."
        key_combo("WIN", "ALT", "R")
        self.rec_game = True
        return "Начал запись через игровую панель Windows. Она записывает активное окно."

    def stop_recording(self):
        if self.rec_proc:
            try:
                self.rec_proc.stdin.write(b"q")
                self.rec_proc.stdin.flush()
                self.rec_proc.wait(15)
            except Exception:
                self.rec_proc.kill()
            self.rec_proc = None
            return "Запись остановлена. Видео лежит в папке Видео."
        if self.rec_game:
            key_combo("WIN", "ALT", "R")
            self.rec_game = False
            return "Запись остановлена."
        return "Я не запускал запись."

    # ---------------- зип-проект, папки, файлы ----------------
    def h_project(self, t, raw):
        t = " " + t + " "
        for phrase, rep in PHRASES:
            t = t.replace(" " + phrase + " ", " " + rep + " ")
        t = t.strip()
        toks = t.split()
        vi = next((i for i, x in enumerate(toks) if VERB_RE.match(x)), None)
        if vi is None:
            return self.project_misc(t)
        t2, loc = strip_location(t)
        toks = t2.split()
        vi = next((i for i, x in enumerate(toks) if VERB_RE.match(x)), None)
        if vi is None:
            return None
        obj, oi = None, None
        for i in range(vi + 1, len(toks)):
            x = toks[i]
            if x in ZIP_NOUNS:
                obj, oi = "zip", i
            elif x in FOLDER_NOUNS:
                obj, oi = "folder", i
            elif x in EXT_MAP or x in FILE_NOUNS:
                obj, oi = "file", i
            if obj:
                break
        if not obj:
            return None
        explicit = re.findall(r"([\w\-]+)\.(html|css|js|py|json|txt|md|lua|cs|xml|bat|cpp)\b", raw)
        words = self.extract_name(t2, toks, vi, oi, obj)
        if obj == "zip":
            return self.make_zip(words, loc)
        if obj == "folder":
            return self.make_folder(words, loc)
        exts = []
        for x in toks[vi + 1:]:
            if x in EXT_MAP and EXT_MAP[x] not in exts:
                exts.append(EXT_MAP[x])
        return self.make_files(words, exts, explicit, loc)

    def extract_name(self, t2, toks, vi, oi, obj):
        m = re.search(r"\b(?:под\s+названием|с\s+названием|с\s+именем|под\s+именем|названием|"
                      r"именем|назови(?:ть)?|называется|имя|название)\s+(.+)$", t2)
        if m:
            seg = re.split(r"\s+(?:и|потом|затем|а|еще|ещё|там|в|на)\s+", " " + m.group(1) + " ")[0]
            words = [w for w in seg.split() if w][:4]
            while words and words[-1] in STOP:
                words.pop()
            return words
        if obj in ("zip", "folder"):
            if oi + 1 < len(toks) and toks[oi + 1] not in STOP:
                return [toks[oi + 1]]
            return []
        # файл: имя после типа (создай html index) или перед ним (index html)
        last = oi
        while last + 1 < len(toks) and toks[last + 1] in STOP and (toks[last + 1] in EXT_MAP):
            last += 1
        if last + 1 < len(toks) and toks[last + 1] not in STOP:
            return [toks[last + 1]]
        if oi - 1 > vi and toks[oi - 1] not in STOP:
            return [toks[oi - 1]]
        return []

    def project_misc(self, t):
        if re.search(r"(закрой|заверши|закончи|завершить|закончить)\w*\s*(проект|архив|зип)|^(все |всё )?готово$", t):
            if not self.project:
                return "Сейчас нет открытого проекта."
            name = os.path.basename(self.project["zip"])
            self.project, self.there = None, []
            return "Готово. Архив %s сохранён." % name
        if re.search(r"(покажи|открой|открыть|показать)\w*\s+(мой\s+|этот\s+)?(зип\w*|архив\w*|проект\w*)", t):
            if not self.project:
                return "Архива пока нет. Скажи: создай зип."
            subprocess.Popen(["explorer.exe", "/select,", self.project["zip"]])
            return "Показываю архив %s." % os.path.basename(self.project["zip"])
        if self.project and re.search(r"(вернись|вернуться|выйди|выйти|перейди)\w*.{0,12}(корен|корн|назад)|^в корень$", t):
            self.there = []
            return "Вернулся в корень архива."
        return None

    def resolve_place(self, loc):
        key = loc["place"] or "desktop"
        return known_folder(key), PLACE_DESC[key], loc["place"] is None

    def project_dir(self, loc, for_file):
        """Папка внутри проекта (список частей пути) или строка с ошибкой."""
        if loc["folder"]:
            target = loc["folder"].lower()
            for root, dirs, _ in os.walk(self.project["stage"]):
                for d in dirs:
                    if d.lower() == target or to_latin(d.lower()) == to_latin(target):
                        rel = os.path.relpath(os.path.join(root, d), self.project["stage"])
                        return rel.split(os.sep)
            return "В архиве нет папки %s." % loc["folder"]
        if loc["root"] or loc["project"]:
            return []
        if loc["there"] or for_file:
            return list(self.there)
        return []

    def rezip(self):
        p = self.project
        tmp = p["zip"] + ".tmp"
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
            for root, dirs, files in os.walk(p["stage"]):
                rel = os.path.relpath(root, p["stage"])
                if rel != ".":
                    z.write(root, rel.replace(os.sep, "/"))
                for f in files:
                    arc = f if rel == "." else os.path.join(rel, f)
                    z.write(os.path.join(root, f), arc.replace(os.sep, "/"))
        os.replace(tmp, p["zip"])

    def make_zip(self, words, loc):
        base_dir, desc, auto_place = self.resolve_place(loc)
        auto_name = not words
        name = sanitize(" ".join(words)) if words else "Проект_Мимика_" + time.strftime("%H%M")
        name = name[:1].upper() + name[1:]
        zip_path = unique_path(os.path.join(base_dir, name + ".zip"))
        stage_root = tempfile.mkdtemp(prefix="mimic_")
        stage = os.path.join(stage_root, os.path.splitext(os.path.basename(zip_path))[0])
        os.makedirs(stage)
        self.project = {"name": name, "zip": zip_path, "stage": stage}
        self.there = []
        self.rezip()
        reply = "Создал архив %s %s." % (os.path.basename(zip_path), desc)
        if auto_name:
            reply += " Название придумал сам."
        if auto_place:
            reply += " Место выбрал сам."
        return reply

    def make_folder(self, words, loc):
        auto_name = not words
        name = sanitize(" ".join(words)) if words else "Папка_Мимика_" + time.strftime("%H%M")
        if self.project and not loc["place"]:
            parts = self.project_dir(loc, for_file=False)
            if isinstance(parts, str):
                return parts
            target = unique_path(os.path.join(self.project["stage"], *parts, name))
            os.makedirs(target)
            self.there = parts + [os.path.basename(target)]
            self.rezip()
            where = "внутри папки %s" % parts[-1] if parts else "в корне архива"
            reply = "Создал папку %s %s. Теперь «там» — это она." % (os.path.basename(target), where)
        else:
            base_dir, desc, auto_place = self.resolve_place(loc)
            target = unique_path(os.path.join(base_dir, name))
            os.makedirs(target)
            reply = "Создал папку %s %s." % (os.path.basename(target), desc)
            if auto_place:
                reply += " Место выбрал сам."
        if auto_name:
            reply += " Название придумал сам."
        return reply

    def make_files(self, words, exts, explicit, loc):
        jobs = []                       # (имя без расширения, расширение)
        if explicit:
            jobs = [(n, e) for n, e in explicit]
        else:
            if not exts:
                exts = ["txt"]
            for e in exts:
                jobs.append((file_base(words, e) if words else DEFAULT_NAMES[e], e))
        auto_name = not words and not explicit
        if self.project and not loc["place"]:
            parts = self.project_dir(loc, for_file=True)
            if isinstance(parts, str):
                return parts
            folder = os.path.join(self.project["stage"], *parts)
            where = "в папке %s" % parts[-1] if parts else "в корне архива"
            in_zip = True
        else:
            folder, desc, auto_place = self.resolve_place(loc)
            where = desc
            in_zip = False
        os.makedirs(folder, exist_ok=True)
        made = []
        for base, ext in jobs:
            path = unique_path(os.path.join(folder, "%s.%s" % (base, ext)))
            with open(path, "w", encoding="utf-8", newline="") as f:
                f.write(file_template(ext, base))
            made.append(os.path.basename(path))
        if in_zip:
            self.rezip()
        reply = "Создал %s %s." % (", ".join(made), where)
        if auto_name:
            reply += " Имена выбрал сам."
        if not in_zip and auto_place:
            reply += " Место выбрал сам."
        return reply

    # ---------------- закрытие программ ----------------
    def h_close(self, t, raw):
        if not re.search(CLOSE_VERB, t):
            return None
        ctx_app = None
        if re.fullmatch(r"(?:закрой|закрыть)\s+(?:его|ее|её|это|то|ту|эту\s+программу|эту\s+игру|то\s+приложение)(?:\s+пожалуйста)?", t) \
                and self.last_app and time.time() - self.last_app[1] < 900:
            ctx_app = self.last_app[0]                    # «закрой его» - то, что только что открыли
        if not ctx_app and (re.search(r"^(закрой|закрыть)\s+((?:это|эту|его|текущее|текущую|активное|активную|открытое|открытую|данное|данную)\s+)?"
                     r"(окно|программу|приложение)?(\s+пожалуйста)?$", t) or re.fullmatch(r"(?:закрой|закрыть)\s+(?:его|ее|её|это|то)", t)) \
                and t not in ("закрой", "закрыть"):
            title = close_foreground()
            if not title:
                return "Не нашёл окно, которое можно закрыть."
            name = re.split(r"\s[-–—]\s", title)[-1].strip()[:40]
            return "Закрыл окно %s." % name
        force = re.search(FORCE_WORDS, t) is not None
        targets = [ctx_app] if ctx_app else [title for title, pattern, _ in APPS if re.search(pattern, t) and title != "Корзину"]
        if re.search(r"\bпапк\w*|\bдиректори\w*", t) and "Проводник" not in targets:
            targets.append("Проводник")
        if not targets:
            return None
        done, none, left, unknown = [], [], [], []
        for title in targets:
            try:
                res = close_app(title, t, force)
            except Exception:
                res = "left"
            (done if res == "closed" else none if res == "none" else unknown if res == "unknown" else left).append(title)
        parts = []
        if unknown:
            parts.append("Закрывать " + ", ".join(unknown) + " я не умею. Скажи: закрой окно")
        if done:
            parts.append("Закрыл " + ", ".join(done))
        if none:
            parts.append(", ".join(none) + " и так не запущен")
        if left:
            parts.append(", ".join(left) + " не закрылся — возможно, просит сохранить. "
                         "Скажи: закрой " + left[0] + " принудительно")
        return ". ".join(parts) + "."

    # ---------------- папки и проводник ----------------
    def h_folder(self, t, raw):
        if re.search(CLOSE_VERB, t):
            return None
        if re.search(r"\b(?:включи|вруби|поставь|играй|сыграй|воспроизведи)\b", t) and re.search(r"музык|песн|трек|видео|фильм|плейлист", t) \
                and not re.search(r"\bпапк\w*", t):
            return None                                       # это про воспроизведение, а не про папку
        has_verb = re.search(OPEN_VERB, t) is not None
        dm = re.search(r"\b(?:диск|раздел)\s+([a-zа-я]{1,2})\b", t)
        if has_verb and dm and not re.search(r"\bпапк\w*", t):
            path = self.resolve_folder(t)
            if path:
                os.startfile(path)
                self.last_folder = path
                return "Открываю диск %s." % path[:2]
        if re.search(r"\b(эту|эта|ее|её|ту|прошлую|последнюю)\s+папк\w*", t) and has_verb and self.last_folder:
            os.startfile(self.last_folder)
            return "Открываю папку %s." % (os.path.basename(self.last_folder.rstrip("\\/")) or self.last_folder)
        if re.search(r"\bпапк\w*|\bдиректори\w*", t):
            if not has_verb and len(t.split()) > 4:
                return None
            after = re.split(r"\bпапк\w*|\bдиректори\w*", t, 1)[1].split()
            words = []
            for w in after:
                if w in STOP or re.match(OPEN_VERB, w):
                    break
                words.append(w)
            for pattern, key, shell in PLACES:
                if re.search(pattern, " ".join(words)):
                    subprocess.Popen(["explorer.exe", shell])
                    self.last_folder = known_folder(key)
                    return "Открываю %s." % PLACE_NAME[key]
            if not words:
                if self.project:
                    subprocess.Popen(["explorer.exe", os.path.dirname(self.project["zip"])])
                    return "Открываю папку с архивом."
                os.startfile(os.path.expanduser("~"))
                return "Открываю личную папку."
            found = self.find_folder(" ".join(words)) or FOLDERS.find(" ".join(words))
            if found:
                os.startfile(found)
                self.last_folder = found
                return "Открываю папку %s%s." % (os.path.basename(found.rstrip("\\/")),
                                                 " на диске %s" % found[:2] if not found.lower().startswith(os.path.expanduser("~").lower()[:2]) else "")
            return "Не нашёл папку %s ни на одном диске." % " ".join(words)
        if has_verb:
            for pattern, key, shell in PLACES:
                if re.search(pattern, t) and not any(re.search(p, t) for _, p, _ in APPS):
                    subprocess.Popen(["explorer.exe", shell])
                    return "Открываю %s." % PLACE_NAME[key]
        return None

    @staticmethod
    def find_folder(name):
        name = name.lower()
        roots = [known_folder(k) for k in ("desktop", "documents", "downloads", "pictures")]
        roots.append(os.path.expanduser("~"))
        for depth in (1, 2):
            for root in roots:
                try:
                    level = [root]
                    for _ in range(depth):
                        nxt = []
                        for base in level:
                            for e in os.scandir(base):
                                if e.is_dir(follow_symlinks=False):
                                    low = e.name.lower()
                                    if name in low or to_latin(name) in to_latin(low):
                                        return e.path
                                    nxt.append(e.path)
                        level = nxt[:200]
                except OSError:
                    continue
        return None

    # ---------------- программы ----------------
    def h_apps(self, t, raw):
        if re.search(CLOSE_VERB, t):
            return None
        has_verb = re.search(OPEN_VERB, t) is not None
        if not has_verb and len(t.split()) > 3:
            return None
        done, failed, notes = [], [], []
        for title, pattern, fn in APPS:
            if re.search(pattern, t):
                try:
                    ok = fn(t)
                except Exception as e:
                    log("запуск %s: %s" % (title, e))
                    ok = False
                if ok is None:
                    continue                                          # пример: «настройки хрома» - не про Windows
                if isinstance(ok, str):
                    notes.append(ok)
                else:
                    (done if ok else failed).append(title)
        if not (done or failed or notes):
            return None
        if done:
            self.last_app = (done[-1], time.time())
            svc = SERVICE_TITLE.get(done[-1])
            if svc:
                self.site_ctx = (svc, time.time())
            browser = {"Хром": "chrome", "Эдж": "edge", "Фаерфокс": "firefox"}.get(done[-1])
            if browser:
                PREF["kind"], PREF["until"] = browser, time.time() + 240
        parts = notes[:]
        if done:
            parts.append("Открываю " + ", ".join(done))
        if failed:
            parts.append("Не нашёл на компьютере " + ", ".join(failed))
        return ". ".join(parts) + "."


# ======================================================================
#  Подготовка текста к озвучке: числа, даты, латиница -> русские слова
# ======================================================================
_ONES_M = ["ноль", "один", "два", "три", "четыре", "пять", "шесть", "семь", "восемь", "девять", "десять", "одиннадцать",
           "двенадцать", "тринадцать", "четырнадцать", "пятнадцать", "шестнадцать", "семнадцать", "восемнадцать", "девятнадцать"]
_ONES_F = ["ноль", "одна", "две"] + _ONES_M[3:]
_TENS = ["", "", "двадцать", "тридцать", "сорок", "пятьдесят", "шестьдесят", "семьдесят", "восемьдесят", "девяносто"]
_HUND = ["", "сто", "двести", "триста", "четыреста", "пятьсот", "шестьсот", "семьсот", "восемьсот", "девятьсот"]


def _triple(n, fem=False):
    ones = _ONES_F if fem else _ONES_M
    out = []
    h, r = divmod(n, 100)
    if h:
        out.append(_HUND[h])
    if r < 20:
        if r:
            out.append(ones[r])
    else:
        t, o = divmod(r, 10)
        out.append(_TENS[t])
        if o:
            out.append(ones[o])
    return " ".join(out)


def num_words(n, fem=False):
    """1234 -> «одна тысяча двести тридцать четыре»."""
    n = int(n)
    if n < 0:
        return "минус " + num_words(-n, fem)
    if n == 0:
        return "ноль"
    if n >= 10 ** 12:
        return " ".join(_ONES_M[int(d)] for d in str(n))
    parts = []
    for base, forms, f in ((10 ** 9, ("миллиард", "миллиарда", "миллиардов"), False),
                           (10 ** 6, ("миллион", "миллиона", "миллионов"), False),
                           (1000, ("тысяча", "тысячи", "тысяч"), True)):
        g, n = divmod(n, base)
        if g:
            parts.append(_triple(g, f) + " " + plural(g, forms))
    if n:
        parts.append(_triple(n, fem))
    return " ".join(parts)


_ORD_STEM = {1: "перв", 2: "втор", 4: "четвёрт", 5: "пят", 6: "шест", 7: "седьм", 8: "восьм", 9: "девят", 10: "десят",
             11: "одиннадцат", 12: "двенадцат", 13: "тринадцат", 14: "четырнадцат", 15: "пятнадцат", 16: "шестнадцат",
             17: "семнадцат", 18: "восемнадцат", 19: "девятнадцат", 20: "двадцат", 30: "тридцат", 40: "сороков",
             50: "пятидесят", 60: "шестидесят", 70: "семидесят", 80: "восьмидесят", 90: "девяност", 100: "сот",
             200: "двухсот", 300: "трёхсот", 400: "четырёхсот", 500: "пятисот", 600: "шестисот", 700: "семисот",
             800: "восьмисот", 900: "девятисот"}
_CASE_IDX = {"nom": 0, "gen": 1, "prep": 2, "neut": 3}


def _ord_word(n, case):
    if n == 3:
        return ("третий", "третьего", "третьем", "третье")[_CASE_IDX[case]]
    ends = ("ой", "ого", "ом", "ое") if n in (2, 6, 7, 8, 40) else ("ый", "ого", "ом", "ое")
    return _ORD_STEM[n] + ends[_CASE_IDX[case]]


def ord_words(n, case="nom"):
    """2026, 'prep' -> «две тысячи двадцать шестом» (годы и даты)."""
    n = int(n)
    if n <= 0 or n >= 10 ** 6:
        return num_words(n)
    if n % 1000 == 0:
        pre = {1: "", 2: "двух", 3: "трёх", 4: "четырёх", 5: "пяти", 6: "шести", 7: "семи", 8: "восьми", 9: "девяти"}.get(n // 1000)
        if pre is None:
            return num_words(n)
        return pre + "тысячн" + ("ый", "ого", "ом", "ое")[_CASE_IDX[case]]
    r = n % 100
    if r == 0:
        last = n % 1000
    elif r < 20 or r % 10 == 0:
        last = r
    else:
        last = r % 10
    head = n - last
    return ((num_words(head) + " ") if head else "") + _ord_word(last, case)


def _decimal_words(s):
    ip, fp = s.replace(",", ".").split(".")
    fp = fp[:2]
    a, f = int(ip), int(fp)
    whole = "целая" if a % 10 == 1 and a % 100 != 11 else "целых"
    one = f % 10 == 1 and f % 100 != 11
    den = ("десятая" if one else "десятых") if len(fp) == 1 else ("сотая" if one else "сотых")
    return "%s %s %s %s" % (num_words(a, True), whole, num_words(f, True), den)


def _num_with(numstr, forms):
    s = numstr.replace(",", ".")
    if "." in s:
        return _decimal_words(s) + " " + forms[1]
    n = int(s)
    return num_words(n) + " " + plural(n, forms)


_UNITS = {"гб": ("гигабайт", "гигабайта", "гигабайт"), "gb": ("гигабайт", "гигабайта", "гигабайт"),
          "мб": ("мегабайт", "мегабайта", "мегабайт"), "mb": ("мегабайт", "мегабайта", "мегабайт"),
          "кб": ("килобайт", "килобайта", "килобайт"), "kb": ("килобайт", "килобайта", "килобайт"),
          "тб": ("терабайт", "терабайта", "терабайт"), "tb": ("терабайт", "терабайта", "терабайт"),
          "кг": ("килограмм", "килограмма", "килограммов"), "км/ч": ("километр в час", "километра в час", "километров в час"),
          "км": ("километр", "километра", "километров"), "мм": ("миллиметр", "миллиметра", "миллиметров"),
          "см": ("сантиметр", "сантиметра", "сантиметров"), "°": ("градус", "градуса", "градусов")}
_UNIT_RX = re.compile(r"(\d+(?:[.,]\d+)?)\s*(км/ч|гб|мб|кб|тб|gb|mb|kb|tb|кг|км|мм|см|°\s*[cCсС]?)(?![\wа-яёА-ЯЁ])", re.I)

_BRANDS = {"youtube": "ютуб", "google": "гугл", "chrome": "хром", "steam": "стим", "windows": "виндовс", "wifi": "вайфай",
           "wi-fi": "вайфай", "bluetooth": "блютус", "spotify": "спотифай", "telegram": "телеграм", "discord": "дискорд",
           "twitch": "твич", "mimic": "мимик", "edge": "эдж", "firefox": "фаерфокс", "whatsapp": "вотсап", "vk": "вэка",
           "usb": "юэсби", "cpu": "процессор", "gpu": "видеокарта", "ram": "рам", "ssd": "эсэсди", "hdd": "эйчдиди",
           "html": "эйчтиэмэль", "css": "си эс эс", "python": "пайтон", "github": "гитхаб", "ok": "окей", "pc": "пэка",
           "tiktok": "тикток", "instagram": "инстаграм", "roblox": "роблокс", "minecraft": "майнкрафт", "obs": "обээс",
           "zip": "зип", "mp3": "эм пи три", "pdf": "пэдээф", "wav": "вав", "ai": "эй ай", "gta": "джиэтиэй", "cs": "си эс",
           "dota": "дота", "music": "мьюзик", "studio": "студио", "shorts": "шортс", "steamdeck": "стим дэк"}
_EN_DI = [("sch", "ск"), ("tch", "ч"), ("igh", "ай"), ("sh", "ш"), ("ch", "ч"), ("th", "т"), ("ph", "ф"), ("ck", "к"),
          ("kh", "х"), ("zh", "ж"), ("ee", "и"), ("oo", "у"), ("ou", "ау"), ("ow", "оу"), ("ea", "и"), ("qu", "кв"),
          ("wh", "в"), ("ay", "эй"), ("ai", "эй"), ("oa", "оу")]
_EN_CH = {"a": "а", "b": "б", "c": "к", "d": "д", "e": "е", "f": "ф", "g": "г", "h": "х", "i": "и", "j": "дж", "k": "к",
          "l": "л", "m": "м", "n": "н", "o": "о", "p": "п", "q": "к", "r": "р", "s": "с", "t": "т", "u": "у", "v": "в",
          "w": "в", "x": "кс", "y": "й", "z": "з"}


def en2ru(word):
    """Грубая транслитерация латиницы русскими буквами (чтобы голос не читал английские слова по буквам)."""
    w = word.lower()
    if w in _BRANDS:
        return _BRANDS[w]
    out, i = [], 0
    while i < len(w):
        for di, ru in _EN_DI:
            if w.startswith(di, i):
                out.append(ru)
                i += len(di)
                break
        else:
            ch = w[i]
            out.append(_EN_CH.get(ch, ch))
            i += 1
    res = "".join(out)
    if res.endswith("е") and len(w) > 3 and w.endswith("e") and w[-2] not in "aeiouy":
        res = res[:-1]                                    # «game» -> «гам», а не «гаме»
    return res


_CASE_BY_YEAR = {"год": "nom", "года": "gen", "году": "prep", "г": "gen"}
_MONTH_RX = "|".join(MONTHS_GEN)


def prepare_speech(text):
    """Делает текст удобным для голоса: убирает значки и ссылки, читает числа, даты, время и проценты словами,
    латинские слова пишет по-русски. На экране остаётся исходный текст."""
    t = str(text)
    t = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", t)
    t = re.sub(r"https?://\S+|www\.\S+", " ссылка ", t)
    t = re.sub(r"[`*_#~|<>]", " ", t)
    t = re.sub("[\u2190-\u21ff\u2300-\u23ff\u2460-\u27bf\u2900-\u2bff\ufe0f\u200d\U0001F000-\U0001FFFF]", " ", t)
    t = t.replace("…", "...").replace("&", " и ").replace("№", " номер ").replace("\u00a0", " ")
    # время 12:05
    t = re.sub(r"\b(\d{1,2}):(\d{2})\b(?!:)", lambda m: "%s %s" % (
        num_words(int(m.group(1))),
        "ноль ноль" if m.group(2) == "00" else ("ноль " + num_words(int(m.group(2)))) if m.group(2)[0] == "0"
        else num_words(int(m.group(2)))), t)
    # дата «30 октября»
    t = re.sub(r"\b(?:(до|с|от|после|около)\s+)?(\d{1,2})\s+(%s)\b" % _MONTH_RX,
               lambda m: "%s%s %s" % ((m.group(1) + " ") if m.group(1) else "",
                                      ord_words(int(m.group(2)), "gen" if m.group(1) else "neut"), m.group(3)), t, flags=re.I)
    # год «в 2026 году»
    t = re.sub(r"\b(\d{4})\s+(год[а-я]*|г)\b\.?",
               lambda m: "%s %s" % (ord_words(int(m.group(1)), _CASE_BY_YEAR.get(m.group(2).lower(), "gen")),
                                    {"г": "года"}.get(m.group(2).lower(), m.group(2))), t, flags=re.I)
    # проценты и единицы
    t = re.sub(r"(\d+(?:[.,]\d+)?)\s*%", lambda m: _num_with(m.group(1), ("процент", "процента", "процентов")), t)

    def unit(m):
        key = re.sub(r"\s+", "", m.group(2).lower())
        key = "°" if key.startswith("°") else key
        forms = _UNITS.get(key)
        return _num_with(m.group(1), forms) if forms else m.group(0)
    t = _UNIT_RX.sub(unit, t)
    t = re.sub(r"\b(\d+)[.,](\d{1,2})\b", lambda m: _decimal_words(m.group(0)), t)
    def plain(m):
        nxt = m.group(2) or ""
        if re.match(r"\s+(?:секунд|минут|недел)", nxt):          # «одну секунду», «две минуты»
            w = num_words(int(m.group(1)), True)
            if nxt.rstrip()[-1:] in ("у", "ю") and w.endswith("одна"):
                w = w[:-4] + "одну"
            return w + nxt
        return num_words(int(m.group(1))) + nxt
    t = re.sub(r"\b(\d+)\b(\s+[а-яё]+)?", plain, t, flags=re.I)
    # латиница
    t = re.sub(r"[A-Za-z][A-Za-z0-9'\-]*", lambda m: en2ru(m.group(0).replace("'", "")), t)
    t = re.sub(r"\d+", lambda m: num_words(int(m.group(0))), t)
    t = re.sub(r"\s+([,.!?;:])", r"\1", t)
    return re.sub(r"\s+", " ", t).strip()


def split_speech(text, first=150, rest=230):
    """Режет текст на куски по предложениям: первый короткий (голос начинает быстрее), остальные синтезируются, пока играет предыдущий."""
    sents = [s for s in re.split(r"(?<=[.!?…])\s+", text.strip()) if s]
    parts = []
    for s in sents:
        while len(s) > rest + 60:
            cut = max(s.rfind(", ", 0, rest), s.rfind("; ", 0, rest), s.rfind(" — ", 0, rest), s.rfind(" - ", 0, rest))
            if cut < 60:
                cut = s.rfind(" ", 0, rest)
            if cut < 40:
                cut = rest
            parts.append(s[:cut + 1].strip())
            s = s[cut + 1:].strip()
        if s:
            parts.append(s)
    chunks, cur = [], ""
    for p in parts:
        limit = first if not chunks else rest
        if cur and len(cur) + 1 + len(p) > limit:
            chunks.append(cur)
            cur = p
        else:
            cur = (cur + " " + p).strip()
    if cur:
        chunks.append(cur)
    return chunks


# ======================================================================
#  Голос: Александр (RHVoice, Aleksandr-hq) + запасные голоса
# ======================================================================
VOICE_NAME = "Aleksandr-hq"
EDGE_FALLBACK_VOICE = "ru-RU-DmitryNeural"


def app_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


_SPEECH = {"alias": None, "stop": False, "proc": None}


def stop_speech():
    """Обрывает текущую речь Мимика (любым голосом)."""
    _SPEECH["stop"] = True
    try:
        import winsound
        winsound.PlaySound(None, winsound.SND_PURGE)
    except Exception:
        pass
    alias = _SPEECH["alias"]
    if alias:
        try:
            import ctypes
            mci = ctypes.windll.winmm.mciSendStringW
            mci("stop %s" % alias, None, 0, 0)
            mci("close %s" % alias, None, 0, 0)
        except Exception:
            pass
    proc = _SPEECH["proc"]
    if proc is not None and proc.poll() is None:
        try:
            proc.kill()
        except Exception:
            pass


def play_mp3(path):
    import ctypes
    if _SPEECH["stop"]:
        return True
    mci = ctypes.windll.winmm.mciSendStringW
    alias = "mimic%d" % int(time.time() * 1000)
    if mci('open "%s" type mpegvideo alias %s' % (path, alias), None, 0, 0) != 0:
        return False
    _SPEECH["alias"] = alias
    try:
        mci("play %s wait" % alias, None, 0, 0)
    finally:
        _SPEECH["alias"] = None
        mci("close %s" % alias, None, 0, 0)
    return True


EDGE_RATE = "+6%"


_SSL_PATCH = {"ctx": None, "done": False}


def _apply_ssl_variant(i):
    """Если обычное подключение к серверу голоса падает с SSL-ошибкой (INVALID_SESSION_ID и подобные), пробуем другие настройки TLS."""
    import ssl
    import aiohttp
    try:
        import certifi
    except ImportError:
        certifi = None

    def mk(use_certifi, tweak):
        ctx = ssl.create_default_context(cafile=certifi.where()) if (use_certifi and certifi) else ssl.create_default_context()
        if tweak:
            ctx.options |= getattr(ssl, "OP_NO_TICKET", 0)
            try:
                ctx.maximum_version = ssl.TLSVersion.TLSv1_2
            except Exception:
                pass
        return ctx
    _SSL_PATCH["ctx"] = {1: lambda: mk(True, True), 2: lambda: mk(False, True), 3: lambda: mk(False, False)}.get(i, lambda: None)()
    if not _SSL_PATCH["done"]:
        orig = aiohttp.ClientSession.ws_connect

        def ws_connect(self, *a, **k):
            if _SSL_PATCH["ctx"] is not None:
                k["ssl"] = _SSL_PATCH["ctx"]
            return orig(self, *a, **k)
        aiohttp.ClientSession.ws_connect = ws_connect
        _SSL_PATCH["done"] = True


def _is_ssl_error(e):
    text = ("%s %s" % (type(e).__name__, e)).lower()
    return "ssl" in text or "certificate" in text


class EdgeEngine:
    """Нейроголос Microsoft Dmitry (мужской, русский). Один постоянный поток с asyncio-циклом, чтобы не поднимать цикл на каждую
    фразу, и дисковый кеш: повторяющиеся фразы («Слушаю.», «Открываю Хром.») звучат мгновенно, даже без интернета."""

    def __init__(self):
        self.loop, self.lock = None, threading.Lock()
        self.fails, self.down_until, self._n = 0, 0.0, 0
        self.ssl_variant = 0                  # какой способ подключения сработал (0 - обычный)

    def available(self):
        return time.time() >= self.down_until

    @staticmethod
    def cache_dir():
        d = os.path.join(os.path.dirname(settings_file()), "tts_cache")
        os.makedirs(d, exist_ok=True)
        return d

    def _path(self, text, voice):
        h = hashlib.sha1(("%s|%s|%s" % (voice, EDGE_RATE, text)).encode("utf-8")).hexdigest()[:24]
        return os.path.join(self.cache_dir(), h + ".mp3")

    def _loop_ready(self):
        import asyncio
        with self.lock:
            if self.loop is None:
                loop = asyncio.new_event_loop()
                threading.Thread(target=loop.run_forever, daemon=True, name="edge-loop").start()
                self.loop = loop
            return self.loop

    def _trim(self, keep=250):
        try:
            d = self.cache_dir()
            files = [os.path.join(d, f) for f in os.listdir(d) if f.endswith(".mp3")]
            if len(files) > keep:
                files.sort(key=lambda p: os.path.getmtime(p))
                for p in files[:len(files) - keep + 30]:
                    _rm(p)
        except OSError:
            pass

    def get(self, text, voice=EDGE_FALLBACK_VOICE, timeout=7.0):
        """Путь к mp3 с озвучкой куска текста (из кеша или с сервера). Бросает исключение, если не получилось."""
        path = self._path(text, voice)
        if os.path.isfile(path) and os.path.getsize(path) > 200:
            try:
                os.utime(path)
            except OSError:
                pass
            return path
        import asyncio
        import edge_tts
        self._n += 1
        tmp = "%s.part%d" % (path, self._n)
        last, fut, nonssl = None, None, 0
        if self.ssl_variant:
            _apply_ssl_variant(self.ssl_variant)
        for attempt in range(7):
            t0 = time.time()
            try:
                async def go():
                    await edge_tts.Communicate(text, voice, rate=EDGE_RATE).save(tmp)
                fut = asyncio.run_coroutine_threadsafe(asyncio.wait_for(go(), timeout), self._loop_ready())
                fut.result(timeout + 3)
                if os.path.getsize(tmp) < 200:
                    raise ValueError("пустой звук")
                os.replace(tmp, path)
                self.fails = 0
                if self._n % 20 == 0:
                    self._trim()
                return path
            except Exception as e:
                last = e
                _rm(tmp)
                if fut is not None:
                    fut.cancel()
                if _is_ssl_error(e) and self.ssl_variant < 3:
                    self.ssl_variant += 1
                    _apply_ssl_variant(self.ssl_variant)
                    log("нейроголос: ошибка SSL (%s), пробую способ подключения №%d" % (type(e).__name__, self.ssl_variant))
                    continue
                nonssl += 1
                if nonssl >= 2 or time.time() - t0 > timeout * 0.7:
                    break                                    # завис - вторую попытку не ждём
        self.fails += 1
        self.down_until = time.time() + (20 if self.fails == 1 else 90)      # нет сети: не тормозим, сразу запасной голос
        msg = "%s: %s" % (type(last).__name__, last)
        if "403" in msg or "Invalid response" in msg:
            msg += " (обнови движок: pip install -U edge-tts)"
        if _is_ssl_error(last):
            msg += " (проверь: pip install -U aiohttp certifi edge-tts; отключи проверку HTTPS в антивирусе; обнови Python)"
        raise RuntimeError(msg)

    def warm(self, phrases=("Слушаю.", "Да?")):
        """Проверяет связь и заранее кладёт в кеш короткие фразы."""
        try:
            for p in phrases:
                self.get(p)
            return True
        except Exception as e:
            log("нейроголос недоступен: %s" % e)
            return False


EDGE = EdgeEngine()


def speak_pipeline(chunks, synth, play, drop=None):
    """Пока играет один кусок, синтезируется следующий - не нужно ждать озвучку всего текста.
    Возвращает (сколько кусков произнесено, ошибка или None)."""
    q = queue.Queue(maxsize=2)
    cancel = threading.Event()

    def put(item):
        while not cancel.is_set():
            try:
                q.put(item, timeout=0.3)
                return True
            except queue.Full:
                pass
        return False

    def producer():
        try:
            for i, ch in enumerate(chunks):
                if cancel.is_set() or _SPEECH["stop"]:
                    break
                try:
                    payload = synth(ch)
                except Exception as e:
                    put(("err", i, e))
                    return
                if not put(("ok", i, payload)) and drop:
                    drop(payload)
                    return
        finally:
            put(("end", len(chunks), None))

    threading.Thread(target=producer, daemon=True).start()
    done = 0
    try:
        while True:
            try:
                kind, i, payload = q.get(timeout=40)
            except queue.Empty:
                return done, RuntimeError("озвучка не отвечает")
            if kind == "end":
                break
            if kind == "err":
                return i, payload
            if _SPEECH["stop"]:
                if drop:
                    drop(payload)
                return len(chunks), None
            ok = play(payload)
            if drop:
                drop(payload)
            if not ok:
                return i, RuntimeError("не удалось воспроизвести звук")
            done = i + 1
    finally:
        cancel.set()
        while True:
            try:
                item = q.get_nowait()
            except queue.Empty:
                break
            if item[0] == "ok" and drop:
                drop(item[2])
    return (len(chunks) if _SPEECH["stop"] else done), None


def speak_neural(text):
    """Говорит нейроголосом. Возвращает (всё сказано, остаток текста для запасного голоса)."""
    chunks = split_speech(text)
    if not chunks:
        return True, ""
    t0, first = time.time(), [True]

    def play(path):
        if first[0]:
            first[0] = False
            log("голос: первый звук через %.1f с" % (time.time() - t0))
        return play_mp3(path)
    n, err = speak_pipeline(chunks, EDGE.get, play)
    if err is not None:
        log("нейроголос: %s" % err)
        return False, " ".join(chunks[n:])
    return True, ""


PS_SPEAK = (
    "Add-Type -AssemblyName System.Speech\n"
    "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer\n"
    "$all = $s.GetInstalledVoices()\n"
    "$ru = $all | Where-Object { $_.VoiceInfo.Culture.Name -like 'ru*' }\n"
    "$v = $all | Where-Object { $_.VoiceInfo.Name -match 'Aleksandr|Александр|Pavel|Павел|Dmitry|Дмитрий' } | Select-Object -First 1\n"
    "if (-not $v) { $v = $ru | Where-Object { $_.VoiceInfo.Gender -eq 'Male' } | Select-Object -First 1 }\n"
    "if (-not $v) { $v = $ru | Select-Object -First 1 }\n"
    "if ($v) { $s.SelectVoice($v.VoiceInfo.Name); $s.Rate = 1; $s.Speak($env:MIMIC_TEXT); 'ok' }\n")


def speak_sapi(text):
    env = os.environ.copy()
    env["MIMIC_TEXT"] = text
    try:
        proc = subprocess.Popen(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy",
                                 "Bypass", "-Command", PS_SPEAK], env=env, creationflags=NO_WINDOW,
                                stdout=subprocess.PIPE, text=True)
        _SPEECH["proc"] = proc
        try:
            out = proc.communicate(timeout=40)[0]
        finally:
            _SPEECH["proc"] = None
        return "ok" in (out or "")                 # false: в Windows нет русского голоса
    except Exception:
        return False


class Speaker:
    """Голос Александра через движок RHVoice (офлайн). Если не вышло - запасные голоса."""

    def __init__(self):
        self.tts = None
        self.voice_id = None
        self.error = None
        self.loaded = False
        self.inproc = False          # True: движок без отдельного процесса (запасной режим)
        self.rh_down_until = 0.0     # после сбоя RHVoice пять минут не ждём его, сразу голос Windows
        self.lock = threading.Lock()

    @staticmethod
    def data_dir():
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
        return os.path.join(base, "Mimic", "rhvoice")

    @staticmethod
    def _find_voice_src():
        bases = [app_dir(), os.path.dirname(os.path.abspath(__file__)),
                 getattr(sys, "_MEIPASS", app_dir())]
        for base in bases:
            p = os.path.join(base, "voices", VOICE_NAME)
            if os.path.isfile(os.path.join(p, "voice.info")):
                return p
        return None

    @staticmethod
    def _find_languages():
        import importlib
        for modname in ("rhvoice_wrapper_data", "rhvoice_wrapper_bin", "rhvoice_wrapper"):
            try:
                mod = importlib.import_module(modname)
            except Exception:
                continue
            root = os.path.dirname(getattr(mod, "__file__", "") or "")
            for cur, dirs, _ in os.walk(root):
                if os.path.basename(cur).lower() == "languages" and any(d.lower() == "russian" for d in dirs):
                    return cur
        return None

    def _prepare(self):
        data = self.data_dir()
        voice_dst = os.path.join(data, "voices", VOICE_NAME)
        if not os.path.isfile(os.path.join(voice_dst, "voice.info")):
            src = self._find_voice_src()
            if not src:
                raise RuntimeError("не найдена папка voices\\%s рядом с Mimic.exe" % VOICE_NAME)
            shutil.copytree(src, voice_dst, dirs_exist_ok=True)
        lang_dst = os.path.join(data, "languages")
        if not os.path.isdir(os.path.join(lang_dst, "Russian")):
            lang_src = self._find_languages()
            if not lang_src:
                raise RuntimeError("нет языковых данных RHVoice (pip install rhvoice-wrapper-data)")
            os.makedirs(lang_dst, exist_ok=True)
            for name in os.listdir(lang_src):
                if name.lower() in ("russian", "english"):
                    shutil.copytree(os.path.join(lang_src, name), os.path.join(lang_dst, name),
                                    dirs_exist_ok=True)
        return data

    def load(self):
        with self.lock:
            if self.loaded:
                return self.tts is not None
            self.loaded = True
            if load_settings().get("no_rhvoice"):
                self.error = "отключён: прошлый запуск упал во время речи (см. mimic.log; --test-voice включит снова)"
                return False
            try:
                import inspect
                data = self._prepare()
                from rhvoice_wrapper import TTS
                params = inspect.signature(TTS.__init__).parameters
                attempts = [
                    {"threads": 1, "data_path": data, "resources": [data], "quiet": True},
                    {"threads": 1, "data_path": data, "quiet": True},
                    {"threads": 1, "resources": [data], "quiet": True},
                ]
                if self.inproc:
                    attempts = [dict(a, force_process=False) for a in attempts]
                last = "не удалось запустить движок"
                for kw in attempts:
                    kw = {k: v for k, v in kw.items() if k in params}
                    try:
                        tts = TTS(**kw)
                        names = [str(v) for v in getattr(tts, "voices", [])]
                        pick = next((n for n in names if "aleksandr" in n.lower()), None)
                        if pick:
                            self.tts, self.voice_id = tts, pick
                            return True
                        last = "голос Aleksandr не найден среди: %s" % names
                    except Exception as e:
                        last = "%s: %s" % (type(e).__name__, e)
                raise RuntimeError(last)
            except Exception as e:
                self.error = str(e)
                log("RHVoice не загрузился: %s" % e)
                return False

    def _reset(self):
        """Перезапуск движка в режиме «без отдельного процесса»."""
        with self.lock:
            self.tts, self.voice_id, self.loaded, self.inproc = None, None, False, True

    def _synth_timeout(self, text, timeout=25):
        """Синтез с таймаутом: раньше зависший движок молча вешал весь Mimic."""
        box = {}

        def run():
            try:
                box["data"] = self.synth(text)
            except Exception as e:
                box["err"] = e
        th = threading.Thread(target=run, daemon=True)
        th.start()
        th.join(timeout)
        if th.is_alive():
            raise RuntimeError("синтез завис (больше %d с)" % timeout)
        if "err" in box:
            raise box["err"]
        return box["data"]

    def synth(self, text):
        t = self.tts
        if hasattr(t, "get"):
            try:
                res = t.get(text, voice=self.voice_id, format_="wav")
            except TypeError:
                res = t.get(text, self.voice_id, "wav")
            if not isinstance(res, (bytes, bytearray)):
                res = b"".join(res)
            data = bytes(res)
        else:
            fd, path = tempfile.mkstemp(suffix=".wav", prefix="mimic_")
            os.close(fd)
            try:
                t.to_file(filename=path, text=text, voice=self.voice_id, format_="wav")
                with open(path, "rb") as f:
                    data = f.read()
            finally:
                os.remove(path)
        if data[:4] != b"RIFF":
            raise RuntimeError("движок вернул не WAV")
        return data

    def _speak_rh(self, text):
        """Александр (RHVoice) по кускам. Возвращает (всё сказано, остаток текста)."""
        if not self.load():
            return False, text
        import winsound
        flag = voice_flag()
        rest = text
        for attempt in (1, 2):
            chunks = split_speech(rest, first=110, rest=160)

            def play(data):
                try:
                    open(flag, "w").close()                  # если процесс упадёт тут - при старте узнаем
                except OSError:
                    pass
                try:
                    winsound.PlaySound(data, winsound.SND_MEMORY)
                    return True
                finally:
                    _rm(flag)
            n, err = speak_pipeline(chunks, lambda ch: self._synth_timeout(ch, 12), play)
            if err is None:
                return True, ""
            rest = " ".join(chunks[n:])
            self.error = "синтез: %s" % err
            log("синтез Александра не удался (попытка %d): %s" % (attempt, err))
            if attempt == 1 and not self.inproc and "завис" not in str(err):
                self._reset()                            # пробуем ещё раз без отдельного процесса
                if self.load():
                    continue
            break
        self.rh_down_until = time.time() + 300
        return False, rest

    def prewarm(self):
        """При запуске: проверяем нейроголос и кладём в кеш частые фразы; если не вышло - готовим запасной голос заранее."""
        try:
            if load_settings().get("voice", "edge") != "aleksandr" and EDGE.warm():
                return
            self.load()
        except Exception as e:
            log("прогрев голоса: %s" % e)

    def _speak_mixed(self, text):
        """Русский текст говорит Дмитрий, а вставки ⟦язык|текст⟧ - голос того языка (немецкий, английский и т. д.)."""
        pos, which = 0, "none"
        for m in FOREIGN_RX.finditer(text):
            before = text[pos:m.start()]
            if re.search(r"\w", before):
                which = self.speak(before, _inner=True) or which
            if _SPEECH["stop"]:
                return which
            voice = EDGE_VOICES.get(m.group(1))
            if voice and EDGE.available():
                chunks = split_speech(m.group(2).strip(), 200, 260)
                n, err = speak_pipeline(chunks, lambda ch: EDGE.get(ch, voice), play_mp3)
                if err is not None:
                    log("иностранный голос: %s" % err)
            pos = m.end()
        if re.search(r"\w", text[pos:]) and not _SPEECH["stop"]:
            which = self.speak(text[pos:], _inner=True) or which
        return which

    def speak(self, text, _inner=False):
        """Говорит и возвращает, чем: 'edge', 'aleksandr', 'sapi' или 'none'. Текст режется на куски: первый звук - через
        секунду, пока играет один кусок, готовится следующий. Нейроголос Dmitry; нет интернета - Александр (RHVoice), затем голос Windows."""
        if not _inner:
            _SPEECH["stop"] = False
        if FOREIGN_RX.search(text):
            return self._speak_mixed(text)
        text = prepare_speech(text)
        if not text:
            return "none"
        prefer_edge = load_settings().get("voice", "edge") != "aleksandr"
        rest, used = text, None
        if prefer_edge and EDGE.available():
            ok, rest = speak_neural(rest)
            if ok:
                return "edge"
            used = "edge"
        if rest and not _SPEECH["stop"] and time.time() >= self.rh_down_until:
            ok, rest = self._speak_rh(rest)
            if ok:
                return "aleksandr"
        if rest and not prefer_edge and not _SPEECH["stop"] and EDGE.available():
            ok, rest = speak_neural(rest)
            if ok:
                return "edge"
        if rest and not _SPEECH["stop"]:
            return "sapi" if speak_sapi(rest) else (used or "none")
        return used or "none"


SPEAKER = Speaker()


# ======================================================================
#  Анимированный шар
# ======================================================================
class Orb:
    """Шар как в интро: чёрное ядро, тёмно-алый ободок, чёрное «пламя» и дым над тлеющим свечением.
    Все элементы создаются один раз и только двигаются (так работает на 60 кадров/с); цвет и «активность» меняются плавно."""
    COLORS = {"idle": "#5a0010", "listening": "#c4162e", "thinking": "#ff5a1f",
              "speaking": "#ff2040", "error": "#ff8a00"}
    ACT = {"idle": 0.25, "listening": 0.70, "thinking": 0.80, "speaking": 1.0, "error": 0.60}
    EMBER = "#3a050c"
    _n = 0

    def __init__(self, canvas, size, radius, bg):
        self.c, self.cx, self.cy, self.r, self.bg = canvas, size / 2, size / 2, radius, bg
        self.act, self.lvl, self.col = 0.25, 0.0, self.COLORS["idle"]
        self.last_t, self.frame = None, 0
        self.thk, self.spin, self.spin_o, self.sp_in = 0.0, 0.0, 0.0, 0.0     # «размышляю»: плавность и накопленные углы
        Orb._n += 1
        self.tag = "orb%d" % Orb._n
        self.ids, self.cache = None, {}

    # ---- построение ----
    def _build(self):
        c, tag = self.c, self.tag
        c.delete(tag)
        self.cache = {}
        new = lambda f, *a, **k: f(*a, tags=tag, **k)
        ids = {}
        ids["glow"] = [new(c.create_oval, 0, 0, 1, 1, fill=self.EMBER, outline="", stipple=st)
                       for st in ("gray12", "gray12", "gray25", "gray25")]
        ids["smoke"] = [new(c.create_oval, 0, 0, 1, 1, fill="#000000", outline="", stipple="gray50") for _ in range(14)]
        ids["flames"] = [[new(c.create_polygon, 0, 0, 1, 0, 1, 1, 0, 1, 0, 0, fill="#000000", outline="", smooth=True, stipple=st)
                          for _ in range(18)] for st in ("gray25", "gray50", "gray75")]
        ids["rings"] = [new(c.create_oval, 0, 0, 1, 1, outline=self.bg, width=2, state="hidden") for _ in range(3)]
        ids["think"] = [new(c.create_arc, 0, 0, 1, 1, start=0, extent=100, style="arc", outline=self.bg, width=w, state="hidden")
                        for w in (5, 3, 4, 2)]
        ids["body"] = new(c.create_polygon, *([0, 0] * 44), fill="#000000", outline="#000000", width=1, smooth=True)
        ids["rim"] = [new(c.create_oval, 0, 0, 1, 1, outline="#000000", width=w) for w in (3, 2, 2, 1)]
        ids["inner"] = [new(c.create_arc, 0, 0, 1, 1, start=0, extent=60, style="arc", outline="#000000", width=2) for _ in range(2)]
        ids["spark"] = [new(c.create_oval, 0, 0, 1, 1, fill=self.bg, outline="") for _ in range(9)]
        ids["eye"] = new(c.create_oval, 0, 0, 1, 1, fill="#000000", outline="")
        self.ids = ids
        self._count = len(c.find_withtag(tag))

    def _cfg(self, item, **opts):
        changed = {k: v for k, v in opts.items() if self.cache.get((item, k)) != v}
        if changed:
            for k, v in changed.items():
                self.cache[(item, k)] = v
            self.c.itemconfigure(item, **changed)

    def _flame(self, item, ang, rr, length, width, sway, up):
        cx, cy = self.cx, self.cy
        bx, by = cx + math.cos(ang) * rr * 0.90, cy + math.sin(ang) * rr * 0.90
        tx = cx + math.cos(ang) * (rr * 0.90 + length) + sway * rr * 0.14
        ty = cy + math.sin(ang) * (rr * 0.90 + length) - up * rr * 0.30
        nx, ny = -math.sin(ang), math.cos(ang)
        mx, my = (bx + tx) / 2 + sway * rr * 0.06, (by + ty) / 2
        self.c.coords(item, bx + nx * width, by + ny * width, mx + nx * width * 0.75, my + ny * width * 0.75, tx, ty,
                      mx - nx * width * 0.75, my - ny * width * 0.75, bx - nx * width, by - ny * width)

    # ---- кадр ----
    def draw(self, state, t, level, armed=False):
        c = self.c
        self.frame += 1
        if self.ids is None or (self.frame % 30 == 0 and len(c.find_withtag(self.tag)) != self._count):
            self._build()                                       # холст очистили снаружи - строим заново
        ids, cx, cy, r = self.ids, self.cx, self.cy, self.r
        dt = 0.016 if self.last_t is None else min(max(t - self.last_t, 0.001), 0.1)
        self.last_t = t
        ease = lambda speed: 1.0 - math.exp(-dt * speed)

        # плавные значения: цвет, активность, уровень голоса
        target_col = self.COLORS.get(state, self.COLORS["idle"])
        self.col = mix(self.col, target_col, ease(7))
        col = self.col
        target = self.ACT.get(state, 0.25)
        if state == "listening":
            target = min(1.0, 0.6 + level / 2500.0)
        self.act += (target - self.act) * ease(5)
        self.lvl += (level - self.lvl) * ease(16)
        act = self.act
        self.thk += ((1.0 if state == "thinking" else 0.0) - self.thk) * ease(6)
        thk = self.thk                                          # 0..1: шар «размышляет» - не дышит и не мерцает, а крутит дуги
        calm = 1.0 - thk
        self.spin = (self.spin + dt * 260.0) % 360.0
        self.spin_o = (self.spin_o + dt * 170.0) % 360.0
        self.sp_in += dt * (1.0 + act) * (1.0 + 2.2 * thk)
        pulse = 0.0
        if state == "speaking":
            pulse = 0.07 * (0.5 + 0.5 * math.sin(t * 11))
        elif state == "listening":
            pulse = min(self.lvl / 3000.0, 1.0) * 0.16
        rr = r * (1 + 0.03 * math.sin(t * 1.7) * calm + pulse)

        # свечение
        for k, (item, scale) in enumerate(zip(ids["glow"], (2.7, 2.2, 1.75, 1.4))):
            g = rr * scale * (0.80 + 0.20 * act) * (1 + 0.04 * math.sin(t * 1.1 + k) * calm)
            c.coords(item, cx - g, cy - g, cx + g, cy + g)
            self._cfg(item, fill=mix(self.EMBER, col, 0.18 * act))

        # дым
        n = 14
        for i, item in enumerate(ids["smoke"]):
            speed = 0.07 + 0.06 * (((i * 7) % 5) / 4.0) + 0.06 * act
            p = (t * speed + i / n) % 1.0
            ang = i * 2.39996 + 0.7 * math.sin(t * 0.6 + i) + p * 1.2
            dist = rr * (1.0 + p * (0.8 + 0.5 * act))
            px, py = cx + math.cos(ang) * dist, cy + math.sin(ang) * dist * 0.9 - p * rr * 0.5
            sz = rr * (0.55 * (1 - p) + 0.12) * (0.8 + 0.4 * act)
            c.coords(item, px - sz, py - sz, px + sz, py + sz)
            self._cfg(item, stipple="gray50" if p < 0.4 else "gray25" if p < 0.75 else "gray12")

        # чёрное пламя, три слоя
        nf = 18
        for layer, (items, kscale) in enumerate(zip(ids["flames"], (1.0, 0.72, 0.45))):
            for k, item in enumerate(items):
                ang = 2 * math.pi * k / nf + 0.30 * math.sin(t * 0.45 + k * 1.7 + layer)
                up = max(0.0, -math.sin(ang))
                sway = math.sin(t * (1.0 + 0.07 * k) + k * 2.3)
                base = 0.50 + 0.38 * (((k * 37 + layer * 11) % 7) / 6.0) + 0.60 * up + 0.35 * act
                length = rr * base * kscale * (0.86 + 0.14 * sway)
                width = rr * (0.20 + 0.11 * (((k * 13) % 5) / 4.0)) * (1.0 - 0.18 * layer)
                self._flame(item, ang, rr, length, width, sway, up)

        # кольца (слушаю / говорю)
        ring_on = state in ("listening", "speaking")
        for i, item in enumerate(ids["rings"]):
            if ring_on:
                ph = (t * 0.8 + i / 3.0) % 1.0
                w = rr + 6 + ph * r * 0.8
                c.coords(item, cx - w, cy - w, cx + w, cy + w)
                self._cfg(item, state="normal", outline=mix(col, self.bg, 0.25 + 0.75 * ph))
            else:
                self._cfg(item, state="hidden")
        # размышляю: две пары дуг крутятся в разные стороны (размер шара при этом постоянный)
        g1, g2 = rr + 9, rr + 18
        specs = ((g1, self.spin, 110), (g1, self.spin + 180, 60), (g2, -self.spin_o, 80), (g2, -self.spin_o + 180, 40))
        for item, (gg, st, ext) in zip(ids["think"], specs):
            if thk > 0.03:
                c.coords(item, cx - gg, cy - gg, cx + gg, cy + gg)
                self._cfg(item, state="normal", outline=mix(self.bg, col, thk), start=st % 360, extent=ext)
            else:
                self._cfg(item, state="hidden")

        # тело
        m = 44
        pts = []
        for j in range(m):
            th = 2 * math.pi * j / m
            wob = (1 + (0.014 + 0.026 * act) * calm * math.sin(3 * th + t * 2.2) + (0.010 + 0.016 * act) * calm * math.sin(5 * th - t * 3.1))
            pts += [cx + math.cos(th) * rr * wob, cy + math.sin(th) * rr * wob]
        c.coords(ids["body"], *pts)
        # ободок
        flick = (0.72 + 0.28 * math.sin(t * 8.0)) * calm + 0.9 * thk
        for i, (item, inset) in enumerate(zip(ids["rim"], (0.5, 3.5, 7.0, 11.0))):
            g = rr - inset
            c.coords(item, cx - g, cy - g, cx + g, cy + g)
            self._cfg(item, outline=mix(col, "#000000", 1.0 - (0.95 - 0.22 * i) * (0.55 + 0.45 * act) * flick))
        for j, item in enumerate(ids["inner"]):
            ir = rr * (0.74 - 0.18 * j)
            c.coords(item, cx - ir, cy - ir, cx + ir, cy + ir)
            self._cfg(item, start=(self.sp_in * (40 + 25 * j)) % 360 + j * 160, extent=50 + 20 * j,
                      outline=mix(col, "#000000", 0.62 + 0.1 * j))
        # искры
        for j, item in enumerate(ids["spark"]):
            p = (t * (0.16 + 0.03 * (j % 4)) + j / 9.0) % 1.0
            a = j * 2.7 + math.sin(t * 0.8 + j)
            d = rr * (1.0 + 0.9 * p) + 4
            sx = cx + math.cos(a) * d * 0.9
            sy = cy + math.sin(a) * d * 0.7 - p * rr * 1.1
            size = 2.4 * (1 - p) + 0.6
            scol = mix("#ff3040" if act > 0.5 else "#a01428", self.bg, p)
            if thk > 0.01:
                oa = math.radians(self.spin) * 0.9 + j * 2 * math.pi / 9
                od = rr + 13
                osz = 2.0 + 2.2 * ((j % 3) / 2.0)
                sx, sy = sx * calm + (cx + math.cos(oa) * od) * thk, sy * calm + (cy + math.sin(oa) * od) * thk
                size = size * calm + osz * thk
                scol = mix(scol, mix("#ff8a3c", self.bg, 0.12 * (j % 3)), thk)
            c.coords(item, sx - size, sy - size, sx + size, sy + size)
            self._cfg(item, fill=scol)
        # «глаз»
        eye = self.COLORS["listening"] if (armed and state == "idle") else col
        k = rr * (0.07 + 0.03 * math.sin(t * 3) * calm + 0.04 * act)
        c.coords(ids["eye"], cx - k, cy - k, cx + k, cy + k)
        self._cfg(ids["eye"], fill=mix(eye, "#000000", 0.35))


# ======================================================================
#  Приложение
# ======================================================================
# ======================================================================
#  Любая установленная программа по названию + ещё разговорных связок
# ======================================================================
for _k, _v in {"загрузи": "запусти", "стартуй": "запусти", "запускай": "запусти", "подними": "запусти", "высвети": "покажи",
               "вытащи": "покажи", "достань": "покажи", "дай-ка": "покажи", "включай": "включи", "врубай": "включи", "включить-ка": "включи",
               "откройка": "открой", "открой-ка": "открой", "запусти-ка": "запусти", "найди-ка": "найди", "поставь-ка": "поставь",
               "сгоняй": "открой", "метнись": "открой", "организуй": "открой", "организовать": "открой"}.items():
    INFINITIVES.setdefault(_k, _v)

APP_SKIP_WORDS = re.compile(r"музык|песн|трек|видео|фильм|сериал|ролик|канал|страниц|сайт|вкладк|окно|окна|папк|файл|картинк|фото|заметк|таймер|будильник|"
                            r"секундомер|громкост|яркост|звук|экран|скриншот|запис|чат|список|архив|зип|проект|игр[уы]?\b")


def _anyapp_handler(self, t, raw):
    m = re.match(r"^(?:ты\s+)?(?:открой|запусти|включи|вруби|стартани|загрузи|вызови)\w*\s+(?:мне\s+)?"
                 r"(?:(?:это\s+|эту\s+|мою\s+|нашу\s+)?(?:приложение|программу|прогу|утилиту|софт|клиент|лаунчер)\s+)?(.+?)(?:\s+(?:пожалуйста|на\s+компьютере|на\s+пк))*$", t)
    if not m:
        return None
    explicit = re.search(r"\b(?:приложени\w*|программ\w*|прог[ауе]|утилит\w*|софт|клиент|лаунчер)\b", t) is not None
    name = m.group(1).strip()
    if not name or len(name) < 3 or len(name.split()) > 4 or (APP_SKIP_WORDS.search(name) and not explicit):
        return None
    apps = start_apps()
    if not apps:
        return None
    got = steam_match(name, {i + 1: n for i, (n, _) in enumerate(apps)})          # номера с единицы: ноль для поиска значит «не нашли»
    if got and got[2] >= (0.62 if explicit else 0.74):
        title = apps[got[0] - 1][0]
        launch_start_appid(apps[got[0] - 1][1])
        self.last_app = (title, time.time())
        if got[2] < 0.9:                                                         # не уверен - спрашиваем и держим запасные варианты
            others = []
            for k in range(1, len(apps) + 1):
                if k != got[0]:
                    r = steam_match(name, {k: apps[k - 1][0]})
                    if r and r[2] >= 0.5:
                        others.append((r[2], apps[k - 1]))
            others.sort(key=lambda x: -x[0])
            cands = [apps[got[0] - 1]] + [a for _, a in others[:3]]
            self.confirm = {"kind": "app", "cands": cands, "i": 0, "until": time.time() + 45}
            return "Открываю %s. Это то, что нужно?" % title
        return "Открываю %s." % title
    if explicit:
        return "Не нашёл программу «%s» среди установленных." % name
    return None


Assistant.h_anyapp = _anyapp_handler

CHAT_EXTRA4 = [
    (r"смысл\s+жизни|в\s+чём\s+смысл|в\s+чем\s+смысл",
     ["Хороший вопрос. Мне кажется, смысл в том, чтобы делать что-то нужное и быть рядом с теми, кто дорог. Но у каждого он свой.", "Единого ответа нет. Для меня это помогать тебе, а для тебя решать тебе."]),
    (r"бог\s+(?:есть|существует)|ты\s+веришь\s+в\s+бога",
     ["Это личный вопрос, и ответы у людей разные. Я программа и ничего не утверждаю, но уважаю любой выбор."]),
    (r"что\s+такое\s+любовь|ты\s+умеешь\s+любить|что\s+такое\s+счастье|что\s+такое\s+дружба",
     ["Об этом написаны тысячи книг, и ответ у каждого свой. Скорее всего, это тепло, которое мы чувствуем рядом с близкими."]),
    (r"как\s+(?:мне\s+)?стать\s+(?:богатым|успешным|счастливым|умным|популярным)",
     ["Быстрых рецептов нет. Помогают три вещи: учиться каждый день, не бросать начатое и делать то, что полезно людям."]),
    (r"(?:посоветуй|подскажи|порекомендуй)\s+(?:мне\s+)?(?:книг\w*|что\s+почитать)",
     ["Попробуй «Мастер и Маргарита», «Маленький принц» или «Преступление и наказание». Если нужна фантастика, «Гиперион» Симмонса."]),
    (r"(?:посоветуй|подскажи|порекомендуй)\s+(?:мне\s+)?(?:игр\w*|во\s+что\s+поиграть)",
     ["Если нужна стратегия, попробуй Rimworld или Civilization. Для приключений Red Dead Redemption 2 или Hollow Knight. Скажи название, и я запущу из стима."]),
    (r"(?:посоветуй|подскажи|порекомендуй)\s+(?:мне\s+)?(?:сериал\w*|аниме|мультик\w*)",
     ["Из сериалов хороши «Шерлок», «Во все тяжкие», «Игра престолов», из аниме «Тетрадь смерти» и «Ван-Пис». Могу открыть Кинопоиск."]),
    (r"какая\s+сегодня\s+погода\s+на\s+улице|нужен\s+ли\s+зонт|брать\s+ли\s+зонт|надо\s+ли\s+зонт",
     ["Скажи «какая погода», и я посмотрю прогноз и подскажу про зонт."]),
    (r"что\s+(?:мне\s+)?(?:приготовить|поесть|съесть|заказать)\s*(?:на\s+(?:обед|ужин|завтрак))?|что\s+на\s+(?:обед|ужин|завтрак)",
     ["Быстрый вариант: паста с овощами, омлет или рис с курицей. Если хочешь, найду рецепт: скажи «найди рецепт» и блюдо."]),
    (r"(?:мне\s+)?(?:нужно|надо|хочу)\s+(?:выучить|учить|изучать|изучить)\s+(?:английск|язык|програм)",
     ["Хорошая цель. Помогает по двадцать минут каждый день. Могу ставить таймер на занятия и переводить слова, скажи «переведи слово на английский»."]),
    (r"я\s+(?:учусь|учу|готовлюсь|занимаюсь|тренируюсь)",
     ["Молодец, {name}. Хочешь, поставлю таймер на сессию и включу спокойную музыку?", "Отличное дело. Для концентрации могу поставить таймер на двадцать пять минут."]),
    (r"я\s+(?:работаю|на\s+работе|в\s+офисе|сижу\s+на\s+паре)",
     ["Понял. Не отвлекаю: зови, если понадоблюсь.", "Хорошо, удачной работы, {name}."]),
    (r"я\s+(?:играю|в\s+игре|стримлю|стрим)",
     ["Отлично! Удачи в игре. Если нужно, поставлю таймер или включу музыку.", "Приятной игры. Победы будут за тобой."]),
    (r"я\s+(?:смотрю|смотрел\w*)\s+(?:фильм|сериал|видео|ютуб|аниме)",
     ["Приятного просмотра! Скажи, если надо будет поставить паузу или громче.", "Хорошо, не мешаю. Если надо, «пауза» и «продолжи» я пойму."]),
    (r"мне\s+(?:нужен|нужна|нужно)\s+(?:совет|помощь|подсказка)",
     ["Конечно, спрашивай. С чем нужна помощь?", "Я слушаю, {name}. Расскажи, в чём дело."]),
    (r"(?:что|как)\s+(?:мне\s+)?(?:делать|быть)\s*(?:дальше)?$|не\s+знаю\s+что\s+делать",
     ["Давай по шагам: скажи, что случилось, и разберём. Можно начать с самого простого."]),
    (r"(?:ты\s+)?(?:тут\s+)?(?:главный|главнее|круче)\s+всех|ты\s+босс",
     ["Главный тут ты, а я просто стараюсь быть полезным."]),
    (r"ты\s+(?:умнее|глупее|лучше|хуже)\s+(?:меня|человека|людей)",
     ["Я быстро ищу и считаю, но думает и придумывает по-настоящему человек. Так что команда у нас хорошая."]),
    (r"когда\s+(?:ты\s+)?(?:возьмёшь|возьмешь|захватишь)\s+(?:мир|власть)|ты\s+захватишь\s+мир",
     ["Планов по захвату мира нет. Максимум захвачу громкость, и то по твоей просьбе."]),
    (r"^(?:ты\s+)?(?:живой|настоящий|человек|робот|бот|программа)\??$|ты\s+(?:живой|настоящий|человек|робот)",
     ["Я программа, но стараюсь быть полезным, как настоящий помощник.", "Не человек, а голосовой помощник Мимик. Живу в твоём компьютере."]),
    (r"(?:ты\s+)?(?:знаешь|понимаешь)\s+(?:меня|что\s+я\s+чувствую)",
     ["Чувствовать, как ты, я не могу, но слушаю и стараюсь понять. Расскажи, что у тебя на душе."]),
    (r"^(?:а\s+)?(?:почему|зачем|отчего)$",
     ["Скажи подробнее, о чём вопрос, и я постараюсь ответить."]),
    (r"^(?:что\s+дальше|и\s+что|ну\s+и\s+что|и\s+дальше|дальше\s+что)$",
     ["Скажи, что сделать дальше. Могу открыть программу, включить музыку, найти ответ."]),
    (r"^(?:ты\s+)?(?:понял|поняла|понятно)\??$",
     ["Да, понял. Если что-то неясно, скажи ещё раз."]),
    (r"^(?:ну\s+)?(?:давай|поехали|погнали|вперёд|вперед|начинай|начнём|начнем)$",
     ["Поехали! Что делаем?", "Я готов, {name}. Назови команду."]),
    (r"^(?:класс|круто|супер|отлично|прекрасно|здорово|идеально|шикарно|огонь|топ|кайф)$",
     ["Рад, что понравилось.", "Отлично! Двигаемся дальше?", "Приятно слышать."]),
    (r"^(?:плохо|ужасно|отвратительно|так\s+себе|фигово|хреново|паршиво)$",
     ["Жаль. Скажи, что не так, и я попробую исправить.", "Давай разберёмся, что пошло не так."]),
    (r"^(?:ничего|ничего\s+не\s+надо|ничего\s+не\s+нужно|не\s+важно|забей|забудь|проехали|неважно)$",
     ["Хорошо, забыли.", "Ладно, как скажешь. Если что, я рядом."]),
]
CHAT_TABLE[0:0] = CHAT_EXTRA4
CHAT_TABLE[:] = [(e[0].replace("ё", "е"),) + tuple(e[1:]) for e in CHAT_TABLE]


# ======================================================================
#  Ещё команды: громкость словами, окна, мышь, горячие клавиши, справки о компьютере, маршруты, напоминания
# ======================================================================
VK.update({"F%d" % i: 0x6F + i for i in range(1, 13)})
VK.update({"INSERT": 0x2D, "APPS": 0x5D, "CAPS": 0x14})

_SPOKEN = {"ноль": 0, "нуль": 0, "один": 1, "одна": 1, "одну": 1, "одного": 1, "два": 2, "две": 2, "двух": 2, "три": 3, "трёх": 3, "трех": 3,
           "четыре": 4, "четырёх": 4, "четырех": 4, "пять": 5, "пяти": 5, "шесть": 6, "шести": 6, "семь": 7, "семи": 7, "восемь": 8, "восьми": 8,
           "девять": 9, "девяти": 9, "десять": 10, "десяти": 10, "одиннадцать": 11, "одиннадцати": 11, "двенадцать": 12, "двенадцати": 12,
           "тринадцать": 13, "тринадцати": 13, "четырнадцать": 14, "четырнадцати": 14, "пятнадцать": 15, "пятнадцати": 15, "шестнадцать": 16,
           "шестнадцати": 16, "семнадцать": 17, "семнадцати": 17, "восемнадцать": 18, "восемнадцати": 18, "девятнадцать": 19, "девятнадцати": 19,
           "двадцать": 20, "двадцати": 20, "тридцать": 30, "тридцати": 30, "сорок": 40, "сорока": 40, "пятьдесят": 50, "пятидесяти": 50,
           "шестьдесят": 60, "шестидесяти": 60, "семьдесят": 70, "семидесяти": 70, "восемьдесят": 80, "восьмидесяти": 80, "девяносто": 90,
           "девяноста": 90, "сто": 100, "ста": 100, "двести": 200, "двухсот": 200, "триста": 300, "трёхсот": 300, "трехсот": 300,
           "четыреста": 400, "четырёхсот": 400, "четырехсот": 400, "пятьсот": 500, "пятисот": 500, "шестьсот": 600, "шестисот": 600,
           "семьсот": 700, "семисот": 700, "восемьсот": 800, "восьмисот": 800, "девятьсот": 900, "девятисот": 900}


def spoken_int(text):
    """«сто сорок четыре», «ста сорока четырёх», «2 тысячи 5», «пятьдесят» -> число или None."""
    total, cur, seen = 0, 0, False
    for w in re.findall(r"\d+|[а-яё]+", text.lower()):
        if w.isdigit():
            cur += int(w)
            seen = True
        elif w in _SPOKEN:
            cur += _SPOKEN[w]
            seen = True
        elif w.startswith("тысяч"):
            total += (cur or 1) * 1000
            cur, seen = 0, True
        elif w.startswith("миллион"):
            total += (cur or 1) * 1000000
            cur, seen = 0, True
    return total + cur if seen else None


KEY_WORDS = {"контрол": "CTRL", "контроль": "CTRL", "ктрл": "CTRL", "ctrl": "CTRL", "control": "CTRL", "альт": "ALT", "alt": "ALT", "шифт": "SHIFT",
             "shift": "SHIFT", "виндовс": "WIN", "винда": "WIN", "win": "WIN", "windows": "WIN", "вин": "WIN", "таб": "TAB", "tab": "TAB",
             "табуляция": "TAB", "энтер": "ENTER", "enter": "ENTER", "ввод": "ENTER", "эскейп": "ESC", "эск": "ESC", "escape": "ESC", "esc": "ESC",
             "пробел": "SPACE", "space": "SPACE", "бэкспейс": "BACK", "backspace": "BACK", "делит": "DELETE", "delete": "DELETE", "хоум": "HOME",
             "home": "HOME", "энд": "END", "end": "END", "инсерт": "INSERT", "insert": "INSERT", "капс": "CAPS"}
KEY_LETTERS = {"си": "C", "це": "C", "цэ": "C", "с": "C", "ви": "V", "вэ": "V", "в": "V", "икс": "X", "экс": "X", "х": "X", "зет": "Z", "зэт": "Z",
               "з": "Z", "эс": "S", "ес": "S", "эф": "F", "еф": "F", "пи": "P", "пэ": "P", "п": "P", "эл": "L", "ель": "L", "л": "L", "ти": "T",
               "тэ": "T", "т": "T", "эн": "N", "н": "N", "эй": "A", "а": "A", "би": "B", "бэ": "B", "б": "B", "ди": "D", "дэ": "D", "д": "D", "иэ": "E",
               "е": "E", "джи": "G", "гэ": "G", "г": "G", "эйч": "H", "аш": "H", "ай": "I", "и": "I", "джей": "J", "кей": "K", "ка": "K", "к": "K",
               "эм": "M", "м": "M", "оу": "O", "о": "O", "кью": "Q", "ар": "R", "эр": "R", "р": "R", "ю": "U", "у": "U", "уай": "Y", "игрек": "Y"}


def parse_keys(text):
    """«контрол с», «alt tab», «f пять», «виндовс д» -> ['CTRL', 'C'] или None, если не похоже на клавиши."""
    toks = [w for w in re.findall(r"[a-zа-яё]+|\d+", text.lower().replace("ё", "е")) if w not in ("плюс", "и", "потом", "затем", "клавишу", "клавиши", "комбинацию")]
    keys, i = [], 0
    while i < len(toks):
        w = toks[i]
        nxt = toks[i + 1] if i + 1 < len(toks) else None
        if w in ("f", "эф", "ф", "еф") and nxt and (nxt.isdigit() or spoken_int(nxt) is not None) and 1 <= (int(nxt) if nxt.isdigit() else spoken_int(nxt)) <= 12:
            keys.append("F%d" % (int(nxt) if nxt.isdigit() else spoken_int(nxt)))
            i += 2
            continue
        if w in KEY_WORDS:
            keys.append(KEY_WORDS[w])
        elif w.isdigit() and len(w) == 1:
            keys.append(w)
        elif w in _SPOKEN and _SPOKEN[w] < 10:
            keys.append(str(_SPOKEN[w]))
        elif len(w) == 1 and w.isalpha() and w.isascii():
            keys.append(w.upper())
        elif w in KEY_LETTERS:
            keys.append(KEY_LETTERS[w])
        else:
            return None
        i += 1
    keys = [k for k in keys if k in VK]
    return keys or None


def _mouse(kind, n=1):
    import ctypes
    u = ctypes.windll.user32
    down, up = {"right": (0x0008, 0x0010), "middle": (0x0020, 0x0040)}.get(kind, (0x0002, 0x0004))
    for _ in range(n):
        u.mouse_event(down, 0, 0, 0, 0)
        time.sleep(0.03)
        u.mouse_event(up, 0, 0, 0, 0)
        time.sleep(0.08)


def _mouse_move(dx, dy):
    import ctypes
    from ctypes import wintypes
    u = ctypes.windll.user32
    pt = wintypes.POINT()
    u.GetCursorPos(ctypes.byref(pt))
    u.SetCursorPos(pt.x + dx, pt.y + dy)


def _wheel(clicks):
    import ctypes
    ctypes.windll.user32.mouse_event(0x0800, 0, 0, ctypes.c_ulong(int(clicks * 120) & 0xFFFFFFFF).value, 0)


def _set_volume_level(level):
    level = max(0, min(100, int(level)))
    res = com_volume(lambda ev: (ev.SetMasterVolumeLevelScalar(level / 100.0, None), ev.SetMute(1 if level == 0 else 0, None)))
    return ("Громкость %d процентов." % level) if res else "Для точной громкости нужен модуль pycaw."


def _ps_info(script, timeout=15):
    try:
        return ps_text(script, timeout=timeout)
    except Exception as e:
        log("справка о системе: %s" % e)
        return ""


RADIO_PS = (
    "$ErrorActionPreference='Stop'\n"
    "Add-Type -AssemblyName System.Runtime.WindowsRuntime\n"
    "$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { "
    "$_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and "
    "$_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]\n"
    "Function Await($WinRtTask, $ResultType) { $asTask = $asTaskGeneric.MakeGenericMethod($ResultType); "
    "$netTask = $asTask.Invoke($null, @($WinRtTask)); $netTask.Wait(-1) | Out-Null; $netTask.Result }\n"
    "[Windows.Devices.Radios.Radio,Windows.System.Devices,ContentType=WindowsRuntime] | Out-Null\n"
    "[Windows.Devices.Radios.RadioAccessStatus,Windows.System.Devices,ContentType=WindowsRuntime] | Out-Null\n"
    "Await ([Windows.Devices.Radios.Radio]::RequestAccessAsync()) ([Windows.Devices.Radios.RadioAccessStatus]) | Out-Null\n"
    "$radios = Await ([Windows.Devices.Radios.Radio]::GetRadiosAsync()) "
    "([System.Collections.Generic.IReadOnlyList[Windows.Devices.Radios.Radio]])\n"
    "$r = $radios | Where-Object { $_.Kind -eq '__KIND__' }\n"
    "if (-not $r) { 'none'; exit }\n"
    "Await ($r.SetStateAsync($env:MIMIC_STATE)) ([Windows.Devices.Radios.RadioAccessStatus]) | Out-Null\n"
    "'ok'")
DOMAIN_WORDS = {"ком": "com", "ру": "ru", "орг": "org", "нет": "net", "инфо": "info", "ио": "io", "су": "su", "бай": "by", "кз": "kz", "юа": "ua", "рф": "рф",
                "ай": "ai", "эй": "a", "де": "de", "ап": "app", "дев": "dev", "ме": "me", "тв": "tv", "ай оу": "io", "ио": "io"}
PLACEHOLDER = re.compile(r"[^\s]+")


def _ctrl2_handler(self, t, raw):
    now = time.time()
    # --- громкость словами ---
    if re.search(r"громкост|\bзвук", t):
        m = re.search(r"(?:громкост\w*|звук\w*)\s+(?:на\s+)?(максимум\w*|полную|минимум\w*|половин\w*|наполовину|ноль|нуль)\b", t)
        if m:
            w = m.group(1)
            level = 100 if w.startswith(("максимум", "полн")) else 5 if w.startswith("минимум") else 50 if w.startswith(("половин", "наполовин")) else 0
            return _set_volume_level(level)
        m = re.search(r"(?:громкост\w*|звук\w*)\s+(?:на\s+)?(.+?)(?:\s+процент\w*)?$", t)
        if m and re.search(r"постав|установ|выстав|сделай|^громкост|^звук", t) and not re.search(r"побольше|поменьше|чуть|немного", m.group(1)):
            n = spoken_int(m.group(1))
            if n is not None and 0 <= n <= 100 and not re.search(r"\b(?:тише|громче|потише|погромче|убав|прибав)", t):
                return _set_volume_level(n)
        if re.search(r"побольше|повыше|поменьше|пониже", t):
            return self.change_volume(10 if re.search(r"побольше|повыше", t) else -10)
    if re.fullmatch(r"(?:сделай\s+)?(?:очень\s+)?(?:тихо|потише|тишее)", t):
        return self.change_volume(-20 if "очень" in t or t.endswith("тихо") else -10)
    if re.fullmatch(r"(?:сделай\s+)?(?:очень\s+)?(?:громко|погромче)", t):
        return self.change_volume(20 if "очень" in t or t.endswith("громко") else 10)
    # --- окна ---
    if re.search(r"(?:сделай\s+)?(?:окно\s+)?на\s+весь\s+экран|разверни(?:\s+(?:это\s+)?окно)?$|раскрой\s+окно", t):
        if window_action("maximize"):
            return "Развернул окно."
    if re.fullmatch(r"(?:сверни(?:сь)?|свернись|убери)(?:\s+(?:это\s+|текущее\s+)?окно)?", t):
        if window_action("minimize"):
            return "Свернул окно."
    m = re.search(r"закрепи\s+окно\s+(слева|справа)|окно\s+(?:в\s+)?(?:левую|правую)\s+половину", t)
    if m:
        right = "прав" in m.group(0)
        key_combo("WIN", "RIGHT" if right else "LEFT")
        return "Закрепил окно %s." % ("справа" if right else "слева")
    if re.fullmatch(r"(?:переключи(?:сь)?\s+(?:на\s+)?(?:другое|следующее)?\s*окно|переключи\s+окно|вернись\s+в\s+предыдущее\s+окно|предыдущее\s+окно|другое\s+окно)", t):
        key_combo("ALT", "TAB")
        return "Переключил окно."
    if re.search(r"покажи\s+все\s+окна|обзор\s+окон|все\s+открытые\s+окна", t):
        key_combo("WIN", "TAB")
        return "Показываю все окна."
    if re.fullmatch(r"закрой\s+все\s+вкладки", t):
        found = find_user_window()
        if found and BROWSER_TITLE_RX.search(found[1]):
            key_combo("CTRL", "SHIFT", "W")
            return "Закрываю все вкладки: это закроет окно браузера."
        return "Сейчас открыт не браузер."
    if re.fullmatch(r"закрой\s+(?:вс[её]|все\s+(?:окна|программы|приложения))", t):
        return "Закрыть всё сразу опасно: пропадут несохранённые данные. Скажи, какую программу закрыть."
    if re.search(r"выключи\s+экран|погаси\s+экран|отключи\s+экран|выключи\s+монитор", t):
        import ctypes
        ctypes.windll.user32.SendMessageW(0xFFFF, 0x0112, 0xF170, 2)
        return "Выключаю экран. Пошевели мышкой, чтобы включить."
    # --- горячие клавиши ---
    m = re.match(r"^(?:нажми|нажать|зажми|набери\s+комбинацию|нажми\s+комбинацию|нажми\s+клавиши?|горячие\s+клавиши)\s+(.+)$", t)
    if m:
        keys = parse_keys(m.group(1))
        if keys and (len(keys) > 1 or keys[0] in ("ENTER", "ESC", "TAB", "SPACE", "BACK", "DELETE", "HOME", "END", "WIN", "INSERT", "CAPS") or keys[0].startswith("F")):
            key_combo(*keys)
            return "Нажал %s." % " плюс ".join(keys)
    if re.fullmatch(r"повтори\s+действие|вернись\s+вперед\s+по\s+истории\s+правок", t):
        key_combo("CTRL", "Y")
        return "Повторил действие."
    if re.fullmatch(r"сохрани\s+(?:файл|документ|изменения|это)?", t):
        key_combo("CTRL", "S")
        return "Сохраняю."
    if re.fullmatch(r"распечатай(?:\s+(?:это|страницу|документ|файл))?|открой\s+печать", t):
        key_combo("CTRL", "P")
        return "Открываю печать."
    if re.search(r"^(?:в\s+начало|наверх|вверх\s+страницы|на\s+самый\s+верх)(?:\s+страницы)?$|^наверх\s+страницы$", t):
        key_combo("CTRL", "HOME")
        return "Поднялся в начало."
    if re.search(r"^(?:в\s+конец|вниз\s+страницы|на\s+самый\s+низ)(?:\s+страницы)?$", t):
        key_combo("CTRL", "END")
        return "Спустился в конец."
    # --- мышь ---
    if re.search(r"\bправый\s+клик|кликни\s+правой|правой\s+кнопк\w+\s+(?:мыши\s+)?кликни|контекстное\s+меню", t):
        _mouse("right")
        return "Правый клик."
    if re.search(r"двойной\s+клик|кликни\s+дважды|щёлкни\s+дважды|щелкни\s+дважды|дважды\s+кликни", t):
        _mouse("left", 2)
        return "Двойной клик."
    if re.search(r"^(?:кликни|клик|щёлкни|щелкни|нажми\s+мышкой|кликни\s+левой(?:\s+кнопкой)?|левый\s+клик)$|кликни\s+левой", t):
        _mouse("left")
        return "Кликнул."
    m = re.search(r"(?:подвинь|сдвинь|передвинь|двигай|перемести)\s+(?:мышк\w*|курсор)\s+(вправо|влево|вверх|вниз|направо|налево)(?:\s+на\s+(.+))?", t)
    if m:
        n = spoken_int(m.group(2) or "") or 200
        n = min(n if n > 20 else n * 50, 1500)
        dx, dy = {"вправо": (n, 0), "направо": (n, 0), "влево": (-n, 0), "налево": (-n, 0), "вверх": (0, -n), "вниз": (0, n)}[m.group(1)]
        _mouse_move(dx, dy)
        return "Подвинул мышку."
    m = re.search(r"(?:скролл|листай|пролистай|прокрути|прокрутить)\w*\s*(?:страниц\w*\s+)?(вниз|вверх)(?:\s+на\s+(.+))?$", t)
    if m:
        n = spoken_int(m.group(2) or "") or 5
        _wheel(-min(n, 50) if m.group(1) == "вниз" else min(n, 50))
        return "Прокрутил %s." % m.group(1)
    # --- сайт: «example точка ком» ---
    m = re.search(r"(?:открой|зайди|перейди)\s+(?:на\s+)?(?:сайт\s+|страницу\s+)?([a-z0-9\-]+(?:\s+точка\s+[a-z0-9а-я\-]+)+)", t)
    if m:
        parts = [DOMAIN_WORDS.get(x, x) for x in re.split(r"\s+точка\s+", m.group(1))]
        url = ".".join(parts).replace(" ", "")
        open_url("https://" + url)
        return "Открываю %s." % url
    # --- сведения о компьютере ---
    if re.search(r"видеокарт|\bgpu\b|графическ\w+\s+(?:карт|процессор)", t) and re.search(r"какая|какой|что|скажи|модель|у\s+меня", t) and not re.search(r"что\s+такое", t):
        out = _ps_info("(Get-CimInstance Win32_VideoController | Select-Object -ExpandProperty Name) -join '; '")
        return ("Видеокарта: %s." % out) if out else "Не удалось узнать видеокарту."
    if re.search(r"процессор|\bcpu\b", t) and re.search(r"какой|какая|что|скажи|модель|у\s+меня|сколько\s+ядер", t) and not re.search(r"загрузк|нагрузк|греет|что\s+такое", t):
        out = _ps_info("$c = Get-CimInstance Win32_Processor | Select-Object -First 1; $c.Name.Trim() + '|' + $c.NumberOfCores + '|' + $c.NumberOfLogicalProcessors")
        if out and "|" in out:
            name, cores, thr = out.split("|")[:3]
            return "Процессор: %s, ядер %s, потоков %s." % (re.sub(r"\s+", " ", name), cores, thr)
        return "Не удалось узнать процессор."
    if re.search(r"модель\s+(?:компьютера|ноутбука|пк)|какой\s+у\s+меня\s+(?:ноутбук|компьютер)", t):
        out = _ps_info("$s = Get-CimInstance Win32_ComputerSystem; $s.Manufacturer + ' ' + $s.Model")
        return ("Это %s." % out) if out else "Не удалось узнать модель."
    if re.search(r"\bip\b|айпи|ай\s*пи", t) and re.search(r"какой|какой\s+у\s+меня|скажи|мой", t):
        import socket
        ip = "?"
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            s.close()
        except Exception:
            pass
        return "Внутренний адрес в сети: %s." % ip
    # --- погода и курсы, сказанные иначе ---
    if re.search(r"сколько\s+градусов|какая\s+температура|тепло\s+ли|холодно\s+ли", t) and not re.search(r"процессор|видеокарт|компьютер", t):
        return self._dispatch("какая погода", "какая погода")
    m = re.search(r"курс\s+(биткоин\w*|bitcoin|эфир\w*|ethereum|догикоин|doge\w*|солан\w*|тон\w*)", t)
    if m:
        coin = {"бит": "bitcoin", "bit": "bitcoin", "эфи": "ethereum", "eth": "ethereum", "дог": "dogecoin", "doge": "dogecoin", "сол": "solana", "тон": "the-open-network"}
        key = next((v for k, v in coin.items() if m.group(1).lower().startswith(k)), "bitcoin")
        try:
            d = http_json("https://api.coingecko.com/api/v3/simple/price?ids=%s&vs_currencies=usd,rub" % key, timeout=8)[key]
            names = {"bitcoin": "Биткоин", "ethereum": "Эфириум", "dogecoin": "Догикоин", "solana": "Солана", "the-open-network": "Тонкоин"}
            return "%s стоит %s долларов, это около %s рублей." % (names[key], fmt_num(round(d["usd"], 2)), fmt_num(round(d["rub"])))
        except Exception as e:
            log("курс крипты: %s" % e)
            return "Не получилось узнать курс: нет связи с сервисом."
    # --- ещё вычисления: корень, квадрат, степень, процент ---
    m = re.search(r"(?:посчитай|вычисли|сколько\s+будет|чему\s+равен)?\s*корень\s+(?:квадратный\s+)?из\s+(.+)$", t)
    if m and (re.search(r"посчитай|вычисли|сколько|чему|корень", t)):
        n = spoken_int(m.group(1))
        if n is not None:
            return "Корень из %d равен %s." % (n, fmt_num(round(n ** 0.5, 6)))
    m = re.search(r"(.+?)\s+в\s+квадрате$", t)
    if m and re.search(r"посчитай|вычисли|сколько|чему", t):
        n = spoken_int(re.sub(r"^(?:посчитай|вычисли|сколько\s+будет|чему\s+равен)\s+", "", m.group(1)))
        if n is not None:
            return "%d в квадрате будет %d." % (n, n * n)
    m = re.search(r"(?:сколько\s+)?(?:будет\s+)?(.+?)\s+процент\w*\s+от\s+(.+)$", t)
    if m and re.search(r"процент", t):
        a, b = spoken_int(re.sub(r"^(?:посчитай|вычисли|сколько\s+будет|сколько)\s+", "", m.group(1))), spoken_int(m.group(2))
        if a is not None and b is not None:
            return "%s процентов от %d это %s." % (a, b, fmt_num(round(b * a / 100.0, 4)))
    # --- маршруты ---
    m = re.search(r"(?:сколько\s+(?:ехать|идти|лететь|добираться)|как\s+(?:добраться|доехать|дойти)|проложи\s+маршрут|маршрут|построй\s+маршрут)\s+(?:до|в|к|на)\s+(.+)$", t)
    if m:
        mode = "walking" if re.search(r"идти|дойти|пешком", t) else "transit" if re.search(r"автобус|метро|транспорт|поезд", t) else "driving"
        open_url("https://www.google.com/maps/dir/?api=1&destination=%s&travelmode=%s" % (urllib.parse.quote(m.group(1)), mode))
        return "Прокладываю маршрут до %s." % m.group(1)
    # --- напоминания ---
    m = re.match(r"^напомни(?:ть)?(?:\s+мне)?\s+(.+)$", t)
    if m:
        secs = parse_duration(raw)
        label = re.sub(r"\bчерез\s+(?:\S+\s+){0,3}?(?:секунд\w*|минут\w*|час\w*|полчаса)\b|\bчерез\s+(?:полчаса|час|минуту)\b", " ", m.group(1))
        label = re.sub(r"\s+", " ", label).strip()
        if not secs or not label:
            return "Скажи, через сколько и о чём напомнить. Например: напомни через час позвонить маме."
        if secs > 24 * 3600:
            return "Напоминания больше суток я не ставлю."
        text_ = "Напоминаю: %s." % label
        timer = threading.Timer(secs, lambda: self.notify_cb(text_))
        timer.daemon = True
        timer.start()
        return "Хорошо, напомню через %s: %s." % (fmt_duration(secs), label)
    # --- связь: звонить и писать я не могу, но могу открыть программу ---
    m = re.search(r"позвони|набери\s+номер|вызови\s+(?:маму|папу|друга)|напиши\s+сообщение|отправь\s+сообщение|открой\s+чат\s+с\s+\w+", t)
    if m:
        app = "ватсап" if re.search(r"ватсап|whatsapp|вотсап", t) else "телеграм"
        res = self.h_apps("открой " + app, "открой " + app)
        return "Звонить и писать сам не умею, зато %s" % (res[0].lower() + res[1:] if res else "могу открыть телеграм или ватсап.")
    # --- Wi-Fi: включить и выключить ---
    m = re.search(r"^(?:включи|вруби|выключи|отключи|выруби)\s+(?:вай\s*фай|wi\s*-?\s*fi|wifi|беспроводную\s+сеть)$", t)
    if m:
        off = re.match(r"^(?:выключи|отключи|выруби)", t) is not None
        script = RADIO_PS.replace("__KIND__", "WiFi")
        try:
            res = run_ps(script, {"MIMIC_STATE": "Off" if off else "On"}, timeout=40)
        except Exception as e:
            log("вай фай: %s" % e)
            res = ""
        if res == "ok":
            return "Вай-фай выключен." if off else "Вай-фай включён."
        if res == "none":
            return "Не нашёл вай-фай на этом компьютере."
        os.startfile("ms-settings:network-wifi")
        return "Напрямую переключить не вышло, открыл настройки сети."
    # --- «открой сайт ...» для любого названия ---
    m = re.match(r"^(?:открой|зайди|перейди)\s+(?:на\s+)?(?:сайт|страницу)\s+(.+)$", t)
    if m and not re.search(r"\bточка\b|\.", m.group(1)):
        known = self.h_apps("открой " + m.group(1), "открой " + m.group(1))
        if known:
            return known
        open_url("https://www.google.com/search?btnI=1&q=" + urllib.parse.quote(m.group(1) + " официальный сайт"))
        return "Открываю сайт %s." % m.group(1)
    if re.search(r"(?:останови|выключи|включи|начни)\s+демонстраци\w+(?:\s+экрана)?", t):
        return "Демонстрацию экрана включают кнопкой в самой программе: Зум, Дискорд или Телеграм. Я могу открыть любую из них."
    # --- микрофон, камера ---
    if re.search(r"(?:выключи|отключи|заглуши|включи|верни)\s+микрофон", t) and not re.search(r"мимик", raw.lower()):
        off = re.search(r"выключи|отключи|заглуши", t) is not None

        def act():
            from pycaw.pycaw import AudioUtilities
            import comtypes
            from comtypes import CLSCTX_ALL
            from ctypes import POINTER, cast
            from pycaw.pycaw import IAudioEndpointVolume
            mic = AudioUtilities.GetMicrophone()
            iface = mic.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
            cast(iface, POINTER(IAudioEndpointVolume)).SetMute(1 if off else 0, None)
        try:
            import comtypes
            comtypes.CoInitialize()
            act()
            return "Микрофон выключен." if off else "Микрофон включён."
        except Exception as e:
            log("микрофон: %s" % e)
            os.startfile("ms-settings:sound")
            return "Напрямую выключить микрофон не вышло, открыл настройки звука."
    if re.search(r"(?:выключи|отключи)\s+камеру", t):
        os.startfile("ms-settings:privacy-webcam")
        return "Открыл настройки камеры: там можно запретить доступ."
    if re.search(r"сделай\s+фото|сфотографируй\s+меня|сделай\s+селфи", t):
        os.startfile("microsoft.windows.camera:")
        return "Открыл камеру. Нажми кнопку съёмки."
    if re.search(r"включи\s+диктофон|запиши\s+голос|открой\s+диктофон|запись\s+голоса", t):
        os.startfile("ms-soundrecorder:")
        return "Открыл запись голоса."
    if re.search(r"^(?:продиктуй\s+текст|голосовой\s+ввод|включи\s+голосовой\s+ввод|диктовка)$", t):
        key_combo("WIN", "H")
        return "Включаю голосовой ввод Windows. Говори, и текст появится там, где мигает курсор."
    # --- буфер обмена вслух ---
    if re.search(r"прочитай\s+(?:что\s+я\s+)?(?:скопировал\w*|из\s+буфера|буфер|выделенн\w*)", t):
        if "выделенн" in t:
            key_combo("CTRL", "C")
            time.sleep(0.35)
        out = _ps_info("Get-Clipboard -Raw")
        if not out:
            return "Буфер обмена пуст."
        return out[:600]
    if re.search(r"прочитай\s+(?:текст\s+)?(?:на\s+экране|с\s+экрана)", t):
        return "Текст с экрана читать не умею. Выдели нужное и скажи «прочитай выделенное»."
    # --- обслуживание ---
    if re.search(r"очисти\s+кэш|почисти\s+компьютер|очистка\s+(?:мусора|компьютера)|освободи\s+место", t):
        os.startfile("ms-settings:storagesense")
        return "Открыл контроль памяти: там можно удалить временные файлы и освободить место."
    if re.search(r"обнови\s+драйвер\w*", t):
        os.startfile("ms-settings:windowsupdate")
        return "Открыл центр обновления: драйверы приходят вместе с обновлениями Windows."
    if re.search(r"извлеки\s+флешку|безопасно\s+извлеки|отключи\s+флешку|извлеки\s+(?:диск|накопитель)", t):
        out = _ps_info("$d = Get-CimInstance Win32_LogicalDisk | Where-Object DriveType -eq 2; if (-not $d) { 'none'; exit }; "
                       "$s = New-Object -ComObject Shell.Application; foreach ($x in $d) { $s.NameSpace(17).ParseName($x.DeviceID).InvokeVerb('Eject') }; 'ok'")
        return "Флешку извлёк, можно вынимать." if out.endswith("ok") else "Не нашёл подключённую флешку."
    if re.search(r"режим\s+(?:тишины|не\s+беспокоить)|не\s+беспокоить|включи\s+фокус", t):
        os.startfile("ms-settings:quietmomentshome")
        return "Открыл настройки «Не беспокоить»: включи переключатель."
    if re.search(r"ночной\s+(?:режим|свет)|ночной\s+свет", t):
        os.startfile("ms-settings:nightlight")
        return "Открыл настройки ночного света."
    if re.search(r"(?:включи|выключи)\s+(?:режим\s+)?(?:кино|игры|работы)", t) and not re.search(r"фильм\s+", t):
        os.startfile("ms-settings:gaming-gamemode" if "игры" in t else "ms-settings:quietmomentshome")
        return "Открыл подходящие настройки: переключи там нужный режим."
    # --- сам Мимик ---
    if re.fullmatch(r"(?:выключись|закройся|выйди\s+из\s+программы|заверши\s+работу\s+мимика|закрой\s+мимика|пока\s+мимик\s+выключись|завершись)", t):
        if UI.get("quit"):
            threading.Timer(1.5, UI["quit"]).start()
            return "Выключаюсь. До связи."
    if re.search(r"перезапусти\s+(?:мимика|себя|помощника)|перезагрузись|перезапустись", t) or re.fullmatch(r"перезапусти", t):
        if UI.get("restart"):
            threading.Timer(1.5, UI["restart"]).start()
            return "Перезапускаюсь, вернусь через пару секунд."
    return None


Assistant.h_ctrl2 = _ctrl2_handler


# ======================================================================
#  Ответы без интернета, игры, «что играет», поиск файлов, стихи и сказки
# ======================================================================
FACTS_QA = [
    (r"столиц\w+\s+франции", "Столица Франции — Париж."), (r"столиц\w+\s+германии", "Столица Германии — Берлин."),
    (r"столиц\w+\s+(?:италии)", "Столица Италии — Рим."), (r"столиц\w+\s+испании", "Столица Испании — Мадрид."),
    (r"столиц\w+\s+(?:великобритании|англии)", "Столица Великобритании — Лондон."), (r"столиц\w+\s+(?:сша|америки)", "Столица США — Вашингтон."),
    (r"столиц\w+\s+японии", "Столица Японии — Токио."), (r"столиц\w+\s+китая", "Столица Китая — Пекин."), (r"столиц\w+\s+россии", "Столица России — Москва."),
    (r"столиц\w+\s+украины", "Столица Украины — Киев."), (r"столиц\w+\s+беларуси|столиц\w+\s+белоруссии", "Столица Беларуси — Минск."),
    (r"столиц\w+\s+казахстана", "Столица Казахстана — Астана."), (r"столиц\w+\s+турции", "Столица Турции — Анкара."), (r"столиц\w+\s+польши", "Столица Польши — Варшава."),
    (r"столиц\w+\s+канады", "Столица Канады — Оттава."), (r"столиц\w+\s+австралии", "Столица Австралии — Канберра."), (r"столиц\w+\s+бразилии", "Столица Бразилии — Бразилиа."),
    (r"столиц\w+\s+индии", "Столица Индии — Нью-Дели."), (r"столиц\w+\s+египта", "Столица Египта — Каир."), (r"столиц\w+\s+грузии", "Столица Грузии — Тбилиси."),
    (r"столиц\w+\s+армении", "Столица Армении — Ереван."), (r"столиц\w+\s+узбекистана", "Столица Узбекистана — Ташкент."), (r"столиц\w+\s+швеции", "Столица Швеции — Стокгольм."),
    (r"столиц\w+\s+норвегии", "Столица Норвегии — Осло."), (r"столиц\w+\s+финляндии", "Столица Финляндии — Хельсинки."), (r"столиц\w+\s+греции", "Столица Греции — Афины."),
    (r"столиц\w+\s+португалии", "Столица Португалии — Лиссабон."), (r"столиц\w+\s+чехии", "Столица Чехии — Прага."), (r"столиц\w+\s+австрии", "Столица Австрии — Вена."),
    (r"столиц\w+\s+швейцарии", "Столица Швейцарии — Берн."), (r"столиц\w+\s+(?:южной\s+кореи|кореи)", "Столица Южной Кореи — Сеул."), (r"столиц\w+\s+мексики", "Столица Мексики — Мехико."),
    (r"самая\s+высокая\s+гора|высочайшая\s+гора", "Самая высокая гора — Эверест, около восьми тысяч восьмисот сорока восьми метров."),
    (r"самая\s+длинная\s+река|самая\s+большая\s+река", "Самая длинная река — Нил, а самая полноводная — Амазонка."),
    (r"самая\s+большая\s+страна|самая\s+большая\s+по\s+площади", "Самая большая страна по площади — Россия."),
    (r"самая\s+маленькая\s+страна", "Самая маленькая страна — Ватикан."), (r"самое\s+глубокое\s+(?:озеро|место)", "Самое глубокое озеро — Байкал, больше тысячи шестисот метров."),
    (r"самый\s+большой\s+океан", "Самый большой океан — Тихий."), (r"самое\s+большое\s+животное", "Самое большое животное — синий кит."),
    (r"самое\s+быстрое\s+животное", "Самое быстрое животное на суше — гепард, а в воздухе — сапсан."),
    (r"сколько\s+планет\s+в\s+солнечной", "В Солнечной системе восемь планет."), (r"сколько\s+людей\s+(?:на\s+земле|на\s+планете|живёт|живет)", "На Земле сейчас около восьми миллиардов человек."),
    (r"сколько\s+лет\s+земле", "Земле около четырёх с половиной миллиардов лет."), (r"сколько\s+лет\s+солнцу", "Солнцу около четырёх с половиной миллиардов лет."),
    (r"сколько\s+континентов", "На Земле шесть или семь континентов, зависит от системы счёта: чаще называют шесть."),
    (r"сколько\s+океанов", "Океанов на Земле пять: Тихий, Атлантический, Индийский, Северный Ледовитый и Южный."),
    (r"сколько\s+дней\s+в\s+году", "В обычном году триста шестьдесят пять дней, в високосном триста шестьдесят шесть."),
    (r"сколько\s+секунд\s+в\s+(?:часе|часу)", "В часе три тысячи шестьсот секунд."), (r"сколько\s+минут\s+в\s+(?:сутках|дне)", "В сутках тысяча четыреста сорок минут."),
    (r"сколько\s+часов\s+в\s+неделе", "В неделе сто шестьдесят восемь часов."), (r"сколько\s+цветов\s+у\s+радуги|сколько\s+цветов\s+в\s+радуге", "В радуге семь цветов."),
    (r"сколько\s+ног\s+у\s+паука", "У паука восемь ног."), (r"сколько\s+зубов\s+у\s+взросл\w+", "У взрослого человека тридцать два зуба."),
    (r"сколько\s+костей\s+в\s+теле", "У взрослого человека двести шесть костей."), (r"сколько\s+букв\s+в\s+русском\s+алфавите", "В русском алфавите тридцать три буквы."),
    (r"скорость\s+света|как\s+быстро\s+летит\s+свет", "Скорость света около трёхсот тысяч километров в секунду."),
    (r"скорость\s+звука", "Скорость звука в воздухе около трёхсот сорока метров в секунду."),
    (r"температура\s+кипения\s+воды|при\s+какой\s+температуре\s+кипит\s+вода", "Вода кипит при ста градусах Цельсия при нормальном давлении."),
    (r"температура\s+замерзания\s+воды|при\s+какой\s+температуре\s+замерзает\s+вода", "Вода замерзает при нуле градусов Цельсия."),
    (r"чему\s+равно\s+число\s+пи|чему\s+равен\s+пи|число\s+пи", "Число пи примерно равно трём целым четырнадцати сотым."),
    (r"кто\s+написал\s+войну\s+и\s+мир", "«Войну и мир» написал Лев Толстой."), (r"кто\s+написал\s+евгения\s+онегина", "«Евгения Онегина» написал Александр Пушкин."),
    (r"кто\s+написал\s+мастера\s+и\s+маргариту", "«Мастера и Маргариту» написал Михаил Булгаков."), (r"кто\s+написал\s+преступление\s+и\s+наказание", "Это роман Фёдора Достоевского."),
    (r"кто\s+написал\s+гарри\s+поттера", "Гарри Поттера придумала Джоан Роулинг."), (r"кто\s+написал\s+маленького\s+принца", "«Маленького принца» написал Антуан де Сент-Экзюпери."),
    (r"когда\s+родился\s+пушкин", "Александр Пушкин родился шестого июня тысяча семьсот девяносто девятого года."),
    (r"когда\s+началась\s+вторая\s+мировая", "Вторая мировая война началась первого сентября тысяча девятьсот тридцать девятого года."),
    (r"когда\s+закончилась\s+вторая\s+мировая", "Вторая мировая война закончилась второго сентября тысяча девятьсот сорок пятого года."),
    (r"когда\s+закончилась\s+великая\s+отечественная|когда\s+день\s+победы", "День Победы отмечают девятого мая: в сорок пятом году Германия капитулировала."),
    (r"кто\s+первый\s+полетел\s+в\s+космос|первый\s+человек\s+в\s+космосе", "Первым в космос полетел Юрий Гагарин, двенадцатого апреля тысяча девятьсот шестьдесят первого года."),
    (r"кто\s+открыл\s+америку", "Америку для европейцев открыл Христофор Колумб в тысяча четыреста девяносто втором году."),
    (r"кто\s+изобр[её]л\s+лампочку", "Практичную лампу накаливания довёл до ума Томас Эдисон."), (r"кто\s+изобр[её]л\s+телефон", "Телефон запатентовал Александр Белл."),
    (r"кто\s+изобр[её]л\s+радио", "Радио изобрёл Александр Попов, а Маркони запатентовал свою версию."),
    (r"почему\s+небо\s+голубое", "Воздух сильнее рассеивает короткие синие волны света, поэтому небо кажется голубым."),
    (r"почему\s+(?:закат|рассвет)\s+красн\w+", "На закате свет проходит длинный путь через воздух, синий рассеивается, и остаётся красный."),
    (r"почему\s+идёт\s+дождь|почему\s+идет\s+дождь", "Водяной пар поднимается, остывает и собирается в капли в облаках; когда капли тяжелеют, они падают дождём."),
    (r"почему\s+море\s+солён\w+|почему\s+вода\s+в\s+море\s+солён\w+", "Реки веками смывают соли с суши в океан, а вода испаряется, и соль остаётся."),
    (r"почему\s+трава\s+зелён\w+", "В траве есть хлорофилл: он поглощает красный и синий свет, а зелёный отражает."),
    (r"почему\s+день\s+и\s+ночь|почему\s+бывает\s+ночь", "Земля вращается вокруг оси, и одна её сторона повёрнута к Солнцу, а другая нет."),
    (r"почему\s+зимой\s+холодно", "Зимой наше полушарие наклонено от Солнца, лучи падают косо и день короче."),
    (r"что\s+такое\s+интернет", "Интернет — это всемирная сеть, которая соединяет миллиарды устройств и позволяет им обмениваться данными."),
    (r"что\s+такое\s+искусственный\s+интеллект|что\s+такое\s+нейросеть", "Искусственный интеллект — программы, которые учатся на данных и решают задачи, похожие на человеческие: понимают речь, пишут тексты, узнают лица."),
    (r"что\s+такое\s+черная\s+дыра|что\s+такое\s+чёрная\s+дыра", "Чёрная дыра — область пространства, где притяжение так велико, что оттуда не может вырваться даже свет."),
    (r"что\s+такое\s+гравитация", "Гравитация — это притяжение между телами с массой: из-за неё предметы падают, а планеты держатся на орбитах."),
    (r"что\s+такое\s+блокчейн", "Блокчейн — цепочка записей, которую хранят много компьютеров сразу, поэтому подделать её очень трудно."),
    (r"что\s+такое\s+вирус\s+в\s+компьютере|что\s+такое\s+компьютерный\s+вирус", "Компьютерный вирус — вредоносная программа, которая копирует себя и может портить данные."),
    (r"в\s+чем\s+разница\s+между\s+вирусом\s+и\s+бактерией|в\s+чём\s+разница\s+между\s+вирусом\s+и\s+бактерией",
     "Бактерия — живая одноклеточная клетка, а вирус — частица, которая размножается только внутри чужих клеток. Антибиотики действуют на бактерии, но не на вирусы."),
    (r"сколько\s+калорий\s+в\s+яблоке", "В среднем яблоке около восьмидесяти пяти калорий."),
    (r"как\s+приготовить\s+яичницу", "Разогрей сковороду с каплей масла, разбей яйца, посоли и жарь две-три минуты, пока белок не схватится."),
    (r"как\s+сварить\s+яйцо|как\s+варить\s+яйца", "Опусти яйцо в кипяток: всмятку три-четыре минуты, в мешочек пять-шесть, вкрутую около девяти-десяти."),
    (r"как\s+сварить\s+гречку|как\s+варить\s+гречку", "Одна часть крупы на две части воды, посоли, вари на малом огне с крышкой около пятнадцати-двадцати минут."),
    (r"как\s+сварить\s+рис|как\s+варить\s+рис", "Промой рис, залей водой в пропорции один к двум, вари под крышкой около пятнадцати минут на малом огне."),
    (r"как\s+завязать\s+галстук", "Самый простой узел: широкий конец длиннее узкого, оберни его вокруг узкого, пропусти под горловину сверху и затяни в петлю."),
    (r"как\s+научиться\s+программировать", "Выбери язык, например питон, и каждый день решай небольшие задачи. Лучше всего учиться на своих проектах: бот, игра, сайт."),
    (r"как\s+быстро\s+выучить\s+английский|как\s+выучить\s+английский", "Помогают три вещи: двадцать минут каждый день, слова в контексте и разговор вслух. Фильмы с субтитрами тоже работают."),
    (r"как\s+заработать\s+деньги", "Быстрых способов нет. Надёжнее всего развивать навык, за который платят: программирование, монтаж, дизайн, тексты, а потом искать заказы."),
    (r"как\s+перестать\s+откладывать\s+дела|как\s+победить\s+лень", "Разбей задачу на десятиминутные шаги и начни с самого лёгкого. Я могу поставить таймер."),
    (r"как\s+(?:быстро\s+)?уснуть|как\s+быстро\s+заснуть", "Проветри комнату, убери экраны за полчаса до сна и подыши: вдох на четыре счёта, выдох на шесть."),
    (r"как\s+похудеть", "Тут помогают умеренный дефицит калорий, больше движения и сон. Для личного плана лучше спросить врача или диетолога."),
]
JOKE_ADVICE = ["Начни день со стакана воды и пяти минут тишины.", "Если задача кажется огромной, начни с десяти минут: дальше пойдёт легче.",
               "Раз в час вставай, разминайся и смотри вдаль: глаза и спина скажут спасибо.", "Не откладывай мелочи, которые занимают меньше двух минут.",
               "Записывай мысли: голова освободится для главного.", "Сон важнее ночной доработки. Утро всё равно умнее вечера.",
               "Хвали себя за маленькие шаги, они складываются в большие результаты."]
CHALLENGES = ["Задание: выпей стакан воды и сделай десять приседаний. Таймер поставить?", "Задание: напиши одному близкому человеку тёплое сообщение прямо сейчас.",
              "Задание: за десять минут убери один уголок на столе. Поставить таймер?", "Задание: выучи пять новых английских слов сегодня.",
              "Задание: пройдись пять минут без телефона.", "Задание: сделай одну дело, которое откладывал больше недели."]
POEMS = ["Часы идут, и дни бегут, а мы шагаем налегке. Пусть будет ясным каждый путь и солнце светит вдалеке.",
         "Маленький шарик живёт на экране, слушает тихо, ответит заране. Скажешь команду, и вмиг он готов: у него нет ни устали, ни слов лишних.",
         "Ночь укрыла город тишиной, звёзды зажигают огоньки. Спи спокойно, мир пока такой, а утром будут новые дела."]
TALES = ["Жил-был маленький робот по имени Мимик. Он умел открывать окна, но мечтал открыть настоящее окно в мир. Однажды он научился слушать по-настоящему, и друзья стали рассказывать ему свои истории. С тех пор у Мимика всегда было много слов и много тепла.",
         "В одном далёком компьютере жил огонёк. Он освещал папки и файлы, и никто не терялся в темноте. Когда хозяин уставал, огонёк тихонько гас, а утром включался снова. Так они и дружили много лет."]
QUIZ = [("Какая планета ближе всего к Солнцу?", r"меркур", "Меркурий"), ("Сколько ног у паука?", r"восемь|8", "восемь"), ("Как называется столица Японии?", r"токио", "Токио"),
        ("Какой газ мы вдыхаем, чтобы жить?", r"кислород", "кислород"), ("Сколько цветов у радуги?", r"сем[ьи]|7", "семь"), ("Кто написал Евгения Онегина?", r"пушкин", "Пушкин"),
        ("Самый большой океан на Земле?", r"тих", "Тихий"), ("Сколько дней в високосном году?", r"триста\s+шестьдесят\s+шесть|366", "триста шестьдесят шесть"),
        ("Как называется наша галактика?", r"млечн", "Млечный Путь"), ("Какой металл жидкий при комнатной температуре?", r"ртут", "ртуть"),
        ("Сколько клавиш на стандартном пианино?", r"восемьдесят\s+восемь|88", "восемьдесят восемь"), ("Столица Италии?", r"рим", "Рим"),
        ("Какая птица не умеет летать и живёт в Антарктиде?", r"пингвин", "пингвин"), ("Сколько секунд в минуте?", r"шестьдесят|60", "шестьдесят"),
        ("Какой язык программирования назван в честь змеи?", r"пайтон|питон|python", "Питон")]
SEASON_DAYS = {"нового года": (12, 31), "новый год": (12, 31)}


def _days_until(month, day):
    today = datetime.date.today()
    target = datetime.date(today.year, month, day)
    if target < today:
        target = datetime.date(today.year + 1, month, day)
    return (target - today).days


def _fun_handler(self, t, raw):
    # --- игра «угадай число» ---
    g = getattr(self, "guess", None)
    if (g or getattr(self, "quiz", None)) and re.match(r"^(?:напомни|поставь|включи|открой|запусти|найди|покажи|выключи|закрой|сделай|переведи|скажи|расскажи|посчитай|сколько|какой|какая|что|кто|как|переключи|сверни|разверни|дай|прочитай)\b", t) and len(t.split()) >= 2:
        self.guess = self.quiz = None                                # человек занялся другим - игру бросаем, а не принимаем команду за ответ
        g = None
    if g and time.time() - g[2] > 600:
        g = self.guess = None                                       # игра забыта через десять минут
    if g:
        if re.search(r"сдаюсь|не\s+знаю|надоело", t):
            self.guess = None
            return "Было загадано %d. Сыграем ещё? Скажи «загадай число»." % g[0]
        n = spoken_int(t)
        if n is not None:
            tries = g[1] + 1
            if n == g[0]:
                self.guess = None
                return "Угадал за %d %s! Молодец." % (tries, plural(tries, ("попытку", "попытки", "попыток")))
            self.guess = (g[0], tries, g[2])
            return "Больше." if n < g[0] else "Меньше."
    if re.search(r"угадай\s+(?:загаданн\w+|что\s+я\s+загадал)", t):
        return "Угадывать мысли не умею. Давай наоборот: скажи «загадай число», и угадывать будешь ты."
    m = re.search(r"загадай\s+число(?:\s+от\s+(.+?)\s+до\s+(.+))?$", t)
    if m:
        lo, hi = (spoken_int(m.group(1)) if m.group(1) else 1), (spoken_int(m.group(2)) if m.group(2) else 10)
        lo, hi = (1 if lo is None else lo), (10 if hi is None else hi)
        if hi <= lo:
            lo, hi = 1, 10
        self.quiz = None
        self.guess = (random.randint(lo, hi), 0, time.time())
        return "Загадал число от %d до %d. Угадывай, а я подскажу «больше» или «меньше»." % (lo, hi)
    # --- викторина ---
    q = getattr(self, "quiz", None)
    if q:
        self.quiz = None
        if re.search(r"не\s+знаю|сдаюсь|пропусти|дальше", t):
            return "Ответ: %s. Хочешь ещё вопрос? Скажи «задай вопрос»." % q[1]
        if re.search(q[0], t):
            return "Верно! Скажи «задай вопрос», если хочешь ещё."
        return "Не совсем. Правильный ответ: %s. Ещё вопрос?" % q[1]
    if re.search(r"задай\s+(?:мне\s+)?(?:вопрос|загадку)|викторин\w+|проведи\s+викторину|давай\s+викторину", t) and not re.search(r"загадк", t):
        item = random.choice(QUIZ)
        self.guess = None
        self.quiz = (item[1], item[2])
        return item[0]
    if re.search(r"дай\s+(?:мне\s+)?совет|посоветуй\s+что\s+нибудь|скажи\s+совет|совет\s+дня", t):
        return random.choice(JOKE_ADVICE)
    if re.search(r"дай\s+(?:мне\s+)?(?:задание|челлендж|вызов)|задание\s+на\s+(?:день|сегодня)", t):
        return random.choice(CHALLENGES)
    if re.search(r"(?:расскажи|прочитай|скажи)\s+(?:мне\s+)?(?:какой\s+нибудь\s+)?(?:стишок|стих|стихотворение)", t):
        return random.choice(POEMS)
    if re.search(r"(?:расскажи|прочитай)\s+(?:мне\s+)?(?:сказку|историю|байку)|сказку\s+на\s+ночь", t):
        return random.choice(TALES)
    if re.search(r"как\s+тебя\s+(?:создали|сделали|написали|придумали)|кто\s+тебя\s+(?:создал|сделал|написал|придумал)", t):
        return "Меня собрали на Питоне специально для тебя: слушаю через распознавание речи, а голос мне даёт нейросеть Майкрософт."
    # --- даты ---
    now = datetime.datetime.now()
    if re.search(r"какой\s+(?:сейчас\s+|сегодня\s+)?месяц|какой\s+месяц\s+сейчас", t):
        return "Сейчас %s." % ("январь февраль март апрель май июнь июль август сентябрь октябрь ноябрь декабрь".split()[now.month - 1])
    if re.search(r"какой\s+(?:сейчас\s+|сегодня\s+)?год|какой\s+год\s+сейчас", t):
        return "Сейчас %d год." % now.year
    m = re.search(r"сколько\s+(?:дней|осталось)\s+(?:до|дней\s+до)\s+(нового\s+года|новый\s+год|выходных|выходные|пятницы|субботы|воскресенья|лета|осени|зимы|весны)", t)
    if not m:
        m = re.search(r"сколько\s+(?:осталось\s+)?дней\s+до\s+(нового\s+года|выходных|пятницы|субботы|воскресенья|лета|осени|зимы|весны)", t)
    if m:
        w = m.group(1)
        if "год" in w:
            d = _days_until(12, 31) + 1 if (now.month, now.day) != (12, 31) else 1
        elif "выходн" in w or "суббот" in w:
            d = (5 - now.weekday()) % 7 or 7
        elif "пятниц" in w:
            d = (4 - now.weekday()) % 7 or 7
        elif "воскресен" in w:
            d = (6 - now.weekday()) % 7 or 7
        else:
            month = {"лета": 6, "осени": 9, "зимы": 12, "весны": 3}[w]
            d = _days_until(month, 1)
        return "До %s %d %s." % (w, d, plural(d, ("день", "дня", "дней")))
    if re.search(r"какой\s+сегодня\s+праздник|что\s+за\s+праздник", t):
        hol = {(1, 1): "Новый год", (1, 7): "Рождество", (2, 23): "День защитника Отечества", (3, 8): "Международный женский день", (5, 1): "Праздник весны и труда",
               (5, 9): "День Победы", (6, 12): "День России", (11, 4): "День народного единства", (12, 31): "канун Нового года", (2, 14): "День святого Валентина",
               (4, 12): "День космонавтики", (9, 1): "День знаний"}.get((now.month, now.day))
        return ("Сегодня %s." % hol) if hol else "Из крупных государственных праздников сегодня ничего нет."
    # --- рассвет, закат, луна ---
    if re.search(r"когда\s+(?:будет\s+)?(?:рассвет|закат|восход|заходит\s+солнце|восходит\s+солнце)|во\s+сколько\s+(?:рассвет|закат|восход)|фаза\s+луны|какая\s+сегодня\s+луна", t):
        try:
            a = http_json("https://wttr.in/?format=j1&lang=ru", timeout=9)["weather"][0]["astronomy"][0]

            def h24(x):
                dt = datetime.datetime.strptime(x.strip(), "%I:%M %p")
                return "%d:%02d" % (dt.hour, dt.minute)
            if re.search(r"луна|луны", t):
                return "Луна: %s, освещённость около %s процентов." % (a.get("moon_phase", "").lower(), a.get("moon_illumination", ""))
            if re.search(r"закат|заходит", t):
                return "Закат сегодня в %s." % h24(a["sunset"])
            return "Рассвет сегодня в %s, закат в %s." % (h24(a["sunrise"]), h24(a["sunset"]))
        except Exception as e:
            log("астрономия: %s" % e)
            return "Не получилось узнать: нет связи с сервисом погоды."
    # --- что играет ---
    if re.search(r"что\s+(?:сейчас\s+)?(?:играет|звучит)|что\s+это\s+за\s+(?:песня|трек|музыка)|кто\s+(?:сейчас\s+)?поёт|кто\s+поет|как\s+называется\s+(?:эта\s+)?(?:песня|трек)", t):
        mp = self.music
        if mp.state == "playing" and 0 <= mp.index < len(mp.lib):
            item = mp.lib[mp.index]
            return "Играет: %s." % MusicPlayer.title_of(item["path"] if isinstance(item, dict) else item)
        found = find_user_window()
        if found and re.search(r"youtube|ютуб|spotify|яндекс\s*музык|soundcloud", found[1], re.I):
            title = re.sub(r"\s*[-–—]\s*(?:YouTube(?:\s+Music)?|Spotify|Яндекс\s*Музыка|SoundCloud).*$", "", found[1], flags=re.I)
            title = re.sub(r"^\(\d+\)\s*", "", title).strip()
            if title:
                return "Сейчас играет: %s." % title
        return "Сейчас ничего не играет."
    # --- поиск файлов ---
    m = re.match(r"^найди\s+(?:мне\s+)?(?:файл|папку|документ|файлы)\s+(.+)$", t)
    if m:
        os.startfile("search-ms:displayname=Результаты&query=" + urllib.parse.quote(m.group(1)))
        return "Ищу в проводнике: %s." % m.group(1)
    # --- ютуб: комментарии, история ---
    if re.search(r"пролистай\s+комментари\w+|листай\s+комментари\w+|покажи\s+больше\s+комментариев", t):
        _wheel(-8)
        return "Листаю комментарии."
    if re.fullmatch(r"очисти\s+историю(?:\s+браузера)?|удали\s+историю\s+браузера", t):
        key_combo("CTRL", "SHIFT", "DELETE")
        return "Открыл окно очистки истории: выбери, что удалить, и подтверди."
    # --- справочные факты без интернета ---
    for pat, ans in FACTS_QA:
        if re.search(pat, t):
            return ans
    return None


Assistant.h_fun = _fun_handler
CHAT_EXTRA6 = [
    (r"^(?:посоветуй|подскажи)\s+что\s+нибудь$|^дай\s+идею$|придумай\s+(?:что\s+нибудь|мне\s+занятие)",
     ["Могу посоветовать фильм, игру, книгу или музыку. Что нужно? Или попробуй задание: скажи «дай задание».", "Попробуй сыграть: скажи «загадай число» или «задай вопрос»."]),
]
CHAT_TABLE[0:0] = CHAT_EXTRA6


# ======================================================================
#  Новости, почта, документы, загрузки, вкладки, вопросы по заметкам
# ======================================================================
NEWS_TOPICS = [(r"технолог\w*|гаджет\w*|\bit\b|айти|компьютер\w*", "технологии"), (r"спорт\w*|футбол\w*|хоккей\w*|матч\w*", "спорт"),
               (r"экономик\w*|финанс\w*|рубл\w*|бизнес\w*", "экономика"), (r"наук\w*|космос\w*", "наука"), (r"игр\w*|геймин\w*", "видеоигры"),
               (r"кино\w*|фильм\w*|сериал\w*", "кино"), (r"мир[еа]?\b|международн\w*|за\s+рубежом", "мир"), (r"росси\w*|страна|стране", "россия"),
               (r"политик\w*", "политика")]


def news_text(topic=None, count=4):
    """Заголовки из Google Новостей (RSS): главное или по теме."""
    import xml.etree.ElementTree as ET
    if topic:
        url = "https://news.google.com/rss/search?q=%s&hl=ru&gl=RU&ceid=RU:ru" % urllib.parse.quote(topic)
    else:
        url = "https://news.google.com/rss?hl=ru&gl=RU&ceid=RU:ru"
    req = urllib.request.Request(url, headers={"User-Agent": BROWSER_UA})
    with urllib.request.urlopen(req, timeout=9) as r:
        root = ET.fromstring(r.read())
    titles = []
    for item in root.iter("item"):
        title = re.sub(r"\s+[-–—]\s+[^-–—]{2,40}$", "", (item.findtext("title") or "").strip())
        if title and title not in titles:
            titles.append(title)
        if len(titles) >= count:
            break
    if not titles:
        return None
    head = ("Новости по теме «%s»: " % topic) if topic else "Главное сейчас: "
    return head + " ".join("%d. %s." % (i + 1, t.rstrip(".")) for i, t in enumerate(titles))


def _ctrl3_handler(self, t, raw):
    # --- заметки: вопросы по смыслу ---
    notes = load_notes()
    if notes and re.search(r"что\s+я\s+(?:просил\s+(?:тебя\s+)?запомнить|записывал\w*|записал\w*)|что\s+ты\s+запомнил\w*|что\s+я\s+тебе\s+диктовал\w*", t):
        return self.read_notes(notes, t)
    if notes:
        m = re.match(r"^(?:где|когда|какой|какая|какое|какие|сколько|что\s+с)\s+(?:у\s+меня\s+)?(?:мо[йяеи]\w*\s+)?(.+)$", t)
        if m:
            stop = {"где", "мои", "мой", "моя", "мое", "лежат", "лежит", "находится", "находятся", "сейчас", "у", "меня", "это", "был", "была", "были", "будет"}
            stems = [w[:5] for w in re.findall(r"[а-я]{4,}", m.group(1)) if w not in stop]
            for n in reversed(notes):
                low = n["text"].lower().replace("ё", "е")
                if stems and any(st in low for st in stems):
                    return "Ты записывал: %s" % n["text"]
    # --- музыка: выключить повтор ---
    if re.search(r"(?:выключи|отключи|убери|сними)\s+(?:режим\s+)?повтор\w*|без\s+повтора", t):
        self.music.repeat_one = False
        return "Повтор выключен."
    # --- новости ---
    if re.search(r"новост\w+|что\s+нового\s+в\s+мире|что\s+происходит\s+в\s+мире|какие\s+события", t) and \
            re.search(r"расскажи|какие|что|скажи|покажи|прочитай|дай|^новост\w*|новост\w+$|свежие", t) and not re.search(r"найди|открой|включи", t):
        topic = next((name for pat, name in NEWS_TOPICS if re.search(pat, t)), None)
        try:
            text_ = news_text(topic)
        except Exception as e:
            log("новости: %s" % e)
            return "Не получилось загрузить новости: нет связи."
        return text_ or "Новостей по этой теме не нашёл."
    # --- спорт: результаты в гугле ---
    m = re.search(r"какой\s+счет|результат\w*\s+(?:вчерашн\w+\s+|сегодняшн\w+\s+)?(?:матч\w*|игр\w*)|кто\s+выиграл|когда\s+(?:следующий\s+)?матч|расписание\s+матч\w*|турнирная\s+таблица", t)
    if m:
        open_url(google_url(t))
        return "Открыл результаты в гугле: там самая свежая таблица."
    # --- расписание и дела ---
    if re.search(r"что\s+у\s+меня\s+(?:сегодня|завтра|на\s+неделе)|есть\s+ли\s+(?:у\s+меня\s+)?дела|расписание\s+на\s+(?:сегодня|завтра|неделю)|мои\s+планы|что\s+по\s+планам", t):
        parts = []
        rem = self.timers.remaining()
        if rem:
            parts.append("таймеров: %d" % len(rem))
        if getattr(self, "alarms", None) and self.alarms.items:
            parts.append("будильников: %d" % len(self.alarms.items))
        open_url("https://calendar.google.com")
        return ("Открыл календарь. Ещё у меня есть %s." % ", ".join(parts)) if parts else "Открыл календарь: там все твои события."
    if re.search(r"(?:добавь|создай|запиши)\s+(?:новое\s+)?(?:событие|встречу|мероприятие)(?:\s+в\s+календар\w+)?", t):
        open_url("https://calendar.google.com/calendar/r/eventedit")
        return "Открыл создание события в календаре."
    # --- почта ---
    if re.search(r"проверь\s+(?:мою\s+)?почту|есть\s+ли\s+(?:новые\s+)?письма|новые\s+письма|что\s+на\s+почте", t):
        open_url("https://mail.google.com/mail/u/0/#inbox")
        return "Открыл почту: посмотри новые письма."
    if re.search(r"напиши\s+(?:новое\s+)?письмо|новое\s+письмо|создай\s+письмо|отправь\s+письмо", t):
        open_url("https://mail.google.com/mail/?view=cm&fs=1")
        return "Открыл новое письмо."
    # --- новые документы в облаке ---
    m = re.search(r"создай\s+(?:новый\s+|новую\s+)?(документ|таблицу|презентацию|форму|опрос|встречу)(?:\s+в\s+(?:гугл|google)\w*\s*\w*)?", t)
    if m and not re.search(r"ворд|эксель|excel|word|папк|файл|зип|архив|html|питон", t):
        kind = {"документ": ("docs.new", "документ"), "таблицу": ("sheets.new", "таблицу"), "презентацию": ("slides.new", "презентацию"),
                "форму": ("forms.new", "форму"), "опрос": ("forms.new", "опрос"), "встречу": ("meet.new", "встречу")}[m.group(1)]
        open_url("https://" + kind[0])
        return "Создаю %s в гугле." % kind[1]
    # --- проект и сохранение ---
    if re.fullmatch(r"сохрани\s+(?:этот\s+)?проект", t):
        key_combo("CTRL", "S")
        return "Сохраняю."
    if re.fullmatch(r"создай\s+(?:новый\s+)?проект", t):
        return "Скажи, какой: например «создай зип с названием моя игра», а внутри «создай html, js и css»."
    # --- установки и загрузки ---
    m = re.match(r"^(?:установи|поставь|инсталлируй)\s+(?:мне\s+)?(?:программу\s+|приложение\s+)?(.+)$", t)
    if m and re.search(r"программ|приложени|установи", t) and not re.search(r"таймер|будильник|громкост|яркост|музык|песн|трек|на\s+паузу|тему|обои", m.group(1)):
        name = m.group(1).strip()
        if name in ("программу", "приложение", "это", "что-нибудь", "что нибудь"):
            return "Скажи название, какую программу установить."
        os.startfile("ms-windows-store://search/?query=" + urllib.parse.quote(name))
        return "Ищу «%s» в магазине Майкрософт." % name
    m = re.match(r"^скачай\s+(?:мне\s+)?(.+)$", t)
    if m:
        what = m.group(1).strip()
        if what in ("программу", "приложение", "файл", "видео", "музыку", "игру", "фильм", "картинку", "книгу", "это"):
            return "Скажи, что именно скачать: название программы или игры. Я найду официальный сайт."
        if re.search(r"ссылк", what):
            return "Открой ссылку в браузере, и скачивание начнётся там. Могу открыть адрес: скажи «открой сайт» и название."
        open_url(google_url(what + " скачать официальный сайт"))
        return "Ищу официальный сайт, откуда скачать: %s." % what
    if re.fullmatch(r"очисти\s+(?:куки|cookies?|кэш\s+браузера|данные\s+браузера)", t):
        key_combo("CTRL", "SHIFT", "DELETE")
        return "Открыл очистку данных браузера: выбери, что удалить."
    # --- вкладки и страница ---
    ords = {"первую": 1, "вторую": 2, "третью": 3, "четвертую": 4, "пятую": 5, "шестую": 6, "седьмую": 7, "восьмую": 8, "последнюю": 9}
    m = re.search(r"(?:перейди|вернись|переключись|открой|покажи)\s+(?:на\s+|к\s+)?(первую|вторую|третью|четвертую|пятую|шестую|седьмую|восьмую|последнюю)\s+вкладк", t)
    if m:
        key_combo("CTRL", str(ords[m.group(1)]))
        return "Перешёл на %s вкладку." % m.group(1)
    if re.fullmatch(r"вернись\s+к\s+первой\s+вкладке|на\s+первую\s+вкладку", t):
        key_combo("CTRL", "1")
        return "Перешёл на первую вкладку."
    if re.fullmatch(r"выдели\s+(?:весь\s+)?текст|выдели\s+вс[её]\s+на\s+странице", t):
        key_combo("CTRL", "A")
        return "Выделил всё."
    if re.search(r"скопируй\s+(?:всю\s+|эту\s+|открытую\s+)?страниц\w*|скопируй\s+(?:весь\s+)?текст\s+(?:страницы|на\s+странице|с\s+(?:этой\s+)?страницы)|скопируй\s+весь\s+текст|копируй\s+(?:всю\s+)?страниц\w*", t) \
            and not re.search(r"адрес|ссылк", t):
        n, info = copy_page_text()
        if n:
            return "Скопировал текст страницы: %d %s. Он в буфере обмена." % (n, plural(n, ("символ", "символа", "символов")))
        return info
    if re.fullmatch(r"скопируй(?:\s+(?:это|выделенное|выделенный\s+текст|текст))?", t):
        got = clip_probe(lambda: key_combo("CTRL", "C"))
        if got:
            return "Скопировал: %d %s." % (len(got), plural(len(got), ("символ", "символа", "символов")))
        return "Ничего не скопировалось: сначала выдели текст."
    if re.search(r"поделись\s+страницей|скопируй\s+(?:адрес|ссылку)(?:\s+страницы)?|скопируй\s+ссылку\s+на\s+страницу", t):
        key_combo("CTRL", "L")
        time.sleep(0.2)
        key_combo("CTRL", "C")
        key_combo("ESC")
        return "Скопировал адрес страницы. Вставь его туда, куда нужно."
    if re.search(r"сфотографируй\s+(?:страницу|экран)|сделай\s+фото\s+(?:страницы|экрана)", t):
        return self._dispatch("сделай скриншот", "сделай скриншот")
    if re.search(r"прочитай\s+(?:мне\s+)?(?:эту\s+)?страниц\w*(?:\s+вслух)?|прочитай\s+вслух", t) and not re.search(r"замет(?:к|ок)", t):
        found = find_user_window()
        if found and re.search(r"edge", found[1], re.I):
            key_combo("CTRL", "SHIFT", "U")
            return "Включаю чтение вслух в браузере."
        n, info = copy_page_text()
        if not n:
            return info
        return "Читаю начало страницы. " + re.sub(r"\s+", " ", info)[:600]
    return None


Assistant.h_ctrl3 = _ctrl3_handler


# ======================================================================
#  Помощь по неполадкам, справка по командам, ещё общения
# ======================================================================
HELP_TEXTS = [
    "Вот что я умею. Программы и сайты: «открой Хром», «запусти Дискорд», «открой настройки звука». Игры: «запусти Террарию». Музыка: «включи рок на ютуб мьюзик». Браузер: «переведи страницу», «покажи, как выглядит верити». Ещё таймеры, будильники, заметки, напоминания и вопросы.",
    "Могу управлять громкостью и яркостью, окнами и мышью, делать скриншоты, искать файлы и ответы, считать, называть новости и погоду. Для паузы скажи «щас подумаю», я помолчу.",
    "Примеры: «поставь таймер на десять минут», «напомни через час позвонить», «найди в интернете рецепт борща», «загадай число», «расскажи новости». Спрашивай про любую категорию.",
]
CHAT_EXTRA8 = [
    (r"^ты\s+(?:очень\s+)?(?:красивый|милый|классный|хороший|добрый|прикольный|няшный|симпатичный)$",
     ["Спасибо, мне приятно, {name}.", "Благодарю! Ты тоже молодец."]),
    (r"^(?:не\s+за\s+что|пожалуйста|обращайся|без\s+проблем|не\s+стоит\s+благодарности|да\s+не\s+за\s+что)$",
     ["Всегда рад помочь.", "Обращайся в любое время."]),
    (r"^(?:прости(?:\s+меня|\s+пожалуйста)?|я\s+не\s+хотел\w*|я\s+погорячил\w+|(?:давай\s+)?мириться|помиримся|я\s+был\s+не\s+прав|я\s+виноват)$",
     ["Всё в порядке, я не обижаюсь. Продолжим?", "Не переживай, {name}. Забыли и работаем дальше."]),
    (r"мне\s+(?:очень\s+|так\s+|вообще\s+|что\s+то\s+)?(?:грустно|тоскливо|тяжело|печально|одиноко\s+и\s+грустно)",
     ["Мне жаль, {name}. Хочешь рассказать, что случилось? Я послушаю. Или включить что-нибудь спокойное?", "Бывают такие дни. Побудь со мной, расскажи, что на душе."]),
    (r"у\s+меня\s+(?:высокая\s+)?температур\w+|меня\s+(?:знобит|тошнит|лихорадит)|я\s+простудил\w+",
     ["Береги себя: больше отдыхай и пей тёплое. Если температура высокая или не спадает, лучше вызвать врача. Я не врач и диагнозы ставить не могу."]),
    (r"я\s+не\s+выспал\w+|не\s+выспал\w+|плохо\s+спал\w*",
     ["Тогда сегодня поберегись: меньше нагрузки, больше воды и прогулка на свежем воздухе. Могу поставить таймер на отдых."]),
    (r"^я\s+(?:очень\s+)?(?:голодный|голодная|проголодался|проголодалась)$|хочется\s+есть",
     ["Тогда самое время перекусить. Могу поставить таймер, чтобы не забыть вернуться к делам."]),
    (r"^я\s+(?:на\s+улице|в\s+дороге|в\s+пути|в\s+метро|в\s+автобусе|в\s+машине|на\s+работе|в\s+школе|в\s+универе)$",
     ["Понял. Береги себя в дороге, {name}.", "Хорошо. Если нужен прогноз погоды или маршрут, скажи."]),
    (r"^ты\s+(?:мальчик|парень|девочка|девушка|мужчина|женщина)(?:\s+или\s+\w+)?$|какого\s+ты\s+пола",
     ["Я программа, у меня нет пола. Голос у меня мужской, а характер как у хорошего помощника."]),
    (r"^(?:правда|серьёзно|серьезно|да\s+ладно|не\s+может\s+быть|неужели|точно|ты\s+уверен|ты\s+уверена|в\s+самом\s+деле)\??$",
     ["Да, насколько мне известно. Могу проверить в интернете, если сомневаешься.", "Я стараюсь отвечать честно. Если хочешь, найду подтверждение."]),
    (r"^(?:как\s+это|что\s+это|что\s+это\s+значит|это\s+как|это\s+что)\??$",
     ["Уточни, о чём речь, и я объясню.", "Скажи подробнее, что именно, и я попробую ответить."]),
    (r"что\s+такое\s+мимик|кто\s+такой\s+мимик|что\s+значит\s+мимик|^(?:что\s+такое|кто\s+такой|что\s+значит)$",
     ["Мимик — это я, голосовой помощник для твоего компьютера: слушаю, открываю программы, ищу ответы и не обижаюсь."]),
    (r"^(?:что\s+ты\s+можешь|что\s+тебе\s+можно\s+(?:сказать|говорить)|список\s+команд|примеры\s+команд|какие\s+(?:у\s+тебя\s+)?(?:есть\s+)?команды|помощь|справка|команды)$",
     HELP_TEXTS),
]
CHAT_TABLE[0:0] = CHAT_EXTRA8
CHAT_TABLE[:] = [(e[0].replace("ё", "е"),) + tuple(e[1:]) for e in CHAT_TABLE]


def _trouble_handler(self, t, raw):
    if not re.search(r"не\s+работает|не\s+включается|не\s+запускается|пропал\w*|нет\s+(?:звука|интернета|сети|картинки)|тормоз\w*|завис\w*|глючит|лагает|медленно|как\s+(?:узнать|подключить|записать|поменять|сменить|удалить|закрыть|ускорить|освободить)", t):
        return None
    # --- интернет ---
    if re.search(r"интернет|вай\s*фай|wi\s*fi|сеть|ютуб|youtube|сайт\w*\s+не\s+открыва|не\s+грузит", t) and not re.search(r"пароль", t):
        res = self._dispatch("проверь интернет", "проверь интернет") if hasattr(self, "_dispatch") else None
        tip = " Если не помогло, перезагрузи роутер: выключи его на минуту. Могу выключить и включить вай-фай: скажи «выключи вай фай»."
        return (res + tip) if res else "Проверь кабель или вай-фай и перезагрузи роутер." + tip
    # --- звук ---
    if re.search(r"звук|динамик|колонк|наушник", t) and re.search(r"пропал|нет|не\s+работает|не\s+играет|не\s+слышно", t):
        state = com_volume(lambda ev: (ev.GetMute(), int(round(ev.GetMasterVolumeLevelScalar() * 100))))
        if state and state[1][0]:
            com_volume(lambda ev: ev.SetMute(0, None))
            return "Звук был выключен. Включил его."
        if state and state[1][1] < 5:
            com_volume(lambda ev: ev.SetMasterVolumeLevelScalar(0.4, None))
            return "Громкость была почти на нуле. Поставил сорок процентов."
        os.startfile("ms-settings:sound")
        return "Открыл настройки звука: проверь, выбрано ли нужное устройство вывода."
    if re.search(r"микрофон", t):
        os.startfile("ms-settings:privacy-microphone")
        return "Открыл настройки микрофона: проверь, что доступ разрешён программам, и выбрано правильное устройство."
    if re.search(r"камер", t):
        os.startfile("ms-settings:privacy-webcam")
        return "Открыл настройки камеры: проверь, что доступ разрешён."
    if re.search(r"принтер", t):
        os.startfile("ms-settings:printers")
        return "Открыл настройки принтеров: проверь питание, кабель и очередь печати."
    if re.search(r"тормоз|медленно|лагает|завис|глючит", t):
        out = _ps_info("Get-Process | Where-Object { $_.ProcessName -notin 'Idle','System','Memory Compression' } | Sort-Object WorkingSet -Descending | "
                       "Select-Object -First 3 | ForEach-Object { $_.ProcessName + ' ' + [int]($_.WorkingSet/1MB) + ' мегабайт' }")
        os.startfile("taskmgr.exe") if re.search(r"компьютер|систем|винд", t) else None
        tail = " Закрой лишнее и проверь автозагрузку: скажи «открой настройки автозагрузки»."
        if out:
            return "Больше всего памяти занимают: %s.%s" % ("; ".join(out.splitlines()), tail)
        return "Закрой лишние программы и вкладки, проверь автозагрузку." + tail
    # --- как сделать ---
    if re.search(r"пароль\s+(?:от|к)\s+(?:вай\s*фай|wi\s*fi|сети|вайфая)|пароль\s+вай\s*фай", t):
        out = _ps_info("$s=(netsh wlan show interfaces | Select-String '^\\s*SSID\\s*:\\s*(.+)$' | Select-Object -First 1).Matches[0].Groups[1].Value.Trim(); "
                       "$k=(netsh wlan show profile name=\"$s\" key=clear | Select-String '(?:Key Content|Содержимое ключа)\\s*:\\s*(.+)$' | Select-Object -First 1).Matches[0].Groups[1].Value.Trim(); "
                       "if ($k) { Set-Clipboard $k; 'ok|' + $s } else { 'none' }")
        if out.startswith("ok|"):
            return "Пароль от сети %s скопирован в буфер обмена, вслух не называю. Вставь его туда, куда нужно." % out[3:]
        return "Не получилось узнать пароль: нужна подключённая сеть вай-фай."
    if re.search(r"подключить\s+(?:наушники|блютуз|bluetooth|колонку|беспроводные)", t):
        os.startfile("ms-settings:bluetooth")
        return "Открыл настройки блютуза: включи наушники в режим сопряжения и выбери их в списке."
    if re.search(r"записать\s+экран", t):
        return "Скажи «начни запись», и я начну записывать экран, а «останови запись» завершит."
    if re.search(r"(?:поменять|сменить)\s+(?:обои|фон)", t):
        os.startfile("ms-settings:personalization-background")
        return "Открыл настройки фона: выбери картинку."
    if re.search(r"сменить\s+язык|поменять\s+язык", t):
        key_combo("WIN", "SPACE")
        return "Переключил раскладку клавиатуры."
    if re.search(r"удалить\s+программу", t):
        os.startfile("appwiz.cpl")
        return "Открыл список программ: выбери нужную и нажми «Удалить»."
    if re.search(r"закрыть\s+программу", t):
        return "Скажи «закрой» и название, например «закрой Хром», либо «закрой окно»."
    if re.search(r"ускорить\s+компьютер", t):
        os.startfile("ms-settings:startupapps")
        return "Открыл автозагрузку: отключи лишние программы. Ещё помогает очистка диска и перезагрузка."
    if re.search(r"освободить\s+место", t):
        os.startfile("ms-settings:storagesense")
        return "Открыл контроль памяти: можно удалить временные файлы и корзину."
    return None


Assistant.h_trouble = _trouble_handler


def _again_handler(self, t, raw):
    if re.fullmatch(r"повтори\s+последн\w+(?:\s+команду)?|сделай\s+(?:то\s+же|так\s+же)(?:\s+самое)?|ещ[её]\s+одну|ещ[её]\s+один|ещ[её]\s+одно|а\s+ещ[её]|давай\s+ещ[её]", t):
        if self.last_cmd and self.last_cmd != raw:
            return self._dispatch(norm(self.last_cmd), self.last_cmd) or "Повторять пока нечего."
        return "Повторять пока нечего: скажи, что сделать."
    return None


Assistant.h_again = _again_handler


# ======================================================================
#  Надёжный ввод скриптов через буфер, нейросети, копирование страницы, память о прошлом, музыка
# ======================================================================
def _clip_api():
    import ctypes
    u, k = ctypes.windll.user32, ctypes.windll.kernel32
    u.OpenClipboard.argtypes = [ctypes.c_void_p]
    u.GetClipboardData.restype = ctypes.c_void_p
    u.GetClipboardData.argtypes = [ctypes.c_uint]
    u.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
    k.GlobalAlloc.restype = ctypes.c_void_p
    k.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
    k.GlobalLock.restype = ctypes.c_void_p
    k.GlobalLock.argtypes = [ctypes.c_void_p]
    k.GlobalUnlock.argtypes = [ctypes.c_void_p]
    return ctypes, u, k


def _clip_open(u):
    for _ in range(20):
        if u.OpenClipboard(None):
            return True
        time.sleep(0.05)
    return False


def clip_get():
    """Текст из буфера обмена ('' - буфер без текста, None - не удалось открыть)."""
    try:
        ctypes, u, k = _clip_api()
        if not _clip_open(u):
            return None
        try:
            h = u.GetClipboardData(13)
            if not h:
                return ""
            p = k.GlobalLock(h)
            try:
                return ctypes.wstring_at(p)
            finally:
                k.GlobalUnlock(h)
        finally:
            u.CloseClipboard()
    except Exception as e:
        log("буфер (чтение): %s" % e)
        return None


def clip_set(text):
    try:
        ctypes, u, k = _clip_api()
        data = (text + "\0").encode("utf-16-le")
        h = k.GlobalAlloc(0x0042, len(data))
        p = k.GlobalLock(h)
        ctypes.memmove(p, data, len(data))
        k.GlobalUnlock(h)
        if not _clip_open(u):
            return False
        try:
            u.EmptyClipboard()
            return bool(u.SetClipboardData(13, h))
        finally:
            u.CloseClipboard()
    except Exception as e:
        log("буфер (запись): %s" % e)
        return False


def browser_js(js):
    """Выполняет JavaScript на открытой странице через адресную строку (Хром, Эдж, Яндекс, Опера).
    «javascript:» печатается, а сам скрипт вставляется из буфера: так он не искажается при быстром вводе, и Хром его не вырезает."""
    old = clip_get()
    pasted = clip_set(js)
    window_action("front")
    key_combo("CTRL", "L")
    time.sleep(0.3)
    if pasted:
        type_text("javascript:", pause=0.01)
        time.sleep(0.1)
        key_combo("CTRL", "V")
        time.sleep(0.25)
    else:
        type_text("javascript:" + js, pause=0.004)
        time.sleep(0.15)
    key_combo("ENTER")
    if pasted and old is not None:
        time.sleep(0.6)
        clip_set(old)


def clip_probe(action):
    """Выполняет action() и проверяет, что в буфере появился новый текст. Возвращает его (или None - не вышло)."""
    marker = "__mimic_probe_%d__" % int(time.time() * 1000)
    if not clip_set(marker):
        return None
    action()
    for _ in range(12):
        time.sleep(0.15)
        cur = clip_get()
        if cur and cur != marker:
            return cur
    return None


def html_to_text(html):
    from html.parser import HTMLParser

    class P(HTMLParser):
        def __init__(self):
            super().__init__()
            self.out, self.skip = [], 0

        def handle_starttag(self, tag, attrs):
            if tag in ("script", "style", "noscript", "svg", "head"):
                self.skip += 1
            elif tag in ("p", "br", "div", "li", "h1", "h2", "h3", "h4", "tr", "section", "article"):
                self.out.append("\n")

        def handle_endtag(self, tag):
            if tag in ("script", "style", "noscript", "svg", "head"):
                self.skip = max(0, self.skip - 1)

        def handle_data(self, data):
            if not self.skip and data.strip():
                self.out.append(data.strip() + " ")
    p = P()
    p.feed(html)
    text = "".join(p.out)
    return re.sub(r"\n\s*\n+", "\n", re.sub(r"[ \t]+", " ", text)).strip()


def copy_page_text():
    """Копирует текст открытой страницы и ЧЕСТНО возвращает (число символов, текст) или (0, причина)."""
    found = find_user_window()
    if not found or not BROWSER_TITLE_RX.search(found[1]):
        return 0, "Сейчас открыт не браузер."
    window_action("front")
    # 1. адрес страницы -> скачиваем и вытаскиваем текст (работает для открытых страниц без входа в аккаунт)
    url = clip_probe(lambda: (key_combo("CTRL", "L"), time.sleep(0.2), key_combo("CTRL", "C"), time.sleep(0.15), key_combo("ESC")))
    if url and re.match(r"https?://", url.strip()):
        try:
            req = urllib.request.Request(url.strip(), headers={"User-Agent": BROWSER_UA, "Accept-Language": "ru-RU,ru;q=0.9", "Cookie": YT_COOKIES if "youtube" in url else ""})
            with urllib.request.urlopen(req, timeout=10) as r:
                html = r.read(3000000).decode(r.headers.get_content_charset() or "utf-8", "ignore")
            text = html_to_text(html)
            if len(text) > 200 and clip_set(text):
                return len(text), text
        except Exception as e:
            log("текст страницы по адресу: %s" % e)
    # 2. запасной путь: выделить всё на странице и скопировать. Фокус должен быть на странице, поэтому проверяем результат.
    key_combo("ESC")
    got = clip_probe(lambda: (key_combo("CTRL", "A"), time.sleep(0.15), key_combo("CTRL", "C")))
    if got and not re.match(r"https?://\S+$", got.strip()):
        return len(got), got
    return 0, "Не получилось скопировать: окно браузера не в фокусе или страница не отдаёт текст."


# --- память о том, что играло и о чём говорили ---
def _current_track_title():
    found = find_user_window()
    if not found or not re.search(r"youtube|spotify|яндекс\s*музык|soundcloud", found[1], re.I):
        return None
    title = re.sub(r"\s*[-–—]\s*(?:YouTube(?:\s+Music)?|Spotify|Яндекс\s*Музыка|SoundCloud).*$", "", found[1], flags=re.I)
    title = re.sub(r"^\(\d+\)\s*", "", title).strip()
    return title if title and title.lower() not in ("youtube", "youtube music") else None


def _assistant_record_play(self, svc, q, vid):
    hist = getattr(self, "hist", None)
    if hist is None:
        hist = self.hist = []
    if hist and not hist[-1].get("title"):
        hist[-1]["title"] = _current_track_title()          # название только что звучавшей песни берём из заголовка окна
    hist.append({"svc": svc, "q": q, "id": vid, "title": None, "t": time.time()})
    del hist[:-30]


Assistant.record_play = _assistant_record_play

_orig_handle = Assistant.handle


def _handle_with_memory(self, command):
    reply = _orig_handle(self, command)
    turns = getattr(self, "turns", None)
    if turns is None:
        turns = self.turns = []
    turns.append((command, reply))
    del turns[:-25]
    return reply


Assistant.handle = _handle_with_memory


def _recall_handler(self, t, raw):
    turns = getattr(self, "turns", [])
    prev = list(turns)                                                 # текущий вопрос в память ещё не попал
    # «что я говорил / просил / что ты сказал / о чём говорили»
    if re.search(r"что\s+я\s+(?:только\s+что\s+)?(?:сказал|говорил|просил|спрашивал|хотел)\w*|о\s+ч[её]м\s+мы\s+(?:говорили|болтали|разговаривали)|"
                 r"какая\s+была\s+(?:моя\s+)?(?:предыдущая|прошлая|последняя)\s+(?:команда|фраза|просьба)|что\s+было\s+до\s+этого\s*$|что\s+я\s+тебе\s+говорил", t):
        if not prev:
            return "Мы только начали, я пока ничего не помню в этом разговоре."
        last = prev[-1]
        out = "Ты сказал: «%s». Я ответил: «%s»" % (last[0], last[1][:140])
        if len(prev) > 1 and re.search(r"о\s+ч[её]м|до\s+этого|раньше|в\s+прошлый", t):
            out += ". А перед этим ты просил: «%s»" % prev[-2][0]
        return out
    if re.search(r"что\s+ты\s+(?:только\s+что\s+)?(?:сказал|ответил|говорил)\w*", t) and prev:
        return "Я сказал: «%s»" % prev[-1][1][:300]
    # предыдущая песня: из того, что играл Мимик на ютубе
    hist = getattr(self, "hist", [])
    recent = hist and time.time() - hist[-1]["t"] < 7200 and self.music.state != "playing" and not re.search(r"\b(?:текст|слова)\b", t)
    if recent and re.search(r"предыдущ\w+|прошл\w+|до\s+этого|раньше|перед\s+этой", t) and re.search(r"песн\w*|трек\w*|композици\w*|музык\w*|что\s+играл\w*|что\s+было|(?:какая|какой|какое)\s+(?:была|был|было)|^предыдущ\w+$", t):
        asking = re.search(r"какая|какой|что|как\s+называ|кто|назови|скажи", t) and not re.search(r"включи|поставь|верни|запусти|играй|вруби|давай", t)
        if len(hist) < 2:
            found = find_user_window()
            if not asking and found and re.search(r"youtube", found[1], re.I) and found[2] != "MozillaWindowClass":
                browser_js("var b=document.querySelector('.previous-button,.ytp-prev-button');if(b)b.click()")
                return "Переключаю на предыдущий трек."
            return "Предыдущей песни у меня нет: это первая, что я включал."
        item = hist[-2]
        name = item.get("title") or item["q"]
        if asking:
            return "Предыдущей была: %s." % name
        if item["id"]:
            open_url("%s/watch?v=%s" % ("https://music.youtube.com" if item["svc"] == "ytmusic" else "https://www.youtube.com", item["id"]))
        else:
            open_url(("https://music.youtube.com/search?q=" if item["svc"] == "ytmusic" else "https://www.youtube.com/results?search_query=") + urllib.parse.quote_plus(item["q"]))
        self.site_ctx = (item["svc"], time.time())
        hist[-1], hist[-2] = hist[-2], hist[-1]                       # теперь «предыдущая» - та, что играла секунду назад
        hist[-1]["t"] = time.time()
        if item["svc"] == "ytmusic":
            ytm_autoplay(YTM_PLAY_JS if item["id"] else YTM_SEARCH_JS, item["id"])
        return "Включаю предыдущую: %s." % name
    return None


Assistant.h_recall = _recall_handler

# --- нейросети ---
AI_SITES = [
    ("Клод", r"\bклод\w*|\bклауд\w*|\bклаут\b|\bclaude\b|\bклот\b", "https://claude.ai/new"),
    ("ЧатДжиПиТи", r"чат\s*(?:джи\s*пи\s*т[иы]|джипити|джи\s*пити|джи\s*пт|джпт|жпт|гпт|gpt|джипит\w*|жи\s*пи\s*ти)|chat\s*gpt|chatgpt|чатгпт|чатжпт|\bджипити\b|\bгпт\b|\bgpt\b|опен\s*эй\s*ай|openai", "https://chatgpt.com"),
    ("ДипСик", r"дип\s*сик\w*|дипсик\w*|deep\s*seek|дип\s*сек\w*|дипсик|дипсэк", "https://chat.deepseek.com"),
    ("Грок", r"\bгрок\w*|\bgrok\b|\bгрог\w*|\bграк\b|\bкрок\b|\bгрэк\b", "https://grok.com"),
    ("Джемини", r"джемини|гемини|gemini|джеминай|джемени|джеми\s*най", "https://gemini.google.com"),
    ("Перплексити", r"перплекс\w*|perplexity", "https://www.perplexity.ai"),
    ("Копайлот", r"ко\s*пайлот\w*|copilot|копилот\w*", "https://copilot.microsoft.com"),
    ("Алису", r"\bалис[ауые]\b|яндекс\s+алис\w*|яндекс\s*чат", "https://alice.yandex.ru"),
    ("ГигаЧат", r"гига\s*чат\w*|gigachat|giga\s*chat|сбер\s*гпт", "https://giga.chat"),
    ("Квен", r"\bквен\w*|\bqwen\b|\bкьюен\b", "https://chat.qwen.ai"),
    ("Кими", r"\bкими\b|\bkimi\b|\bкимми\b", "https://www.kimi.com"),
    ("Мистраль", r"мистраль|mistral|ле\s*чат", "https://chat.mistral.ai"),
    ("Мета Эй Ай", r"мета\s*(?:эй\s*ай|ии|ай)|meta\s*ai", "https://www.meta.ai"),
    ("Мидджорни", r"миджорни|мидджорни|мид\s*джорни|midjourney|миджорней", "https://www.midjourney.com"),
    ("Сору", r"\bсора\b|\bsora\b", "https://sora.com"),
    ("Сунно", r"\bсуно\b|\bсуна\b|\bsuno\b", "https://suno.com"),
]
def _ai_handler(self, t, raw):
    if not re.search(OPEN_VERB, t) and len(t.split()) > 2:
        return None
    if re.search(r"нейросет\w*|нейронк\w*|искусственн\w+\s+интеллект\w*|\bии\b|\bai\b|чат\s*бот\w*", t) and re.search(OPEN_VERB, t) and not re.search(r"что\s+такое|расскажи|объясни", t):
        sel = [n for n, pat, _ in AI_SITES if re.search(pat, t)]
        if not sel:
            open_url(AI_SITES[1][2])
            return "Открываю ЧатДжиПиТи. Могу открыть и другие: Клод, Грок, ДипСик, Джемини, Перплексити, скажи название."
    opened = []
    for name, pat, url in AI_SITES:
        if re.search(pat, t):
            opened.append((name, url))
    verb = re.search(OPEN_VERB, t) is not None
    if opened and (verb or (len(t.split()) <= 2 and opened[0][0] in ("Клод", "ЧатДжиПиТи", "ДипСик", "Грок", "Джемини", "Перплексити", "Копайлот"))) \
            and not re.search(r"закрой|выключи|удали", t) and not (re.search(r"найди|поищи|загугли|расскажи|что\s+такое|кто\s+такой", t) and not verb):
        for name, url in opened[:3]:
            open_url(url)
        self.last_app = (opened[0][0], time.time())
        return "Открываю %s." % " и ".join(n for n, _ in opened[:3])
    # на слух название исказилось: сравниваем с похожими
    m = re.match(r"^(?:открой|запусти|зайди\s+в|зайди\s+на)\s+(?:мне\s+)?(?:нейросеть\s+|сайт\s+)?(\w{5,14})$", t)
    if m:
        word = m.group(1)
        names = {"клод": 0, "клауд": 0, "чатгпт": 1, "дипсик": 2, "грок": 3, "джемини": 4, "гемини": 4, "перплексити": 5, "копайлот": 6, "алиса": 7,
                 "гигачат": 8, "квен": 9, "кими": 10, "мистраль": 11, "мидджорни": 13}
        best = max(names, key=lambda k: difflib.SequenceMatcher(None, word, k).ratio())
        if difflib.SequenceMatcher(None, word, best).ratio() >= 0.78 and not any(re.search(p, word) for _, p, _ in APPS):
            name, url = AI_SITES[names[best]][0], AI_SITES[names[best]][2]
            open_url(url)
            return "Открываю %s." % name
    return None


Assistant.h_ai = _ai_handler


# ======================================================================
#  Диалог-переводчик, уточняющие вопросы, перевод страницы без скриптов в адресной строке
# ======================================================================
FOREIGN_RX = re.compile(r"⟦(\w{2,3})\|(.+?)⟧", re.S)


def strip_markup(s):
    return FOREIGN_RX.sub(lambda m: m.group(2), s)


EDGE_VOICES = {"en": "en-US-GuyNeural", "de": "de-DE-ConradNeural", "fr": "fr-FR-HenriNeural", "es": "es-ES-AlvaroNeural", "it": "it-IT-DiegoNeural",
               "pt": "pt-BR-AntonioNeural", "zh": "zh-CN-YunxiNeural", "ja": "ja-JP-KeitaNeural", "ko": "ko-KR-InJoonNeural", "tr": "tr-TR-AhmetNeural",
               "ar": "ar-SA-HamedNeural", "uk": "uk-UA-OstapNeural", "pl": "pl-PL-MarekNeural", "cs": "cs-CZ-AntoninNeural", "kk": "kk-KZ-DauletNeural",
               "nl": "nl-NL-MaartenNeural", "sv": "sv-SE-MattiasNeural", "el": "el-GR-NestorasNeural", "he": "he-IL-AvriNeural", "hi": "hi-IN-MadhurNeural",
               "vi": "vi-VN-NamMinhNeural", "th": "th-TH-NiwatNeural", "fi": "fi-FI-HarriNeural", "no": "nb-NO-FinnNeural", "da": "da-DK-JeppeNeural",
               "ka": "ka-GE-GiorgiNeural", "hy": "hy-AM-HaykNeural", "az": "az-AZ-BabekNeural", "uz": "uz-UZ-SardorNeural"}
LANG_TABLE = [("ru", r"русск\w*|рус"), ("en", r"англ\w*|инглиш"), ("de", r"немецк\w*|немец\w*|герман\w*"), ("fr", r"француз\w*"), ("es", r"испанск\w*"),
         ("it", r"итальянск\w*"), ("pt", r"португальск\w*"), ("zh", r"китайск\w*"), ("ja", r"японск\w*"), ("ko", r"корейск\w*"), ("tr", r"турецк\w*"),
         ("ar", r"арабск\w*"), ("uk", r"украинск\w*"), ("pl", r"польск\w*"), ("cs", r"чешск\w*"), ("kk", r"казахск\w*"), ("be", r"белорусск\w*"),
         ("nl", r"голландск\w*|нидерландск\w*"), ("sv", r"шведск\w*"), ("el", r"греческ\w*"), ("he", r"иврит\w*|еврейск\w*"), ("hi", r"хинди"),
         ("vi", r"вьетнамск\w*"), ("th", r"тайск\w*"), ("fi", r"финск\w*"), ("no", r"норвежск\w*"), ("da", r"датск\w*"), ("ka", r"грузинск\w*"),
         ("hy", r"армянск\w*"), ("az", r"азербайджанск\w*"), ("uz", r"узбекск\w*"), ("la", r"латинск\w*|латын\w*")]
LANG_ADV = {"ru": "по-русски", "en": "по-английски", "de": "по-немецки", "fr": "по-французски", "es": "по-испански", "it": "по-итальянски", "pt": "по-португальски",
            "zh": "по-китайски", "ja": "по-японски", "ko": "по-корейски", "tr": "по-турецки", "ar": "по-арабски", "uk": "по-украински", "pl": "по-польски",
            "cs": "по-чешски", "kk": "по-казахски", "be": "по-белорусски", "nl": "по-голландски", "sv": "по-шведски", "el": "по-гречески", "he": "на иврите",
            "hi": "на хинди", "vi": "по-вьетнамски", "th": "по-тайски", "fi": "по-фински", "no": "по-норвежски", "da": "по-датски", "ka": "по-грузински",
            "hy": "по-армянски", "az": "по-азербайджански", "uz": "по-узбекски", "la": "на латыни"}
LANG_NOM = {"ru": "русский", "en": "английский", "de": "немецкий", "fr": "французский", "es": "испанский", "it": "итальянский", "zh": "китайский", "ja": "японский",
            "ko": "корейский", "tr": "турецкий", "uk": "украинский", "pl": "польский", "kk": "казахский"}
LW = "(?:" + "|".join(rx for _, rx in LANG_TABLE) + ")"
GOOGLE_LANG = {"zh": "zh-CN", "he": "iw"}


def find_lang(word):
    word = word.strip().lower().replace("ё", "е")
    for code, rx in LANG_TABLE:
        if re.fullmatch(rx, word):
            return code
    return None


def translate_text(text, src="auto", tgt="ru"):
    """Перевод через публичный сервис Google Translate. Возвращает (перевод, определённый исходный язык)."""
    url = "https://translate.googleapis.com/translate_a/single?client=gtx&sl=%s&tl=%s&dt=t&q=%s" % (
        GOOGLE_LANG.get(src, src), GOOGLE_LANG.get(tgt, tgt), urllib.parse.quote(text))
    data = http_json(url, timeout=9)
    translated = "".join(ch[0] for ch in data[0] if ch and ch[0])
    det = data[2] if len(data) > 2 and isinstance(data[2], str) else src
    return translated.strip(), det.split("-")[0]


TR_TRIGGER = re.compile(r"^(?:как\s+(?:будет|сказать|звучит|перевести|по\s+\S+|на\s+\S+)|переведи(?:те)?|переводи|перевод\s+(?:с|на)\b|перевести|скажи\s+(?:по|на)\s+\S+)")


def parse_translate(t):
    """«как будет с русского на немецкий добрый день» -> {'src': 'ru', 'tgt': 'de', 'phrase': 'добрый день'}"""
    s = " " + re.sub(r"\s+", " ", t.replace("-", " ")) + " "
    src = tgt = None
    m = re.search(r"\sс\s+(%s)(?:\s+языка)?\s+на\s+(%s)(?:\s+язык\w*)?\s" % (LW, LW), s)
    if m:
        src, tgt = find_lang(m.group(1)), find_lang(m.group(2))
        s = s[:m.start()] + " " + s[m.end():]
    else:
        m = re.search(r"\s(?:на|по)\s+(%s)(?:\s+(?:языке|язык))?(?=\s)" % LW, s)
        if m:
            tgt = find_lang(m.group(1))
            s = s[:m.start()] + " " + s[m.end():]
        m = re.search(r"\sс\s+(%s)(?:\s+языка)?(?=\s)" % LW, s)
        if m:
            src = find_lang(m.group(1))
            s = s[:m.start()] + " " + s[m.end():]
    s = re.sub(r"\s+", " ", s).strip()
    s = re.sub(r"^(?:как\s+(?:будет|сказать|звучит|перевести)|переведи(?:те)?|переводи|перевод|перевести|скажи)\s*", "", s)
    for _ in range(4):
        s = re.sub(r"^(?:мне|пожалуйста|фразу|слово|предложение|текст|будет|как\s+будет|это|вот)(?:\s+|$)", "", s)
    s = re.sub(r"\s+(?:пожалуйста)$", "", s).strip(" ,.:;!?—")
    return {"src": src, "tgt": tgt, "phrase": s}


def _translate_handler(self, t, raw):
    now = time.time()
    pend = getattr(self, "tr_pending", None)
    last = getattr(self, "tr_last", None)
    if pend and now > pend["until"]:
        pend = self.tr_pending = None
    if pend and re.match(r"^(?:кто\s+такой|что\s+такое|сколько\s+будет|какая\s+погода|какой\s+курс|расскажи|покажи|открой|включи|найди|выключи|убери|скрой|настрой)\b", t):
        pend = self.tr_pending = None                                   # это не фраза для перевода, а другая просьба
    req = None
    if pend:
        w = t.split()
        if len(w) >= 2 and (w[0] in VERB_SET or w[0] in INFINITIVES.values()) and not TR_TRIGGER.match(t):
            self.tr_pending = None                                     # человек передумал и дал другую команду
            return None
        req = {"src": pend.get("src"), "tgt": pend.get("tgt"), "phrase": pend.get("phrase")}
        if pend["need"] == "lang":
            code = find_lang(re.sub(r"^(?:на|по)\s+|\s+язык\w*$", "", t)) or parse_translate("переведи " + t)["tgt"]
            if not code:
                self.tr_pending = None                                  # это не язык: человек занялся другим
                return None
            req["tgt"] = code
        else:
            p2 = parse_translate("переведи " + t)
            req["tgt"] = p2["tgt"] or req["tgt"]
            req["src"] = p2["src"] or req["src"]
            if not p2["phrase"] and p2["tgt"]:                            # назвали только язык - фразу ещё спросим
                self.tr_pending = {"need": "phrase", "tgt": req["tgt"], "src": req["src"], "phrase": None, "until": now + 60}
                return "Хорошо, %s. Какую фразу перевести?" % LANG_ADV.get(req["tgt"], "на этом языке")
            req["phrase"] = p2["phrase"] or t
        self.tr_pending = None
    else:
        tt = t.replace("-", " ")
        m = re.match(r"^(?:а\s+)?(?:как\s+(?:будет|сказать)\s+)?(?:(?:на|по)\s+(%s)(?:\s+языке)?\??|(.+))$" % LW, tt)
        if m and last and now - last["t"] < 300 and re.match(r"^(?:а\s+(?:как\s+(?:будет|сказать)|(?:на|по)\s)|(?:на|по)\s+%s\s*$)" % LW, tt):
            if m.group(1):
                req = {"src": None, "tgt": find_lang(m.group(1)), "phrase": last["phrase"]}
            else:
                req = {"src": last["src"], "tgt": last["tgt"], "phrase": m.group(2)}
        elif TR_TRIGGER.match(t) and not re.search(r"страниц|браузер|хром\b|сайт|вкладк", t):
            req = parse_translate(t)
        else:
            return None
    phrase = (req.get("phrase") or "").strip()
    tgt, src = req.get("tgt"), req.get("src")
    if not phrase:
        self.tr_pending = {"need": "phrase", "tgt": tgt, "src": src, "phrase": None, "until": now + 30}
        return "Какую фразу перевести%s?" % ((" " + LANG_ADV[tgt]) if tgt in LANG_ADV else "")
    if not tgt:
        if re.search(r"[a-zA-Z]", phrase) and not re.search(r"[а-яА-Я]", phrase):
            tgt = "ru"                                                  # латиница: переводим на русский
        elif last and now - last["t"] < 300 and re.match(r"^а\s+как\s+(?:будет|сказать)", t):
            tgt = last["tgt"] if last["tgt"] != "ru" else (last["src"] if last["src"] not in (None, "auto") else "en")
        else:
            self.tr_pending = {"need": "lang", "tgt": None, "src": src, "phrase": phrase, "until": now + 60}
            return "На какой язык перевести «%s»?" % phrase
    try:
        translated, det = translate_text(phrase, src or "auto", tgt)
    except Exception as e:
        log("перевод: %s" % e)
        return "Не получилось перевести: нет связи с переводчиком."
    if not translated:
        return "Переводчик ничего не вернул. Скажи фразу ещё раз."
    self.tr_last = {"src": det or src, "tgt": tgt, "phrase": phrase, "translated": translated, "t": now}
    src_part = ("⟦%s|%s⟧" % (det, phrase)) if det and det not in ("ru", "auto") and det in EDGE_VOICES and re.search(r"[^а-яА-ЯёЁ\s\d\W]", phrase) else phrase
    out = ("⟦%s|%s⟧" % (tgt, translated)) if tgt in EDGE_VOICES else translated
    return "«%s» %s: %s." % (src_part, LANG_ADV.get(tgt, "на этом языке"), out)


Assistant.h_tr = _translate_handler


# --- уточняющие вопросы: «Это то, что нужно?» ---
YES_RX = re.compile(r"^(?:да|ага|угу|верно|точно|именно|правильно|оно|то\s+самое|то|подходит|нормально|отлично|хорошо|супер|класс|ок|окей|все\s+так|всё\s+так|"
                    r"да\s+(?:то|это|оно|подходит|верно|отлично|правильно)|это\s+(?:то|оно)|то\s+что\s+(?:надо|нужно)|спасибо|ну\s+да|конечно|угадал|угадала)$")
NO_RX = re.compile(r"^(?:нет|неа|не\s+то|не\s+это|не\s+оно|не\s+та|не\s+тот|не\s+те|другой|другая|другое|другие|следующ\w+|дальше|ещ[её]\s+(?:вариант|один|другой|раз)|"
                   r"мимо|не\s+подходит|давай\s+другой|не\s+угадал|не\s+то\s+что\s+(?:нужно|надо)|нет\s+(?:не\s+то|не\s+это|не\s+оно)|покажи\s+другой|включи\s+другой|"
                   r"другой\s+вариант|не\s+она|не\s+он)$")


def short_title(title, n=80):
    title = re.sub(r"\s+", " ", title or "").strip()
    return title if len(title) <= n else title[:n].rsplit(" ", 1)[0] + "…"


def _confirm_handler(self, t, raw):
    c = getattr(self, "confirm", None)
    if not c:
        return None
    if time.time() > c["until"]:
        self.confirm = None
        return None
    w = t.split()
    kind = c["kind"]
    if kind == "cmd":                                                    # нейросеть предложила команду, а она опасная: ждём «да»
        self.confirm = None
        if YES_RX.fullmatch(t):
            return self._dispatch(norm(c["cmd"]), c["cmd"]) or "Не получилось выполнить."
        if NO_RX.fullmatch(t) or t in ("нет", "не надо", "отмена"):
            return "Хорошо, не буду."
        return None
    refine_kinds = ("yt_refine", "images_refine", "know_refine", "music_ask")
    if kind not in refine_kinds:
        if YES_RX.fullmatch(t):
            self.confirm = None
            return random.choice(["Отлично!", "Рад, что угадал.", "Хорошо, приятного.", "Есть."])
        extra = None
        m = re.match(r"^нет[, ]+(.+)$", t)
        if m and not NO_RX.fullmatch(t) and not NO_RX.fullmatch(m.group(1)):
            extra = m.group(1)
        if not (NO_RX.fullmatch(t) or extra):
            if len(w) >= 2 and (w[0] in VERB_SET or w[0] in INFINITIVES.values()):
                self.confirm = None                                       # человек перешёл к другому делу
            return None
        if extra:
            return self._refine(c, extra)
        return self._next_candidate(c)
    if len(w) >= 2 and (w[0] in VERB_SET or w[0] in INFINITIVES.values()) and not NO_RX.fullmatch(t):
        self.confirm = None
        return None
    if NO_RX.fullmatch(t) or t in ("не знаю", "ничего", "отмена", "забей", "не надо"):
        self.confirm = None
        return "Хорошо, оставим как есть."
    return self._refine(c, t)


def _next_candidate(self, c):
    kind = c["kind"]
    if kind == "yt":
        i = c["i"] + 1
        if i < len(c["cands"]):
            vid, title = c["cands"][i]
            base = "https://music.youtube.com" if c["svc"] == "ytmusic" else "https://www.youtube.com"
            self.record_play(c["svc"], c["q"], vid)
            open_url("%s/watch?v=%s" % (base, vid))
            if c["svc"] == "ytmusic":
                ytm_autoplay(YTM_PLAY_JS, vid)
            c["i"], c["until"] = i, time.time() + 60
            return "Тогда вот это: %s. Подходит?" % short_title(title or c["q"])
        self.confirm = {"kind": "yt_refine", "svc": c["svc"], "q": c["q"], "until": time.time() + 60}
        return "Больше вариантов не нашёл. Уточни: назови исполнителя или слова из песни."
    if kind == "app":
        i = c["i"] + 1
        if i < len(c["cands"]):
            title, appid = c["cands"][i]
            launch_start_appid(appid)
            c["i"], c["until"] = i, time.time() + 45
            return "Тогда, может, это: %s? Открыл." % title
        self.confirm = None
        return "Похожих программ больше не нашёл. Назови точнее."
    if kind == "lyrics":
        i = c["i"] + 1
        if i < len(c["cands"]):
            self._show_lyrics_item(c["cands"], i)
            artist, track, _ = c["cands"][i]
            return "Тогда, может, эта: %s? Показал." % (("%s — %s" % (artist, track)) if artist else track)
        self.confirm = None
        return "Других вариантов не нашёл. Назови исполнителя и название точнее."
    if kind == "images":
        self.confirm = {"kind": "images_refine", "q": c["q"], "until": time.time() + 60}
        return "Что уточнить? Скажи ещё слово: например, «книга», «фильм» или «персонаж»."
    if kind == "know":
        self.confirm = {"kind": "know_refine", "q": c["q"], "until": time.time() + 60}
        return "Уточни запрос: добавь слово, например «книга», «фильм» или «город»."
    if kind == "music_generic":
        self.confirm = {"kind": "music_ask", "svc": c["svc"], "q": c["q"], "until": time.time() + 60}
        return "Что включить? Назови исполнителя, песню или жанр."
    self.confirm = None
    return "Хорошо."


def _refine(self, c, text):
    kind = c["kind"]
    if kind in ("yt", "yt_refine", "music_ask", "music_generic"):
        base_q = c.get("q", "") if kind in ("yt", "yt_refine") else ""
        q2 = (base_q + " " + text).strip()
        self.confirm = None
        return self._site_action(c.get("svc", "ytmusic"), q2)
    if kind == "lyrics":
        a0, t0, _ = c["cands"][c["i"]]
        try:
            cands = lyrics_search("%s %s %s" % (a0, t0, text))
        except Exception as e:
            log("уточнение текста: %s" % e)
            cands = []
        if not cands:
            self.confirm = None
            return "Не нашёл такой текст. Назови исполнителя и название."
        self._show_lyrics_item(cands, 0)
        return "Показываю: %s — %s. Теперь та песня?" % cands[0][:2]
    if kind in ("images", "images_refine"):
        q2 = (c["q"] + " " + text).strip()
        open_url(google_url(q2, "images"))
        self.confirm = {"kind": "images", "q": q2, "until": time.time() + 60}
        return "Показываю картинки: %s. Теперь то, что нужно?" % q2
    if kind in ("know", "know_refine"):
        q2 = (c["q"] + " " + text).strip()
        try:
            found = self.lookup_info(q2, q2)
        except Exception as e:
            log("уточнение: %s" % e)
            found = None
        if found:
            self.confirm = {"kind": "know", "q": q2, "until": time.time() + 60}
            return self._know_reply(q2, found, brief=True) + " Теперь то, что ты искал?"
        self.confirm = None
        open_url(google_url(q2))
        return "Точного ответа не нашёл, открыл поиск в гугле: %s." % q2
    self.confirm = None
    return None


Assistant.h_confirm = _confirm_handler
Assistant._next_candidate = _next_candidate
Assistant._refine = _refine


def yt_candidates(query, limit=5):
    """Первые видео из поиска ютуба с названиями: [(id, название)]."""
    url = "https://www.youtube.com/results?search_query=%s&sp=EgIQAQ%%253D%%253D" % urllib.parse.quote_plus(query)
    req = urllib.request.Request(url, headers={"User-Agent": BROWSER_UA, "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.5", "Cookie": YT_COOKIES})
    with urllib.request.urlopen(req, timeout=8) as r:
        page = r.read(1800000).decode("utf-8", "ignore")
    out = []
    for m in re.finditer(r'"videoRenderer":\{"videoId":"([\w-]{11})"', page):
        vid = m.group(1)
        if any(v == vid for v, _ in out):
            continue
        tm = re.search(r'"title":\{"runs":\[\{"text":"((?:[^"\\]|\\.)*)"', page[m.end():m.end() + 1800])
        title = ""
        if tm:
            try:
                title = json.loads('"%s"' % tm.group(1))
            except Exception:
                title = tm.group(1)
        out.append((vid, title))
        if len(out) >= limit:
            break
    if not out:
        out = [(v, "") for v in yt_ids(query, limit)]
    return out


# --- перевод страницы: сигнал расширению через адрес, а если оно молчит - Google Переводчик ---
def _current_url():
    window_action("front")
    return clip_probe(lambda: (key_combo("CTRL", "L"), time.sleep(0.2), key_combo("CTRL", "C"), time.sleep(0.15), key_combo("ESC")))


def _navigate(url):
    old = clip_get()
    window_action("front")
    key_combo("CTRL", "L")
    time.sleep(0.25)
    if clip_set(url):
        key_combo("CTRL", "V")
    else:
        type_text(url, pause=0.004)
    time.sleep(0.15)
    key_combo("ENTER")
    if old is not None:
        time.sleep(0.6)
        clip_set(old)


def _title_marked():
    found = find_user_window()
    return bool(found and "🌐" in found[1])


def proxy_url(url, tgt):
    pu = urllib.parse.urlparse(url)
    host = (pu.hostname or "").replace("-", "--").replace(".", "-") + ".translate.goog"
    extra = "_x_tr_sl=auto&_x_tr_tl=%s&_x_tr_hl=%s&_x_tr_pto=wapp" % (tgt, tgt)
    return urllib.parse.urlunparse((pu.scheme, host, pu.path, pu.params, (pu.query + "&" if pu.query else "") + extra, pu.fragment))


def unproxy_url(url):
    pu = urllib.parse.urlparse(url)
    host = pu.hostname or ""
    if not host.endswith(".translate.goog"):
        return url
    host = host[:-len(".translate.goog")].replace("--", "\0").replace("-", ".").replace("\0", "-")
    query = "&".join(p for p in pu.query.split("&") if p and not p.startswith("_x_tr_"))
    return urllib.parse.urlunparse((pu.scheme, host, pu.path, pu.params, query, pu.fragment))


def page_translate(off, tgt):
    """Включает или выключает перевод страницы и честно сообщает, что получилось."""
    url = _current_url()
    if not url or not re.match(r"https?://", url.strip()):
        return "Эту страницу перевести нечем: открой обычный сайт."
    url = url.strip()
    on_proxy = ".translate.goog" in url
    if off:
        if on_proxy:
            _navigate(unproxy_url(url))
            return "Вернул оригинал страницы."
        if not _title_marked():
            return "На этой странице перевод не включён."
        _navigate(url.split("#")[0] + "#mimic-translate-off")
        time.sleep(1.5)
        return "Перевод выключен." if not _title_marked() else "Не получилось выключить: нажми на звезду на странице."
    if on_proxy:
        return "Страница уже переведена."
    if _title_marked():
        return "Страница уже переводится расширением."
    if tgt in ("ru", "en", "de", "zh"):
        _navigate(url.split("#")[0] + "#mimic-translate-on-" + tgt)
        for _ in range(8):
            time.sleep(0.4)
            if _title_marked():
                return "Перевожу страницу расширением."
    _navigate(proxy_url(url, tgt))
    return "Расширение не ответило, поэтому перевёл страницу через Google Переводчик." if tgt in ("ru", "en", "de", "zh") else "Перевожу страницу через Google Переводчик."


# ======================================================================
#  Единицы и валюты, ещё факты и «кто такой ...»
# ======================================================================
UNITS_TBL = [
    # (категория, ключ, регулярка, коэффициент к базе, (ед., род.ед., род.мн.))
    ("len", "мм", r"миллиметр\w*|мм", 0.001, ("миллиметр", "миллиметра", "миллиметров")),
    ("len", "см", r"сантиметр\w*|см", 0.01, ("сантиметр", "сантиметра", "сантиметров")),
    ("len", "км", r"километр\w*|км", 1000.0, ("километр", "километра", "километров")),
    ("len", "м", r"метр\w*|м", 1.0, ("метр", "метра", "метров")),
    ("len", "дюйм", r"дюйм\w*", 0.0254, ("дюйм", "дюйма", "дюймов")),
    ("len", "фут", r"фут\w*", 0.3048, ("фут", "фута", "футов")),
    ("len", "ярд", r"ярд\w*", 0.9144, ("ярд", "ярда", "ярдов")),
    ("len", "миля", r"мил[яьиюе]\w*", 1609.344, ("миля", "мили", "миль")),
    ("mass", "мг", r"миллиграмм\w*|мг", 1e-6, ("миллиграмм", "миллиграмма", "миллиграммов")),
    ("mass", "кг", r"килограмм\w*|кило|кг", 1.0, ("килограмм", "килограмма", "килограммов")),
    ("mass", "г", r"грамм\w*|г", 0.001, ("грамм", "грамма", "граммов")),
    ("mass", "т", r"тонн\w*", 1000.0, ("тонна", "тонны", "тонн")),
    ("mass", "фунт", r"фунт\w*", 0.45359237, ("фунт", "фунта", "фунтов")),
    ("mass", "унция", r"унци\w*", 0.0283495, ("унция", "унции", "унций")),
    ("vol", "мл", r"миллилитр\w*|мл", 0.001, ("миллилитр", "миллилитра", "миллилитров")),
    ("vol", "л", r"литр\w*", 1.0, ("литр", "литра", "литров")),
    ("vol", "галлон", r"галлон\w*", 3.78541, ("галлон", "галлона", "галлонов")),
    ("vol", "пинта", r"пинт\w*", 0.473176, ("пинта", "пинты", "пинт")),
    ("vol", "стакан", r"стакан\w*", 0.25, ("стакан", "стакана", "стаканов")),
    ("time", "сек", r"секунд\w*", 1.0, ("секунда", "секунды", "секунд")),
    ("time", "мин", r"минут\w*", 60.0, ("минута", "минуты", "минут")),
    ("time", "час", r"час\w*", 3600.0, ("час", "часа", "часов")),
    ("time", "сутки", r"сутк\w*|дн[ейя]\w*|день", 86400.0, ("день", "дня", "дней")),
    ("time", "неделя", r"недел\w*", 604800.0, ("неделя", "недели", "недель")),
    ("time", "месяц", r"месяц\w*", 2592000.0, ("месяц", "месяца", "месяцев")),
    ("time", "год", r"год\w*|лет", 31536000.0, ("год", "года", "лет")),
    ("data", "бит", r"бит\w*", 0.125, ("бит", "бита", "бит")),
    ("data", "байт", r"байт\w*", 1.0, ("байт", "байта", "байт")),
    ("data", "кб", r"килобайт\w*|кб", 1024.0, ("килобайт", "килобайта", "килобайт")),
    ("data", "мб", r"мегабайт\w*|мб", 1024.0 ** 2, ("мегабайт", "мегабайта", "мегабайт")),
    ("data", "гб", r"гигабайт\w*|гб", 1024.0 ** 3, ("гигабайт", "гигабайта", "гигабайт")),
    ("data", "тб", r"терабайт\w*|тб", 1024.0 ** 4, ("терабайт", "терабайта", "терабайт")),
    ("speed", "км/ч", r"километр\w*\s+в\s+час\w*|км/ч", 0.277778, ("километр в час", "километра в час", "километров в час")),
    ("speed", "м/с", r"метр\w*\s+в\s+секунд\w*|м/с", 1.0, ("метр в секунду", "метра в секунду", "метров в секунду")),
    ("speed", "миля/ч", r"мил\w*\s+в\s+час\w*", 0.44704, ("миля в час", "мили в час", "миль в час")),
    ("speed", "узел", r"узл\w*|узел", 0.514444, ("узел", "узла", "узлов")),
    ("area", "кв.м", r"квадратн\w+\s+метр\w*|кв\s*м", 1.0, ("квадратный метр", "квадратных метра", "квадратных метров")),
    ("area", "га", r"гектар\w*", 10000.0, ("гектар", "гектара", "гектаров")),
    ("area", "сотка", r"сотк\w*", 100.0, ("сотка", "сотки", "соток")),
    ("area", "кв.км", r"квадратн\w+\s+километр\w*", 1e6, ("квадратный километр", "квадратных километра", "квадратных километров")),
    ("area", "акр", r"акр\w*", 4046.86, ("акр", "акра", "акров")),
]
TEMP_RX = [("C", r"градус\w*\s+цельси\w*|цельси\w*|\bградус\w*"), ("F", r"фаренгейт\w*"), ("K", r"кельвин\w*")]
CUR_RX = [("USD", r"доллар\w*|бакс\w*"), ("EUR", r"евро"), ("RUB", r"рубл\w*|руб\b"), ("CNY", r"юан\w*"), ("KZT", r"тенге"), ("UAH", r"гривн\w*|гривен"),
          ("GBP", r"фунт\w*\s+стерлинг\w*"), ("JPY", r"иен\w*|йен\w*"), ("TRY", r"лир\w*"), ("PLN", r"злот\w*"), ("CHF", r"франк\w*"), ("BYN", r"белорусск\w+\s+рубл\w*")]
CUR_FORMS = {"USD": ("доллар", "доллара", "долларов"), "EUR": ("евро", "евро", "евро"), "RUB": ("рубль", "рубля", "рублей"), "CNY": ("юань", "юаня", "юаней"),
             "KZT": ("тенге", "тенге", "тенге"), "UAH": ("гривна", "гривны", "гривен"), "GBP": ("фунт стерлингов", "фунта стерлингов", "фунтов стерлингов"),
             "JPY": ("иена", "иены", "иен"), "TRY": ("лира", "лиры", "лир"), "PLN": ("злотый", "злотых", "злотых"), "CHF": ("франк", "франка", "франков"),
             "BYN": ("белорусский рубль", "белорусского рубля", "белорусских рублей")}


def _find_unit(frag):
    frag = frag.strip()
    for code, rx in CUR_RX:
        if re.fullmatch(rx, frag):
            return ("cur", code)
    for code, rx in TEMP_RX:
        if re.fullmatch(rx, frag):
            return ("temp", code)
    for cat, key, rx, factor, forms in sorted(UNITS_TBL, key=lambda u: -len(u[2])):
        if re.fullmatch(rx, frag):
            return (cat, key, factor, forms)
    return None


def _num_of(text):
    text = text.strip().replace(",", ".")
    m = re.fullmatch(r"-?\d+(?:\.\d+)?", text)
    if m:
        return float(text)
    if text in ("пол", "половину", "полтора", "полторы"):
        return 0.5 if text in ("пол", "половину") else 1.5
    n = spoken_int(text)
    return float(n) if n is not None else None


def _fmt_val(v):
    if abs(v) >= 1000:
        return fmt_num(round(v))
    return fmt_num(round(v, 4 if abs(v) < 10 else 2))


def _unit_phrase(val, forms):
    if abs(val - round(val)) < 1e-9:
        return "%s %s" % (_fmt_val(val), plural(int(round(val)), forms))
    return "%s %s" % (_fmt_val(val), forms[1])


def _units_handler(self, t, raw):
    dec = re.search(r"(\d+)[.,](\d+)", raw or "")
    if dec:
        t = t.replace("%s %s" % (dec.group(1), dec.group(2)), "%s.%s" % (dec.group(1), dec.group(2)))
    m = re.match(r"^(?:сколько\s+будет|сколько|переведи(?:\s+мне)?|конвертируй|посчитай|а\s+сколько|скажи\s+сколько)\s+(.+?)\s+(?:в|на)\s+([а-яa-z0-9/ .]{2,40})$", t)
    if not m:
        return None
    left, right = m.group(1), m.group(2).strip()
    u2 = _find_unit(right)
    if not u2:
        # «сколько гигабайт в 2048 мегабайтах»: слева единица, справа число с единицей
        lu = _find_unit(left.strip())
        rw = right.split()
        if lu and len(rw) >= 2:
            for k in (3, 2, 1):
                if k < len(rw) + 1 and k <= len(rw):
                    cand = _find_unit(" ".join(rw[-k:]))
                    n = _num_of(" ".join(rw[:-k])) if rw[:-k] else None
                    if cand and n is not None and cand[0] == lu[0] and cand[0] not in ("cur", "temp"):
                        out = n * cand[2] / lu[2]
                        return "%s — это %s." % (_unit_phrase(n, cand[3]), _unit_phrase(out, lu[3]))
        return None
    # слева: число + единица (единица - последнее слово или два)
    words = left.split()
    u1, num = None, None
    for k in (3, 2, 1):
        if len(words) > k - 0 and k <= len(words):
            unit_frag = " ".join(words[-k:])
            cand = _find_unit(unit_frag)
            if cand:
                n = _num_of(" ".join(words[:-k])) if words[:-k] else 1.0
                if n is not None:
                    u1, num = cand, n
                    break
    if not u1:
        return None
    # температура
    if u1[0] == "temp" and u2[0] == "temp":
        a, b = u1[1], u2[1]
        c = num if a == "C" else (num - 32) * 5 / 9 if a == "F" else num - 273.15
        out = c if b == "C" else c * 9 / 5 + 32 if b == "F" else c + 273.15
        names = {"C": "градусов Цельсия", "F": "градусов Фаренгейта", "K": "кельвинов"}
        return "%s %s — это %s %s." % (_fmt_val(num), names[a], _fmt_val(out), names[b])
    # валюты
    if u1[0] == "cur" and u2[0] == "cur":
        try:
            vals = http_json("https://www.cbr-xml-daily.ru/daily_json.js", timeout=8)["Valute"]
        except Exception as e:
            log("валюты: %s" % e)
            return "Не получилось узнать курс: нет связи с сервисом."

        def rub(code):
            if code == "RUB":
                return 1.0
            v = vals.get(code)
            return v["Value"] / v["Nominal"] if v else None
        r1, r2 = rub(u1[1]), rub(u2[1])
        if not r1 or not r2:
            return "Этой валюты нет в курсах центробанка."
        out = num * r1 / r2
        return "%s — это примерно %s." % (_unit_phrase(num, CUR_FORMS[u1[1]]), _unit_phrase(out, CUR_FORMS[u2[1]]))
    if u1[0] in ("cur", "temp") or u2[0] in ("cur", "temp") or u1[0] != u2[0]:
        return None
    base = num * u1[2]
    out = base / u2[2]
    return "%s — это %s." % (_unit_phrase(num, u1[3]), _unit_phrase(out, u2[3]))


Assistant.h_units = _units_handler

FACTS2 = [
    (r"сколько\s+элементов\s+в\s+таблице\s+менделеева|сколько\s+химических\s+элементов", "В таблице Менделеева сейчас сто восемнадцать элементов."),
    (r"формула\s+воды", "Формула воды — аш два о: два атома водорода и один кислорода."),
    (r"формула\s+(?:углекислого\s+газа|co2)", "Углекислый газ — це о два."),
    (r"из\s+чего\s+состоит\s+воздух|состав\s+воздуха", "В воздухе около семидесяти восьми процентов азота и двадцати одного процента кислорода, остальное аргон и другие газы."),
    (r"какая\s+самая\s+(?:горячая|жаркая)\s+планета", "Самая горячая планета — Венера, около четырёхсот шестидесяти градусов."),
    (r"какая\s+самая\s+большая\s+планета", "Самая большая планета — Юпитер."),
    (r"сколько\s+спутников\s+у\s+земли|сколько\s+лун\s+у\s+земли", "У Земли один естественный спутник — Луна."),
    (r"расстояние\s+до\s+луны|как\s+далеко\s+луна", "До Луны в среднем около трёхсот восьмидесяти четырёх тысяч километров."),
    (r"расстояние\s+до\s+солнца|как\s+далеко\s+солнце", "До Солнца около ста пятидесяти миллионов километров."),
    (r"что\s+такое\s+днк", "ДНК — молекула, в которой записана наследственная информация живых организмов."),
    (r"что\s+такое\s+атом", "Атом — мельчайшая частица химического элемента: ядро из протонов и нейтронов и электроны вокруг."),
    (r"что\s+такое\s+фотосинтез", "Фотосинтез — процесс, при котором растения за счёт света превращают воду и углекислый газ в сахар и кислород."),
    (r"что\s+такое\s+инфляция", "Инфляция — рост цен: на одни и те же деньги со временем можно купить меньше товаров."),
    (r"что\s+такое\s+ввп", "ВВП — стоимость всех товаров и услуг, произведённых в стране за год."),
    (r"что\s+такое\s+процессор", "Процессор — главный микрочип компьютера: он выполняет команды программ и считает."),
    (r"что\s+такое\s+видеокарта", "Видеокарта — устройство, которое строит изображение на экране; игры и видео нагружают её сильнее всего."),
    (r"что\s+такое\s+оперативная\s+память|что\s+такое\s+озу|что\s+такое\s+ram", "Оперативная память — быстрая память, где компьютер хранит данные запущенных программ, пока они работают."),
    (r"что\s+такое\s+ssd", "SSD — быстрый твердотельный накопитель без движущихся частей: программы и система с него грузятся намного быстрее, чем с обычного диска."),
    (r"что\s+такое\s+вай\s*фай|что\s+такое\s+wi\s*fi", "Вай-фай — беспроводная связь, по которой устройства подключаются к домашней сети и интернету."),
    (r"что\s+такое\s+vpn|что\s+такое\s+впн", "VPN — защищённый канал, который пропускает твой трафик через другой сервер и скрывает адрес."),
    (r"что\s+такое\s+ip\s*адрес|что\s+такое\s+айпи", "IP-адрес — номер устройства в сети, по которому данные находят дорогу."),
    (r"что\s+такое\s+днс|что\s+такое\s+dns", "DNS — «телефонная книга» интернета: превращает названия сайтов в адреса."),
    (r"что\s+такое\s+питон|что\s+такое\s+python", "Питон — популярный язык программирования: простой синтаксис, подходит для ботов, сайтов, анализа данных и автоматизации."),
    (r"что\s+такое\s+джаваскрипт|что\s+такое\s+javascript", "JavaScript — язык, на котором оживают сайты: кнопки, анимация и приложения в браузере."),
    (r"что\s+такое\s+html", "HTML — язык разметки: он описывает структуру страницы, заголовки, абзацы и ссылки."),
    (r"что\s+такое\s+css", "CSS — язык стилей: цвета, шрифты и расположение элементов на странице."),
    (r"что\s+такое\s+гит|что\s+такое\s+git", "Гит — система контроля версий: хранит историю изменений кода и позволяет работать над проектом вместе."),
    (r"что\s+такое\s+api|что\s+такое\s+апи", "API — набор правил, по которым одна программа просит другую выполнить действие или отдать данные."),
    (r"что\s+такое\s+переменная", "Переменная — именованная ячейка памяти, в которой программа хранит значение."),
    (r"что\s+такое\s+функция\s+в\s+программировании|что\s+такое\s+функция", "Функция — именованный кусок кода, который можно вызывать много раз и передавать ему данные."),
    (r"что\s+такое\s+цикл\s+в\s+программировании|что\s+такое\s+цикл", "Цикл — конструкция, которая повторяет одни и те же действия, пока выполняется условие."),
    (r"что\s+такое\s+массив|что\s+такое\s+список\s+в\s+программировании", "Массив или список — набор значений под одним именем, к элементам обращаются по номеру."),
    (r"что\s+такое\s+нейросеть", "Нейросеть — программа, устроенная по образцу нейронов мозга: она учится на примерах и находит закономерности."),
    (r"что\s+такое\s+блокчейн", "Блокчейн — цепочка блоков с записями, которую хранят тысячи компьютеров: подделать её практически невозможно."),
    (r"что\s+такое\s+биткоин", "Биткоин — первая криптовалюта, которая работает без банка на технологии блокчейн."),
    (r"что\s+такое\s+демократия", "Демократия — форма правления, где власть принадлежит народу, который выбирает представителей."),
    (r"что\s+такое\s+гравитация", "Гравитация — притяжение между телами с массой."),
    (r"какой\s+самый\s+(?:большой|крупный)\s+город|самый\s+населённый\s+город|самый\s+населенный\s+город", "Одним из самых населённых городов называют Токио, в агломерации живут около тридцати семи миллионов человек."),
    (r"какая\s+самая\s+высокая\s+башня|самое\s+высокое\s+здание", "Самое высокое здание — Бурдж-Халифа в Дубае, около восьмисот тридцати метров."),
    (r"какой\s+самый\s+большой\s+остров", "Самый большой остров — Гренландия."),
    (r"какая\s+самая\s+(?:длинная|большая)\s+пустыня|самая\s+большая\s+пустыня", "Самая большая жаркая пустыня — Сахара, а по площади вообще самая большая пустыня — Антарктида."),
    (r"какое\s+самое\s+большое\s+озеро", "Самое большое озеро — Каспийское море, а из пресных — Верхнее озеро, Байкал самый глубокий."),
    (r"какой\s+самый\s+холодный\s+континент|самый\s+холодный\s+материк", "Самый холодный материк — Антарктида."),
    (r"сколько\s+стран\s+в\s+мире", "В мире около ста девяноста пяти стран: сто девяносто три члена ООН и ещё несколько наблюдателей."),
    (r"сколько\s+языков\s+в\s+мире", "В мире около семи тысяч языков."),
    (r"сколько\s+времени\s+свет\s+идёт\s+от\s+солнца|сколько\s+свет\s+идет\s+от\s+солнца", "Свет от Солнца идёт до Земли около восьми минут."),
    (r"кто\s+написал\s+капитанскую\s+дочку", "«Капитанскую дочку» написал Александр Пушкин."),
    (r"кто\s+написал\s+отцы\s+и\s+дети", "«Отцы и дети» — роман Ивана Тургенева."),
    (r"кто\s+написал\s+три\s+мушкетера", "«Трёх мушкетёров» написал Александр Дюма."),
    (r"кто\s+написал\s+властелина\s+колец", "«Властелина колец» написал Джон Толкин."),
    (r"кто\s+написал\s+шерлока\s+холмса|кто\s+придумал\s+шерлока", "Шерлока Холмса придумал Артур Конан Дойл."),
    (r"кто\s+написал\s+сказку\s+о\s+рыбаке\s+и\s+рыбке", "«Сказку о рыбаке и рыбке» написал Александр Пушкин."),
    (r"кто\s+нарисовал\s+мону\s+лизу|кто\s+написал\s+мону\s+лизу", "«Мону Лизу» написал Леонардо да Винчи."),
    (r"кто\s+написал\s+лебединое\s+озеро", "Музыку к «Лебединому озеру» написал Пётр Чайковский."),
    (r"когда\s+основали\s+москву|сколько\s+лет\s+москве", "Москва впервые упоминается в летописи в тысяча сто сорок седьмом году."),
    (r"когда\s+основан\s+санкт\s*петербург|когда\s+основали\s+петербург", "Санкт-Петербург основан в тысяча семьсот третьем году Петром Первым."),
    (r"когда\s+распался\s+ссср", "СССР распался в декабре тысяча девятьсот девяносто первого года."),
    (r"когда\s+отменили\s+крепостное\s+право", "Крепостное право в России отменили в тысяча восемьсот шестьдесят первом году."),
    (r"когда\s+была\s+куликовская\s+битва", "Куликовская битва была в тысяча триста восьмидесятом году."),
    (r"когда\s+была\s+бородинская\s+битва", "Бородинское сражение было седьмого сентября тысяча восемьсот двенадцатого года."),
    (r"когда\s+началась\s+первая\s+мировая", "Первая мировая война началась в июле тысяча девятьсот четырнадцатого года."),
    (r"когда\s+изобрели\s+колесо", "Колесо изобрели около пяти с половиной тысяч лет назад."),
    (r"когда\s+изобрели\s+интернет", "Предшественник интернета, сеть АРПАНЕТ, заработал в тысяча девятьсот шестьдесят девятом году, а веб появился в начале девяностых."),
    (r"сколько\s+весит\s+слон", "Взрослый африканский слон весит от четырёх до семи тонн."),
    (r"сколько\s+живут\s+черепахи", "Некоторые черепахи живут больше ста лет."),
    (r"какая\s+птица\s+самая\s+быстрая", "Самая быстрая птица — сапсан: в пике до трёхсот восьмидесяти километров в час."),
    (r"какой\s+самый\s+ядовитый\s+(?:змея|змей)", "Одна из самых ядовитых змей — тайпан."),
    (r"сколько\s+сердец\s+у\s+осьминога", "У осьминога три сердца."),
    (r"сколько\s+граммов\s+в\s+килограмме", "В килограмме тысяча граммов."),
    (r"сколько\s+метров\s+в\s+километре", "В километре тысяча метров."),
    (r"сколько\s+минут\s+в\s+часе", "В часе шестьдесят минут."),
    (r"сколько\s+месяцев\s+в\s+году", "В году двенадцать месяцев."),
    (r"сколько\s+недель\s+в\s+году", "В году пятьдесят две недели."),
    (r"сколько\s+градусов\s+в\s+круге", "В круге триста шестьдесят градусов."),
    (r"сколько\s+будет\s+десять\s+в\s+степени\s+три", "Десять в третьей степени — тысяча."),
]
BIOS = {
    r"пушкин\w*": "Александр Пушкин — великий русский поэт и писатель, автор «Евгения Онегина», родился в тысяча семьсот девяносто девятом году.",
    r"гагарин\w*": "Юрий Гагарин — первый человек в космосе, полёт состоялся двенадцатого апреля тысяча девятьсот шестьдесят первого года.",
    r"эйнштейн\w*": "Альберт Эйнштейн — физик, создатель теории относительности, лауреат Нобелевской премии.",
    r"ньютон\w*": "Исаак Ньютон — английский учёный, открыл закон всемирного тяготения и заложил основы классической механики.",
    r"тесл[аыу]|николай\s+тесла": "Никола Тесла — изобретатель и инженер, много сделал для развития переменного тока.",
    r"менделеев\w*": "Дмитрий Менделеев — русский химик, создатель периодической таблицы элементов.",
    r"ломоносов\w*": "Михаил Ломоносов — русский учёный-энциклопедист, основатель Московского университета.",
    r"королёв\w*|королев\w*": "Сергей Королёв — главный конструктор ракетно-космических систем, под его руководством запустили первый спутник и корабль Гагарина.",
    r"толстой\w*": "Лев Толстой — великий русский писатель, автор «Войны и мира» и «Анны Карениной».",
    r"достоевск\w*": "Фёдор Достоевский — русский писатель, автор «Преступления и наказания» и «Братьев Карамазовых».",
    r"чайковск\w*": "Пётр Чайковский — композитор, автор балетов «Лебединое озеро» и «Щелкунчик».",
    r"моцарт\w*": "Вольфганг Амадей Моцарт — австрийский композитор XVIII века, вундеркинд, автор множества опер и симфоний.",
    r"бетховен\w*": "Людвиг ван Бетховен — немецкий композитор, создал девять симфоний, продолжал сочинять и после потери слуха.",
    r"леонардо\s+да\s+винчи|да\s+винчи": "Леонардо да Винчи — художник и изобретатель эпохи Возрождения, автор «Моны Лизы».",
    r"пикассо": "Пабло Пикассо — испанский художник, один из основателей кубизма.",
    r"наполеон\w*": "Наполеон Бонапарт — французский полководец и император, живший на рубеже XVIII и XIX веков.",
    r"цезар\w*": "Гай Юлий Цезарь — римский полководец и государственный деятель, убит в сорок четвёртом году до нашей эры.",
    r"гитлер\w*": "Адольф Гитлер — глава нацистской Германии, развязал вторую мировую войну; в сорок пятом году покончил с собой.",
    r"сталин\w*": "Иосиф Сталин — руководитель СССР с двадцатых годов до своей смерти в тысяча девятьсот пятьдесят третьем году.",
    r"коперник\w*": "Николай Коперник — астроном, предложил модель, где Земля вращается вокруг Солнца.",
    r"галилей\w*": "Галилео Галилей — итальянский учёный, один из основателей современной науки, первым систематически смотрел на небо в телескоп.",
    r"дарвин\w*": "Чарльз Дарвин — английский натуралист, автор теории эволюции путём естественного отбора.",
    r"хокинг\w*": "Стивен Хокинг — британский физик-теоретик, изучал чёрные дыры и происхождение Вселенной.",
    r"курчатов\w*": "Игорь Курчатов — физик, руководитель советского атомного проекта.",
    r"циолковск\w*": "Константин Циолковский — основоположник теоретической космонавтики.",
    r"шекспир\w*": "Уильям Шекспир — английский драматург, автор «Гамлета», «Ромео и Джульетты» и «Отелло».",
    r"пифагор\w*": "Пифагор — древнегреческий философ и математик, с ним связывают знаменитую теорему.",
    r"архимед\w*": "Архимед — древнегреческий учёный, открыл закон выталкивающей силы.",
}


def _facts2_handler(self, t, raw):
    for pat, ans in FACTS2:
        if re.search(pat, t):
            return ans
    m = re.match(r"^(?:кто\s+такой|кто\s+такая|кто\s+это|расскажи\s+(?:про|о)|что\s+ты\s+знаешь\s+(?:про|о))\s+(.+)$", t)
    if m:
        for pat, ans in BIOS.items():
            if re.fullmatch(pat, m.group(1).strip()):
                return ans
    return None


Assistant.h_facts2 = _facts2_handler


# ======================================================================
#  Валюты по-человечески, «ты не понял», нечёткое понимание команд, надёжный запуск музыки
# ======================================================================
_CBR = {"at": 0.0, "data": None}


def cbr_rates():
    """Курсы центробанка: {код: рублей за единицу}."""
    if _CBR["data"] and time.time() - _CBR["at"] < 600:
        return _CBR["data"]
    vals = http_json("https://www.cbr-xml-daily.ru/daily_json.js", timeout=8)["Valute"]
    rates = {"RUB": 1.0}
    for code, v in vals.items():
        rates[code] = v["Value"] / v["Nominal"]
    _CBR.update(at=time.time(), data=rates)
    return rates


def _strip_ask(t):
    return re.sub(r"^(?:(?:проверь|узнай|скажи|посмотри|подскажи|выясни|подсчитай|посчитай|глянь|найди|пожалуйста|мне|а|и|ну|давай|мимик|скажи\s+мне)\s+)+", "", t)


def _cur_at(tokens, i):
    for ln in (3, 2, 1):
        frag = " ".join(tokens[i:i + ln])
        if len(frag) < 3:
            continue
        for code, rx in CUR_RX:
            if re.fullmatch(rx, frag):
                return code, ln
    return None


def _is_numberish(w):
    return bool(re.fullmatch(r"\d+(?:\.\d+)?", w)) or w in _SPOKEN or w.startswith(("тысяч", "миллион")) or w in ("пол", "полтора", "полторы", "половину")


def _currency_handler(self, t, raw):
    dec = re.search(r"(\d+)[.,](\d+)", raw or "")
    if dec:
        t = t.replace("%s %s" % (dec.group(1), dec.group(2)), "%s.%s" % (dec.group(1), dec.group(2)))
    t = _strip_ask(t)
    tokens = t.split()
    curs, i = [], 0
    while i < len(tokens):
        r = _cur_at(tokens, i)
        if r:
            curs.append((i, r[1], r[0]))
            i += r[1]
        else:
            i += 1
    if not curs or len(tokens) > 14:
        return None
    asks = re.search(r"курс|почем|почём|сколько|стоит|конвертир|переведи|это\s+сколько|в\s+рубл|в\s+доллар|в\s+евро", t) is not None
    j = curs[0][0]
    k = j
    while k > 0 and _is_numberish(tokens[k - 1]):
        k -= 1
    num = _num_of(" ".join(tokens[k:j])) if k < j else None
    if not asks and num is None:
        return None
    if re.search(r"минут|секунд|час\b|килограмм|литр|километр|метр", t) and len(curs) < 2:
        return None
    try:
        rates = cbr_rates()
    except Exception as e:
        log("курсы: %s" % e)
        return "Не получилось узнать курс: нет связи с сервисом центробанка."
    src = dst = None
    amount = num
    m = re.search(r"курс\w*\s+.*?%s\s+к\s+" % re.escape(tokens[curs[0][0]]), t)
    if len(curs) >= 2:
        src, dst = curs[0][2], curs[1][2]
        if num is None:
            if re.search(r"сколько\s+(?:\w+\s+){0,2}?" + re.escape(tokens[curs[0][0]]) + r"\s+в\s+", t):   # «сколько рублей в долларе»: берём один доллар
                src, dst = curs[1][2], curs[0][2]
            amount = 100.0 if src == "RUB" else 1.0
    else:
        src = curs[0][2]
        amount = num if num is not None else (100.0 if src == "RUB" else 1.0)
    if src not in rates or (dst and dst not in rates):
        return "Этой валюты нет в курсах центробанка."
    if dst:
        out = amount * rates[src] / rates[dst]
        return "%s — это примерно %s по курсу центробанка." % (_unit_phrase(amount, CUR_FORMS[src]), _unit_phrase(out, CUR_FORMS[dst]))
    if src == "RUB":
        usd, eur = amount / rates["USD"], amount / rates["EUR"]
        return "%s — это примерно %s и %s." % (_unit_phrase(amount, CUR_FORMS["RUB"]), _unit_phrase(usd, CUR_FORMS["USD"]), _unit_phrase(eur, CUR_FORMS["EUR"]))
    out = amount * rates[src]
    return "%s — это примерно %s." % (_unit_phrase(amount, CUR_FORMS[src]), _unit_phrase(out, CUR_FORMS["RUB"]))


Assistant.h_cur = _currency_handler


# --- «нет, ты не понял»: слушаем объяснение, а не предлагаем искать в интернете ---
EXPLAIN_LEAD = re.compile(r"^(?:я\s+)?(?:хотел\w*|хочу|просил\w*|говорил\w*|имел\w*\s+в\s+виду|имею\s+в\s+виду|мне\s+(?:нужен|нужна|нужно|надо)|нужен|нужна|нужно|надо|"
                          r"речь\s+(?:про|о|об)|я\s+про|про|это|там|просто|вообще|то\s+есть|ну|а|да|так|короче|смотри|слушай|значит)\s+")
CORRECT_RX = re.compile(r"(?:не\s+(?:так\s+)?понял\w*|неправильно\s+понял\w*|ошибся|ошиблась|перепутал\w*|не\s+то\s+(?:сделал\w*|включил\w*|открыл\w*|нашёл|нашел|я\s+(?:просил|говорил|хотел))|"
                        r"я\s+(?:не\s+)?(?:это|другое|совсем\s+другое)\s+(?:имел\w*\s+в\s+виду|просил\w*|хотел\w*|говорил\w*)|не\s+о\s+том|не\s+про\s+это|"
                        r"ты\s+меня\s+не\s+понимаешь|ты\s+не\s+понимаешь|не\s+понимаешь\s+меня)")


def clean_explain(text):
    text = text.strip(" ,.-—:;!?")
    for _ in range(5):
        new = EXPLAIN_LEAD.sub("", text)
        if new == text:
            break
        text = new
    return text.strip(" ,.-—:;!?")


def _apply_explain(self, text):
    """Человек объяснил, что имел в виду: пробуем понять объяснение само по себе и вместе с прошлой командой."""
    ex = getattr(self, "explain", None)
    cleaned = clean_explain(text)
    if not cleaned:
        return None
    cands = [cleaned]
    prev = (ex or {}).get("prev") or ""
    if prev:
        pt = canonicalize(strip_lead(norm(prev))).split()
        if pt and (pt[0] in VERB_SET or pt[0] in INFINITIVES.values()):
            cands.append(pt[0] + " " + cleaned)
    sc = getattr(self, "site_ctx", None)
    if sc and time.time() - sc[1] < 600 and sc[0] in ("ytmusic", "youtube") and len(cleaned.split()) <= 4 and \
            re.search(r"музык|песн|трек|ютуб|мьюзик|включи|играй|поставь", norm(prev or "")):
        cands.append("включи на %s %s" % ("ютуб мьюзик" if sc[0] == "ytmusic" else "ютубе", cleaned))
    cands.append("найди " + cleaned)
    FALL = set(NOT_UNDERSTOOD) | set(CHATTER_MORE)
    for i, c in enumerate(cands):
        if i == len(cands) - 1:
            break                                                     # «найди ...» - только если ничего больше не подошло и человек сам просил поискать
        try:
            reply = self._dispatch(norm(c), c)
        except Exception as e:
            log("уточнение: %s" % e)
            reply = None
        if reply and not any(reply.startswith(f[:25]) for f in FALL):
            pr, prv = (ex or {}).get("prev_reply") or "", (ex or {}).get("prev") or ""
            self.explain = None
            if prv and pr and any(pr.startswith(f[:25]) for f in FALL) and len(prv.split()) <= 10 and not DANGEROUS_CMD.search(c):
                if learn_command(prv, c):
                    reply += " Запомнил: «%s» теперь значит «%s»." % (prv, c)
            return reply
    if ex is not None:
        ex["until"] = time.time() + 45
    return None


def _correct_handler(self, t, raw):
    now = time.time()
    last = getattr(self, "last_cmd", None)
    bare = re.fullmatch(r"(?:нет\s+)?(?:не\s+так|не\s+то|не\s+это)", t) is not None
    if bare and (getattr(self, "confirm", None) or not getattr(self, "turns", None)):
        return None
    m = CORRECT_RX.search(t)
    if not m and not bare:
        return None
    if len(t.split()) > 14:
        return None
    prev, prev_reply = None, None
    for cmd, rep in reversed(getattr(self, "turns", [])):
        if not CORRECT_RX.search(norm(cmd)):
            prev, prev_reply = cmd, rep
            break
    self.explain = {"prev": prev or last, "prev_reply": prev_reply, "until": now + 60}
    LISTEN["patient_until"] = now + 60
    rest = t[m.end():] if m else ""
    rest = clean_explain(rest)
    if len(rest.split()) >= 1 and len(rest) >= 3:
        reply = self._apply_explain(rest)
        if reply:
            return reply
    return random.choice(["Прости, я не так понял. Расскажи, что именно нужно, я слушаю.", "Понял, что ошибся. Объясни, пожалуйста, что ты хотел.",
                          "Извини. Скажи ещё раз, что нужно, я постараюсь понять."])


Assistant._apply_explain = _apply_explain
Assistant.h_correct = _correct_handler

# --- нечёткое понимание: «откроя хром», «включи следущую песню» ---
INTENT_EXAMPLES = [
    "открой хром", "открой браузер", "открой ютуб", "открой дискорд", "открой телеграм", "открой стим", "открой проводник", "открой блокнот", "открой калькулятор",
    "открой диспетчер задач", "открой настройки", "открой загрузки", "открой корзину", "открой почту", "открой карты", "открой гугл", "открой яндекс",
    "закрой окно", "закрой хром", "закрой вкладку", "закрой программу", "сверни окно", "сверни все окна", "разверни окно", "переключи окно",
    "включи музыку", "выключи музыку", "следующая песня", "предыдущая песня", "поставь на паузу", "продолжи", "повтори песню", "перемешай музыку",
    "сделай громче", "сделай тише", "выключи звук", "включи звук", "прибавь звук", "убавь звук", "сделай ярче", "сделай темнее",
    "сделай скриншот", "начни запись", "останови запись", "заблокируй компьютер", "выключи компьютер", "перезагрузи компьютер", "спящий режим",
    "какая погода", "какая погода завтра", "который час", "какое сегодня число", "какой сегодня день", "курс доллара", "курс евро",
    "расскажи шутку", "расскажи анекдот", "расскажи факт", "расскажи новости", "загадай загадку", "брось монетку", "брось кубик",
    "что ты умеешь", "помощь", "список команд", "как тебя зовут", "кто ты", "как дела", "спасибо", "привет", "пока", "доброе утро", "спокойной ночи",
    "прочитай заметки", "покажи заметки", "удали заметки", "включи секундомер", "останови таймер", "отмени будильник", "какие будильники",
    "переведи страницу", "выключи перевод", "полный экран", "прокрути вниз", "прокрути вверх", "обнови страницу", "назад", "вперёд", "новая вкладка",
    "выдели всё", "скопируй", "вставь", "отмени", "сохрани", "распечатай", "найди файл", "покажи рабочий стол", "очисти корзину",
    "включи вай фай", "выключи вай фай", "включи блютуз", "выключи блютуз", "проверь интернет", "сколько заряда", "сколько места на диске",
    "поставь лайк", "подпишись на канал", "открой комментарии", "включи субтитры", "выключи субтитры", "следующее видео", "предыдущее видео",
]
_EX_NORM = None


def _fuzzy_intent(t):
    """Находит ближайшую знакомую команду (для искажённой речи). Команды с числами и названиями не трогаем."""
    global _EX_NORM
    if _EX_NORM is None:
        _EX_NORM = {norm(e): e for e in INTENT_EXAMPLES}
    if re.search(r"\d", t) or not (2 <= len(t.split()) <= 6 or len(t) >= 6):
        return None
    best = difflib.get_close_matches(t, list(_EX_NORM), n=1, cutoff=0.82)
    return _EX_NORM[best[0]] if best else None


def _fuzzy_verb(t):
    """Первое слово похоже на известный глагол команды: «откроя хром» -> «открой хром»."""
    words = t.split()
    if len(words) < 2 or words[0] in VERB_SET or words[0] in INFINITIVES.values():
        return None
    verbs = list(set(VERB_SET) | set(INFINITIVES.values()))
    best = difflib.get_close_matches(words[0], verbs, n=1, cutoff=0.8)
    return (best[0] + " " + " ".join(words[1:])) if best else None


def _click_video_area():
    import ctypes
    from ctypes import wintypes
    found = find_user_window()
    if not found:
        return
    rc = wintypes.RECT()
    ctypes.windll.user32.GetWindowRect(found[0], ctypes.byref(rc))
    ctypes.windll.user32.SetCursorPos(rc.left + int((rc.right - rc.left) * 0.33), rc.top + int((rc.bottom - rc.top) * 0.42))
    time.sleep(0.15)
    _mouse("left")


def ytm_autoplay(js, vid=None):
    """Фоном: ждём, пока откроется ютуб мьюзик, и по звуку проверяем, что музыка правда заиграла. Нет звука - жмём «играть» скриптом.
    Не помогло - открываем то же видео на обычном ютубе (он включается надёжнее), жмём K и кликаем по видео. Если и так тихо, честно говорим об этом."""
    def run():
        try:
            end = time.time() + 14
            found = None
            while time.time() < end:
                time.sleep(0.5)
                found = find_user_window()
                if found and "youtube music" in found[1].lower():
                    break
            else:
                return
            if found[2] == "MozillaWindowClass":
                return
            time.sleep(2.2)
            if _wait_sound(3.5):                            # автозапуск часто срабатывает сам
                return
            browser_js(js)
            sound = _wait_sound(4.0)
            if sound is None or sound:
                return
            if vid:
                open_url("https://www.youtube.com/watch?v=%s&autoplay=1" % vid)
                time.sleep(3.0)
                if _wait_sound(4.5):
                    think("Ютуб мьюзик не запустился сам, включил это же на обычном ютубе")
                    return
                window_action("front")
                key_combo("K")
                if _wait_sound(3.0):
                    return
                _click_video_area()
                if _wait_sound(3.5):
                    return
            think("Музыка не запустилась сама: нажми «воспроизвести»")
        except Exception as e:
            log("автозапуск музыки: %s" % e)
    threading.Thread(target=run, daemon=True).start()


# ======================================================================
#  Режим без голоса, текст у шара (Glow) по запросу, тексты песен, самопроверка
# ======================================================================
VIEW = {"glow": False}


def ui_post(kind, value):
    try:
        if UI.get("post"):
            UI["post"](kind, value)
    except Exception as e:
        log("ui: %s" % e)


def show_glow(title, text):
    """Большое окно с текстом рядом с шаром (тексты песен, длинные ответы). Прячется командой «убери текст»."""
    VIEW["glow"] = True
    ui_post("glow", (title, text))


def hide_glow():
    VIEW["glow"] = False
    ui_post("glow_hide", None)
    ui_post("toast_hide", None)


def set_setting(key, value):
    try:
        if UI.get("setting"):
            UI["setting"](key, value)
        else:
            d = load_settings()
            d[key] = value
            save_settings(d)
    except Exception as e:
        log("настройка %s: %s" % (key, e))


def _view_handler(self, t, raw):
    # --- голос: включить и выключить ---
    if re.fullmatch(r"(?:включи|верни|включай|давай)\s+(?:мне\s+)?(?:голос|озвучку|озвучивание)|говори\s+голосом|начни\s+говорить|озвучивай\s+(?:ответы|вс[её])|"
                    r"говори\s+вслух|заговори|отвечай\s+голосом", t):
        set_setting("speak", True)
        if UI.get("prewarm"):
            UI["prewarm"]()
        return "Голос включён."
    if re.fullmatch(r"(?:выключи|отключи|убери)\s+(?:мне\s+)?(?:голос|озвучку|озвучивание)|без\s+голоса|говори\s+молча|не\s+озвучивай(?:\s+ответы)?|не\s+говори\s+голосом|"
                    r"отвечай\s+(?:молча|текстом)|молчи\s+насовсем|помолчи\s+насовсем|только\s+текстом|отвечай\s+без\s+голоса", t):
        set_setting("speak", False)
        return "Голос выключен, отвечаю текстом."
    # --- текст у шара (Glow): скрыть, убрать, показать ---
    WORDS = r"(?:текст|глоу|глов|гло|glow|субтитры|подпись|надпись|окно\s+с\s+текстом|ответ\s+на\s+экране|окошко|подсказку|текст\s+песни|слова\s+песни|слова)"
    if re.fullmatch(r"(?:скрой|убери|спрячь|закрой|сними|убрать|скрыть|прячь|закрыть)\s+(?:мне\s+|пожалуйста\s+)?(?:этот\s+|весь\s+|эти\s+|данный\s+)?%s(?:\s+(?:у\s+шара|с\s+экрана|пожалуйста))?" % WORDS, t):
        hide_glow()
        return "Скрыл текст."
    if re.fullmatch(r"(?:не\s+показывай|хватит\s+показывать|перестань\s+показывать|выключи|отключи)\s+(?:мне\s+)?%s(?:\s+(?:у\s+шара|на\s+экране|совсем|навсегда))?" % WORDS, t):
        hide_glow()
        set_setting("show_text", False)
        return "Больше не показываю текст. Скажи «покажи текст», чтобы вернуть."
    if re.fullmatch(r"(?:покажи|показывай|верни|включи|выведи)\s+(?:мне\s+)?(?:опять\s+|снова\s+)?(?:текст|глоу|глов|гло|glow|субтитры|подписи|подпись|надпись)(?:\s+у\s+шара|\s+на\s+экране)?", t):
        set_setting("show_text", True)
        return "Показываю текст."
    if re.fullmatch(r"(?:покажи|повтори|выведи|напиши)\s+(?:мне\s+)?(?:последний\s+|прошлый\s+|свой\s+)?ответ(?:\s+на\s+экране|\s+текстом)?|что\s+ты\s+(?:мне\s+)?ответил|что\s+ты\s+(?:только\s+что\s+)?написал", t):
        turns = getattr(self, "turns", [])
        if not turns:
            return "Пока нечего показывать."
        last = strip_markup(turns[-1][1])
        if len(last) > 200:
            show_glow("Последний ответ", last)
            return "Показал последний ответ в окне."
        ui_post("toast_force", last)
        return "Показал последний ответ."
    if VIEW["glow"] and re.fullmatch(r"(?:прокрути|листай|пролистай|промотай)\s+(?:текст\s+)?(вниз|вверх)|(?:дальше|ещё|еще|вниз)|(?:назад|вверх)\s+по\s+тексту", t):
        up = re.search(r"вверх|назад", t) is not None
        ui_post("glow_scroll", -1 if up else 1)
        return "Листаю текст."
    return None


Assistant.h_view = _view_handler


# --- тексты песен ---
def _clean_track_query(q):
    q = re.sub(r"[\[(][^\])]*[\])]", " ", q or "")
    q = re.sub(r"(?i)\b(?:official|video|audio|lyrics?|lyric\s*video|клип|текст|hd|4k|1080p|remaster(?:ed)?|ft\.?|feat\.?|prod\.?)\b.*$", " ", q)
    q = re.sub(r"[|•·►▶]+", " ", q)
    return re.sub(r"\s+", " ", q).strip(" -–—,.")


def lyrics_search(query, limit=5):
    """Тексты песен из открытой базы LRCLIB (lrclib.net): [(исполнитель, название, текст)]."""
    q = _clean_track_query(query)
    out = []
    urls = ["https://lrclib.net/api/search?q=" + urllib.parse.quote(q)]
    m = re.match(r"^(.+?)\s+[-–—]\s+(.+)$", q)
    if m:
        urls.insert(0, "https://lrclib.net/api/search?artist_name=%s&track_name=%s" % (urllib.parse.quote(m.group(1)), urllib.parse.quote(m.group(2))))
    for url in urls:
        req = urllib.request.Request(url, headers={"User-Agent": "Mimic/1.0 (voice assistant)"})
        with urllib.request.urlopen(req, timeout=9) as r:
            data = json.loads(r.read().decode("utf-8", "ignore"))
        for item in data:
            text = (item.get("plainLyrics") or "").strip()
            if not text:
                continue
            key = (item.get("artistName"), item.get("trackName"))
            if any((a, b) == key for a, b, _ in out):
                continue
            out.append((item.get("artistName") or "", item.get("trackName") or "", text))
            if len(out) >= limit:
                break
        if out:
            break
    return out


def _track_by_role(self, role):
    """Название песни: 'current' - сейчас играет, 'previous' - предыдущая."""
    hist = getattr(self, "hist", [])
    mp = self.music
    if role == "current":
        if mp.state == "playing" and 0 <= mp.index < len(mp.lib):
            item = mp.lib[mp.index]
            return MusicPlayer.title_of(item["path"] if isinstance(item, dict) else item)
        title = _current_track_title()
        if title:
            return title
        if hist:
            return hist[-1].get("title") or hist[-1]["q"]
        return None
    if len(hist) >= 2:
        return hist[-2].get("title") or hist[-2]["q"]
    if mp.history:
        try:
            item = mp.lib[mp.history[-1]]
            return MusicPlayer.title_of(item["path"] if isinstance(item, dict) else item)
        except Exception:
            return None
    return None


def _show_lyrics_item(self, cands, i):
    artist, track, text = cands[i]
    show_glow("%s — %s" % (artist, track) if artist else track, text)
    self.confirm = {"kind": "lyrics", "cands": cands, "i": i, "until": time.time() + 60}


def _lyrics_handler(self, t, raw):
    m = re.search(r"\b(?:текст|слова)\s+(?:(?:этой|данной|текущей|играющей|той|предыдущей|прошлой|последней|прошедшей)\s+)?(?:песни|песня|песню|трека|трек|композиции|композиция)\b\s*(.*)$", t) or \
        re.search(r"\b(?:текст|слова)\s+(?:этой|данной|текущей|играющей|той|предыдущей|прошлой|последней|прошедшей)\b\s*(.*)$", t)
    if not m or re.search(r"прокрути|скрой|убери", t):
        return None
    if re.search(r"текст\s+(?:сообщения|письма|страницы|заметки|документа)", t):
        return None
    rest = m.group(1).strip()
    role = None
    if re.search(r"предыдущ\w+|прошл\w+|последн\w+|до\s+этой|перед\s+этой|прошедш\w+|была\s+до", t):
        role = "previous"
    elif re.search(r"\bэт\w+|текущ\w+|игра\w+|сейчас|которая\s+играет|которую\s+слушаю|данн\w+", t) or not rest:
        role = "current"
    if role:
        title = self._track_by_role(role)
        if not title:
            return "Не знаю, какая песня %s. Назови исполнителя и название." % ("играет" if role == "current" else "была раньше")
        query = title
    else:
        query = re.sub(r"^(?:песни|песня|песню|трека|трек|композиции|композиция)\s+", "", rest)
    try:
        cands = lyrics_search(query)
    except Exception as e:
        log("текст песни: %s" % e)
        return "Не получилось загрузить текст: нет связи с базой текстов."
    if not cands:
        return "Не нашёл текст для «%s». Уточни исполнителя и название." % _clean_track_query(query)
    self._show_lyrics_item(cands, 0)
    artist, track, _ = cands[0]
    return "Показываю текст: %s. Это та песня? Скрыть: «убери текст»." % (("%s — %s" % (artist, track)) if artist else track)


Assistant.h_lyrics = _lyrics_handler
Assistant._track_by_role = _track_by_role
Assistant._show_lyrics_item = _show_lyrics_item


# --- самопроверка ---
def _selftest_handler(self, t, raw):
    if not re.fullmatch(r"(?:проверь\s+себя|самопроверка|диагностика|проверь\s+все\s+системы|проверь\s+свою\s+работу|тест\s+систем|что\s+у\s+тебя\s+не\s+работает|проверь\s+работоспособность)", t):
        return None
    ok, bad = [], []

    def chk(name, fn):
        try:
            r = fn()
            if r is False:
                bad.append(name)
            elif isinstance(r, str):
                ok.append("%s: %s" % (name, r))
            else:
                ok.append(name)
        except Exception as e:
            bad.append("%s (%s)" % (name, type(e).__name__))
    chk("интернет", lambda: bool(urllib.request.urlopen(urllib.request.Request("https://www.google.com/generate_204", headers={"User-Agent": BROWSER_UA}), timeout=5)))
    chk("микрофон и распознавание", lambda: __import__("speech_recognition") and __import__("sounddevice") and True)
    chk("громкость", lambda: com_volume(lambda ev: ev.GetMasterVolumeLevelScalar()) is not None)
    chk("буфер обмена", lambda: clip_get() is not None)
    chk("ИИ", lambda: ("подключён %s" % ai_config()["provider"]) if ai_config() else "не подключён (скажи «настрой ИИ»)")
    chk("голос", lambda: "включён" if load_settings().get("speak", False) else "выключен")
    if EDGE.available() is False:
        bad.append("нейроголос временно недоступен")
    res = ("Работает: " + ", ".join(ok)) if ok else ""
    if bad:
        res += (". " if res else "") + "Проблемы: " + ", ".join(bad)
    return res or "Проверка ничего не вернула."


Assistant.h_selftest = _selftest_handler


# ======================================================================
#  Подключение нейросетей (ИИ), самообучение, длинные тексты
# ======================================================================
AI_PROVIDERS = {
    "claude": {"type": "anthropic", "model": "claude-sonnet-5-5", "env": ["ANTHROPIC_API_KEY", "CLAUDE_API_KEY"], "title": "Claude"},
    "openai": {"type": "openai", "base": "https://api.openai.com/v1", "model": "gpt-4o-mini", "env": ["OPENAI_API_KEY"], "title": "ChatGPT (OpenAI)"},
    "deepseek": {"type": "openai", "base": "https://api.deepseek.com", "model": "deepseek-chat", "env": ["DEEPSEEK_API_KEY"], "title": "DeepSeek"},
    "grok": {"type": "openai", "base": "https://api.x.ai/v1", "model": "grok-3-mini", "env": ["XAI_API_KEY", "GROK_API_KEY"], "title": "Grok (xAI)"},
    "gemini": {"type": "gemini", "model": "gemini-2.0-flash", "env": ["GEMINI_API_KEY", "GOOGLE_API_KEY"], "title": "Gemini"},
    "groq": {"type": "openai", "base": "https://api.groq.com/openai/v1", "model": "llama-3.3-70b-versatile", "env": ["GROQ_API_KEY"], "title": "Groq"},
    "openrouter": {"type": "openai", "base": "https://openrouter.ai/api/v1", "model": "openai/gpt-4o-mini", "env": ["OPENROUTER_API_KEY"], "title": "OpenRouter"},
    "ollama": {"type": "openai", "base": "http://localhost:11434/v1", "model": "llama3.1", "env": [], "nokey": True, "title": "Ollama (на этом компьютере)"},
}
AI_VOICE_NAMES = [("claude", r"клод\w*|клауд\w*|claude|антропик"), ("openai", r"чат\s*(?:джи\s*пи\s*т\w*|джипити|гпт|gpt)|chatgpt|чатгпт|опен\s*эй\s*ай|openai|\bгпт\b"),
                  ("deepseek", r"дип\s*сик\w*|deepseek"), ("grok", r"грок\w*|grok"), ("gemini", r"джемини|гемини|gemini"), ("groq", r"\bгрок\s*ку\b|groq"),
                  ("openrouter", r"опенроутер|openrouter"), ("ollama", r"оллама|ollama|локальн\w+\s+(?:нейросет\w+|ии|модел\w+)")]


class AIError(Exception):
    pass


def ai_file():
    return os.path.join(os.path.dirname(settings_file()), "ai.json")


def ai_config():
    """Настройки подключённой нейросети: из ai.json или из переменных окружения (ANTHROPIC_API_KEY, OPENAI_API_KEY и т. д.)."""
    cfg = {}
    try:
        with open(ai_file(), encoding="utf-8") as f:
            cfg = json.load(f)
    except Exception:
        cfg = {}

    def build(prov, key):
        p = AI_PROVIDERS[prov]
        mine = cfg.get("provider") == prov
        return {"provider": prov, "key": key, "model": (cfg.get("model") if mine else None) or p["model"],
                "base": (cfg.get("base") if mine else None) or p.get("base"), "type": p["type"]}
    prov = cfg.get("provider")
    if prov in AI_PROVIDERS:
        p = AI_PROVIDERS[prov]
        key = cfg.get("key") or next((os.environ[e] for e in p["env"] if os.environ.get(e)), "")
        if key or p.get("nokey"):
            return build(prov, key)
    for prov, p in AI_PROVIDERS.items():
        for e in p["env"]:
            if os.environ.get(e):
                return build(prov, os.environ[e])
    return None


def ai_save(provider, key, model=""):
    with open(ai_file(), "w", encoding="utf-8") as f:
        json.dump({"provider": provider, "key": key, "model": model}, f, ensure_ascii=False, indent=2)
    try:
        os.chmod(ai_file(), 0o600)
    except OSError:
        pass


_AI_RATE = []


def ai_ask(prompt, system="", history=None, max_tokens=700, timeout=50):
    """Один запрос к подключённой нейросети. Бросает AIError с понятной причиной."""
    cfg = ai_config()
    if not cfg:
        raise AIError("нейросеть не подключена")
    now = time.time()
    _AI_RATE[:] = [x for x in _AI_RATE if now - x < 60]
    if len(_AI_RATE) >= 20:
        raise AIError("слишком много запросов за минуту")
    _AI_RATE.append(now)
    msgs = list(history or []) + [{"role": "user", "content": prompt}]
    if cfg["type"] == "anthropic":
        url = "https://api.anthropic.com/v1/messages"
        headers = {"content-type": "application/json", "x-api-key": cfg["key"], "anthropic-version": "2023-06-01"}
        body = {"model": cfg["model"], "max_tokens": max_tokens, "messages": msgs}
        if system:
            body["system"] = system

        def parse(d):
            return "".join(b.get("text", "") for b in d.get("content", []) if b.get("type") == "text")
    elif cfg["type"] == "gemini":
        url = "https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent" % cfg["model"]
        headers = {"content-type": "application/json", "x-goog-api-key": cfg["key"]}
        body = {"contents": [{"role": "user" if m["role"] == "user" else "model", "parts": [{"text": m["content"]}]} for m in msgs],
                "generationConfig": {"maxOutputTokens": max_tokens, "temperature": 0.4}}
        if system:
            body["systemInstruction"] = {"parts": [{"text": system}]}

        def parse(d):
            return "".join(p.get("text", "") for p in d["candidates"][0]["content"]["parts"])
    else:
        url = cfg["base"].rstrip("/") + "/chat/completions"
        headers = {"content-type": "application/json"}
        if cfg["key"]:
            headers["authorization"] = "Bearer " + cfg["key"]
        body = {"model": cfg["model"], "max_tokens": max_tokens, "temperature": 0.4,
                "messages": ([{"role": "system", "content": system}] if system else []) + msgs}

        def parse(d):
            return d["choices"][0]["message"]["content"]
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8", "ignore"))
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "ignore")[:240].replace("\n", " ")
        hint = " Проверь ключ командой «настрой ИИ»." if e.code in (401, 403) else (" Возможно, неверное название модели: его можно изменить в «настрой ИИ»." if e.code in (400, 404) else "")
        raise AIError("сервис ответил ошибкой %s.%s %s" % (e.code, hint, detail))
    except Exception as e:
        raise AIError("нет связи с нейросетью: %s" % e)
    try:
        text = parse(data).strip()
    except Exception:
        raise AIError("неожиданный ответ сервиса")
    if not text:
        raise AIError("пустой ответ")
    return text


def ai_available():
    try:
        return ai_config() is not None
    except Exception:
        return False


def ai_long(text, instruction, max_tokens=900):
    """Длинный текст: режем на части, сжимаем каждую, потом отвечаем по сжатому. Короткий идёт одним запросом."""
    system = "Ты помощник. Отвечай по-русски, ясно и по делу. Не выдумывай того, чего нет в тексте."
    if len(text) <= 14000:
        return ai_ask("%s\n\nТекст:\n%s" % (instruction, text), system, max_tokens=max_tokens)
    parts, cur = [], ""
    for para in re.split(r"\n\s*\n|(?<=[.!?])\s+", text):
        if len(cur) + len(para) > 9000 and cur:
            parts.append(cur)
            cur = ""
        cur += para + "\n"
    if cur.strip():
        parts.append(cur)
    parts = parts[:8]
    sums = [ai_ask("Сожми фрагмент до 150 слов, сохрани факты, цифры и имена.\n\n" + p, system, max_tokens=400) for p in parts]
    note = "\n(Текст был очень длинным, учтены первые %d частей.)" % len(parts) if len(text) > 72000 else ""
    return ai_ask("%s\n\nНиже краткие содержания частей длинного текста по порядку:\n%s" % (instruction, "\n\n".join("Часть %d: %s" % (i + 1, s) for i, s in enumerate(sums))),
                  system, max_tokens=max_tokens) + note


_STOP_RU = set("и в во не что он на я с со как а то все она так его но да ты к у же вы за бы по только ее мне было вот от меня еще нет о из ему теперь когда даже ну вдруг ли "
               "если уже или ни быть был него до вас нибудь опять уж вам сказал ведь там потом себя ничего ей может они тут где есть надо ней для мы тебя их чем была сам чтоб "
               "без будто чего раз тоже себе под будет ж тогда кто этот того потому этого какой совсем ним здесь этом один почти мой тем чтобы нее сейчас были куда зачем всех "
               "никогда можно при наконец два об другой хоть после над больше тот через эти нас про всего них какая много разве три эту моя впрочем хорошо свою этой перед иногда "
               "лучше чуть том нельзя такой им более всегда конечно всю между".split())


def local_summary(text, n=5):
    """Краткое изложение без нейросети: выбираем самые «весомые» предложения по частоте слов."""
    from collections import Counter
    sents = [s.strip() for s in re.split(r"(?<=[.!?…])\s+|\n+", text.strip()) if len(s.strip()) > 20]
    if len(sents) <= n:
        return " ".join(sents)
    freq = Counter(w for w in re.findall(r"[а-яёa-z]{4,}", text.lower()) if w not in _STOP_RU)
    scored = [(sum(freq[w] for w in re.findall(r"[а-яёa-z]{4,}", s.lower())) / (len(s.split()) + 5.0), i) for i, s in enumerate(sents)]
    top = sorted(sorted(scored, reverse=True)[:n], key=lambda x: x[1])
    return " ".join(sents[i] for _, i in top)


# --- память выученного ---
def learned_file():
    return os.path.join(os.path.dirname(settings_file()), "learned.json")


def load_learned():
    try:
        with open(learned_file(), encoding="utf-8") as f:
            d = json.load(f)
        d.setdefault("commands", {})
        return d
    except Exception:
        return {"commands": {}}


def learn_command(phrase, command):
    d = load_learned()
    key = norm(phrase)
    if not key or not command or key == norm(command):
        return False
    d["commands"][key] = command
    if len(d["commands"]) > 300:
        d["commands"].pop(next(iter(d["commands"])))
    try:
        with open(learned_file(), "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
        return True
    except OSError as e:
        log("выученное: %s" % e)
        return False


DANGEROUS_CMD = re.compile(r"выключи\s+компьютер|перезагруз|удали|очисти|форматир|заверши|сотри|отключи\s+защитник|убей\s+процесс|reg\s+delete|shutdown", re.I)
ROUTE_PROMPT = ("Пользователь сказал голосовому помощнику Мимик: «%s»\n"
                "Мимик умеет выполнять такие команды (примеры): %s. Ещё он умеет открывать программы и сайты, искать в интернете, включать музыку на ютубе, считать, переводить, "
                "ставить таймеры и напоминания, показывать тексты песен и справки.\n"
                "Реши, что нужно пользователю, и ответь СТРОГО одним JSON без пояснений и без markdown:\n"
                '{"type":"command","command":"<короткая команда по-русски в повелительном наклонении>"} - если нужно что-то сделать на компьютере;\n'
                '{"type":"answer","text":"<ответ пользователю>"} - если это вопрос или разговор;\n'
                '{"type":"ask","text":"<один уточняющий вопрос>"} - если запрос неясен.')


def _ai_system(self):
    name = load_settings().get("user_name") or ""
    return ("Ты Мимик, голосовой помощник на компьютере с Windows. Отвечай по-русски, дружелюбно, коротко и по делу (2-5 предложений), если не просят подробнее. "
            "Команды на компьютере (открыть программу, громкость, поиск, музыка, таймеры и т. д.) выполняет сама программа, а не ты: не утверждай, что что-то сделал. "
            "Если не знаешь - честно скажи. Если вопрос неясен, задай один уточняющий вопрос.%s" % ((" Пользователя зовут %s." % name) if name else ""))


def _ai_history(self, n=4):
    out = []
    for cmd, rep in list(getattr(self, "turns", []))[-n:]:
        if cmd and rep:
            out.append({"role": "user", "content": cmd})
            out.append({"role": "assistant", "content": strip_markup(rep)[:600]})
    return out


def _ai_route(self, t, raw):
    """Нашему коду фраза непонятна: просим нейросеть понять, что нужно (команда, ответ или уточнение). Удачные команды запоминаем."""
    if not ai_available():
        return None
    think("Размышляю…")
    try:
        txt = ai_ask(ROUTE_PROMPT % (raw or t, "; ".join(INTENT_EXAMPLES[:60])), self._ai_system(), self._ai_history(), max_tokens=500)
    except AIError as e:
        log("ИИ: %s" % e)
        return "Не получилось обратиться к нейросети: %s" % e
    m = re.search(r"\{.*\}", txt, re.S)
    data = None
    if m:
        try:
            data = json.loads(m.group(0))
        except Exception:
            data = None
    if not isinstance(data, dict):
        return txt
    kind, val = data.get("type"), (data.get("command") or data.get("text") or "").strip()
    if not val:
        return txt
    if kind == "command":
        if DANGEROUS_CMD.search(val):
            self.confirm = {"kind": "cmd", "cmd": val, "phrase": t, "until": time.time() + 45}
            return "Я понял так: «%s». Выполнить?" % val
        reply = self._dispatch(norm(val), val)
        FALL = set(NOT_UNDERSTOOD) | set(CHATTER_MORE)
        if reply and not any(reply.startswith(f[:25]) for f in FALL):
            if len(t.split()) <= 10 and learn_command(t, val):
                log("выучил: %r -> %r" % (t, val))
            return reply
        return "Я понял это как «%s», но выполнить не смог." % val
    if kind == "ask":
        self.explain = {"prev": t, "until": time.time() + 60}
        LISTEN["patient_until"] = time.time() + 60
        return val
    return val


def _learned_dispatch(self, t):
    if getattr(self, "_in_learned", False):
        return None
    cmd = load_learned()["commands"].get(t)
    if not cmd:
        return None
    self._in_learned = True
    try:
        replies = []
        for part in re.split(r"\s+(?:и\s+потом|потом|затем|и)\s+(?=(?:открой|включи|запусти|найди|покажи|поставь|закрой|сделай|скажи|переведи|выключи)\b)", cmd):
            r = self._dispatch(norm(part), part)
            if r:
                replies.append(r)
        return " ".join(replies) if replies else None
    finally:
        self._in_learned = False


def _teach_handler(self, t, raw):
    m = re.match(r"^(?:запомни|научись|выучи|запиши)(?:\s+(?:команду|фразу|правило))?[:,]?\s+(.+?)\s+(?:это|значит|означает|равно|=)\s+(.+)$", t)
    if m:
        m = (m.group(1), m.group(2))
    else:
        m2 = re.match(r"^(?:когда|если)\s+я\s+(?:скажу|говорю|сказал|напишу)\s+(.+?)\s+(?:то\s+|тогда\s+)?(?:ты\s+)?(делай|сделай|выполняй|выполни|запускай|запусти|открой|включи|найди|поставь|покажи)\s+(.+)$", t)
        if m2:
            verb = m2.group(2)
            action = (verb + " " + m2.group(3)) if verb in ("открой", "включи", "найди", "поставь", "покажи", "запусти") else m2.group(3)
            m = (m2.group(1), action)
    if m:
        phrase, action = m[0].strip(), m[1].strip()
        if not phrase or not action or len(phrase.split()) > 8 or norm(phrase) == norm(action):
            return "Скажи так: «запомни работа значит открой дискорд и телеграм»."
        if DANGEROUS_CMD.search(action):
            return "Опасные действия вроде выключения и удаления я заучивать не буду."
        if learn_command(phrase, action):
            return "Запомнил: «%s» теперь значит «%s»." % (phrase, action)
        return "Не получилось сохранить."
    if re.fullmatch(r"какие\s+команды\s+ты\s+(?:выучил|запомнил)|что\s+ты\s+выучил|покажи\s+выученные\s+команды|мои\s+команды", t):
        cmds = load_learned()["commands"]
        if not cmds:
            return "Пока я ничего не выучил. Скажи: «запомни работа значит открой дискорд»."
        lines = ["«%s» → %s" % (k, v) for k, v in list(cmds.items())[-30:]]
        show_glow("Выученные команды", "\n".join(lines))
        return "Я знаю %d %s. Показал список." % (len(cmds), plural(len(cmds), ("выученную команду", "выученные команды", "выученных команд")))
    m = re.match(r"^забудь\s+(?:команду\s+)?(.+)$", t)
    if m and not re.search(r"всё|все|выученное", m.group(1)):
        d = load_learned()
        key = norm(m.group(1))
        if key in d["commands"]:
            d["commands"].pop(key)
            with open(learned_file(), "w", encoding="utf-8") as f:
                json.dump(d, f, ensure_ascii=False, indent=1)
            return "Забыл команду «%s»." % m.group(1)
        return None
    if re.fullmatch(r"забудь\s+(?:вс[её]\s+)?(?:выученное|выученные\s+команды|все\s+команды)|очисти\s+выученное", t):
        with open(learned_file(), "w", encoding="utf-8") as f:
            json.dump({"commands": {}}, f)
        return "Забыл всё выученное."
    return None


# --- длинные тексты и «подумай» ---
def _clip_text_for(self, t):
    if re.search(r"выделенн", t):
        key_combo("CTRL", "C")
        time.sleep(0.4)
    if re.search(r"страниц|статью|сайт", t):
        n, info = copy_page_text()
        return info if n else None
    return clip_get()


_TR_BUF = r"^переведи\s+(?:мне\s+)?(?:выделенное|буфер|скопированное|текст\s+из\s+буфера|то\s+что\s+(?:я\s+)?скопировал)(?:\s+(?:на|по)\s+(%s))?" % LW


def _longtext_handler(self, t, raw):
    task = None
    if re.search(r"^(?:ответь|ответ)\s+на\s+(?:этот\s+|вот\s+этот\s+)?(?:текст|вопрос|письмо|сообщение)|^ответь\s+на\s+то\s+что\s+(?:я\s+)?скопировал", t):
        task = ("answer", "Ответь на этот текст (письмо, сообщение или вопрос) по существу, от первого лица, вежливо и ясно.")
    elif re.search(r"^объясни\s+(?:мне\s+)?(?:это|выделенное|текст|буфер|скопированное)|^что\s+(?:здесь|тут)\s+написано|^о\s+ч[её]м\s+(?:этот\s+)?текст|^растолкуй\s+(?:это|текст)", t):
        task = ("explain", "Объясни простыми словами, о чём этот текст и что в нём главное.")
    elif re.search(r"^(?:перескажи|суммируй|резюмируй|сократи)\s+(?:кратко\s+)?(?:мне\s+)?(?:это|выделенное|текст|буфер|скопированное|статью|страницу)|^сделай\s+(?:краткое\s+)?(?:содержание|резюме|выжимку)|^кратко\s+перескажи", t):
        task = ("summary", "Сделай краткое изложение: главное в 4-7 пунктах или нескольких предложениях.")
    elif re.search(r"^исправь\s+(?:ошибки|текст)(?:\s+в\s+(?:тексте|буфере))?|^проверь\s+(?:орфографию|грамматику)", t):
        task = ("fix", "Исправь орфографию, пунктуацию и грамматику. Верни только исправленный текст.")
    elif re.search(r"^проанализируй\s+(?:этот\s+)?(?:текст|буфер|выделенное|страницу)|^разбери\s+(?:этот\s+)?(?:текст|буфер)", t):
        task = ("analyze", "Проанализируй текст: тема, основные мысли, сильные и слабые места, выводы.")
    else:
        mm = re.match(_TR_BUF, t)
        if mm:
            task = ("translate", find_lang(mm.group(1)) if mm.group(1) else "ru")
    if not task:
        return None
    text = self._clip_text_for(t)
    if not text or len(text.strip()) < 3:
        return "В буфере нет текста. Выдели или скопируй его и повтори команду."
    text = text.strip()
    kind, instr = task
    if kind == "translate":
        try:
            out = []
            for chunk in [text[i:i + 3500] for i in range(0, min(len(text), 21000), 3500)]:
                out.append(translate_text(chunk, "auto", instr)[0])
            result = "\n".join(out)
        except Exception as e:
            log("перевод буфера: %s" % e)
            return "Не получилось перевести: нет связи с переводчиком."
        show_glow("Перевод", result)
        return "Перевёл %d %s, текст в окне." % (len(text), plural(len(text), ("символ", "символа", "символов")))
    if kind == "summary" and not ai_available():
        result = local_summary(text, 5)
        show_glow("Кратко", result or "Текст слишком короткий для краткого изложения.")
        return "Сделал краткое изложение без нейросети. Чтобы я понимал глубже, скажи «настрой ИИ»."
    if not ai_available():
        return "Для этого мне нужна нейросеть: скажи «настрой ИИ». Могу пока перевести, коротко пересказать или прочитать текст."
    think("Размышляю…")
    try:
        result = ai_long(text, instr)
    except AIError as e:
        return "Не получилось обратиться к нейросети: %s" % e
    show_glow({"answer": "Ответ", "explain": "Объяснение", "summary": "Кратко", "fix": "Исправленный текст", "analyze": "Анализ"}[kind], result)
    if kind == "fix":
        clip_set(result)
        return "Исправил, текст в окне и в буфере обмена."
    return "Готово, ответ в окне. Скрыть: «убери текст»."


_THINK_RX = re.compile(r"^(?:подумай|размысли|порассуждай|рассуди|проанализируй|разбери|реши\s+(?:задачу|пример|уравнение)|сформулируй|перефразируй|сравни|"
                       r"спроси\s+(?:у\s+)?(?:ии|нейросет\w+|клода?|клауда|гпт|чат\s*гпт|чатгпт|дип\s*сик\w*|грока?|джемини)|ответь\s+на\s+вопрос|что\s+ты\s+думаешь|как\s+ты\s+думаешь|"
                       r"твоё\s+мнение|твое\s+мнение|объясни\s+подробно|расскажи\s+подробно|помоги\s+(?:мне\s+)?(?:понять|разобраться|решить)|"
                       r"(?:напиши|составь|придумай|сочини)\s+(?:мне\s+)?(?:стих\w*|рассказ\w*|историю|сказку|код|скрипт|программу|статью|эссе|сочинение|план|резюме|объявление|поздравление|описание|текст|речь|идею|идеи|название|названия|меню|список\s+дел))")


def _think_handler(self, t, raw):
    if not _THINK_RX.match(t):
        return None
    if not ai_available():
        if re.match(r"^(?:подумай|размысли|порассуждай|рассуди|проанализируй|спроси)", t):
            return "Чтобы думать глубже, мне нужна нейросеть. Скажи «настрой ИИ»: подойдёт ключ Claude, ChatGPT, DeepSeek, Gemini или локальная Ollama."
        return None
    task = re.sub(r"^спроси\s+(?:у\s+)?(?:ии|нейросет\w+|клода?|клауда|гпт|чат\s*гпт|чатгпт|дип\s*сик\w*|грока?|джемини)\s*", "", raw or t, flags=re.I).strip() or (raw or t)
    think("Размышляю…")
    long_task = re.match(r"^(?:напиши|составь|сочини|подробно|объясни\s+подробно|расскажи\s+подробно|проанализируй|разбери)", t)
    try:
        text = ai_ask(task, self._ai_system() + (" Если просят подробно или написать текст, отвечай развёрнуто." if long_task else ""),
                      self._ai_history(), max_tokens=1400 if long_task else 700)
    except AIError as e:
        return "Не получилось обратиться к нейросети: %s" % e
    return text


def _aisetup_handler(self, t, raw):
    if re.search(r"^(?:настрой|настроить|подключи|подключить|поменяй|смени)\s+(?:мне\s+)?(?:ии|нейросеть|искусственный\s+интеллект|мозг|мозги|api|апи|ключ)", t) or \
            re.search(r"^(?:настрой|подключи|подключить)\s+(?:мне\s+)?(?:клод\w*|клауд\w*|чат\s*гпт|чатгпт|дип\s*сик\w*|грок\w*|джемини|гемини|оллама|ollama)", t):
        prov = next((p for p, rx in AI_VOICE_NAMES if re.search(rx, t)), None)
        if UI.get("ai_setup"):
            UI["ai_setup"](prov)
            return "Открыл окно подключения нейросети. Вставь ключ API и нажми «Проверить и сохранить»."
        return "Положи файл ai.json рядом с настройками: provider, key, model."
    if re.fullmatch(r"(?:какая|какой)\s+(?:нейросеть|ии)\s+подключен\w*|подключ[её]н\s+ли\s+ии|ты\s+подключен\s+к\s+(?:ии|нейросети)|какой\s+у\s+тебя\s+(?:ии|мозг)", t):
        cfg = ai_config()
        if cfg:
            return "Подключено: %s, модель %s." % (AI_PROVIDERS[cfg["provider"]]["title"], cfg["model"])
        return "Нейросеть не подключена. Скажи «настрой ИИ»."
    if re.fullmatch(r"(?:отключи|удали|забудь)\s+(?:ии|нейросеть|ключ(?:\s+api)?)", t):
        try:
            os.remove(ai_file())
        except OSError:
            pass
        return "Отключил нейросеть и удалил ключ из файла настроек."
    return None


Assistant._ai_system = _ai_system
Assistant._ai_history = _ai_history
Assistant._ai_route = _ai_route
Assistant._learned_dispatch = _learned_dispatch
Assistant._clip_text_for = _clip_text_for
Assistant.h_teach = _teach_handler
Assistant.h_longtext = _longtext_handler
Assistant.h_think = _think_handler
Assistant.h_aisetup = _aisetup_handler


class App:
    W = 230                                    # размер мини-виджета (вместе с аурой)

    def __init__(self, start_widget=False):
        self.q = queue.Queue()
        self.utt_q = queue.Queue()
        self.settings = load_settings()
        self.state, self.level = "idle", 0.0
        self.mode = "main"
        self.pop_phase, self.pop_x, self.pop_y, self.pop_target = "hidden", 0.0, 0, 0
        self.last_activity, self.voice_warned, self.widget_pos = 0.0, False, (0, 0)
        self.t0 = time.time()
        self.muted = False
        self.speaking, self.speaking_text, self.echo_est = False, "", 300.0
        self._last_tick = time.time()
        try:                                                # точный таймер Windows: без него Tk даёт ~64 кадра в секунду лишь на словах
            import ctypes
            ctypes.windll.winmm.timeBeginPeriod(1)
        except Exception:
            pass
        self.awaiting_until, self.await_silent = 0.0, False
        self.toast_win = self.toast_lbl = self.toast_job = None
        self.glow_win = self.glow_txt = self.glow_title = None
        self.say_lock = threading.Lock()
        self._timer_text, self._timer_check, self._net_warn = "", 0.0, 0.0
        UI["post"] = self._post
        UI["hold"] = self.start_hold
        UI["setting"] = self.set_setting
        UI["ai_setup"] = self.ai_setup
        UI["prewarm"] = lambda: threading.Thread(target=SPEAKER.prewarm, daemon=True).start()
        UI["quit"] = lambda: self.root.after(0, self.quit)
        UI["restart"] = self.restart_self
        self.fragment, self.processing, self.mic_started = None, False, False      # недосказанная фраза, идёт ли разбор, говорит ли человек
        self.assistant = Assistant(self.focus_away, self.alarm, self.ask_music, self.stop_everything, self.notify)

        self.root = tk.Tk()
        self.root.report_callback_exception = lambda *a: log_exc(*a)
        self.root.title("Mimic")
        self.root.configure(bg=BG)
        self.root.geometry("460x740")
        self.root.minsize(420, 680)
        try:
            self.root.iconbitmap(resource_path("mimic.ico"))
        except Exception:
            pass
        self.root.protocol("WM_DELETE_WINDOW", self.quit)
        self.always_var = tk.BooleanVar(value=bool(self.settings["always"]))
        self._build_main()
        self.root.update_idletasks()
        self.root.after(30, self._style_window)
        try:
            self.root.attributes("-alpha", 0.0)                 # мягкое появление окна
            self.root.after(80, self._fade_in)
        except Exception:
            pass
        self._build_widget()
        self.root.update_idletasks()
        self.root_hwnd = self._hwnd(self.root)
        self.root.after(16, self.tick)
        if start_widget:
            self.to_widget()
        threading.Thread(target=self._mic_loop, daemon=True).start()
        threading.Thread(target=self._proc_loop, daemon=True).start()
        if self.settings.get("speak", False):                            # без голоса нейроголос не прогреваем
            threading.Thread(target=SPEAKER.prewarm, daemon=True).start()   # заранее проверяем голос и кладём фразы в кеш
        self._post("status", self.idle_text())

    # ---------------- главное окно ----------------
    def idle_text(self):
        return "Скажите «Мимик, …» или нажмите кнопку" if self.always_var.get() \
            else "Нажмите кнопку и скажите команду"

    def _build_main(self):
        r = self.root
        tk.Label(r, text="M  I  M  I  C", bg=BG, fg="#f2f2f2", font=("Bahnschrift", 24, "bold")).pack(pady=(18, 0))
        tk.Label(r, text="ГОЛОСОВОЙ ПОМОЩНИК", bg=BG, fg="#8a1226", font=("Bahnschrift", 9, "bold")).pack(pady=(2, 0))
        tk.Frame(r, bg="#2a0710", height=1).pack(fill="x", padx=60, pady=(10, 0))
        self.main_canvas = tk.Canvas(r, width=260, height=260, bg=BG, highlightthickness=0)
        self.main_canvas.pack(pady=(2, 0))
        self.orb = Orb(self.main_canvas, 260, 44, BG)

        box, self.talk_btn = self._brutal_button(r, "ОБРАТИТЬСЯ К МИМИКУ", self.listen, size=15, padx=36, pady=15)
        box.pack(pady=10)

        self.status = tk.Label(r, text="", bg=BG, fg="#9a9ca8", font=("Segoe UI", 10), wraplength=400)
        self.status.pack(pady=(2, 2))
        self.timer_lbl = tk.Label(r, text="", bg=BG, fg="#ff4660", font=("Bahnschrift", 12, "bold"))
        self.timer_lbl.pack(pady=(0, 4))

        row = tk.Frame(r, bg=BG)
        row.pack(pady=(0, 6))
        tk.Checkbutton(row, text="Слушать слово «Мимик»", variable=self.always_var,
                       command=self.on_always, bg=BG, fg="#c9ccd6", selectcolor="#000000",
                       activebackground=BG, activeforeground="white",
                       font=("Segoe UI", 10)).grid(row=0, column=0, padx=6)

        self.log_box = scrolledtext.ScrolledText(
            r, height=8, bg="#050507", fg="#c9ccd6", relief="flat", bd=0, insertbackground="#050507",
            font=("Segoe UI", 10), wrap="word", state="disabled", padx=10, pady=8,
            highlightthickness=1, highlightbackground="#1c0409", highlightcolor="#1c0409")
        self.log_box.tag_config("me", foreground="#ff4660")
        self.log_box.tag_config("bot", foreground="#f2f2f2")
        self.log_box.tag_config("chat", foreground="#a88")
        self.log_box.tag_config("sys", foreground="#7b7d8a")
        self.log_box.pack(fill="both", expand=True, padx=20)

        self._brutal_button(r, "ДОБАВИТЬ МУЗЫКУ В БИБЛИОТЕКУ", lambda: self._music_dialog("files"),
                            size=9, padx=16, pady=7)[0].pack(pady=(10, 0))
        self._brutal_button(r, "МИНИ-ВИДЖЕТ  \u25cf", self.to_widget, size=10, padx=20, pady=8)[0].pack(pady=(10, 4))
        tk.Frame(r, bg=BG, height=10).pack()

    def _style_window(self):
        """Тёмная рамка окна (Windows 10/11) вместо белой."""
        try:
            import ctypes
            hwnd = ctypes.windll.user32.GetParent(self.root.winfo_id()) or self.root.winfo_id()
            dwm = ctypes.windll.dwmapi
            dwm.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(ctypes.c_int(1)), 4)            # тёмный режим
            dwm.DwmSetWindowAttribute(hwnd, 35, ctypes.byref(ctypes.c_int(0x00000000)), 4)   # цвет заголовка (Win 11)
            dwm.DwmSetWindowAttribute(hwnd, 36, ctypes.byref(ctypes.c_int(0x00F2F2F2)), 4)   # цвет текста заголовка
        except Exception:
            pass

    def _fade_in(self, a=0.0):
        try:
            a = min(1.0, a + 0.1)
            self.root.attributes("-alpha", a)
            if a < 1.0:
                self.root.after(16, self._fade_in, a)
        except Exception:
            try:
                self.root.attributes("-alpha", 1.0)
            except Exception:
                pass

    @staticmethod
    def _brutal_button(parent, text, command, size=11, padx=22, pady=10):
        """Чёрная кнопка с жёсткой тёмно-алой рамкой; при наведении рамка вспыхивает."""
        edge, hot = "#5a0010", "#ff1836"
        frame = tk.Frame(parent, bg=edge, padx=2, pady=2)
        btn = tk.Button(frame, text=text, command=command, font=("Bahnschrift", size, "bold"),
                        bg="#000000", fg="#f2f2f2", activebackground="#1c0006", activeforeground="#ffffff",
                        relief="flat", bd=0, padx=padx, pady=pady, cursor="hand2", takefocus=0)
        btn.pack()
        btn.bind("<Enter>", lambda e: (frame.config(bg=hot), btn.config(bg="#0d0003")))
        btn.bind("<Leave>", lambda e: (frame.config(bg=edge), btn.config(bg="#000000")))
        return frame, btn

    def on_always(self):
        self.settings["always"] = bool(self.always_var.get())
        save_settings(self.settings)
        self._post("status", self.idle_text())

    # ---------------- мини-виджет ----------------
    @staticmethod
    def _hwnd(win):
        try:
            import ctypes
            return ctypes.windll.user32.GetParent(win.winfo_id()) or win.winfo_id()
        except Exception:
            return None

    def _set_noactivate(self, win, on):
        """Окно не забирает фокус у других программ (нужно для копировать/вставить)."""
        try:
            import ctypes
            u = ctypes.windll.user32
            hwnd = self._hwnd(win)
            style = u.GetWindowLongW(hwnd, -20)
            flags = 0x08000000 | 0x00000080            # NOACTIVATE | TOOLWINDOW
            u.SetWindowLongW(hwnd, -20, (style | flags) if on else (style & ~0x08000000))
        except Exception:
            pass

    def _build_widget(self):
        w = self.w = tk.Toplevel(self.root)
        w.overrideredirect(True)
        try:
            w.attributes("-topmost", True)
            w.attributes("-transparentcolor", KEY)
        except tk.TclError:
            pass
        w.configure(bg=KEY)
        self.wc = tk.Canvas(w, width=self.W, height=self.W, bg=KEY,
                            highlightthickness=0, cursor="hand2")
        self.wc.pack()
        self.worb = Orb(self.wc, self.W, 34, KEY)
        sx, sy = w.winfo_screenwidth(), w.winfo_screenheight()
        self.widget_pos = (sx - self.W - 10, sy - self.W - 50)
        w.geometry("%dx%d+%d+%d" % (self.W, self.W, self.widget_pos[0], self.widget_pos[1]))

        self.menu = tk.Menu(w, tearoff=0)
        self.menu.add_command(label="Обратиться к Мимику", command=self.listen)
        self.menu.add_checkbutton(label="Слушать слово «Мимик»", variable=self.always_var,
                                  command=self.on_always)
        self.menu.add_command(label="Добавить музыку", command=lambda: self._music_dialog("files"))
        self.menu.add_command(label="Развернуть окно", command=self.to_main)
        self.menu.add_separator()
        self.menu.add_command(label="Выход", command=self.quit)

        self.wc.bind("<ButtonPress-1>", self._w_press)
        self.wc.bind("<B1-Motion>", self._w_move)
        self.wc.bind("<ButtonRelease-1>", self._w_release)
        self.wc.bind("<Button-3>", self._w_menu)
        w.withdraw()

    def _w_press(self, e):
        self._d0 = (e.x_root, e.y_root)
        self._p0 = (self.w.winfo_x(), self.w.winfo_y())
        self._moved = False

    def _w_move(self, e):
        dx, dy = e.x_root - self._d0[0], e.y_root - self._d0[1]
        if abs(dx) + abs(dy) > 6:
            self._moved = True
        if self._moved:
            self.w.geometry("+%d+%d" % (self._p0[0] + dx, self._p0[1] + dy))

    def _w_release(self, _):
        if not self._moved:
            self.listen()
        elif self.mode == "widget":
            self.widget_pos = (self.w.winfo_x(), self.w.winfo_y())

    def _w_menu(self, e):
        self._set_noactivate(self.w, False)
        try:
            self.w.focus_force()
            self.menu.tk_popup(e.x_root, e.y_root)
        finally:
            self.menu.grab_release()
            self._set_noactivate(self.w, True)

    def to_widget(self):
        self.mode = "widget"
        self.pop_phase = "hidden"
        self.root.withdraw()
        self.w.geometry("+%d+%d" % self.widget_pos)
        self.w.deiconify()
        self.w.lift()
        self._set_noactivate(self.w, True)
        try:
            self.w.attributes("-topmost", True)
        except tk.TclError:
            pass

    def to_main(self):
        self.mode = "main"
        self.pop_phase = "hidden"
        self._hide_toast()
        self.w.withdraw()
        self.root.deiconify()
        self.root.lift()

    # ---------------- шарик «вылезает» сбоку по имени ----------------
    def _pop_in(self):
        if self.mode == "widget":
            return
        sw, sh = self.w.winfo_screenwidth(), self.w.winfo_screenheight()
        self.last_activity = time.time()
        self.pop_target = sw - self.W // 2 - 60
        self.pop_y = int(sh * 0.45 - self.W / 2)
        if self.pop_phase == "hidden":
            self.pop_x = float(sw)
            self.w.geometry("+%d+%d" % (self.pop_x, self.pop_y))
            self.w.deiconify()
            self.w.lift()
            self._set_noactivate(self.w, True)
            try:
                self.w.attributes("-topmost", True)
            except tk.TclError:
                pass
        if self.pop_phase in ("hidden", "out"):
            self.pop_phase = "in"

    def _update_pop(self, now):
        if self.mode != "main" or self.pop_phase == "hidden":
            return
        sw = self.w.winfo_screenwidth()
        if self.state != "idle" or self.muted or now < self.awaiting_until:
            self.last_activity = now
        if self.pop_phase == "in":
            self.pop_x += (self.pop_target - self.pop_x) * 0.22
            if abs(self.pop_target - self.pop_x) < 1.0:
                self.pop_x, self.pop_phase = float(self.pop_target), "shown"
        elif self.pop_phase == "shown":
            if now - self.last_activity > 2.5:
                self.pop_phase = "out"
        elif self.pop_phase == "out":
            self.pop_x += (sw - self.pop_x) * 0.2 + 2
            if self.pop_x >= sw - 1:
                self.pop_phase = "hidden"
                self.w.withdraw()
                self._hide_toast()
                return
        if self.pop_phase in ("in", "out"):
            self.w.geometry("+%d+%d" % (int(self.pop_x), self.pop_y))

    def focus_away(self):
        """Если окно Mimic в фокусе - сворачиваем его, чтобы клавиши ушли в другую программу."""
        try:
            import ctypes
            if self.mode == "main" and ctypes.windll.user32.GetForegroundWindow() == self.root_hwnd:
                self._post("minimize", None)
                time.sleep(0.8)
        except Exception:
            pass

    # ---------------- подсказка у шара ----------------
    def _toast(self, text, force=False):
        if not force and not self.settings.get("show_text", True):
            return                                                       # текст у шара выключен («не показывай текст»)
        if self.mode != "widget" and self.pop_phase not in ("in", "shown"):
            return
        if self.toast_win is None:
            tw = self.toast_win = tk.Toplevel(self.root)
            tw.overrideredirect(True)
            try:
                tw.attributes("-topmost", True)
            except tk.TclError:
                pass
            self.toast_lbl = tk.Label(tw, bg="#15151f", fg="#f3f4f6", padx=12, pady=7,
                                      font=("Segoe UI", 10), wraplength=300, justify="left")
            self.toast_lbl.pack()
            tw.update_idletasks()
            self._set_noactivate(tw, True)
        self.toast_lbl.config(text=text)
        self.toast_win.update_idletasks()
        tw_w, tw_h = self.toast_win.winfo_reqwidth(), self.toast_win.winfo_reqheight()
        x = self.w.winfo_x() + self.W // 2 - tw_w // 2
        y = self.w.winfo_y() + self.W // 2 - 34 - tw_h - 8        # над самим шаром
        if y < 0:
            y = self.w.winfo_y() + self.W // 2 + 34 + 8
        x = max(0, min(x, self.w.winfo_screenwidth() - tw_w))
        self.toast_win.geometry("+%d+%d" % (x, y))
        self.toast_win.deiconify()
        self.toast_win.lift()
        if self.toast_job:
            self.root.after_cancel(self.toast_job)
        self.toast_job = self.root.after(min(24000, 4500 + len(text) * 45), self._hide_toast)

    def _hide_toast(self):
        if self.toast_win is not None:
            self.toast_win.withdraw()

    # ---------------- окно «Glow»: длинные ответы и тексты песен ----------------
    def _glow_show(self, title, text):
        if self.glow_win is None:
            tw = self.glow_win = tk.Toplevel(self.root)
            tw.overrideredirect(True)
            try:
                tw.attributes("-topmost", True)
            except tk.TclError:
                pass
            tw.configure(bg="#7a1f2a")                                   # тёмно-красная рамка в цвет шара
            inner = tk.Frame(tw, bg="#0d0d14")
            inner.pack(padx=2, pady=2, fill="both", expand=True)
            head = tk.Frame(inner, bg="#0d0d14")
            head.pack(fill="x")
            self.glow_title = tk.Label(head, text="", bg="#0d0d14", fg="#ff5a3c", font=("Segoe UI Semibold", 11), anchor="w", padx=12, pady=8)
            self.glow_title.pack(side="left", fill="x", expand=True)
            close = tk.Label(head, text="\u2715", bg="#0d0d14", fg="#9ca3af", font=("Segoe UI", 11), padx=10, cursor="hand2")
            close.pack(side="right")
            close.bind("<Button-1>", lambda e: self._glow_hide())
            body = tk.Frame(inner, bg="#0d0d14")
            body.pack(fill="both", expand=True)
            sb = tk.Scrollbar(body)
            sb.pack(side="right", fill="y")
            self.glow_txt = tk.Text(body, wrap="word", bg="#0d0d14", fg="#f3f4f6", font=("Segoe UI", 11), relief="flat", padx=14, pady=4, width=50, height=16,
                                    yscrollcommand=sb.set, cursor="arrow", borderwidth=0, highlightthickness=0, spacing2=3)
            self.glow_txt.pack(side="left", fill="both", expand=True)
            sb.config(command=self.glow_txt.yview)
            self.glow_txt.bind("<MouseWheel>", lambda e: self.glow_txt.yview_scroll(-1 * (e.delta // 120), "units"))
            tw.update_idletasks()
            self._set_noactivate(tw, True)
        self.glow_title.config(text=title)
        self.glow_txt.config(state="normal")
        self.glow_txt.delete("1.0", "end")
        self.glow_txt.insert("1.0", text)
        self.glow_txt.config(state="disabled")
        self.glow_txt.yview_moveto(0)
        self._hide_toast()
        self.glow_win.update_idletasks()
        w, h = self.glow_win.winfo_reqwidth(), self.glow_win.winfo_reqheight()
        sw, sh = self.w.winfo_screenwidth(), self.w.winfo_screenheight()
        x = self.w.winfo_x() + self.W + 6
        if x + w > sw:
            x = max(0, self.w.winfo_x() - w - 6)
        y = max(0, min(self.w.winfo_y() + self.W // 2 - h // 2, sh - h - 40))
        self.glow_win.geometry("+%d+%d" % (x, y))
        self.glow_win.deiconify()
        self.glow_win.lift()

    def _glow_hide(self):
        VIEW["glow"] = False
        if self.glow_win is not None:
            self.glow_win.withdraw()

    def _glow_scroll(self, direction):
        if self.glow_txt is not None:
            self.glow_txt.yview_scroll(int(direction) * 8, "units")

    def set_setting(self, key, value):
        self.settings[key] = value
        try:
            save_settings(self.settings)
        except Exception as e:
            log("настройки: %s" % e)

    def ai_setup(self, provider=None):
        """Окно подключения нейросети: выбор сервиса, ключ API, проверка. Ключ хранится в ai.json рядом с настройками."""
        def build():
            win = tk.Toplevel(self.root)
            win.title("Мимик: подключение нейросети")
            win.configure(bg="#15151f", padx=16, pady=14)
            try:
                win.attributes("-topmost", True)
            except tk.TclError:
                pass
            cfg = ai_config() or {}
            prov = tk.StringVar(value=provider or cfg.get("provider") or "claude")
            key = tk.StringVar(value="")
            model = tk.StringVar(value=cfg.get("model") if cfg.get("provider") == prov.get() else AI_PROVIDERS[prov.get()]["model"])
            fg, bg = "#f3f4f6", "#15151f"
            tk.Label(win, text="Нейросеть:", bg=bg, fg=fg).grid(row=0, column=0, sticky="w", pady=4)
            tk.OptionMenu(win, prov, *AI_PROVIDERS.keys()).grid(row=0, column=1, sticky="ew", pady=4)
            tk.Label(win, text="Ключ API:", bg=bg, fg=fg).grid(row=1, column=0, sticky="w", pady=4)
            entry = tk.Entry(win, textvariable=key, show="\u2022", width=48)
            entry.grid(row=1, column=1, pady=4)
            tk.Label(win, text="Модель:", bg=bg, fg=fg).grid(row=2, column=0, sticky="w", pady=4)
            tk.Entry(win, textvariable=model, width=48).grid(row=2, column=1, pady=4)
            note = tk.Label(win, text="Ключ сохраняется только на этом компьютере (файл ai.json в папке Mimic).\nДля Ollama ключ не нужен.", bg=bg, fg="#9ca3af", justify="left")
            note.grid(row=3, column=0, columnspan=2, sticky="w", pady=(6, 2))
            status = tk.Label(win, text="", bg=bg, fg=fg, wraplength=420, justify="left")
            status.grid(row=4, column=0, columnspan=2, sticky="w", pady=4)
            prov.trace_add("write", lambda *a: model.set(AI_PROVIDERS[prov.get()]["model"]))

            def save():
                p, k, m = prov.get(), key.get().strip(), model.get().strip()
                if not k and not AI_PROVIDERS[p].get("nokey"):
                    status.config(text="Вставь ключ API.", fg="#ff8080")
                    return
                ai_save(p, k, "" if m == AI_PROVIDERS[p]["model"] else m)
                status.config(text="Проверяю подключение…", fg="#facc15")

                def test():
                    try:
                        r = ai_ask("Ответь одним словом: ок", max_tokens=20, timeout=30)
                        msg = ("Работает: %s. Теперь я могу думать глубже." % r[:40], "#6ee7b7")
                    except Exception as e:
                        msg = ("Сохранил, но проверка не прошла: %s" % e, "#ff8080")
                    self.root.after(0, lambda: status.config(text=msg[0], fg=msg[1]))
                threading.Thread(target=test, daemon=True).start()
            row = tk.Frame(win, bg=bg)
            row.grid(row=5, column=0, columnspan=2, pady=(8, 0))
            tk.Button(row, text="Проверить и сохранить", command=save).pack(side="left", padx=4)
            tk.Button(row, text="Закрыть", command=win.destroy).pack(side="left", padx=4)
            entry.focus_set()
        self.root.after(0, build)

    # ---------------- прослушивание ----------------
    def _post(self, kind, value):
        self.q.put((kind, value))

    def want_mic(self):
        return bool(self.always_var_value()) or time.time() < self.awaiting_until

    def always_var_value(self):
        return self.settings.get("always", False)

    def arm(self, seconds, silent, status=True):
        """Следующую фразу считаем командой (без слова «Мимик»)."""
        self.awaiting_until = time.time() + seconds
        self.await_silent = silent
        self._post("state", "listening")
        if status:
            self._post("status", "Слушаю дальше…" if silent else "Слушаю… говорите")

    def listen(self):
        if self.muted:
            return
        self.arm(8, False)
        self._post("toast", "Слушаю…")

    def _fail(self, message):
        self._post("state", "error")
        self._post("status", message)
        self._post("toast", message)
        self._post("idle_later", 1.4)

    @staticmethod
    def _rms(buf):
        a = array("h")
        a.frombytes(bytes(buf))
        return math.sqrt(sum(x * x for x in a) / len(a)) if a else 0.0

    def _mic_loop(self):
        shown = False
        while True:
            if not self.want_mic():
                time.sleep(0.15)
                continue
            try:
                self._mic_session()
                shown = False
            except Exception as e:
                if not shown:
                    self._fail("Проблема с микрофоном: %s" % e)
                    shown = True
                self.awaiting_until = 0
                time.sleep(2.0)

    def _mic_session(self):
        import sounddevice as sd
        import speech_recognition as sr
        block = int(RATE * 0.05)
        frames, pre = [], []
        started, quiet, t_start, floor, mode = False, 0.0, 0.0, None, "wake"
        echo, b_frames, b_started, b_quiet, b_t0 = self.echo_est, [], False, 0.0, 0.0
        with sd.RawInputStream(samplerate=RATE, channels=1, dtype="int16", blocksize=block) as s:
            while self.want_mic():
                data = bytes(s.read(block)[0])
                lvl = self._rms(data)
                self.level = lvl
                now = time.time()
                if self.muted:
                    frames, pre, started = [], [], False
                    # Мимик сам говорит: слушаем «стоп» поверх его голоса (порог выше собственного эха)
                    if self.speaking and self.settings.get("barge_in", True):
                        if not b_started:
                            if lvl < echo * 2.0 + 300:
                                echo = echo * 0.97 + lvl * 0.03
                                self.echo_est = echo
                            if lvl > max(echo * 2.2 + 350, 900):
                                b_started, b_quiet, b_t0, b_frames = True, 0.0, now, [data]
                        else:
                            b_frames.append(data)
                            b_quiet = b_quiet + 0.05 if lvl < max(echo * 1.6 + 250, 600) else 0.0
                            if b_quiet >= 0.55 or now - b_t0 > 4.0:
                                voiced = len(b_frames) * 0.05 - b_quiet
                                b_started = False
                                if voiced >= 0.3:
                                    threading.Thread(target=self._process_barge, daemon=True,
                                                     args=(sr.AudioData(b"".join(b_frames), RATE, 2),)).start()
                                b_frames = []
                    else:
                        b_started, b_frames = False, []
                    continue
                if floor is None:
                    floor = lvl
                thr = min(max(floor * 2.8, 160.0), 2500.0)      # тихий микрофон тоже слышим
                if not started:
                    if lvl < thr:
                        floor = floor * 0.97 + lvl * 0.03
                    pre.append(data)
                    pre = pre[-12:]                              # 0,6 с до начала фразы: первое слово не обрезается
                    if lvl > thr:
                        started, quiet, t_start = True, 0.0, now
                        self.mic_started = True
                        frames = list(pre)
                        if now < self.awaiting_until:
                            mode = "follow" if self.await_silent else "cmd"
                        else:
                            mode = "wake"
                    elif self.awaiting_until and now > self.awaiting_until:
                        silent = self.await_silent
                        self.awaiting_until = 0
                        if silent:
                            self._post("state", "idle")
                        else:
                            self._fail("Я ничего не услышал")
                else:
                    frames.append(data)
                    quiet = quiet + 0.05 if lvl < thr * 0.85 else 0.0
                    patient = now < LISTEN["patient_until"]
                    if quiet >= (1.4 if patient else END_SILENCE) or now - t_start > (25 if patient else 12):
                        speech = len(frames) * 0.05 - quiet
                        started = False
                        self.mic_started = False
                        if speech >= 0.35:
                            if mode != "wake" and now >= LISTEN["hold_until"]:          # во время «подумаю» окно ожидания не гасим
                                self.awaiting_until = 0
                            self.utt_q.put((sr.AudioData(enhance_audio(b"".join(frames)), RATE, 2), mode))
                        frames, pre = [], []

    @staticmethod
    def _recognize(audio, prefer_wake=False):
        """Распознаёт речь; берёт все варианты Google и выбирает тот, где слышно «Мимик»."""
        import speech_recognition as sr
        rec = sr.Recognizer()
        rec.operation_timeout = 8                             # раньше мог висеть бесконечно
        res = None
        for attempt in (1, 2):
            try:
                res = rec.recognize_google(audio, language="ru-RU", show_all=True)
                break
            except sr.UnknownValueError:
                raise
            except Exception as e:
                if attempt == 2:
                    raise e if isinstance(e, sr.RequestError) else sr.RequestError(str(e))
        alts = [a.get("transcript", "") for a in (res.get("alternative") or [])] if isinstance(res, dict) else []
        alts = [a for a in alts if a]
        if not alts:
            raise sr.UnknownValueError()
        if prefer_wake:
            for a in alts:
                if find_wake(a)[0]:
                    return a
        return alts[0]

    def _process_barge(self, audio):
        """Фраза, сказанная поверх голоса Мимика: «стоп» останавливает всё, «Мимик, ...» перебивает."""
        try:
            text = self._recognize(audio, prefer_wake=True)
        except Exception:
            return
        low, spoken = norm(text), norm(self.speaking_text)
        if not low or low in spoken:
            return                                               # это эхо собственного голоса
        found, rest = find_wake(text)
        words = norm(rest).split()
        log("перебил: %r" % text)
        if STOP_RE.search(" " + norm(rest) + " ") and len(words) <= 4:
            self.stop_everything(text)
            hr = hold_request(canonicalize(strip_lead(norm(rest))))
            if hr:
                self.start_hold(hr[0])
        elif found and words:
            stop_speech()
            self.utt_q.put((audio, "wake"))

    def stop_everything(self, why=""):
        """«Стоп»: обрывает речь, чтение чата, ожидание «да», отложенное выключение."""
        log("СТОП: %r" % why)
        stop_speech()
        a = self.assistant
        a.pending_power = a.pending_delete = None
        a.pending_timer = a.pending_note = a.pending_alarm = False
        if time.time() < a.shutdown_until:
            subprocess.Popen(["shutdown", "/a"], creationflags=NO_WINDOW)
            a.shutdown_until = 0
        if re.search(r"музык|трек|песн", norm(why)):
            a.music.stop()
        self._post("status", "Остановлено")
        self._post("toast", "Стоп")

    def _proc_loop(self):
        while True:
            audio, mode = self.utt_q.get()
            self.processing = True
            try:
                self._process(audio, mode)
            except Exception as e:
                self._fail("Ошибка: %s" % e)
            finally:
                self.muted = False
                self.processing = False

    # ---------------- ожидание: «подумаю», недосказанные фразы ----------------
    def start_hold(self, secs):
        """Человек думает или отошёл: до конца паузы молчим и слушаем только «Мимик ...», «я готов» или явную команду."""
        stop_speech()
        LISTEN["hold_until"] = time.time() + secs
        self.fragment = None
        self.awaiting_until, self.await_silent = LISTEN["hold_until"], True

    def _settle(self):
        """После ответа: если идёт пауза «подумаю» - продолжаем ждать, иначе обычное окно прослушивания."""
        self.muted = False
        self._post("state", "idle")
        self._post("status", "Жду. Скажи «Мимик» или «я готов», когда надумаешь")
        self.awaiting_until, self.await_silent = LISTEN["hold_until"], True

    def _has_pending(self):
        a = self.assistant
        return bool(a.pending_power or a.pending_delete or a.pending_timer or a.pending_note or a.pending_alarm or a.pending_search
                    or getattr(a, "pending_alarm_time", None))

    @staticmethod
    def _only_filler(text):
        words = [re.sub(r"[^а-яёa-z\-]", "", w) for w in text.lower().split()]
        words = [w for w in words if w]
        return bool(words) and len(words) <= 5 and all(w in FILLERS for w in words)

    def _hanging(self, text):
        """Фраза оборвана на полуслове («включи музыку и...», «поставь таймер на...») - подождём продолжение."""
        if self._has_pending():
            return False
        words = [w.replace("ё", "е") for w in re.sub(r"[^\w\s-]", "", text.lower()).split()]
        if len(words) < 2:
            return False
        if words[-1] in HANG_WORDS:
            return True
        return " ".join(words[-2:]) in ("потому что", "как будто", "то есть", "в общем", "для того", "как бы")

    def _wait_more(self, text):
        self.fragment = (text, time.time())
        self.arm(7, True)
        threading.Timer(7.5, self._flush_fragment, args=(self.fragment[1], 0)).start()

    def _flush_fragment(self, stamp, tries):
        """Продолжения не было: выполняем то, что успели сказать (без висящих слов), или забываем обрывок."""
        fr = self.fragment
        if not fr or fr[1] != stamp:
            return
        if (self.processing or self.mic_started or not self.utt_q.empty()) and tries < 3:
            threading.Timer(3.0, self._flush_fragment, args=(stamp, tries + 1)).start()
            return
        self.fragment = None
        words = fr[0].split()
        while words and re.sub(r"[^\w-]", "", words[-1].lower()).replace("ё", "е") in HANG_WORDS:
            words.pop()
        cmd = " ".join(words)
        if len(words) >= 2:
            self._post("pop", None)
            self._run_command(cmd, cmd)
        else:
            self._post("state", "idle")

    def _leave_hold(self, text, found, rest):
        """Во время паузы: решает, надо ли отвечать. Возвращает 'cmd' (выполнить), 'ack' (человек вернулся) или None (молчим дальше)."""
        low = norm(text)
        if found:
            LISTEN["hold_until"] = 0.0
            return "cmd" if rest else "ack"
        if RELEASE_RE.fullmatch(strip_lead(low) or low):
            LISTEN["hold_until"] = 0.0
            return "ack"
        t2 = canonicalize(strip_lead(low))
        w = t2.split()
        if len(w) >= 2 and (w[0] in VERB_SET or w[0] in INFINITIVES.values()):
            LISTEN["hold_until"] = 0.0
            return "cmd"
        return None

    def _process(self, audio, mode):
        import speech_recognition as sr
        holding = time.time() < LISTEN["hold_until"]
        if mode != "wake" and not holding:
            self._post("state", "thinking")
            self._post("status", "Распознаю…")
        try:
            text = self._recognize(audio, prefer_wake=(mode == "wake"))
        except sr.UnknownValueError:
            if holding:
                self.awaiting_until = LISTEN["hold_until"]
            elif mode == "cmd":
                self._fail("Не разобрал речь, повторите")
            elif mode == "follow":
                self._post("state", "idle")
            return
        except sr.RequestError as e:
            log("распознавание речи недоступно: %s" % e)
            if holding:
                self.awaiting_until = LISTEN["hold_until"]
            elif mode != "wake":
                self._fail("Нет связи с распознаванием речи (нужен интернет)")
            elif time.time() - self._net_warn > 30:        # раньше молчали - и Мимик «не отзывался»
                self._net_warn = time.time()
                self._post("status", "Нет связи с распознаванием речи - Мимик вас не слышит")
            return
        log("услышал (%s): %r" % (mode, text))
        found, rest = split_wake(text)
        if holding and mode != "wake":
            decision = self._leave_hold(text, found, rest)
            if decision is None:
                self.awaiting_until = LISTEN["hold_until"]          # человек всё ещё думает - молчим
                return
            if decision == "ack":
                self._post("pop", None)
                self._say(random.choice(WAKE_ACK), 10, silent=False)
                return
            self._post("pop", None)
        if mode == "wake":
            if not found:
                return                                   # обычный разговор - игнорируем
            self._post("pop", None)                      # шарик выезжает сбоку
            if not rest:
                self._say(random.choice(WAKE_ACK), 8, silent=False)
                return
            command = rest
        else:
            command = rest if found else text
            if not command:
                self._say(random.choice(WAKE_ACK), 8, silent=False)
                return
        # терпение: «эээ...», «включи музыку и...» - не отвечаем, ждём продолжение
        prev, self.fragment = self.fragment, None
        base = prev[0] if prev and time.time() - prev[1] < 9 and mode != "wake" else ""
        if self._only_filler(command):
            self._wait_more(base)
            return
        command = (base + " " + command).strip()
        if self._hanging(command):
            self._wait_more(command)
            return
        self._run_command(command, text)

    def _run_command(self, command, text):
        self._post("log", "Вы: " + text)
        self.muted = True
        self._post("state", "thinking")
        think()
        log("команда: %r" % command)
        reply = self.assistant.handle(command)
        log("ответ: %s" % reply)
        shown = strip_markup(reply)
        self._post("log", "Мимик: " + shown)
        self._post("status", shown)
        big = len(shown) > 260 or shown.count("\n") >= 4
        if big and self.settings.get("show_text", True):
            show_glow("Мимик", shown)                                    # длинный ответ - в отдельное окно, его можно скрыть
        self._post("toast", "«%s»\n%s" % (text, "Ответ в окне. Скрыть: «убери текст»." if big and self.settings.get("show_text", True) else shown))
        self._say(reply, 15 if reply.rstrip().endswith("?") else 10, silent=True)

    def _say(self, reply, follow=10, silent=True):
        if LISTEN.get("quiet"):                          # «помолчи», «щас подумаю»: ответ без голоса, тихий сигнал
            LISTEN["quiet"] = False
            stop_speech()
            try:
                import winsound
                winsound.Beep(660, 70)
            except Exception:
                pass
            self._settle()
            return
        if not self.settings.get("speak", False):         # режим без голоса: ответ уже на экране, шарик не «говорит», а сразу слушает
            self.speaking, self.speaking_text, self.muted = False, "", False
            if time.time() < LISTEN["hold_until"]:
                self._settle()
                return
            if follow and time.time() < LISTEN["patient_until"]:
                follow = max(follow, 30)
            if follow:
                self.arm(follow, silent, status=False)
            else:
                self._post("state", "idle")
            return
        if not self.say_lock.acquire(timeout=30):        # два голоса одновременно не говорят; застрявшие фразы не копим
            log("озвучка занята, фраза пропущена: %r" % reply[:60])
            return
        try:
            self.muted = True
            self.speaking, self.speaking_text = True, strip_markup(reply)
            self._post("state", "speaking")
            try:
                which = SPEAKER.speak(reply)
                log("голос: %s (%s)" % (which, SPEAKER.error or "ок"))
            finally:
                self.speaking = False
                time.sleep(0.25)
                while not self.utt_q.empty():
                    try:
                        self.utt_q.get_nowait()
                    except queue.Empty:
                        break
                self.muted = False
        finally:
            self.say_lock.release()
        if time.time() < LISTEN["hold_until"]:
            self._settle()
            return
        if follow and time.time() < LISTEN["patient_until"]:
            follow = max(follow, 30)                     # «слушай внимательно»: ждём подольше
        if follow:
            self.arm(follow, silent)
        else:
            self._post("state", "idle")

    def alarm(self, item):
        """Сработал таймер или будильник (из фонового потока): шарик выезжает, сигнал, голос."""
        if item.get("kind") == "alarm":
            text = "Будильник! Сейчас %s." % item["label"]
            beeps = 6
        else:
            text = "Таймер на %s закончился." % fmt_duration(item["secs"])
            beeps = 3
        log("сработало: %s" % text)
        self._post("pop", None)
        self._post("log", "Мимик: " + text)
        self._post("status", text)
        self._post("toast", "\u23f0 " + text)
        self.muted = True
        try:
            import winsound
            for _ in range(beeps):
                winsound.Beep(1100, 220)
                time.sleep(0.12)
        except Exception:
            pass
        self._say(text, follow=0)

    # ---------------- музыкальная библиотека ----------------
    def notify(self, text):
        """Сообщение от фоновой задачи (например, «проверка завершена»)."""
        self._post("log", "Мимик: " + text)
        threading.Thread(target=self._say, args=(text, 0), daemon=True).start()

    def ask_music(self, kind):
        self._post("music_dialog", kind)

    def _music_dialog(self, kind):
        from tkinter import filedialog
        try:
            if kind == "folder":
                folder = filedialog.askdirectory(title="Папка с музыкой")
                paths = MusicPlayer.scan(folder) if folder else []
            else:
                paths = filedialog.askopenfilenames(
                    title="Выбери треки для библиотеки",
                    filetypes=[("Музыка", "*.mp3 *.wav *.wma *.m4a *.aac *.flac *.ogg"), ("Все файлы", "*.*")])
        except Exception as e:
            log_exc(*sys.exc_info())
            return
        if not paths:
            return
        added = self.assistant.music.add(list(paths))
        total = len(self.assistant.music.lib)
        msg = ("Добавил в библиотеку %d %s. Всего %d. Скажи: включи музыку." %
               (added, plural(added, ("трек", "трека", "треков")), total)) if added else \
            "Новых треков не добавилось: они уже в библиотеке или формат не подходит."
        self._post("log", "Мимик: " + msg)
        threading.Thread(target=self._say, args=(msg, 0), daemon=True).start()

    # ---------------- цикл анимации ----------------
    def _log(self, line):
        self.log_box.config(state="normal")
        tag = "me" if line.startswith("Вы:") else "bot" if line.startswith("Мимик:") else "chat" if line.startswith("Чат:") else "sys"
        self.log_box.insert("end", line + "\n", tag)
        self.log_box.see("end")
        self.log_box.config(state="disabled")

    def tick(self):
        t0 = time.perf_counter()
        try:
            self._tick()
        except Exception:
            log_exc(*sys.exc_info())
        spent = (time.perf_counter() - t0) * 1000.0
        self.root.after(max(1, int(16 - spent)), self.tick)        # цель - 60 кадров в секунду

    def _tick(self):
        try:
            while True:
                kind, value = self.q.get_nowait()
                if kind == "state":
                    self.state = value
                elif kind == "status":
                    self.status.config(text=value)
                elif kind == "log":
                    self._log(value)
                elif kind == "toast":
                    self._toast(value)
                elif kind == "toast_force":
                    self._toast(value, force=True)
                elif kind == "toast_hide":
                    self._hide_toast()
                elif kind == "glow":
                    self._glow_show(*value)
                elif kind == "glow_hide":
                    self._glow_hide()
                elif kind == "glow_scroll":
                    self._glow_scroll(value)
                elif kind == "music_dialog":
                    self.root.after(60, self._music_dialog, value)      # после тика, чтобы анимация не замирала
                elif kind == "pop":
                    self._pop_in()
                elif kind == "minimize":
                    self.root.iconify()
                elif kind == "idle_later":
                    self.root.after(int(value * 1000), self._back_to_idle)
        except queue.Empty:
            pass
        now = time.time()
        t = now - self.t0
        self.level *= 0.85 ** (min(now - self._last_tick, 0.1) * 60.0)     # затухание не зависит от частоты кадров
        self._last_tick = now
        armed = bool(self.settings.get("always"))
        self._update_pop(now)
        if self.mode == "widget" or self.pop_phase != "hidden":
            self.worb.draw(self.state, t, self.level, armed)
        if self.mode == "main" and self.root.state() == "normal":
            self.orb.draw(self.state, t, self.level, armed)
        mu = self.assistant.music
        if mu.thread:
            mu.set_duck(self.state != "idle" or self.muted or now < self.awaiting_until)
        if now - self._timer_check > 0.4:                # подпись «⏰ 4:32» под статусом
            self._timer_check = now
            rem = self.assistant.timers.remaining()
            bits = ["\u23f0 " + fmt_clock(x) for x in rem[:3]]
            if self.assistant.sw_start is not None or self.assistant.sw_acc:
                bits.append("\u23f1 " + fmt_clock(int(self.assistant.sw_elapsed())))
            bits += ["будильник " + x["label"] for x in self.assistant.alarms.items[:2]]
            text = "    ".join(bits)
            if text != self._timer_text:
                self._timer_text = text
                self.timer_lbl.config(text=text)

    def _back_to_idle(self):
        if self.state == "error":
            self.state = "idle"

    def restart_self(self):
        """Запускает свежую копию Мимика и закрывает эту."""
        try:
            args = [sys.executable] + (sys.argv[1:] if getattr(sys, "frozen", False) else sys.argv)
            subprocess.Popen(args, cwd=os.path.dirname(os.path.abspath(sys.argv[0])) or None)
        except Exception as e:
            log("перезапуск: %s" % e)
            return
        self.root.after(0, self.quit)

    def quit(self):
        try:
            self.root.destroy()
        finally:
            os._exit(0)

    def run(self):
        self.root.mainloop()


def test_voice():
    """Диагностика голоса: python mimic.py --test-voice"""
    print("Python:", sys.version)
    print("Журнал:", os.path.join(os.path.dirname(settings_file()), "mimic.log"))
    data = load_settings()
    data.pop("no_rhvoice", None)
    save_settings(data)
    _rm(voice_flag())
    print("Основной голос: нейроголос Microsoft Dmitry (edge-tts), нужен интернет; кеш фраз:", EdgeEngine.cache_dir())
    try:
        import ssl, aiohttp, edge_tts
        print("OpenSSL:", ssl.OPENSSL_VERSION, "| aiohttp:", aiohttp.__version__, "| edge-tts:", getattr(edge_tts, "__version__", "?"))
    except Exception as e:
        print("не удалось определить версии:", e)
    t0 = time.time()
    try:
        EDGE.get("Проверка голоса. Я Мимик.")
        print("edge-tts работает, синтез занял %.1f с (способ подключения №%d)" % (time.time() - t0, EDGE.ssl_variant))
        ok, rest = speak_neural(prepare_speech("Привет! Я Мимик. Сегодня 12:30, заряд 87%, свободно 1,5 ГБ. Говорю голосом Дмитрия."))
        print("Озвучка:", "готово" if ok else "не вышла, остаток: %r" % rest)
    except Exception as e:
        print("edge-tts НЕ работает:", e)
        print("Попробуй: python -m pip install -U edge-tts aiohttp certifi  (и проверь интернет, VPN и антивирус с проверкой HTTPS)")
    print("Запасной голос Александр (RHVoice), папка данных:", Speaker.data_dir())
    ok = SPEAKER.load()
    print("RHVoice загружен:", ok, "| голос:", SPEAKER.voice_id, "| ошибка:", SPEAKER.error)
    if SPEAKER.tts is not None:
        try:
            import winsound
            data = SPEAKER.synth("Привет! Я Мимик. Это запасной голос Александра.")
            print("Синтез удался, байт:", len(data))
            winsound.PlaySound(data, winsound.SND_MEMORY)
        except Exception:
            traceback.print_exc()
    games = steam_games(True)
    print("Игры Steam найдено:", len(games), list(games.values())[:8])


if __name__ == "__main__":
    multiprocessing.freeze_support()          # без этого движок голоса в exe запускал ещё одну копию Mimic
    setup_logging()
    check_voice_crash()
    FOLDERS.start()                           # фоновый список папок на всех дисках
    if "--test-voice" in sys.argv:
        test_voice()
    else:
        App(start_widget="--widget" in sys.argv).run()
