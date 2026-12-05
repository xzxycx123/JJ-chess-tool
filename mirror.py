import ctypes
import os
import re
import subprocess
from collections import deque
from ctypes import wintypes
from pathlib import Path
from threading import Thread

from PIL import Image, ImageGrab


ROOT = Path(__file__).resolve().parent
SCRCPY_DIR = ROOT / "scrcpy-win64-v5.0.1"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
DEVICE_LINE = re.compile(r"-->\s+\([^)]+\)\s+(\S+)")
TEXTURE_LINE = re.compile(r"Texture:\s+(\d+)x(\d+)")


def enable_dpi_awareness():
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))


class Mirror:
    def __init__(self):
        self.process = None
        self.title = f"象棋助手 · 手机投屏 [{os.getpid()}]"
        self.output = deque(maxlen=16)
        self.serial = None
        self.texture = None
        self.user32 = ctypes.windll.user32
        self.user32.FindWindowW.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR)
        self.user32.FindWindowW.restype = wintypes.HWND
        self.user32.IsIconic.argtypes = (wintypes.HWND,)
        self.user32.IsIconic.restype = wintypes.BOOL

    def start(self):
        if self.running:
            return
        executable = SCRCPY_DIR / "scrcpy.exe"
        if not executable.is_file():
            raise ValueError(f"找不到 scrcpy：{executable}")
        self.output = deque(maxlen=16)
        self.serial = None
        self.texture = None
        self.process = subprocess.Popen(
            [str(executable), "--no-control", "--no-audio", "--render-driver=software",
             "--window-width=425", f"--window-title={self.title}"],
            cwd=SCRCPY_DIR, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace",
            creationflags=NO_WINDOW,
        )
        Thread(target=self._collect, args=(self.process,), daemon=True).start()

    def _collect(self, process):
        with process.stdout:
            for line in process.stdout:
                if process is not self.process:
                    return
                self.output.append(line.strip())
                device = DEVICE_LINE.search(line)
                texture = TEXTURE_LINE.search(line)
                if device and self.serial is None:
                    self.serial = device[1]
                if texture:
                    self.texture = int(texture[1]), int(texture[2])

    @property
    def running(self) -> bool:
        return self.process is not None and self.process.poll() is None

    def window(self):
        return self.user32.FindWindowW(None, self.title)

    def problem(self) -> str:
        lines = self.output.copy()
        detail = "\n".join(lines).lower()
        if "unauthorized" in detail:
            return "请在手机上允许 USB 调试，然后重新连接。"
        if "multiple" in detail and "device" in detail:
            return "检测到多台 Android 设备。请仅保留需要投屏的设备，然后重新连接。"
        if "offline" in detail:
            return "Android 设备离线。请重插数据线并确认手机已解锁。"
        if "no adb device" in detail or "could not find any" in detail or "no devices" in detail:
            return "未检测到 Android 设备。请连接数据线、开启 USB 调试后重试。"
        for line in reversed(lines):
            if line.startswith("ERROR:") or "Permission denied" in line:
                return f"scrcpy 启动失败。{line}"
        return "投屏已关闭。请连接 Android 手机后重试。"

    def capture(self) -> Image.Image:
        window = self.window()
        if not window:
            raise ValueError("请先连接投屏，待 scrcpy 显示棋盘后再抓取。")
        if self.user32.IsIconic(window):
            raise ValueError("请恢复最小化的 scrcpy 窗口，再抓取棋盘。")
        try:
            frame = ImageGrab.grab(window=window)
        except OSError as error:
            raise ValueError("无法读取 scrcpy 窗口。请确认投屏仍在运行，然后重试。") from error
        texture = self.texture
        if texture:
            frame = frame.crop(_video_bounds(frame.size, texture))
        frame = prepare_frame(frame, trim=texture is None)
        frame.info["scrcpy_texture"] = texture
        return frame

    def tap(self, frame: Image.Image, point: tuple[float, float]):
        texture = frame.info.get("scrcpy_texture")
        if not self.running or not self.serial or not texture or texture != self.texture:
            raise ValueError("无法确认投屏设备及画面尺寸，请重新连接投屏。")
        if not (SCRCPY_DIR / "adb.exe").is_file():
            raise ValueError("找不到 scrcpy 自带的 adb.exe。")
        command = _tap_command(frame.size, texture, point)
        return subprocess.Popen(
            [str(SCRCPY_DIR / "adb.exe"), "-s", self.serial, "shell", command],
            cwd=SCRCPY_DIR, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            stdin=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace",
            creationflags=NO_WINDOW,
        )

    def close(self):
        if self.running:
            self.process.terminate()
            self.process.wait(timeout=2)


def _video_bounds(window: tuple[int, int], texture: tuple[int, int]):
    width, height = window
    video_width, video_height = texture
    scale = min(width / video_width, height / video_height)
    drawn_width = max(1, round(video_width * scale))
    drawn_height = max(1, round(video_height * scale))
    left, top = (width - drawn_width) // 2, (height - drawn_height) // 2
    return left, top, left + drawn_width, top + drawn_height


def _tap_command(frame_size, texture, point) -> str:
    width, height = frame_size
    video_width, video_height = texture
    x, y = point
    if not (0 <= x < width and 0 <= y < height):
        raise ValueError("推荐走法超出投屏画面，请校准棋盘。")

    # Map each point against the current Android display size. The device
    # may be using an override or a video encoder with a different resolution.
    orient = '"$w" -lt "$h"' if video_width > video_height else '"$w" -gt "$h"'
    commands = [
        "display=$(wm size) || exit 2",
        'size=${display##* }',
        'case "$size" in *[!0-9x]*|*x*x|x*|*x) exit 2;; *x*) ;; *) exit 2;; esac',
        'w=${size%x*}; h=${size#*x}',
        '[ "$w" -gt 0 ] && [ "$h" -gt 0 ] || exit 2',
        f"if [ {orient} ]; then t=$w; w=$h; h=$t; fi",
        f'diff=$((w * {video_height} - h * {video_width}))',
        f'[ "$((diff * 50))" -le "$((w * {video_height}))" ] && '
        f'[ "$((-diff * 50))" -le "$((w * {video_height}))" ] || exit 2',
        f'input tap "$((w * {int(x)} / {width}))" "$((h * {int(y)} / {height}))"',
    ]
    return "; ".join(commands)


def prepare_frame(image: Image.Image, trim=True) -> Image.Image:
    frame = image.convert("RGB")
    content = frame.convert("L").point(lambda value: 255 if value > 18 else 0).getbbox()
    if not content:
        raise ValueError("当前画面是黑屏。请唤醒并解锁手机，打开象棋棋盘后重试。")
    if trim:
        frame = frame.crop(content)
    if frame.width < 150 or frame.height < 230:
        raise ValueError("截图太小。请放大投屏窗口后重试。")
    return frame
