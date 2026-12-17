# -*- coding: utf-8 -*-
"""
FFmpeg 工具箱  ·  单文件 GUI
=====================================================================
六个一键式功能：
    1. 视频转封装
    2. 视频 / 音频流合并
    3. 视频拼接（多段视频头尾合并）
    4. 封装软字幕（按容器自动选择 MP4 / MKV 命令）
    5. 问题视频的检测及修复
    6. 视频压缩 / 重新编码（可选硬件加速 NVENC / QSV）

设计要点：
    * 仅依赖 Python 标准库 + 系统已安装的 ffmpeg / ffprobe
    * 全部用 subprocess 参数列表调用，绝不拼 shell 命令行、绝不 shell=True
      —— 中文 / 日文 / 韩文 / 俄文 / 阿拉伯文 / 表情符号 / & ( ) % ! ^ 空格
         等任意文件名都能原样正确传递
    * 原生 Windows WM_DROPFILES 拖放，DragQueryFileW 宽字符读取，Unicode 无损
    * 后台线程执行 + 队列刷新 UI，界面不卡顿，可随时取消
    * 启动时自检运行环境（FFmpeg / ffprobe / 编码器 / 硬件加速），不满足即弹窗提示
"""
from __future__ import annotations

import ctypes
import itertools
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from ctypes import wintypes

import tkinter as tk
from tkinter import ttk, filedialog, messagebox

IS_WIN = os.name == "nt"
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if IS_WIN else 0
# 打包成单文件 exe 后 __file__ 指向临时解压目录，配置必须落在 exe 同目录才能持久保存
BASE_DIR = (os.path.dirname(sys.executable) if getattr(sys, "frozen", False)
            else os.path.dirname(os.path.abspath(__file__)))
CONFIG_PATH = os.path.join(BASE_DIR, "ffmpeg_toolkit_config.json")

# --------------------------------------------------------------------------
# 容器 / 文件类型
# --------------------------------------------------------------------------
VIDEO_EXTS = {
    ".mp4", ".mkv", ".mov", ".m4v", ".avi", ".ts", ".m2ts", ".mts", ".flv",
    ".webm", ".wmv", ".mpg", ".mpeg", ".vob", ".3gp", ".ogv", ".rmvb", ".asf",
}
AUDIO_EXTS = {
    ".mp3", ".aac", ".m4a", ".flac", ".wav", ".ogg", ".opus", ".wma",
    ".ac3", ".dts", ".ape", ".aiff", ".aif", ".caf", ".amr", ".mp2", ".oga",
}
SUB_EXTS = {".srt", ".ass", ".ssa", ".vtt", ".sub", ".sbv", ".txt", ".scc"}
MP4_FAMILY = {".mp4", ".m4v", ".mov"}          # 需要 mov_text
MKV_FAMILY = {".mkv"}                           # 字幕流可直接 copy
SUB_CAPABLE = MP4_FAMILY | MKV_FAMILY

REMUX_FORMATS = [
    ("MP4  (.mp4)", ".mp4"),
    ("MKV  (.mkv)", ".mkv"),
    ("MOV  (.mov)", ".mov"),
    ("M4V  (.m4v)", ".m4v"),
    ("TS   (.ts)", ".ts"),
    ("FLV  (.flv)", ".flv"),
    ("AVI  (.avi)", ".avi"),
    ("WebM (.webm)", ".webm"),
]

# --------------------------------------------------------------------------
# 视频压缩 / 重新编码参数表
# --------------------------------------------------------------------------
COMPRESS_CODECS = [
    ("H.264 / AVC  (libx264)", "libx264", ".mp4"),
    ("H.265 / HEVC (libx265)", "libx265", ".mp4"),
    ("AV1          (libaom-av1)", "libaom-av1", ".mp4"),
    ("VP9          (libvpx-vp9)", "libvpx-vp9", ".webm"),
]
CODEC_DEFAULT_CRF = {"libx264": 23, "libx265": 28, "libaom-av1": 30, "libvpx-vp9": 32}
# x264 / x265 的 CRF 为 0~51，AV1 / VP9 为 0~63；档位一律以该编码器默认值为锚点
CODEC_CRF_MAX = {"libx264": 51, "libx265": 51, "libaom-av1": 63, "libvpx-vp9": 63}
PRESET_LABELS = ["最快", "较快", "平衡", "较慢", "最慢"]
PRESET_VALUES = {
    "libx264":    ["ultrafast", "veryfast", "medium", "slow", "veryslow"],
    "libx265":    ["ultrafast", "veryfast", "medium", "slow", "veryslow"],
    "libaom-av1": ["8", "7", "5", "3", "1"],          # -cpu-used
    "libvpx-vp9": ["8", "5", "2", "1", "0"],          # -cpu-used
    "nvenc":      ["p1", "p3", "p4", "p6", "p7"],
    "qsv":        ["veryfast", "faster", "medium", "slow", "veryslow"],
}
HW_BACKENDS = ["自动选择（NVENC 优先）", "NVENC (NVIDIA)", "QSV (Intel 核显)"]
HW_ENCODER = {
    "libx264":    {"nvenc": "h264_nvenc", "qsv": "h264_qsv"},
    "libx265":    {"nvenc": "hevc_nvenc", "qsv": "hevc_qsv"},
    "libaom-av1": {"nvenc": "av1_nvenc"},
    "libvpx-vp9": {},
}
# 探测实际能否初始化（不只是列表里有）
HW_PROBE = {"nvenc": "h264_nvenc", "qsv": "h264_qsv"}
AUDIO_CODECS = [("复制原音轨（不重编码）", "copy"), ("AAC", "aac"),
                ("MP3", "libmp3lame"), ("Opus", "libopus")]
COMPRESS_CONTAINERS = [("MP4  (.mp4)", ".mp4"), ("MKV  (.mkv)", ".mkv"),
                       ("WebM (.webm)", ".webm")]
RESOLUTIONS = [("保持原始", "keep"), ("1080p  1920×1080", "1920x1080"),
               ("720p  1280×720", "1280x720"), ("480p  854×480", "854x480"),
               ("自定义宽高…", "custom")]

# --------------------------------------------------------------------------
# 主题
# --------------------------------------------------------------------------
BG = "#1b1d23"
CARD = "#252830"
CARD2 = "#2d313b"
FG = "#e8eaf0"
MUTED = "#9aa1b1"
ACCENT = "#4c8bf5"
OK_C = "#57d38c"
ERR_C = "#ff6b6b"
WARN_C = "#ffc857"
LOG_BG = "#14161b"
# 具名字体：所有控件引用同一批字体对象，窗口缩放时只改 size 即可全局生效
FONT = "AppUIFont"             # 常规
FONT_B = "AppUIFontBold"       # 常规加粗
FONT_T = "AppUITitleFont"      # 标题
FONT_S = "AppUIFontSmall"      # 说明文字
FONT_XS = "AppUIFontTiny"      # 顶部状态提示（版本 / 硬件）
FONT_NUM = "AppUINumFont"      # 数值输入框（略小于正文，避免框体突兀）
MONO = "AppUIMonoFont"         # 等宽日志
BASE_PT = {FONT: 17, FONT_B: 17, FONT_T: 24, FONT_S: 15,
           FONT_XS: 13, FONT_NUM: 16, MONO: 15}
BASE_GEOM = (2200, 1870)       # 字体缩放的基准窗口尺寸；横向放宽以便长文件名单行显示

# CRF 档位文案：说结果、给动作，不说量化参数；(档位名, 强调色, 可操作建议)
CRF_TIERS = [
    ("接近视觉无损", ACCENT, "肉眼几乎看不出与原片的差别，但文件明显变大。适合收藏或母版，日常分享通常没必要。"),
    ("高画质", ACCENT, "画质很好、文件偏大。想再小一点，把数值调大 2~3。"),
    ("平衡 · 推荐", OK_C, "画质与体积较平衡，不确定就用这个值。想更清晰调小 2~3，想更小调大 2~3。"),
    ("体积优先", WARN_C, "文件更小，快速运动的画面细节开始有损失。适合手机观看或网络传输。"),
    ("画质下降明显", ERR_C, "压缩痕迹会比较明显，建议只用于临时预览或草稿。"),
]


def crf_tier(v, default):
    """返回档位序号 0~4；以该编码器默认值为中心做相对分档，不写死 18/23/28。"""
    if v <= default - 6:
        return 0
    if v <= default - 1:
        return 1
    if v <= default + 4:
        return 2
    if v <= default + 10:
        return 3
    return 4


def crf_segments(default, cmax):
    """刻度条五段边界，覆盖 0~cmax 且与 crf_tier 的分档一一对应。"""
    return [(0, default - 6, "接近无损"),
            (default - 5, default - 1, "高画质"),
            (default, default + 4, "平衡"),
            (default + 5, default + 10, "省体积"),
            (default + 11, cmax, "画质下降")]


def dec(b) -> str:
    """容错解码 ffmpeg 输出（可能 UTF-8 / GBK / 本地代码页）。"""
    if isinstance(b, str):
        return b
    encs = ["utf-8", "gbk"]
    if IS_WIN:
        encs.append("mbcs")
    for e in encs:
        try:
            return b.decode(e)
        except (UnicodeDecodeError, LookupError):
            continue
    return b.decode("utf-8", "replace")


def ext_of(p: str) -> str:
    return os.path.splitext(p)[1].lower()


def is_video(p: str) -> bool:
    return ext_of(p) in VIDEO_EXTS


def is_audio(p: str) -> bool:
    return ext_of(p) in AUDIO_EXTS


def is_sub(p: str) -> bool:
    return ext_of(p) in SUB_EXTS


def short(p: str, n: int = 68) -> str:
    """日志里缩略显示长路径（不影响实际执行路径）。"""
    s = str(p)
    return s if len(s) <= n else s[: n // 2 - 2] + " … " + s[-(n // 2 - 2):]


def display_cmd(args) -> str:
    """仅用于展示；真实执行用参数列表，不经过 shell。"""
    out = []
    for a in args:
        a = str(a)
        out.append('"' + a + '"' if (not a or any(c.isspace() for c in a)) else a)
    return " ".join(out)


# 源媒体常见「非致命但会刷屏」的告警特征 → 普通人能懂的说明
SOURCE_SIGNS = [
    (r"Timestamps are unset|pts has no value|pts_has_no_value",
     "缺时间戳（部分数据包没有 PTS/DTS）"),
    (r"sps_id \d+ out of range|non-existing PPS|non-existing SPS",
     "H.264 参数集异常（码流不完整或非标准）"),
    (r"Input buffer exhausted|channel element .* is not allocated|"
     r"Error submitting packet to decoder|Invalid data found",
     "音视频数据包损坏（解码器无法读完整帧）"),
    (r"concealing .* errors|corrupt|error while decoding|decode_slice_error",
     "码流存在损坏帧"),
]
# 这些是 ffmpeg 的 warning / deprecated 提示，不该染成红色「错误」
SOURCE_SOFT_WARN = re.compile(
    r"Timestamps are unset|pts has no value|This is deprecated|"
    r"deprecated and will stop working|Application provided invalid|"
    r"non-monotonous DTS", re.I)


def classify_source_warnings(lines):
    """把 ffmpeg 的 stderr 归类成「源文件问题」中文说明，去重后返回列表。"""
    text = "\n".join(lines or [])
    return [desc for pat, desc in SOURCE_SIGNS if re.search(pat, text, re.I)]


def unique_output(dirpath: str, stem: str, ext: str, avoid=(), suffix: str = "") -> str:
    """生成不覆盖任何现有文件的输出路径。"""
    if not ext.startswith("."):
        ext = "." + ext
    avoid_n = {os.path.normcase(os.path.abspath(a)) for a in avoid if a}
    base = stem + suffix
    for i in itertools.count():
        name = base + ("" if i == 0 else "_%d" % i) + ext
        p = os.path.join(dirpath, name)
        if os.path.exists(p):
            continue
        if os.path.normcase(os.path.abspath(p)) in avoid_n:
            continue
        return p


def popen_kw() -> dict:
    return dict(
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=CREATE_NO_WINDOW,
    )


def run_quiet(args, timeout=25):
    """同步跑 ffprobe 等短命令，返回 (code, stdout_text, stderr_text)。"""
    try:
        p = subprocess.run(args, capture_output=True, timeout=timeout,
                           stdin=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW)
        return p.returncode, dec(p.stdout), dec(p.stderr)
    except Exception as e:
        return -1, "", str(e)


def find_bin(name: str) -> str:
    p = shutil.which(name)
    if p:
        return os.path.abspath(p)
    cands = []
    for env in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        d = os.environ.get(env)
        if d:
            cands.append(os.path.join(d, "ffmpeg", "bin", name + ".exe"))
    cands += [
        os.path.join("D:", os.sep, "MediaSoftware", "ffmpeg", "bin", name + ".exe"),
        os.path.join("C:", os.sep, "ffmpeg", "bin", name + ".exe"),
    ]
    for c in cands:
        if os.path.isfile(c):
            return os.path.abspath(c)
    return ""


def subtitle_codec(ext: str) -> str:
    """MP4 家族必须转 mov_text；MKV 家族可直接 copy（srt / ass / webvtt）。"""
    return "mov_text" if ext in MP4_FAMILY else "copy"


def encode_video_args(soft_codec, hw=None, preset=2, mode="crf", crf=23, bitrate=2000):
    """生成 -c:v 及质量控制参数，返回 (参数列表, 是否硬件编码)。

    hw: None=软件编码，'nvenc' / 'qsv'=硬件编码（该编码无硬件实现时自动退回软件）。
    preset: 0~4 对应「最快 … 最慢」；mode: 'crf' 恒定质量 / 'bitrate' 目标码率。
    """
    preset = max(0, min(4, int(preset)))
    try:
        crf = max(0, min(CODEC_CRF_MAX.get(soft_codec, 51), int(crf)))
    except (TypeError, ValueError):
        crf = CODEC_DEFAULT_CRF.get(soft_codec, 23)
    try:
        bitrate = max(50, int(bitrate))
    except (TypeError, ValueError):
        bitrate = 2000
    enc = HW_ENCODER.get(soft_codec, {}).get(hw) if hw else None
    if enc:
        if hw == "nvenc":
            args = ["-c:v", enc, "-preset", PRESET_VALUES["nvenc"][preset],
                    "-pix_fmt", "yuv420p"]
            args += (["-rc", "constqp", "-qp", str(crf)] if mode == "crf"
                     else ["-rc", "vbr", "-b:v", "%dk" % bitrate])
        else:
            args = ["-c:v", enc, "-preset", PRESET_VALUES["qsv"][preset]]
            args += (["-global_quality", str(crf)] if mode == "crf"
                     else ["-b:v", "%dk" % bitrate])
        return args, True
    if soft_codec in ("libaom-av1", "libvpx-vp9"):
        args = ["-c:v", soft_codec, "-cpu-used", PRESET_VALUES[soft_codec][preset]]
        args += (["-crf", str(crf), "-b:v", "0"] if mode == "crf"
                 else ["-b:v", "%dk" % bitrate])
    else:
        args = ["-c:v", soft_codec, "-preset", PRESET_VALUES[soft_codec][preset]]
        args += (["-crf", str(crf)] if mode == "crf" else ["-b:v", "%dk" % bitrate])
    args += ["-pix_fmt", "yuv420p"]
    return args, False


# ==========================================================================
# 原生 Windows 拖放（零第三方依赖，Unicode 宽字符）
# ==========================================================================
class NativeDrop:
    WM_DROPFILES = 0x0233
    WM_DESTROY = 0x0002
    GWLP_WNDPROC = -4

    def __init__(self, root, sink):
        """sink 为 queue.Queue：窗口过程只投递事件，绝不在此调用 Tk 函数。

        Tk 的 mainloop 会释放 GIL，若从 ctypes 窗口过程回调里重入 Tcl
        （after_idle / tk.call），会触发 PyEval_RestoreThread fatal error。
        """
        self.sink = sink
        self.ok = False
        self._cb = None
        self.old = 0
        self.hwnd = None
        if not IS_WIN:
            return
        try:
            self.user32 = ctypes.windll.user32
            self.shell32 = ctypes.windll.shell32
            ctypes.windll.ole32.OleInitialize(None)

            P = ctypes.c_void_p
            WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND,
                                         wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
            self.WNDPROC = WNDPROC
            self.user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
            self.user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, P]
            self.user32.CallWindowProcW.restype = ctypes.c_ssize_t
            self.user32.CallWindowProcW.argtypes = [P, wintypes.HWND, wintypes.UINT,
                                                   wintypes.WPARAM, wintypes.LPARAM]
            self.shell32.DragAcceptFiles.argtypes = [wintypes.HWND, wintypes.BOOL]
            self.shell32.DragQueryFileW.restype = wintypes.UINT
            self.shell32.DragQueryFileW.argtypes = [P, wintypes.UINT, wintypes.LPWSTR, wintypes.UINT]
            self.shell32.DragQueryPoint.restype = wintypes.BOOL
            self.shell32.DragQueryPoint.argtypes = [P, ctypes.POINTER(wintypes.POINT)]
            self.shell32.DragFinish.argtypes = [P]

            self.hwnd = wintypes.HWND(root.winfo_id())
            self._cb = WNDPROC(self._proc)
            setter = getattr(self.user32, "SetWindowLongPtrW", None) or self.user32.SetWindowLongW
            setter.restype = ctypes.c_ssize_t
            setter.argtypes = [wintypes.HWND, ctypes.c_int, P]
            self._setter = setter
            self.old = setter(self.hwnd, self.GWLP_WNDPROC,
                              ctypes.cast(self._cb, ctypes.c_void_p))
            if not self.old:
                raise RuntimeError("SetWindowLongPtrW 返回空")
            caller = getattr(self.user32, "CallWindowProcW", None) or self.user32.CallWindowProcW
            caller.restype = ctypes.c_ssize_t
            caller.argtypes = [P, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
            self._caller = caller
            self.shell32.DragAcceptFiles(self.hwnd, True)
            self.ok = True
        except Exception as e:
            print("[拖放初始化失败，仍可使用选择文件按钮]", e, file=sys.stderr)

    def _proc(self, hwnd, msg, wparam, lparam):
        if msg == self.WM_DROPFILES:
            hd = ctypes.c_void_p(wparam)
            pt = wintypes.POINT()
            has_pt = bool(self.shell32.DragQueryPoint(hd, ctypes.byref(pt)))
            n = self.shell32.DragQueryFileW(hd, 0xFFFFFFFF, None, 0)
            paths = []
            for i in range(n):
                ln = self.shell32.DragQueryFileW(hd, i, None, 0) + 1
                buf = ctypes.create_unicode_buffer(ln)
                self.shell32.DragQueryFileW(hd, i, buf, ln)
                if buf.value:
                    paths.append(os.path.normpath(buf.value))
            self.shell32.DragFinish(hd)
            x, y = (pt.x, pt.y) if has_pt else (None, None)
            self.sink.put(("drop", paths, x, y))
            return 0
        if msg == self.WM_DESTROY:
            try:
                self._setter(hwnd, self.GWLP_WNDPROC, ctypes.c_void_p(self.old))
            except Exception:
                pass
            return self._caller(ctypes.c_void_p(self.old), hwnd, msg, wparam, lparam)
        return self._caller(ctypes.c_void_p(self.old), hwnd, msg, wparam, lparam)

    def restore(self):
        if self.ok and self.old:
            try:
                self._setter(self.hwnd, self.GWLP_WNDPROC, ctypes.c_void_p(self.old))
            except Exception:
                pass
            try:
                ctypes.windll.ole32.OleUninitialize()
            except Exception:
                pass
            self.ok = False


# ==========================================================================
# 通用组件：拖放区
# ==========================================================================
class DropZone(ttk.LabelFrame):
    is_dropzone = True

    def __init__(self, parent, app, title, kind="video", single=True, on_change=None):
        super().__init__(parent, text=title, padding=(10, 8))
        self.app = app
        self.kind = kind
        self.single = single
        self.on_change = on_change
        self.paths = []

        self.label = tk.Label(self, text="⬇  把文件拖到这里，或点击此区域选择文件",
                              bg=CARD2, fg=MUTED, font=FONT, anchor="w", justify="left",
                              padx=10, pady=9, relief="flat", cursor="hand2",
                              wraplength=1500)
        self.label._wrap_fit = True
        self.label.pack(fill="x", pady=(0, 8))
        self.label.bind("<Button-1>", lambda e: self.pick())
        self.label.bind("<Enter>", lambda e: self.label.configure(bg="#353a47"))
        self.label.bind("<Leave>", lambda e: self.label.configure(bg=CARD2))

        bar = ttk.Frame(self)
        bar.pack(fill="x")
        ttk.Button(bar, text="选择文件…", command=self.pick, width=13).pack(side="left")
        ttk.Button(bar, text="清空", command=self.clear, width=7).pack(side="left", padx=6)
        self.hint = ttk.Label(bar, text=self._accept_hint(), foreground=MUTED)
        self.hint.pack(side="left", padx=10)

    def _accept_hint(self):
        return {"video": "接受视频文件", "audio": "接受音频文件",
                "subtitle": "接受字幕文件（可多个）", "any": "接受任意文件"}.get(self.kind, "")

    def _filetypes(self):
        if self.kind == "video":
            return [("视频文件", " ".join("*" + e for e in sorted(VIDEO_EXTS))), ("所有文件", "*.*")]
        if self.kind == "audio":
            return [("音频文件", " ".join("*" + e for e in sorted(AUDIO_EXTS))), ("所有文件", "*.*")]
        if self.kind == "subtitle":
            return [("字幕文件", " ".join("*" + e for e in sorted(SUB_EXTS))), ("所有文件", "*.*")]
        return [("所有文件", "*.*")]

    def pick(self):
        ps = filedialog.askopenfilenames(title="选择文件", filetypes=self._filetypes())
        if ps:
            self.add_paths([os.path.normpath(p) for p in ps])

    def _match(self, p):
        if self.kind == "any":
            return True
        return {"video": is_video, "audio": is_audio, "subtitle": is_sub}[self.kind](p)

    def add_paths(self, paths):
        good = [p for p in paths if self._match(p)]
        if not good:
            return 0
        if self.single:
            self.paths = [good[0]]
        else:
            for p in good:
                if os.path.normcase(p) not in {os.path.normcase(q) for q in self.paths}:
                    self.paths.append(p)
        self._refresh()
        return len(good)

    def clear(self):
        self.paths = []
        self._refresh()

    def _refresh(self):
        if not self.paths:
            self.label.configure(text="⬇  把文件拖到这里，或点击此区域选择文件", fg=MUTED)
        elif self.single:
            self.label.configure(text="📄  " + self.paths[0], fg=FG)
        else:
            # 批量时最多显示 3 行，避免列表把整个页签撑高；路径保持完整不缩略
            txt = "\n".join("📄  " + p for p in self.paths[:3])
            if len(self.paths) > 3:
                txt += "\n… 共 %d 个文件（将依次批量处理）" % len(self.paths)
            self.label.configure(text=txt, fg=FG)
        if self.kind == "video" and self.app is not None:
            try:
                self.app.show_source_info(self.paths[0] if self.paths else None)
            except Exception:
                pass
        if self.on_change:
            self.on_change()

    def get(self):
        return self.paths[0] if self.paths else None

    def all(self):
        return list(self.paths)

    def count(self):
        return len(self.paths)


# ==========================================================================
# 通用组件：输出位置
# ==========================================================================
class OutputSelector(ttk.LabelFrame):
    def __init__(self, parent, app, on_change=None, default_ext=".mp4", allow_inplace=True):
        super().__init__(parent, text="输出位置", padding=(10, 8))
        self.app = app
        self.on_change = on_change
        self.default_ext = default_ext
        self.allow_inplace = allow_inplace
        self.mode = tk.StringVar(value="original")
        self.custom_dir = tk.StringVar(value="")

        top = ttk.Frame(self)
        top.pack(fill="x")
        ttk.Radiobutton(top, text="原文件目录（自动命名，推荐）", value="original",
                        variable=self.mode, command=self._changed).pack(side="left")
        ttk.Radiobutton(top, text="自定义目录", value="custom",
                        variable=self.mode, command=self._changed).pack(side="left", padx=(18, 0))
        if allow_inplace:
            ttk.Radiobutton(top, text="同目录同名覆盖（原地替换）", value="inplace",
                            variable=self.mode, command=self._changed).pack(side="left", padx=(18, 0))

        row = ttk.Frame(self)
        row.pack(fill="x", pady=(8, 4))
        self.entry = ttk.Entry(row, textvariable=self.custom_dir)
        self.entry.pack(side="left", fill="x", expand=True)
        ttk.Button(row, text="浏览…", command=self.browse, width=8).pack(side="left", padx=(6, 0))
        self.prev = ttk.Label(self, text="输出：—", foreground=MUTED, font=FONT_S,
                              wraplength=1500)
        self.prev._wrap_fit = True
        self.prev.pack(fill="x", pady=(2, 0))
        self._changed(notify=False)

    def _changed(self, notify=True):
        st = "normal" if self.mode.get() == "custom" else "disabled"
        self.entry.configure(state=st)
        if notify and self.on_change:
            self.on_change()

    def browse(self):
        d = filedialog.askdirectory(title="选择输出目录")
        if d:
            self.custom_dir.set(os.path.normpath(d))
            self._changed()

    def get(self, input_path, suffix="", ext=None, reserved=()):
        """返回 (输出路径, 原地替换目标 或 None)。

        reserved：批量时已分配给其它作业的输出路径，避免同名互相覆盖。
        """
        ext = ext or self.default_ext
        if not ext.startswith("."):
            ext = "." + ext
        inp = os.path.abspath(input_path)
        dirp = os.path.dirname(inp)
        stem = os.path.splitext(os.path.basename(inp))[0]
        avoid = [inp] + list(reserved or ())
        mode = self.mode.get()
        if mode == "inplace" and not self.allow_inplace:
            raise ValueError("此功能不支持原地覆盖，请选择「原文件目录」或「自定义目录」")
        if mode == "inplace":
            tmp = unique_output(dirp, stem, ext, avoid=avoid, suffix=".__fftmp__")
            target = os.path.join(dirp, stem + ext)
            return tmp, target
        if mode == "custom":
            dirp = self.custom_dir.get().strip()
            if not dirp:
                raise ValueError("请先选择自定义输出目录")
            if not os.path.isdir(dirp):
                raise ValueError("输出目录不存在：\n" + dirp)
        return unique_output(dirp, stem, ext, avoid=avoid, suffix=suffix), None

    def set_preview(self, text):
        self.prev.configure(text="输出：" + text)


# ==========================================================================
# 主应用
# ==========================================================================
class App:
    def __init__(self, root):
        self.root = root
        self.q = queue.Queue()
        self.busy = False
        self.cancel_event = threading.Event()
        self._batch_n, self._batch_i = 1, 0     # 批量作业总数 / 当前索引（主线程维护）
        self.proc = None
        self.ffmpeg = ""
        self.ffprobe = ""
        self.cfg = {}
        self.bin_code = -1
        self.encoders = set()            # ffmpeg -encoders 解析出的编码器集合
        self.encoders_ready = False
        self.hw_caps = {}                # 硬件后端是否真的能初始化
        self.hw_enabled = tk.BooleanVar(value=False)
        self.hw_backend = tk.StringVar(value=HW_BACKENDS[0])
        self.source_info = {}            # 当前原文件探测结果（供压缩页复用）
        self._source_path = ""           # 正在显示的原文件路径

        root.title("FFmpeg 工具箱")
        root.geometry("%dx%d" % BASE_GEOM)
        root.minsize(1520, 1700)
        root.configure(bg=BG)
        self._init_fonts()
        self._style()
        self._build_header()
        self._build_source_bar()
        self._load_config()              # 先加载配置，压缩页才能恢复已保存的参数
        self._build_tabs()
        self._build_footer()
        self.dnd = NativeDrop(root, self.q)
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        root.bind("<Configure>", self._on_configure)
        root.after_idle(self._sync_font_scale)   # 窗口映射后按真实尺寸校准一次
        root.after(60, self._poll)
        root.after(200, self._start_env_probe)
        self._env_retry = 0
        root.after(800, self._env_check)
        self.log("欢迎使用 FFmpeg 工具箱。六个页签均为「选文件 → 选项 → 输出 → 执行」的一键式流程。", "ok")
        self.log("拖放支持：可直接把文件拖到对应虚线区域；也可点击区域选择文件；拉动窗口可同步放大字号。", "info")
        self.log("视频拼接：拖入多个视频，按列表顺序头尾合并；智能模式会自动选择无损直拼或重编码。", "info")
        self.log("重新编码时如需提速，可勾选右上角「⚡ 硬件加速」；硬件编码失败会弹窗询问是否回退软件编码。", "info")

    # ---------------------------- 字体与窗口缩放 ----------------------------
    def _init_fonts(self):
        from tkinter import font as tkfont
        fam = "Microsoft YaHei UI"
        specs = [
            (FONT, fam, BASE_PT[FONT], "normal"),
            (FONT_B, fam, BASE_PT[FONT_B], "bold"),
            (FONT_T, fam, BASE_PT[FONT_T], "bold"),
            (FONT_S, fam, BASE_PT[FONT_S], "normal"),
            (FONT_XS, fam, BASE_PT[FONT_XS], "normal"),
            (FONT_NUM, fam, BASE_PT[FONT_NUM], "bold"),
            (MONO, "Consolas", BASE_PT[MONO], "normal"),
        ]
        names = set(self.root.tk.call("font", "names"))
        self._font_specs = []
        for name, family, size, weight in specs:
            if name in names:
                f = tkfont.Font(root=self.root, name=name, exists=True)
            else:
                f = tkfont.Font(root=self.root, name=name, family=family,
                                size=size, weight=weight)
            f.configure(family=family, size=size, weight=weight)
            self._font_specs.append((f, size))
        self._font_scale = 1.0

    def _on_configure(self, ev):
        """窗口放大/缩小时，字号按窗口相对基准尺寸等比变化。"""
        if ev.widget is not self.root or not hasattr(self, "_font_specs"):
            return
        self._apply_ratio(ev.width, ev.height)

    def _sync_font_scale(self):
        self._apply_ratio(self.root.winfo_width(), self.root.winfo_height())

    def _apply_ratio(self, w, h):
        if w < 200 or h < 200:
            return
        # 文件名 / 路径类标签：折行宽度跟随窗口真实可用宽度，尽量单行完整显示
        fit = max(600, int(w - 66))
        if fit != getattr(self, "_wrap_fit_val", None):
            self._wrap_fit_val = fit
            for widget in self._all_widgets(self.root):
                if getattr(widget, "_wrap_fit", False):
                    try:
                        if int(widget.cget("wraplength")) != fit:
                            widget.configure(wraplength=fit)
                    except (tk.TclError, TypeError, ValueError):
                        pass
        r = min(w / BASE_GEOM[0], h / BASE_GEOM[1])
        r = max(0.8, min(2.6, r))
        if abs(r - self._font_scale) < 0.02:
            return
        self._font_scale = r
        for f, base in self._font_specs:
            f.configure(size=max(7, int(round(base * r))))
        # 说明文字 / 拖放区的折行宽度同步放宽，避免字号变大后行数暴增
        for widget in self._all_widgets(self.root):
            if isinstance(widget, tk.Label) and getattr(widget, "_auto_wrap", False):
                widget.configure(wraplength=int(getattr(widget, "_wrap_base", 900) * r))
            elif isinstance(widget, tk.Label) and getattr(widget, "_wrap_base", 0):
                widget.configure(wraplength=int(widget._wrap_base * r))

    @staticmethod
    def _all_widgets(w):
        yield w
        for c in w.winfo_children():
            yield from App._all_widgets(c)

    # ---------------------------- UI 基础 ----------------------------
    def _make_tick_images(self, n=26):
        """勾选框图片：未选中为空框；选中为蓝底 + 白色对勾（clam 主题原本是 X 形）。"""
        def build(fill, border, tick=None):
            im = tk.PhotoImage(width=n, height=n, master=self.root)
            im.put(border, to=(1, 1, n - 2, n - 2))
            im.put(fill, to=(3, 3, n - 4, n - 4))
            if tick:
                def seg(x0, y0, x1, y1, w):
                    steps = max(abs(x1 - x0), abs(y1 - y0)) * 3
                    for i in range(steps + 1):
                        t = i / steps
                        x, y = x0 + (x1 - x0) * t, y0 + (y1 - y0) * t
                        r = w // 2
                        im.put(tick, to=(int(x) - r, int(y) - r,
                                         int(x) + r, int(y) + r))
                # 一短一长两段斜线构成 ✓，不是交叉的 X
                seg(round(n * .22), round(n * .52), round(n * .42), round(n * .72), 3)
                seg(round(n * .42), round(n * .72), round(n * .80), round(n * .30), 4)
            return im
        self._tick_images = [
            build("#eef1f7", "#8b93a5"),              # 默认：空框
            build("#3a3e49", "#555b68"),              # 禁用：空框
            build("#3a3e49", "#555b68", "#9aa1b1"),  # 禁用 + 选中
            build("#ffffff", ACCENT),                 # 悬停：空框
            build("#629bff", "#629bff", "#ffffff"),   # 悬停 + 选中
            build(ACCENT, ACCENT, "#ffffff"),         # 选中：蓝底白对勾
        ]
        return self._tick_images

    def _install_tick_style(self, s):
        """用自定义图片元素替换 Checkbutton.indicator，保留 clam 的布局与点击区域。"""
        n = 26
        un, un_dis, sel_dis, un_act, sel_act, sel = self._make_tick_images(n)
        try:
            s.element_create("Tick.indicator", "image", str(un),
                             ("disabled", "!selected", str(un_dis)),
                             ("disabled", "selected", str(sel_dis)),
                             ("!disabled", "active", "!selected", str(un_act)),
                             ("!disabled", "active", "selected", str(sel_act)),
                             ("!disabled", "selected", str(sel)),
                             width=n, sticky="w")
        except tk.TclError:
            return
        def swap(node):
            out = []
            for name, opts in node:
                d = dict(opts) if opts else None
                if d and "children" in d:
                    d["children"] = swap(d["children"])
                out.append(("Tick.indicator" if name == "Checkbutton.indicator" else name, d))
            return out
        try:
            # 直接覆盖 clam 的默认 TCheckbutton 布局，所有勾选框自动使用新图形
            lay = swap(s.layout("TCheckbutton"))
            s.layout("TCheckbutton", lay)
            s.layout("Tick.TCheckbutton", lay)
        except tk.TclError:
            pass

    def _style(self):
        s = ttk.Style()
        try:
            s.theme_use("clam")
        except tk.TclError:
            pass
        s.configure(".", background=BG, foreground=FG, font=FONT, borderwidth=0)
        s.configure("TFrame", background=BG)
        s.configure("TLabel", background=BG, foreground=FG)
        s.configure("TLabelframe", background=BG, bordercolor="#3a3e49", relief="solid", borderwidth=1)
        s.configure("TLabelframe.Label", background=BG, foreground=ACCENT, font=FONT_B)
        s.configure("TButton", background=CARD2, foreground=FG, bordercolor="#454a57",
                    relief="flat", padding=(9, 6))
        s.map("TButton", background=[("active", "#3b4250"), ("disabled", "#262932")],
              foreground=[("disabled", MUTED)])
        s.configure("Accent.TButton", background=ACCENT, foreground="#ffffff",
                    font=FONT_B, padding=(14, 9))
        s.map("Accent.TButton", background=[("active", "#629bff"), ("disabled", "#35456a")])
        s.configure("TEntry", fieldbackground=CARD2, foreground=FG, insertcolor=FG,
                    bordercolor="#454a57", relief="flat", padding=5, font=FONT)
        # 下拉箭头：clam 主题由 arrowsize 控制箭头大小
        s.configure("TCombobox", fieldbackground=CARD2, background=CARD2,
                    foreground=FG, bordercolor="#454a57", arrowcolor=FG,
                    arrowsize=26, relief="flat", padding=6)
        s.map("TCombobox", fieldbackground=[("readonly", CARD2)],
              foreground=[("readonly", FG)])
        # 勾选框 / 单选框：indicatorsize 放大点击图标，padding 放大整体点击区域
        for sty in ("TCheckbutton", "TRadiobutton"):
            s.configure(sty, background=BG, foreground=FG,
                        indicatorsize=26, indicatormargin=(2, 2, 10, 2),
                        indicatorbackground="#eef1f7",
                        indicatorforeground=ACCENT, padding=(3, 7))
            s.map(sty, background=[("active", BG)],
                  indicatorbackground=[("active", "#ffffff")])
        s.configure("TNotebook", background=BG, borderwidth=0, tabmargins=(4, 6, 4, 0))
        s.configure("TNotebook.Tab", background=CARD, foreground=MUTED, padding=(20, 9),
                    borderwidth=0, font=FONT)
        s.map("TNotebook.Tab", background=[("selected", ACCENT)], foreground=[("selected", "#ffffff")])
        s.configure("TProgressbar", background=ACCENT, troughcolor=CARD2,
                    bordercolor=CARD2, lightcolor=ACCENT, darkcolor=ACCENT)
        self.root.option_add("*TCombobox*Listbox.background", CARD2)
        self.root.option_add("*TCombobox*Listbox.foreground", FG)
        self.root.option_add("*TCombobox*Listbox.selectBackground", ACCENT)
        self.root.option_add("*TCombobox*Listbox.font", FONT)
        self._install_tick_style(s)

    def _build_header(self):
        h = ttk.Frame(self.root, padding=(10, 10, 10, 6))
        h.pack(fill="x")
        tk.Label(h, text="FFmpeg 工具箱", bg=BG, fg=FG, font=FONT_T).pack(side="left")
        ttk.Button(h, text="⚙ 设置", command=self.settings, width=10).pack(side="right")
        self.hw_check = ttk.Checkbutton(h, text="⚡ 硬件加速", variable=self.hw_enabled,
                                        command=self._on_hw_toggle)
        self.hw_check.pack(side="right", padx=(0, 16))
        self.hw_label = ttk.Label(h, text="硬件：探测中…", foreground=MUTED,
                                  font=FONT_XS)
        self.hw_label.pack(side="right", padx=(0, 16))
        self.bin_label = ttk.Label(h, text="FFmpeg：检测中…", foreground=MUTED,
                                   font=FONT_XS)
        self.bin_label.pack(side="right", padx=18)

    def _build_source_bar(self):
        """原文件信息：分辨率 / 码率 / 帧率 / 编码格式，拖入或选择文件后自动探测。"""
        box = ttk.LabelFrame(self.root, text="原文件信息", padding=(10, 5))
        box.pack(fill="x", padx=14, pady=(0, 4))
        self.src_fields = {}
        for key, title in [("file", "文件"), ("res", "分辨率"),
                           ("bitrate", "码率"), ("fps", "帧率"), ("codec", "编码格式")]:
            f = ttk.Frame(box)
            f.pack(side="left", padx=(0, 22))
            ttk.Label(f, text=title + "：", foreground=MUTED, font=FONT_S).pack(side="left")
            lab = ttk.Label(f, text="—", foreground=FG, font=FONT_S)
            lab.pack(side="left")
            self.src_fields[key] = lab

    def show_source_info(self, path):
        """切换当前原文件；探测放后台线程，结果经队列回主线程显示。"""
        path = path or ""
        if path == self._source_path:
            return
        self._source_path = path
        self.source_info = {}
        for lab in self.src_fields.values():
            lab.configure(text="—")
        if not path:
            return
        self.src_fields["file"].configure(text=short(os.path.basename(path), 34))
        for key in ("res", "bitrate", "fps", "codec"):
            self.src_fields[key].configure(text="探测中…")
        self._probe_source(path)

    def _probe_source(self, path):
        threading.Thread(target=self._probe_source_worker, args=(path,),
                         daemon=True).start()

    def _probe_source_worker(self, path):
        self.q.put(("source_info", path, probe_media(path, self.ffprobe)))

    def _on_tab_changed(self, ev=None):
        try:
            idx = self.nb.index(self.nb.select())
            zone = getattr(self.tabs[idx], "video", None)
            self.show_source_info(zone.get() if zone else None)
        except Exception:
            pass

    def _build_tabs(self):
        self.nb = ttk.Notebook(self.root)
        self.nb.pack(fill="both", expand=True, padx=14, pady=(4, 6))
        self.nb.bind("<<NotebookTabChanged>>", self._on_tab_changed)
        self.tabs = []
        for cls, name in [(RemuxTab, "  视频转封装  "), (MergeTab, "  视音频合并  "),
                          (SpliceTab, "  视频拼接  "),
                          (SubtitleTab, "  封装软字幕  "), (RepairTab, "  检测与修复  "),
                          (CompressTab, "  视频压缩  ")]:
            f = ttk.Frame(self.nb, padding=6)
            self.nb.add(f, text=name)
            tab = cls(f, self)
            tab.pack(fill="both", expand=True)
            self.tabs.append(tab)
        self.repair_tab = next((t for t in self.tabs if isinstance(t, RepairTab)), None)
        self.compress_tab = next((t for t in self.tabs if isinstance(t, CompressTab)), None)

    def _build_footer(self):
        box = ttk.LabelFrame(self.root, text="运行日志", padding=(8, 6))
        box.pack(fill="x", padx=14, pady=(0, 4))
        self.logtext = tk.Text(box, height=7, bg=LOG_BG, fg="#cfd4de", font=MONO,
                              relief="flat", wrap="none", insertbackground=FG)
        sb = ttk.Scrollbar(box, orient="vertical", command=self.logtext.yview)
        self.logtext.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.logtext.pack(side="left", fill="both", expand=True)
        for tag, c in [("err", ERR_C), ("warn", WARN_C), ("ok", OK_C),
                       ("cmd", "#7aa2f7"), ("muted", MUTED)]:
            self.logtext.tag_config(tag, foreground=c)
        self.logtext.configure(state="disabled")

        bar = ttk.Frame(self.root, padding=(14, 2, 14, 12))
        bar.pack(fill="x")
        self.status = ttk.Label(bar, text="就绪", foreground=MUTED, width=56, anchor="w")
        self.status.pack(side="left")
        self.pbar = ttk.Progressbar(bar, mode="determinate", maximum=100, length=380)
        self.pbar.pack(side="left", padx=10)
        self.pct_label = ttk.Label(bar, text="0%", foreground=FG, width=8,
                                   anchor="w", font=FONT_S)
        self.pct_label.pack(side="left")
        self.speed_label = ttk.Label(bar, text="速度：—", foreground=MUTED,
                                     width=20, anchor="w", font=FONT_S)
        self.speed_label.pack(side="left", padx=(14, 0))
        self.cancel_btn = ttk.Button(bar, text="取消当前任务", command=self.cancel,
                                     state="disabled", width=14)
        self.cancel_btn.pack(side="right")

    # ---------------------------- 配置 ----------------------------
    def _load_config(self):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                self.cfg = json.load(f)
        except Exception:
            self.cfg = {}
        self.ffmpeg = self.cfg.get("ffmpeg") or find_bin("ffmpeg")
        self.ffprobe = self.cfg.get("ffprobe") or find_bin("ffprobe")
        if not self.ffprobe and self.ffmpeg:
            guess = os.path.join(os.path.dirname(self.ffmpeg),
                                 "ffprobe.exe" if IS_WIN else "ffprobe")
            if os.path.isfile(guess):
                self.ffprobe = guess
        self.hw_backend.set(self.cfg.get("hw_backend") or HW_BACKENDS[0])
        self._refresh_bin_label()

    def _refresh_bin_label(self):
        if self.ffmpeg and os.path.isfile(self.ffmpeg):
            code, out, _ = run_quiet([self.ffmpeg, "-version"], timeout=8)
            self.bin_code = code
            v = ""
            if code == 0 and out:
                m = re.search(r"version\s+([0-9][0-9.]*)", out)
                v = m.group(1) if m else ""
            if code != 0:
                self.log("版本探测未返回（退出码 %s）。若后续任务也失败，通常是安全软件/权限"
                         "阻止了子进程启动，请以普通桌面会话运行或检查杀毒软件。" % code, "warn")
            self.bin_label.configure(
                text=("FFmpeg %s  ✓ 已就绪" % v) if v else "FFmpeg ✓ 已就绪",
                foreground=OK_C)
            self.log("已找到 FFmpeg：%s" % self.ffmpeg, "ok")
            self.log("已找到 FFprobe：%s" % (self.ffprobe or "未找到（部分检测功能受限）"), "info")
        else:
            self.bin_label.configure(text="FFmpeg ✗ 未找到（点右上角设置）", foreground=ERR_C)
            self.log("未找到 ffmpeg，请点右上角「设置」指定 ffmpeg.exe 路径。", "err")

    def settings(self):
        d = tk.Toplevel(self.root)
        d.title("设置")
        d.configure(bg=BG)
        d.geometry("720x250")
        d.resizable(False, False)
        d.transient(self.root)
        d.grab_set()
        f = ttk.Frame(d, padding=16)
        f.pack(fill="both", expand=True)
        ttk.Label(f, text="ffmpeg.exe 路径：").grid(row=0, column=0, sticky="w", pady=8)
        v1 = tk.StringVar(value=self.ffmpeg)
        e1 = ttk.Entry(f, textvariable=v1, width=62)
        e1.grid(row=0, column=1, sticky="ew")
        ttk.Button(f, text="浏览", width=7, command=lambda: self._pick_bin(v1, "ffmpeg")).grid(row=0, column=2, padx=5)
        ttk.Label(f, text="ffprobe.exe 路径：").grid(row=1, column=0, sticky="w", pady=8)
        v2 = tk.StringVar(value=self.ffprobe)
        e2 = ttk.Entry(f, textvariable=v2, width=62)
        e2.grid(row=1, column=1, sticky="ew")
        ttk.Button(f, text="浏览", width=7, command=lambda: self._pick_bin(v2, "ffprobe")).grid(row=1, column=2, padx=5)
        ttk.Label(f, text="硬件加速后端：").grid(row=2, column=0, sticky="w", pady=8)
        cb = ttk.Combobox(f, state="readonly", width=28, textvariable=self.hw_backend,
                          values=HW_BACKENDS, font=FONT)
        cb.grid(row=2, column=1, sticky="w")

        def save():
            self.ffmpeg, self.ffprobe = v1.get().strip(), v2.get().strip()
            self.cfg["ffmpeg"] = self.ffmpeg
            self.cfg["ffprobe"] = self.ffprobe
            self.cfg["hw_backend"] = self.hw_backend.get()
            try:
                with open(CONFIG_PATH, "w", encoding="utf-8") as fp:
                    json.dump(self.cfg, fp, ensure_ascii=False, indent=2)
            except Exception as e:
                self.log("配置保存失败：%s" % e, "warn")
            d.destroy()
            self._refresh_bin_label()
            self.bin_code = -1
            self._start_env_probe()

        bar = ttk.Frame(f)
        bar.grid(row=3, column=0, columnspan=3, pady=(16, 0))
        ttk.Button(bar, text="保存", command=save, style="Accent.TButton").pack(side="right")
        ttk.Button(bar, text="自动搜索", command=lambda: (v1.set(find_bin("ffmpeg")),
                                                     v2.set(find_bin("ffprobe")))).pack(side="right", padx=8)
        ttk.Button(bar, text="取消", command=d.destroy).pack(side="right", padx=8)

    def _pick_bin(self, var, typ):
        p = filedialog.askopenfilename(title="选择 " + typ,
                                       filetypes=[("可执行文件", "*.exe"), ("所有文件", "*.*")])
        if p:
            var.set(os.path.normpath(p))

    def on_close(self):
        if self.busy and not messagebox.askyesno("确认", "任务正在执行，确定要退出吗？"):
            return
        self.cancel_event.set()
        if self.proc:
            try:
                self.proc.terminate()
            except Exception:
                pass
        try:
            self.dnd.restore()
        except Exception:
            pass
        self.root.destroy()

    # ---------------------------- 日志 / 队列 ----------------------------
    def log(self, msg, level="info"):
        self.q.put(("log", str(msg), level))

    def _set_progress(self, pct):
        pct = max(0, min(100, pct))
        self.pbar["value"] = pct
        self.pct_label.configure(text="%.1f%%" % pct)

    def _poll(self):
        handled = 0
        try:
            while True:
                item = self.q.get_nowait()
                handled += 1
                k = item[0]
                if k == "log":
                    _, msg, level = item
                    tag = {"err": "err", "warn": "warn", "ok": "ok", "cmd": "cmd",
                           "muted": "muted"}.get(level, None)
                    self.logtext.configure(state="normal")
                    t = time.strftime("%H:%M:%S")
                    self.logtext.insert("end", "[%s] %s\n" % (t, msg), tag)
                    self.logtext.see("end")
                    self.logtext.configure(state="disabled")
                elif k == "drop":
                    try:
                        self.handle_drop(item[1], item[2], item[3])
                    except Exception as e:
                        self.log("拖放分发失败：%s" % e, "err")
                elif k == "status":
                    txt = item[1]
                    if self._batch_n > 1:
                        txt = "[%d/%d] %s" % (self._batch_i + 1, self._batch_n, txt)
                    self.status.configure(text=txt, foreground=item[2] if len(item) > 2 else FG)
                elif k == "progress":
                    pct = max(0, min(100, item[1]))
                    if self._batch_n > 1:      # 子任务百分比映射到整体区间
                        pct = (self._batch_i + pct / 100.0) / self._batch_n * 100
                    self._set_progress(pct)
                elif k == "batch":
                    self._batch_n, self._batch_i = max(1, item[1]), 0
                elif k == "batch_index":
                    self._batch_i = item[1]
                elif k == "batch_progress":
                    self._set_progress(item[1])
                elif k == "speed":
                    self.speed_label.configure(text="速度：" + item[1], foreground=FG)
                elif k == "source_info":
                    path, info = item[1], item[2]
                    if path == self._source_path:
                        self.source_info = info
                        for key in ("res", "bitrate", "fps"):
                            self.src_fields[key].configure(text=info.get(key, "—"))
                        codec = " / ".join(x for x in (info.get("vcodec"),
                                                       info.get("acodec")) if x)
                        self.src_fields["codec"].configure(text=codec or "—")
                        try:
                            if self.compress_tab is not None:
                                self.compress_tab.apply_source_info(path, info)
                        except Exception:
                            pass
                elif k == "report":
                    try:
                        if self.repair_tab is not None:
                            self.repair_tab.set_report(item[1])
                    except Exception:
                        pass
                elif k == "splice_probe":
                    try:
                        item[1].on_probe(item[2], item[3])
                    except Exception:
                        pass
                elif k == "detect_done":
                    self.busy = False
                    self.cancel_btn.configure(state="disabled")
                    self.set_execute_buttons("normal")
                    self.status.configure(text="检测完成", foreground=FG)
                    self.pbar["value"] = 100
                    self.pct_label.configure(text="100%")
                    self.speed_label.configure(text="速度：—", foreground=MUTED)
                elif k == "env_ready":
                    self.encoders, self.hw_caps = item[1], item[2]
                    self.encoders_ready = True
                    avail = [k for k, v in self.hw_caps.items() if v]
                    self.hw_label.configure(
                        text=("硬件：" + "/".join(k.upper() for k in avail) + " 可用")
                             if avail else "硬件加速：不可用",
                        foreground=OK_C if avail else MUTED)
                    self.log("环境探测完成：编码器 %d 个；硬件后端 %s" %
                             (len(self.encoders), ", ".join(k.upper() for k in avail) or "无"),
                             "ok" if avail else "warn")
                    # 若在 ffprobe 就绪前就拖入了文件，环境就绪后补探一次
                    if self._source_path and not self.source_info:
                        self._probe_source(self._source_path)
                elif k == "hw_confirm":
                    _, why, ev, box = item
                    yes = messagebox.askyesno(
                        "硬件加速编码失败",
                        "硬件编码器执行失败：\n\n%s\n\n"
                        "· 点「是」：回退到 CPU 软件编码继续（较慢但兼容性最好）\n"
                        "· 点「否」：停止本次编码，不生成成品\n\n"
                        "常见原因：显卡驱动异常 / 显卡被其它程序占用 / 分辨率或像素格式不受支持。"
                        % short(why, 400))
                    box["result"] = "fallback" if yes else "stop"
                    ev.set()
                elif k == "done":
                    self.busy = False
                    self.cancel_btn.configure(state="disabled")
                    self.set_execute_buttons("normal")
                    ok = item[1]
                    self._set_progress(item[3] if len(item) > 3 else (100 if ok else 0))
                    self.speed_label.configure(text="速度：完成" if ok else "速度：—",
                                              foreground=MUTED)
                    self._batch_n, self._batch_i = 1, 0
                    if item[2]:
                        self.log("任务结束：" + item[2], "ok" if ok else "err")
        except queue.Empty:
            pass
        self.root.after(60, self._poll)

    def set_execute_buttons(self, state):
        for t in self.tabs:
            try:
                t.execute_btn.configure(state=state)
                if hasattr(t, "detect_btn"):
                    t.detect_btn.configure(state=state)
            except Exception:
                pass

    # ---------------------------- 任务执行 ----------------------------
    def _base(self):
        # 必须保留 stats：加 -nostats 会让 -progress 只在结束时输出一次（fps 恒 0），
        # 周期性进度与帧/秒速度都拿不到。stderr 的 stats 行在 read_err 里被过滤掉。
        return [self.ffmpeg, "-nostdin", "-hide_banner", "-y",
                "-progress", "pipe:1", "-stats_period", "0.5"]

    def confirm_overwrite(self, target):
        """「同目录同名覆盖」二次确认；批量时传入列表，一次确认全部目标。"""
        targets = (list(target) if isinstance(target, (list, tuple))
                   else ([target] if target else []))
        if not targets:
            return True
        exists = [t for t in targets if os.path.isfile(t)]
        if len(targets) == 1:
            return messagebox.askyesno(
                "确认覆盖",
                "当前为「同目录同名覆盖」模式，任务成功后将%s：\n\n%s\n\n确定继续吗？" %
                ("替换已有文件" if exists else "生成同名文件", targets[0]))
        listing = "\n".join("· " + short(t, 80) for t in targets[:6])
        if len(targets) > 6:
            listing += "\n… 共 %d 个文件" % len(targets)
        return messagebox.askyesno(
            "确认批量覆盖",
            "当前为「同目录同名覆盖」模式，将依次处理 %d 个文件，"
            "其中 %d 个已有同名文件会被覆盖：\n\n%s\n\n确定继续吗？"
            % (len(targets), len(exists), listing))

    def check_bin(self):
        if not self.ffmpeg or not os.path.isfile(self.ffmpeg):
            messagebox.showerror("缺少 FFmpeg",
                                 "未找到 ffmpeg.exe，程序无法执行任何任务。\n\n"
                                 "请点击右上角「设置」指定 ffmpeg.exe 的完整路径，\n"
                                 "或安装 FFmpeg 后点「自动搜索」。")
            return False
        return True

    def require_encoders(self, names, where="此功能"):
        """执行前检查 FFmpeg 是否编入了所需编码器；不满足则弹窗提示并阻止执行。"""
        if not self.encoders_ready or not self.encoders:
            return True                      # 探测尚未完成，不阻塞用户
        miss = [n for n in names if n not in self.encoders]
        if miss:
            self.log("%s 所需编码器缺失：%s" % (where, ", ".join(miss)), "err")
            messagebox.showerror(
                "运行环境不满足",
                "%s 需要以下编码器，但当前 FFmpeg 构建中没有：\n\n  %s\n\n"
                "解决办法：换用包含完整编码器的 FFmpeg 构建（如官方 gyan.dev / BtbN 的\n"
                "full 版），或在「设置」中指向另一个 ffmpeg.exe。" % (where, ", ".join(miss)))
            return False
        return True

    # ---------------------------- 硬件加速 / 环境自检 ----------------------------
    def choose_hw_backend(self):
        """返回实际可用的硬件后端 key（'nvenc' / 'qsv'）或 None。"""
        b = self.hw_backend.get()
        if b.startswith("NVENC"):
            order = ["nvenc"]
        elif b.startswith("QSV"):
            order = ["qsv"]
        else:
            order = ["nvenc", "qsv"]
        for k in order:
            if self.hw_caps.get(k):
                return k
        return None

    def _on_hw_toggle(self):
        if not self.hw_enabled.get():
            self.log("硬件加速已关闭，后续重新编码使用 CPU 软件编码。", "info")
            return
        if not self.encoders_ready:
            messagebox.showinfo("稍候", "正在探测硬件编码能力，请稍后再勾选。")
            self.hw_enabled.set(False)
            return
        b = self.choose_hw_backend()
        if not b:
            messagebox.showwarning(
                "硬件加速不可用",
                "本机未探测到可用的硬件编码后端（NVENC / QSV）。\n\n"
                "硬件加速通常不需要额外安装运行环境，所需条件是：\n"
                "  · NVIDIA / Intel 显卡驱动正常且版本较新\n"
                "  · FFmpeg 构建中含 h264_nvenc / h264_qsv 等编码器\n\n"
                "可点「设置」核对 FFmpeg 路径，或取消勾选使用 CPU 软件编码。")
            self.hw_enabled.set(False)
            return
        self.log("已启用硬件加速：%s（%s）" % (b.upper(), HW_PROBE[b]), "ok")

    def _start_env_probe(self):
        """后台探测编码器清单与硬件编码能力，避免启动时卡界面。"""
        def work():
            encs, caps = set(), {}
            if self.ffmpeg and os.path.isfile(self.ffmpeg):
                code, out, _ = run_quiet([self.ffmpeg, "-hide_banner", "-encoders"], timeout=20)
                if code == 0:
                    for line in out.splitlines():
                        m = re.match(r"^\s*[VAS][\.\w]{5}\s+(\S+)", line)
                        if m:
                            encs.add(m.group(1))
                for k, test_enc in HW_PROBE.items():
                    if test_enc not in encs:
                        caps[k] = False
                        continue
                    c2, _, _ = run_quiet(
                        [self.ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error",
                         "-y", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=25",
                         "-frames:v", "1", "-c:v", test_enc, "-f", "null", "-"], timeout=30)
                    caps[k] = (c2 == 0)
            self.q.put(("env_ready", encs, caps))
        threading.Thread(target=work, daemon=True).start()

    def _env_check(self):
        """启动时检查运行环境，条件不具备则弹窗明确提示。"""
        if not self.encoders_ready:
            self._env_retry += 1
            if self._env_retry < 30:
                self.root.after(300, self._env_check)
            return
        errors, warns = [], []
        if not self.ffmpeg or not os.path.isfile(self.ffmpeg):
            errors.append("未找到 ffmpeg.exe（所有功能不可用）")
        elif self.bin_code != 0:
            errors.append("ffmpeg 无法启动（-version 退出码 %s）" % self.bin_code)
        if not self.ffprobe or not os.path.isfile(self.ffprobe):
            warns.append("未找到 ffprobe.exe：检测修复、字幕轨统计、时长进度会受限")
        need = ["libx264", "aac", "mov_text"]
        miss = [n for n in need if n not in self.encoders] if self.encoders else []
        if miss:
            errors.append("FFmpeg 缺少必要编码器：%s" % ", ".join(miss))
        avail = [k.upper() for k, v in self.hw_caps.items() if v]
        if not avail:
            warns.append("未探测到可用的硬件编码后端（NVENC / QSV），只能使用 CPU 软件编码")
        if self.hw_enabled.get() and not avail:
            warns.append("当前已勾选硬件加速，但没有可用后端，请取消勾选")
        for e in errors:
            self.log("环境检查：ERROR " + e, "err")
        for w in warns:
            self.log("环境检查：WARN " + w, "warn")
        if errors:
            messagebox.showerror(
                "运行环境检查未通过",
                "以下条件不满足，程序无法正常工作：\n\n" +
                "\n".join("  ✗ " + x for x in errors) +
                "\n\n建议：安装带完整编码器的 FFmpeg，然后点右上角「设置」指定\n"
                "ffmpeg.exe / ffprobe.exe 路径（或点「自动搜索」）。\n" +
                ("\n其它提示：\n" + "\n".join("  · " + x for x in warns) if warns else ""))
        elif warns:
            messagebox.showwarning(
                "运行环境提示",
                "程序可以运行，但有以下条件受限：\n\n" +
                "\n".join("  · " + x for x in warns) +
                "\n\n基础功能不受影响；如需完整能力请补齐对应组件后重启程序。")

    def probe_duration(self, path):
        if not self.ffprobe:
            return 0.0
        code, out, _ = run_quiet([self.ffprobe, "-v", "error", "-show_entries",
                                  "format=duration", "-of", "default=nw=1:nk=1", path])
        try:
            return float(out.strip().splitlines()[0])
        except Exception:
            return 0.0

    def probe_streams(self, path):
        if not self.ffprobe:
            return []
        code, out, _ = run_quiet([self.ffprobe, "-v", "error", "-show_streams",
                                  "-of", "json", path])
        try:
            return json.loads(out).get("streams", [])
        except Exception:
            return []

    def hw_reencode(self, build, desc="全量重编码"):
        """为「兜底的全量重编码」生成硬件优先的尝试序列。

        build(video_args) 需返回完整的 ffmpeg 参数列表。返回
        [(说明, 参数, 是否硬件), (说明, 参数)] —— 硬件失败由 _worker 弹窗询问回退。
        """
        hw = self.choose_hw_backend() if self.hw_enabled.get() else None
        res = []
        if hw:
            va, ok = encode_video_args("libx264", hw, preset=1, mode="crf", crf=20)
            if ok:
                res.append(("硬件加速：%s（%s）" % (desc, HW_PROBE[hw]), build(va), True))
        va, _ = encode_video_args("libx264", None, preset=1, mode="crf", crf=20)
        res.append(("%s：H.264 + AAC" % desc, build(va)))
        return res

    def start_task(self, label, attempts, duration=0.0, inplace=None, extra_success=None,
                   chain=False):
        """单文件入口（兼容旧调用）：内部包成一个批量作业。

        attempts: [(说明, 参数列表[, 是否硬件编码]), ...]
        chain=False：依次尝试直到成功（自动降级，硬件失败会弹窗询问是否回退软件编码）
        chain=True ：必须依次全部成功（用于 2-pass 等分阶段任务）
        """
        self.start_batch(label, [(label, attempts, duration, inplace, extra_success)], chain)

    def start_batch(self, label, jobs, chain=False):
        """批量入口：jobs = [(子标签, attempts, duration, inplace, extra_success), ...]
        依次串行执行，每个作业内部仍保留自动降级 / 2-pass / 原地替换 / 后处理。
        """
        self._launch(label, jobs, chain)

    def _launch(self, label, jobs, chain):
        if self.busy:
            messagebox.showinfo("忙", "已有任务正在执行，请等待或先取消。")
            return
        if not self.check_bin():
            return
        hw_on = bool(self.hw_enabled.get())
        self.busy = True
        self.cancel_event.clear()
        self._src_warned = False
        self.pbar["value"] = 0
        self.pct_label.configure(text="0%")
        self.speed_label.configure(text="速度：待开始…", foreground=MUTED)
        self.set_execute_buttons("disabled")
        self.cancel_btn.configure(state="normal")
        self.status.configure(text=label + " …", foreground=FG)
        self.log("═══ %s ═══%s" % (label, "（共 %d 个文件）" % len(jobs) if len(jobs) > 1 else ""), "ok")
        if hw_on:
            self.log("硬件加速：已开启（%s）" % (self.choose_hw_backend() or "无可用的后端"), "info")
        th = threading.Thread(target=self._worker,
                              args=(label, jobs, hw_on, chain), daemon=True)
        th.start()

    def _hw_fallback(self, why):
        """后台线程请求主线程弹窗，返回 'fallback'（回退软件编码）或 'stop'（停止）。"""
        ev = threading.Event()
        box = {"result": "stop"}
        self.q.put(("hw_confirm", why, ev, box))
        ev.wait(300)
        return box["result"]

    def _worker(self, label, jobs, hw_on, chain):
        """串行执行批量作业；进度条按整体作业数推进。"""
        n = len(jobs)
        self.q.put(("batch", n))
        results = []
        last = ""
        try:
            for bi, job in enumerate(jobs):
                if self.cancel_event.is_set():
                    break
                sub, attempts, duration, inplace, extra_success = job[:5]
                cleanup = job[5] if len(job) > 5 else None
                self.q.put(("batch_index", bi))
                if n > 1:
                    self.q.put(("log", "───── [%d/%d] %s ─────" % (bi + 1, n, sub), "cmd"))
                    self.q.put(("status", "[%d/%d] %s" % (bi + 1, n, short(sub, 44)), FG))
                    self.q.put(("speed", "待开始…"))
                try:
                    ok, last = self._run_job(attempts, duration, inplace, extra_success,
                                             hw_on, chain)
                finally:
                    if cleanup:
                        try:
                            cleanup()
                        except Exception:
                            pass
                results.append(ok)
                if n > 1:
                    self.q.put(("log", "  %s [%d/%d] %s" %
                                ("✔" if ok else "×", bi + 1, n, sub), "ok" if ok else "err"))
                    self.q.put(("batch_progress", (bi + 1) / n * 100))
        except Exception:
            self.q.put(("log", traceback.format_exc(), "err"))
        finally:
            good = sum(1 for x in results if x)
            total = n if not self.cancel_event.is_set() else len(results)
            ok = (good == n) and not self.cancel_event.is_set()
            if n == 1:
                text = ("已完成 · " + last) if ok else "执行失败或被取消"
                pct = 100 if ok else 0
            else:
                text = "批量完成 %d/%d" % (good, total)
                if good < total:
                    text += "（%d 个失败或被取消，详见运行日志）" % (total - good)
                pct = 100 if ok else min(99.9, good / max(1, n) * 100)
            self.q.put(("done", ok, text, pct))

    def _run_job(self, attempts, duration, inplace, extra_success, hw_on, chain):
        """执行一个作业（一组自动降级方案），返回 (是否成功, 成功方案说明)。"""
        ok = False
        last = ""
        try:
            for i, item in enumerate(attempts):
                if self.cancel_event.is_set():
                    break
                desc, args = item[0], item[1]
                is_hw = len(item) > 2 and bool(item[2])
                self.q.put(("log", "▶ " + desc, "cmd"))
                self.q.put(("log", "  " + display_cmd(args), "muted"))
                good, why = self._run_one(args, duration)
                if good:
                    ok, last = True, desc
                    if not chain:
                        break
                    continue
                if self.cancel_event.is_set():
                    break
                if chain:
                    self.q.put(("log", "  × 此步骤失败（%s），中止后续步骤。" % short(why, 160), "err"))
                    ok = False
                    break
                if is_hw and hw_on:
                    r = self._hw_fallback(why)
                    if r == "stop":
                        self.q.put(("log", "已按用户选择停止编码，不再回退软件编码。", "warn"))
                        break
                    self.q.put(("log", "已确认：回退到 CPU 软件编码继续…", "warn"))
                    if i + 1 >= len(attempts):
                        self.q.put(("log", "  × 没有可用的软件编码兜底方案。", "err"))
                    continue
                if i + 1 < len(attempts):
                    self.q.put(("log", "  × 此方式失败（%s），自动切换兼容方式重试…" % short(why, 90), "warn"))
                else:
                    self.q.put(("log", "  × 失败原因：" + short(why, 300), "err"))
            if inplace and not ok:
                tmp, _ = inplace
                try:
                    if os.path.isfile(tmp):
                        os.remove(tmp)
                except Exception:
                    pass
            if ok and inplace:
                tmp, target = inplace
                try:
                    os.replace(tmp, target)
                    self.q.put(("log", "✔ 已写入同名目标（原文件同目录）：" + target, "ok"))
                except Exception as e:
                    ok = False
                    self.q.put(("log", "× 原地替换失败：%s（成品保留在 %s）" % (e, tmp), "err"))
            if ok and extra_success:
                try:
                    extra_success()
                except Exception as e:
                    self.q.put(("log", "后处理异常：%s" % e, "warn"))
        except Exception:
            self.q.put(("log", traceback.format_exc(), "err"))
        return ok, last

    def _run_one(self, args, duration):
        try:
            p = subprocess.Popen(args, **popen_kw())
        except Exception as e:
            self.q.put(("log", "  × 无法启动进程：%s" % e, "err"))
            return False, str(e)
        self.proc = p
        errs = []

        def read_err():
            for raw in iter(p.stderr.readline, b""):
                line = dec(raw).rstrip("\r\n")
                if not line.strip():
                    continue
                if line.lstrip().startswith("frame=") and "speed=" in line:
                    continue        # stats 进度行：已由 -progress 解析，不写入日志
                errs.append(line)
                if SOURCE_SOFT_WARN.search(line):
                    lv = "warn"       # 缺时间戳 / deprecated：源问题提示，不是执行错误
                elif re.search(r"error|invalid|failed|could not|not supported|"
                               r"unable|no such|错误|无法", line, re.I):
                    lv = "err"
                elif re.search(r"warning|deprecated|warn", line, re.I):
                    lv = "warn"
                else:
                    lv = "info"
                self.q.put(("log", "  " + line, lv))

        stat = {"frame": 0, "fps": 0.0, "x": "", "last_fps": 0.0,
                "last_frame": 0, "last_t": time.time()}

        def emit_speed():
            """当前处理速度（帧/每秒）：优先 ffmpeg 的 fps 字段，缺失时按帧数差估算。"""
            fps = stat["fps"]
            if fps <= 0:
                now = time.time()
                df, dt = stat["frame"] - stat["last_frame"], now - stat["last_t"]
                if dt >= 0.4 and df > 0:
                    fps = df / dt
                    stat["last_frame"], stat["last_t"] = stat["frame"], now
            if fps > 0:
                stat["last_fps"] = fps
            fps = stat["last_fps"]
            txt = ("%d 帧/秒" % round(fps)) if fps > 0 else "—"
            if stat["x"]:
                txt += "（%s）" % stat["x"]
            self.q.put(("speed", txt))

        def read_out():
            for raw in iter(p.stdout.readline, b""):
                line = dec(raw).strip()
                if "=" not in line:
                    continue
                k, v = line.split("=", 1)
                if k == "frame":
                    try:
                        stat["frame"] = int(v)
                    except ValueError:
                        pass
                elif k == "fps":
                    try:
                        stat["fps"] = float(v)
                    except ValueError:
                        pass
                elif k == "speed":
                    stat["x"] = v.strip()
                elif k in ("out_time_ms", "out_time_us") and duration > 0:
                    try:
                        t = float(v) / 1e6
                        pct = min(99.5, t / duration * 100)
                        self.q.put(("progress", pct))
                        self.q.put(("status", "处理中  %.1f%%   %s / %s" %
                                    (pct, fmt_time(t), fmt_time(duration)), FG))
                    except ValueError:
                        pass
                elif k == "progress":
                    emit_speed()
                    if v.strip() == "end":
                        self.q.put(("progress", 100))

        t1 = threading.Thread(target=read_err, daemon=True)
        t2 = threading.Thread(target=read_out, daemon=True)
        t1.start()
        t2.start()
        code = p.wait()
        t1.join(timeout=3)
        t2.join(timeout=3)
        self.proc = None
        if self.cancel_event.is_set():
            return False, "用户取消"
        signs = classify_source_warnings(errs)
        if signs and not getattr(self, "_src_warned", False):
            self._src_warned = True
            self.q.put(("log", "⚠ 源文件本身存在问题：" + "；".join(signs), "warn"))
            self.q.put(("log", "  这些提示来自源文件的码流，不是本工具出错。流复制（-c copy）"
                        "只能原样搬运，无法修复已损坏的数据包。", "warn"))
            self.q.put(("log", "  若成品播放有卡顿/无声/时长异常，请改用「检测与修复」"
                        "（重建时间戳）或「视频压缩」重新编码。", "warn"))
        if code == 5 and not errs:
            self.q.put(("log", "  × 子进程被拒绝启动（退出码 5，拒绝访问）。通常是安全软件 / "
                        "沙箱限制，请在普通桌面会话中运行本程序。", "err"))
        if code != 0:
            return False, (" ; ".join(errs[-6:]) or ("退出码 %d" % code))
        return True, ""

    def cancel(self):
        if not self.busy:
            return
        self.cancel_event.set()
        self.status.configure(text="正在取消…", foreground=WARN_C)
        if self.proc:
            try:
                self.proc.terminate()
            except Exception:
                pass
        self.log("收到取消请求，正在中止…", "warn")

    # ---------------------------- 拖放分发 ----------------------------
    def handle_drop(self, paths, x=None, y=None):
        paths = [p for p in paths if os.path.exists(p)]
        if not paths:
            return
        self.log("拖入 %d 个文件：%s" % (len(paths), short(paths[0], 90)), "info")
        zone = None
        if x is not None:
            rx, ry = self.root.winfo_rootx(), self.root.winfo_rooty()
            for dx, dy in [(0, 0), (0, 31), (8, 31), (-8, 31), (0, 40), (8, 40)]:
                try:
                    name = self.root.winfo_containing(rx + x + dx, ry + y + dy)
                    w = self.root.nametowidget(name) if isinstance(name, str) else name
                    p = w
                    while p is not None:
                        if getattr(p, "is_dropzone", False):
                            zone = p
                            break
                        p = getattr(p, "master", None)
                    if zone:
                        break
                except Exception:
                    continue
        if zone and zone.add_paths(paths) > 0:
            return
        self._dispatch(paths)

    def _dispatch(self, paths):
        idx = self.nb.index(self.nb.select())
        t = self.tabs[idx]
        if idx == 0:
            t.video.add_paths([p for p in paths if is_video(p)])
        elif idx == 1:
            v = [p for p in paths if is_video(p)]
            a = [p for p in paths if is_audio(p)]
            if v:
                t.video.add_paths(v)
            if a:
                t.audio.add_paths(a)
            if not v and not a:
                t.video.add_paths(paths[:1])
        elif idx == 2:
            v = [p for p in paths if is_video(p)]
            if v:
                t.video.add_paths(v)
        elif idx == 3:
            v = [p for p in paths if is_video(p)]
            s = [p for p in paths if is_sub(p)]
            if v:
                t.video.add_paths(v)
            if s:
                t.subs.add_paths(s)
            if not v and not s:
                t.video.add_paths(paths[:1])
        elif idx == 4:
            t.video.add_paths([p for p in paths if is_video(p)] or paths[:1])
        elif idx == 5:
            t.video.add_paths([p for p in paths if is_video(p)] or paths[:1])


def fmt_time(sec):
    try:
        sec = int(sec)
    except Exception:
        return "?"
    h, m, s = sec // 3600, (sec % 3600) // 60, sec % 60
    return "%02d:%02d:%02d" % (h, m, s) if h else "%02d:%02d" % (m, s)


CODEC_NAMES = {
    "h264": "H.264", "hevc": "H.265/HEVC", "av1": "AV1", "vp9": "VP9",
    "mpeg4": "MPEG-4", "mpeg2video": "MPEG-2", "mpeg1video": "MPEG-1",
    "vc1": "VC-1", "wmv3": "WMV3", "prores": "ProRes", "huffyuv": "HuffYUV",
    "aac": "AAC", "mp3": "MP3", "opus": "Opus", "vorbis": "Vorbis",
    "ac3": "AC-3", "eac3": "E-AC-3", "flac": "FLAC", "dts": "DTS",
    "truehd": "TrueHD", "pcm_s16le": "PCM", "alac": "ALAC",
    "subrip": "SRT", "ass": "ASS", "mov_text": "mov_text", "webvtt": "WebVTT",
}


def friendly_codec(name):
    n = (name or "").lower()
    return CODEC_NAMES.get(n, (name or "").upper() if len(n) <= 5 else (name or ""))


def probe_media(path, ffprobe):
    """ffprobe 读取原文件信息：分辨率 / 码率 / 帧率 / 编码格式 / 时长。"""
    if not ffprobe or not path or not os.path.isfile(path):
        return {}
    try:
        code, out, _ = run_quiet(
            [ffprobe, "-v", "error", "-show_entries",
             "format=duration,bit_rate:stream=codec_type,codec_name,width,height,"
             "r_frame_rate,avg_frame_rate,bit_rate",
             "-of", "json", path], timeout=12)
        if code != 0:
            return {}
        data = json.loads(out)
    except Exception:
        return {}
    fmt = data.get("format") or {}
    streams = data.get("streams") or []
    vs = next((s for s in streams if s.get("codec_type") == "video"), {})
    auds = [s for s in streams if s.get("codec_type") == "audio"]
    info = {"path": path}
    if vs.get("width") and vs.get("height"):
        info["res"] = "%s×%s" % (vs["width"], vs["height"])
    br = fmt.get("bit_rate") or vs.get("bit_rate")
    if not br:
        total = 0
        for s in streams:
            try:
                total += int(s.get("bit_rate") or 0)
            except (ValueError, TypeError):
                pass
        br = total or None
    try:
        if br and float(br) > 0:
            info["bitrate"] = "%.0f kbps" % (float(br) / 1000.0)
    except (ValueError, TypeError):
        pass
    rate = vs.get("avg_frame_rate") or vs.get("r_frame_rate") or ""
    if rate and "/" in rate:
        a, b = rate.split("/", 1)
        try:
            fps = float(a) / float(b)
            if fps > 0:
                info["fps"] = "%.4g fps" % fps
        except (ValueError, ZeroDivisionError):
            info["fps"] = rate + " fps"
    elif rate:
        info["fps"] = rate + " fps"
    if vs.get("codec_name"):
        info["vcodec"] = friendly_codec(vs["codec_name"])
    if auds and auds[0].get("codec_name"):
        info["acodec"] = friendly_codec(auds[0]["codec_name"])
    try:
        d = float(fmt.get("duration") or 0)
        if d > 0:
            info["duration"] = fmt_time(d)
    except (ValueError, TypeError):
        pass
    return info


# ==========================================================================
# 视频拼接（头尾合并）核心逻辑
# ==========================================================================
def _even(n):
    n = int(n or 0)
    return max(2, n - (n % 2))


def _fps_pair(rate):
    """把 ffprobe 的帧率（分数或数字）转成 (数值, 滤镜表达式)。"""
    rate = (rate or "").strip()
    fps = 0.0
    if rate and "/" in rate:
        try:
            a, b = rate.split("/", 1)
            if float(b) > 0:
                fps = float(a) / float(b)
        except (ValueError, ZeroDivisionError):
            fps = 0.0
    elif rate:
        try:
            fps = float(rate)
        except ValueError:
            fps = 0.0
    if fps <= 0 or fps > 480:
        return 30.0, "30"
    return fps, rate.replace(" ", "")


def _rotation_of(vs):
    rot = 0
    for sd in vs.get("side_data_list") or []:
        if isinstance(sd, dict) and sd.get("rotation") is not None:
            try:
                rot = int(round(float(sd["rotation"])))
                break
            except (TypeError, ValueError):
                pass
    if not rot:
        try:
            rot = int(round(float((vs.get("tags") or {}).get("rotate") or 0)))
        except (TypeError, ValueError):
            rot = 0
    return rot % 360


def probe_splice(path, ffprobe):
    """探测单个片段用于拼接的完整参数；读取失败返回 {}。"""
    if not ffprobe or not path or not os.path.isfile(path):
        return {}
    try:
        code, out, _ = run_quiet(
            [ffprobe, "-v", "error", "-show_streams", "-show_format",
             "-of", "json", path], timeout=20)
        if code != 0:
            return {}
        data = json.loads(out)
    except Exception:
        return {}
    fmt = data.get("format") or {}
    streams = data.get("streams") or []
    vstreams = [s for s in streams if s.get("codec_type") == "video"]
    main = next((s for s in vstreams
                 if not (s.get("disposition") or {}).get("attached_pic")),
                vstreams[0] if vstreams else None)
    auds = [s for s in streams if s.get("codec_type") == "audio"]
    a0 = auds[0] if auds else {}
    try:
        dur = float(fmt.get("duration") or 0)
    except (TypeError, ValueError):
        dur = 0.0
    info = {"path": path, "duration": dur, "vdur": dur}
    if main is not None:
        try:
            vdur = float(main.get("duration") or 0)
        except (TypeError, ValueError):
            vdur = 0.0
        w = int(main.get("width") or 0)
        h = int(main.get("height") or 0)
        rot = _rotation_of(main)
        fps, expr = _fps_pair(main.get("avg_frame_rate") or main.get("r_frame_rate") or "")
        info.update({
            "has_video": bool(main.get("codec_name")) and w > 0 and h > 0,
            "vdur": vdur or dur,
            "vcodec": main.get("codec_name") or "",
            "width": w, "height": h,
            "dw": (h if rot % 180 == 90 else w),
            "dh": (w if rot % 180 == 90 else h),
            "pix_fmt": main.get("pix_fmt") or "",
            "sar": main.get("sample_aspect_ratio") or "1:1",
            "rotation": rot,
            "v_rel": vstreams.index(main),
            "fps": fps, "fps_expr": expr,
            "color_transfer": (main.get("color_transfer") or "").lower(),
            "color_primaries": (main.get("color_primaries") or "").lower(),
            "color_space": (main.get("color_space") or "").lower(),
        })
    else:
        info["has_video"] = False
    info.update({
        "has_audio": bool(a0),
        "acodec": a0.get("codec_name") or "",
        "sample_rate": str(a0.get("sample_rate") or ""),
        "channels": int(a0.get("channels") or 0),
        "audio_count": len(auds),
    })
    return info


def _is_hdr(m):
    return ((m.get("color_transfer") or "") in ("smpte2084", "arib-std-b67")
            or (m.get("color_primaries") or "") == "bt2020")


def splice_plan(paths, metas):
    """分析片段能否无损直拼，并给出重编码统一所需的目标参数。"""
    infos, missing = [], []
    for p in paths:
        m = (metas or {}).get(p) or {}
        infos.append(m)
        if not m or not m.get("has_video"):
            missing.append(p)
    reasons, warnings = [], []
    if missing:
        reasons.append("有片段不含视频画面")
    else:
        first = infos[0]

        def same(key):
            return all(i.get(key) == first.get(key) for i in infos)

        if not same("vcodec"):
            reasons.append("视频编码不同")
        if not all((i["dw"], i["dh"]) == (first["dw"], first["dh"]) for i in infos):
            reasons.append("分辨率不同")
        if not same("pix_fmt"):
            reasons.append("像素格式不同")
        if not same("sar"):
            reasons.append("画面比例不同")
        if not all(abs(i["fps"] - first["fps"]) < 0.02 for i in infos):
            reasons.append("帧率不同")
        if not same("rotation"):
            reasons.append("旋转方向不同")
        hdr = [_is_hdr(i) for i in infos]
        if any(hdr) and not all(hdr):
            reasons.append("HDR 与 SDR 混合")
        elif all(hdr) and not same("color_transfer"):
            reasons.append("HDR 传递特性不同")
        af = [i.get("has_audio") for i in infos]
        if any(af) and not all(af):
            reasons.append("部分片段有音轨、部分没有")
        elif all(af):
            for key, label in (("acodec", "音频编码不同"),
                               ("sample_rate", "音频采样率不同"),
                               ("channels", "音频声道数不同")):
                if not same(key):
                    reasons.append(label)
        if any(i.get("audio_count", 0) > 1 for i in infos):
            warnings.append("部分片段有多条音轨，成片只保留第一条音轨")
        if any(hdr):
            warnings.append("检测到 HDR 素材：重编码会转为 SDR，可能偏色")
    first = infos[0] if infos and infos[0].get("has_video") else {}
    total = sum((i.get("vdur") or i.get("duration") or 0) for i in infos)
    return {
        "ok": not missing,
        "can_copy": (not missing) and not reasons,
        "reasons": reasons,
        "warnings": warnings,
        "missing_video": missing,
        "total": total,
        "has_audio_out": any(i.get("has_audio") for i in infos),
        "all_audio": bool(infos) and all(i.get("has_audio") for i in infos),
        "target_w": _even(first.get("dw") or 0),
        "target_h": _even(first.get("dh") or 0),
        "fps_expr": first.get("fps_expr") or "30",
        "infos": infos,
        "paths": list(paths),
    }


def concat_list_text(paths):
    """生成 concat demuxer 列表文件内容。

    路径写成绝对路径 + 正斜杠；单引号按 ffconcat 语法转义为 '\\''，
    避免中文 / emoji / &()%! 等文件名在解析列表时出错。
    """
    lines = ["ffconcat version 1.0"]
    for p in paths:
        q = os.path.abspath(p).replace("\\", "/")
        q = q.replace("'", "'\\''")
        lines.append("file '%s'" % q)
    return "\n".join(lines) + "\n"


def build_splice_filter(plan):
    """为重编码拼接生成 filter_complex：统一分辨率/帧率/音频后 concat。"""
    out_audio = bool(plan["has_audio_out"])
    w, h = plan["target_w"], plan["target_h"]
    fps = plan["fps_expr"] or "30"
    parts, order = [], []
    for i, m in enumerate(plan["infos"]):
        try:
            d = float(m.get("vdur") or m.get("duration") or 0)
        except (TypeError, ValueError):
            d = 0.0
        vf = ("fps=%s,scale=%d:%d:force_original_aspect_ratio=decrease,"
              "pad=%d:%d:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1,format=yuv420p"
              % (fps, w, h, w, h))
        vf += (",trim=duration=%.3f,setpts=PTS-STARTPTS" % d if d > 0
               else ",setpts=PTS-STARTPTS")
        parts.append("[%d:v:%d]%s[v%d]" % (i, m.get("v_rel", 0), vf, i))
        order.append("[v%d]" % i)
        if out_audio:
            if m.get("has_audio"):
                af = ("aresample=out_sample_rate=48000:out_chlayout=stereo:"
                      "out_sample_fmt=fltp:async=1:first_pts=0,apad")
                if d > 0:
                    af += ",atrim=duration=%.3f,asetpts=N/SR/TB" % d
                else:
                    af += ",asetpts=N/SR/TB"
                parts.append("[%d:a:0]%s[a%d]" % (i, af, i))
            else:
                dur = d if d > 0 else 1.0
                parts.append("anullsrc=r=48000:cl=stereo,atrim=duration=%.3f,"
                             "asetpts=N/SR/TB[a%d]" % (dur, i))
            order.append("[a%d]" % i)
    parts.append("%sconcat=n=%d:v=1:a=%d[v]%s" % (
        "".join(order), len(plan["infos"]), 1 if out_audio else 0,
        "[a]" if out_audio else ""))
    return ";".join(parts)


def section(parent, text):
    f = ttk.Frame(parent)
    f.pack(fill="x", pady=(7, 2))
    tk.Label(f, text=text, bg=BG, fg=ACCENT, font=FONT_B).pack(side="left")
    return f


def hint(parent, text):
    lbl = tk.Label(parent, text=text, bg=BG, fg=MUTED, font=FONT_S,
                   justify="left", wraplength=1500, anchor="w")
    lbl._auto_wrap = True
    lbl._wrap_base = 1500
    lbl.pack(fill="x", pady=(2, 0))
    return lbl


# ==========================================================================
# 视频转封装
# ==========================================================================
class RemuxTab(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent)
        self.app = app
        self.columnconfigure(0, weight=1)

        section(self, "选择文件（可拖入 / 点击选择）")
        self.video = DropZone(self, app, "视频文件（可拖入多个）", "video", False, self.preview)
        self.video.pack(fill="x")

        section(self, "选择封装格式")
        f = ttk.Frame(self)
        f.pack(fill="x", pady=4)
        self.fmt = tk.StringVar(value=".mp4")
        self.fmt_cb = ttk.Combobox(f, state="readonly", width=22, textvariable=self.fmt,
                                   values=[n for n, _ in REMUX_FORMATS], font=FONT)
        self.fmt_cb.current(0)
        self.fmt_cb.pack(side="left")
        self.fmt_cb.bind("<<ComboboxSelected>>", lambda e: self.preview())
        self.faststart = tk.BooleanVar(value=True)
        ttk.Checkbutton(f, text="MP4/MOV 加 faststart（边下边播）",
                        variable=self.faststart, command=self.preview).pack(side="left", padx=16)
        hint(self, "可一次拖入多个视频，将依次批量处理（参数共用、逐个输出，互不覆盖）。默认不重编码（流复制，秒级完成）；若目标容器不支持源文件的编码，会自动降级为「仅重编码音频」或「全量重编码」，无需手动干预。")

        section(self, "选择输出位置")
        self.out = OutputSelector(self, app, self.preview)
        self.out.pack(fill="x")

        self.execute_btn = ttk.Button(self, text="▶  执行转封装", style="Accent.TButton",
                                      command=self.execute)
        self.execute_btn.pack(pady=14, ipadx=18)

    def target_ext(self):
        return dict(REMUX_FORMATS)[self.fmt_cb.get()]

    def preview(self):
        n = self.video.count()
        self.execute_btn.configure(text=("▶  执行转封装（%d 个文件）" % n) if n > 1
                                   else "▶  执行转封装")
        p = self.video.get()
        if not p:
            self.out.set_preview("—")
            return
        try:
            out, target = self.out.get(p, "", self.target_ext())
            self.out.set_preview(("将生成 %d 个文件，例如 " % n if n > 1 else "") +
                                 (target if target else out))
        except Exception as e:
            self.out.set_preview("（%s）" % e)

    def _build_job(self, inp, reserved=()):
        ext = self.target_ext()
        out, inplace = self.out.get(inp, "", ext, reserved=reserved)
        app = self.app
        base = app._base()
        # 输入侧：为缺时间戳的包生成 PTS、忽略源的非致命错误（与「快速修复」一致），
        # 这样 "Timestamps are unset" / "pts has no value" 不会再把流复制逼成重编码。
        common = (["-fflags", "+genpts", "-err_detect", "ignore_err",
                   "-i", inp, "-map", "0:v?", "-map", "0:a?"])
        tail = ["-avoid_negative_ts", "make_zero", "-max_muxing_queue_size", "4096"]
        if ext in MP4_FAMILY and self.faststart.get():
            tail += ["-movflags", "+faststart"]
        tail += [out]

        def attempt(extra_before, extra_after, desc):
            return (desc, base + extra_before + common + extra_after + tail)

        attempts = []
        if ext in SUB_CAPABLE:
            # 保留字幕；MP4 需把 srt/ass 转成 mov_text，MKV 可直通
            attempts.append(attempt([], ["-map", "0:s?", "-c", "copy",
                                         "-c:s", subtitle_codec(ext)], "流复制（保留字幕）"))
            if ext in MKV_FAMILY:
                # MP4 的 mov_text 字幕无法直接塞进 MKV，转成 SRT / ASS 文本字幕
                attempts.append(attempt([], ["-map", "0:s?", "-c", "copy",
                                             "-c:s", "srt"], "兼容模式：字幕转 SRT"))
                attempts.append(attempt([], ["-map", "0:s?", "-c", "copy",
                                             "-c:s", "ass"], "兼容模式：字幕转 ASS"))
            if ext in MP4_FAMILY:
                attempts.append(attempt([], ["-map", "0:s?", "-c:v", "copy",
                                             "-c:a", "aac", "-b:a", "192k",
                                             "-c:s", "mov_text"], "兼容模式：音频转 AAC"))
            sc = "srt" if ext in MKV_FAMILY else "mov_text"
            attempts += app.hw_reencode(
                lambda va: base + common + ["-map", "0:s?"] + va +
                           ["-c:a", "aac", "-b:a", "192k", "-c:s", sc] + tail,
                "兼容模式：全量重编码")
        else:
            attempts.append(attempt([], ["-c", "copy"], "流复制"))
            attempts.append(attempt([], ["-c:v", "copy", "-c:a", "aac", "-b:a", "192k"],
                                    "兼容模式：音频转 AAC"))
            attempts += app.hw_reencode(
                lambda va: base + common + va +
                           ["-c:a", "aac", "-b:a", "192k"] + tail,
                "兼容模式：全量重编码")
        return ((short(os.path.basename(inp), 44), attempts, app.probe_duration(inp),
                 (out, inplace) if inplace else None, None), out)

    def execute(self):
        inputs = self.video.all()
        if not inputs:
            messagebox.showwarning("缺少文件", "请先选择（或拖入）视频文件。")
            return
        jobs, reserved, targets = [], [], []
        try:
            for inp in inputs:
                job, out = self._build_job(inp, reserved)
                jobs.append(job)
                reserved.append(out)
                if job[3]:
                    targets.append(job[3][1])
        except Exception as e:
            messagebox.showerror("输出路径", str(e))
            return
        if targets and not self.app.confirm_overwrite(targets):
            return
        self.app.log("转封装：%d 个文件 → %s" % (len(inputs), self.target_ext()), "info")
        self.app.start_batch("视频转封装", jobs)


# ==========================================================================
# 视频 / 音频流合并
# ==========================================================================
class MergeTab(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent)
        self.app = app
        section(self, "选择文件（视频 + 音频，可一次全拖进来）")
        row = ttk.Frame(self)
        row.pack(fill="x")
        self.video = DropZone(row, app, "视频文件（提供画面，可多个）", "video", False, self.preview)
        self.video.pack(side="left", fill="both", expand=True, padx=(0, 5))
        self.audio = DropZone(row, app, "音频文件（提供声音，可多个）", "audio", False, self.preview)
        self.audio.pack(side="right", fill="both", expand=True, padx=(5, 0))

        section(self, "合并选项")
        f = ttk.Frame(self)
        f.pack(fill="x", pady=4)
        self.keep_audio = tk.BooleanVar(value=False)
        self.shortest = tk.BooleanVar(value=True)
        ttk.Checkbutton(f, text="保留视频原有音轨（追加为新音轨）",
                        variable=self.keep_audio).pack(side="left")
        ttk.Checkbutton(f, text="以较短的流结束（-shortest）",
                        variable=self.shortest).pack(side="left", padx=20)
        hint(self, "默认用外部音频替换原音轨；勾选「保留」则两条音轨都在，可在播放器中切换。批量：只放 1 个音频时所有视频共用，音频数与视频数相同时按顺序一一配对。")

        section(self, "选择输出位置")
        self.out = OutputSelector(self, app, self.preview)
        self.out.pack(fill="x")
        self.execute_btn = ttk.Button(self, text="▶  执行合并", style="Accent.TButton",
                                      command=self.execute)
        self.execute_btn.pack(pady=14, ipadx=18)

    def preview(self):
        n = self.video.count()
        self.execute_btn.configure(text=("▶  执行合并（%d 个视频）" % n) if n > 1
                                   else "▶  执行合并")
        p = self.video.get()
        if not p:
            self.out.set_preview("—")
            return
        ext = ext_of(p) if ext_of(p) in SUB_CAPABLE or ext_of(p) in VIDEO_EXTS else ".mkv"
        try:
            out, target = self.out.get(p, "_mux", ext)
            self.out.set_preview(("将生成 %d 个文件，例如 " % n if n > 1 else "") +
                                 (target if target else out))
        except Exception as e:
            self.out.set_preview("（%s）" % e)

    def _build_job(self, v, a, reserved=()):
        ext = ext_of(v)
        if ext not in VIDEO_EXTS:
            ext = ".mkv"
        out, inplace = self.out.get(v, "_mux", ext, reserved=reserved)
        app = self.app
        maps = ["-map", "0:v?"]
        if self.keep_audio.get():
            maps += ["-map", "0:a?"]
        if ext in SUB_CAPABLE:
            maps += ["-map", "0:s?"]
        maps += ["-map", "1:a?"]

        tail = []
        if ext in MP4_FAMILY:
            tail += ["-movflags", "+faststart"]
        if self.shortest.get():
            tail += ["-shortest"]
        tail += [out]

        def mk(extra, desc):
            return (desc, app._base() + ["-i", v, "-i", a] + maps + extra + tail)

        attempts = [
            mk(["-c", "copy"] + (["-c:s", subtitle_codec(ext)] if ext in SUB_CAPABLE else []),
               "流复制合并（保留画质）"),
            mk(["-c:v", "copy", "-c:a", "aac", "-b:a", "192k"] +
               (["-c:s", subtitle_codec(ext)] if ext in SUB_CAPABLE else []) +
               ["-max_muxing_queue_size", "4096"], "兼容模式：音频转 AAC"),
        ]
        if ext in MKV_FAMILY:
            attempts.append(mk(["-c", "copy", "-c:s", "srt"], "兼容模式：字幕转 SRT"))
        return ((short(os.path.basename(v), 44), attempts, app.probe_duration(v),
                 (out, inplace) if inplace else None, None), out)

    def execute(self):
        videos, audios = self.video.all(), self.audio.all()
        if not videos or not audios:
            messagebox.showwarning("缺少文件", "请同时选择视频文件和音频文件。")
            return
        if len(audios) > 1 and len(audios) != len(videos):
            messagebox.showwarning(
                "文件数量不匹配",
                "已拖入 %d 个视频、%d 个音频。批量合并支持两种搭配：\n\n"
                "· 只放 1 个音频 → 所有视频共用这个音频\n"
                "· 音频数与视频数相同 → 按顺序一一配对\n\n请调整文件数量后再执行。" %
                (len(videos), len(audios)))
            return
        pairs = [(v, audios[0] if len(audios) == 1 else audios[i])
                 for i, v in enumerate(videos)]
        jobs, reserved, targets = [], [], []
        try:
            for v, a in pairs:
                job, out = self._build_job(v, a, reserved)
                jobs.append(job)
                reserved.append(out)
                if job[3]:
                    targets.append(job[3][1])
        except Exception as e:
            messagebox.showerror("输出路径", str(e))
            return
        if targets and not self.app.confirm_overwrite(targets):
            return
        self.app.log("合并：%d 个视频 + %s" %
                     (len(videos), "共用 1 个音频" if len(audios) == 1
                      else "%d 个音频（一一配对）" % len(audios)), "info")
        self.app.start_batch("视音频流合并", jobs)


# ==========================================================================
# 视频拼接（多段视频头尾合并）
# ==========================================================================
class SpliceList(ttk.LabelFrame):
    """可拖放、可调整顺序的视频片段列表。"""
    is_dropzone = True

    def __init__(self, parent, app, on_change=None):
        super().__init__(parent, text="视频片段（按列表从上到下的顺序首尾拼接）", padding=(10, 8))
        self.app = app
        self.on_change = on_change
        self.paths = []
        self.meta = {}

        self.label = tk.Label(self, text="⬇  把视频拖到这里，或点击此区域添加（可一次多个）",
                              bg=CARD2, fg=MUTED, font=FONT, anchor="w", justify="left",
                              padx=10, pady=9, relief="flat", cursor="hand2",
                              wraplength=1500)
        self.label._wrap_fit = True
        self.label.pack(fill="x", pady=(0, 8))
        self.label.bind("<Button-1>", lambda e: self.pick())
        self.label.bind("<Enter>", lambda e: self.label.configure(bg="#353a47"))
        self.label.bind("<Leave>", lambda e: self.label.configure(bg=CARD2))

        wrap = ttk.Frame(self)
        wrap.pack(fill="x")
        self.listbox = tk.Listbox(wrap, height=7, bg=CARD2, fg=FG, font=FONT,
                                  selectbackground=ACCENT, selectforeground="#ffffff",
                                  activestyle="none", highlightthickness=0, relief="flat",
                                  borderwidth=0, exportselection=False)
        sb = ttk.Scrollbar(wrap, orient="vertical", command=self.listbox.yview)
        self.listbox.configure(yscrollcommand=sb.set)
        self.listbox.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.listbox.bind("<<ListboxSelect>>", self._on_select)

        bar = ttk.Frame(self)
        bar.pack(fill="x", pady=(8, 0))
        ttk.Button(bar, text="添加视频…", command=self.pick, width=12).pack(side="left")
        ttk.Button(bar, text="上移", command=lambda: self.move(-1), width=6).pack(side="left", padx=(6, 0))
        ttk.Button(bar, text="下移", command=lambda: self.move(1), width=6).pack(side="left", padx=(6, 0))
        ttk.Button(bar, text="删除", command=self.remove, width=6).pack(side="left", padx=(6, 0))
        ttk.Button(bar, text="清空", command=self.clear, width=6).pack(side="left", padx=(6, 0))
        ttk.Label(bar, text="按列表顺序头尾拼接；选中一行可在上方查看该片段信息",
                  foreground=MUTED, font=FONT_S).pack(side="left", padx=12)

    def _filetypes(self):
        return [("视频文件", " ".join("*" + e for e in sorted(VIDEO_EXTS))),
                ("所有文件", "*.*")]

    def pick(self):
        ps = filedialog.askopenfilenames(title="选择视频片段", filetypes=self._filetypes())
        if ps:
            self.add_paths([os.path.normpath(p) for p in ps])

    def add_paths(self, paths):
        good, added = [], 0
        existing = {os.path.normcase(q) for q in self.paths}
        for p in paths:
            p = os.path.normpath(p)
            if not is_video(p):
                continue
            good.append(p)
            k = os.path.normcase(p)
            if k not in existing:
                self.paths.append(p)
                existing.add(k)
                added += 1
        if good:
            self._render()
            sel = self.listbox.curselection()
            self.app.show_source_info(self.paths[sel[0]] if sel else self.paths[0])
            self._notify()
        return len(good)

    def get(self):
        return self.paths[0] if self.paths else None

    def all(self):
        return list(self.paths)

    def count(self):
        return len(self.paths)

    def set_meta(self, meta):
        self.meta = meta or {}
        self._render()

    def _render(self):
        cur = list(self.listbox.curselection())
        self.listbox.delete(0, "end")
        for i, p in enumerate(self.paths):
            m = self.meta.get(p) or {}
            name = os.path.basename(p)
            if m.get("has_video"):
                txt = "%d.  %s   ·   %s   ·   %s×%s" % (
                    i + 1, name, fmt_time(m.get("vdur") or m.get("duration") or 0),
                    m.get("dw") or "?", m.get("dh") or "?")
            else:
                txt = "%d.  %s" % (i + 1, name)
            self.listbox.insert("end", txt)
        for i in cur:
            if i < len(self.paths):
                self.listbox.selection_set(i)

    def _on_select(self, ev=None):
        sel = self.listbox.curselection()
        if sel and 0 <= sel[0] < len(self.paths):
            self.app.show_source_info(self.paths[sel[0]])

    def move(self, delta):
        sel = self.listbox.curselection()
        if not sel:
            return
        i = sel[0]
        j = i + delta
        if not (0 <= j < len(self.paths)):
            return
        self.paths[i], self.paths[j] = self.paths[j], self.paths[i]
        self._render()
        self.listbox.selection_set(j)
        self.listbox.see(j)
        self.app.show_source_info(self.paths[j])
        self._notify()

    def remove(self):
        sel = self.listbox.curselection()
        if not sel:
            return
        i = sel[0]
        if 0 <= i < len(self.paths):
            del self.paths[i]
        self._render()
        if self.paths:
            j = min(i, len(self.paths) - 1)
            self.listbox.selection_set(j)
            self.app.show_source_info(self.paths[j])
        else:
            self.app.show_source_info(None)
        self._notify()

    def clear(self):
        if not self.paths:
            return
        self.paths = []
        self.meta = {}
        self._render()
        self.app.show_source_info(None)
        self._notify()

    def _notify(self):
        if self.on_change:
            self.on_change()


class SpliceTab(ttk.Frame):
    """视频拼接：多段视频按列表顺序头尾合并。"""

    def __init__(self, parent, app):
        super().__init__(parent)
        self.app = app
        self.meta = {}
        self.plan = None
        self._probe_gen = 0
        self._probing = False

        section(self, "选择视频片段（可一次拖入多个，按列表顺序头尾拼接）")
        self.video = SpliceList(self, app, self._on_list_change)
        self.video.pack(fill="x")

        section(self, "拼接选项")
        row = ttk.Frame(self)
        row.pack(fill="x", pady=(2, 2))
        self.mode = tk.StringVar(value="smart")
        for val, txt in (("smart", "智能判断（推荐）"),
                         ("copy", "无损直拼"),
                         ("encode", "强制重编码")):
            ttk.Radiobutton(row, text=txt, value=val, variable=self.mode,
                            command=self._on_mode).pack(side="left", padx=(0, 22))
        row2 = ttk.Frame(self)
        row2.pack(fill="x", pady=(2, 2))
        ttk.Label(row2, text="输出格式：", foreground=MUTED).pack(side="left")
        self.fmt = tk.StringVar(value="MP4  (.mp4)")
        self.fmt_cb = ttk.Combobox(row2, state="readonly", width=18,
                                   values=["MP4  (.mp4)", "MKV  (.mkv)"],
                                   textvariable=self.fmt, font=FONT)
        self.fmt_cb.pack(side="left")
        self.fmt_cb.bind("<<ComboboxSelected>>", lambda e: self.preview())

        self.status = tk.Label(self, text="", bg=BG, fg=MUTED, font=FONT_S,
                               anchor="w", justify="left", wraplength=1500)
        self.status._auto_wrap = True
        self.status._wrap_base = 1500
        self.status.pack(fill="x", pady=(4, 0))
        hint(self, "智能模式：先检测所有片段，参数一致时无损直拼（秒级完成）；不一致时自动重编码统一。"
                   "重编码以第一段为基准统一分辨率与帧率，不同分辨率的片段等比缩放并补黑边；"
                   "无音轨的片段自动补静音。每个片段只保留第一路视频与第一条音轨，内嵌字幕不带入成片。")

        section(self, "选择输出位置")
        self.out = OutputSelector(self, app, self.preview, default_ext=".mp4",
                                  allow_inplace=False)
        self.out.pack(fill="x")

        self.execute_btn = ttk.Button(self, text="▶  执行拼接", style="Accent.TButton",
                                      command=self.execute)
        self.execute_btn.pack(pady=14, ipadx=18)
        self._update_analysis()

    def out_ext(self):
        return ".mkv" if "mkv" in self.fmt.get().lower() else ".mp4"

    def preview(self):
        paths = self.video.all()
        n = len(paths)
        self.execute_btn.configure(text=("▶  执行拼接（%d 个片段）" % n) if n >= 2
                                   else "▶  执行拼接")
        if not paths:
            self.out.set_preview("—")
            return
        try:
            out, target = self.out.get(paths[0], "_merged", self.out_ext())
            self.out.set_preview(target if target else out)
        except Exception as e:
            self.out.set_preview("（%s）" % e)

    def _on_mode(self):
        self._update_analysis()

    def _on_list_change(self):
        self.preview()
        paths = self.video.all()
        self._probe_gen += 1
        gen = self._probe_gen
        if not paths:
            self.meta = {}
            self.plan = None
            self._probing = False
            self.video.set_meta({})
            self._update_analysis()
            return
        self._probing = True
        self._update_analysis()
        threading.Thread(target=self._probe_worker, args=(gen, paths),
                         daemon=True).start()

    def _probe_worker(self, gen, paths):
        data = {}
        for p in paths:
            data[p] = probe_splice(p, self.app.ffprobe)
        self.app.q.put(("splice_probe", self, gen, data))

    def on_probe(self, gen, data):
        if gen != self._probe_gen:
            return
        self._probing = False
        alive = set(self.video.all())
        self.meta = {k: v for k, v in data.items() if k in alive}
        self.video.set_meta(self.meta)
        self._update_analysis()

    def _current_plan(self):
        paths = self.video.all()
        if len(paths) < 2:
            return None
        metas = {p: self.meta.get(p) or {} for p in paths}
        if any(not metas[p] for p in paths):
            return None
        return splice_plan(paths, metas)

    def _update_analysis(self):
        paths = self.video.all()
        n = len(paths)
        mode = self.mode.get()
        if n == 0:
            self.plan = None
            self.status.configure(
                text="至少添加 2 个视频片段，程序会按列表顺序把后一段接到前一段末尾。",
                foreground=MUTED)
            return
        if n < 2:
            self.plan = None
            self.status.configure(
                text="已添加 1 个片段，还需再添加至少 1 个才能拼接。", foreground=MUTED)
            return
        if self._probing:
            self.status.configure(text="正在分析 %d 个片段的参数…" % n, foreground=MUTED)
            return
        plan = self._current_plan()
        self.plan = plan
        if plan is None:
            self.status.configure(
                text="部分片段参数读取失败：智能模式将直接按重编码处理（执行时会再次确认）。",
                foreground=WARN_C)
            return
        total = "总时长 %s" % fmt_time(plan["total"]) if plan["total"] > 0 else ""
        if plan["missing_video"]:
            names = "、".join(os.path.basename(p) for p in plan["missing_video"][:3])
            self.status.configure(
                text="⚠ 以下文件不含视频画面，无法拼接：%s" % names, foreground=ERR_C)
            return
        if mode == "copy":
            if plan["can_copy"]:
                self.status.configure(
                    text="无损直拼：所有片段参数一致，将直接流复制（不重编码，速度快）。%s" % total,
                    foreground=OK_C)
            else:
                self.status.configure(
                    text="⚠ 检测到参数不一致（%s）：无损直拼可能失败或花屏，执行前会再次确认。"
                    % "、".join(plan["reasons"]), foreground=WARN_C)
        elif mode == "encode":
            self.status.configure(
                text="强制重编码：统一为第一段的分辨率 / 帧率，H.264 + AAC。%s" % total,
                foreground=ACCENT)
        elif plan["can_copy"]:
            self.status.configure(
                text="✓ 参数一致：将无损直拼（流复制，速度快、不损画质）。%s" % total,
                foreground=OK_C)
        else:
            self.status.configure(
                text="参数不一致，将自动重编码统一（%s）。%s"
                % ("、".join(plan["reasons"]), total), foreground=WARN_C)
        if plan["warnings"]:
            self.status.configure(
                text=self.status.cget("text") + "  " + "；".join(plan["warnings"]))

    def _ensure_meta(self):
        app = self.app
        if not app.ffprobe or not os.path.isfile(app.ffprobe):
            messagebox.showerror(
                "缺少 ffprobe",
                "视频拼接需要 ffprobe.exe 读取片段参数。\n\n"
                "请点击右上角「设置」指定 ffprobe.exe 的路径。")
            return False
        paths = self.video.all()
        changed = False
        for p in paths:
            if not self.meta.get(p):
                self.meta[p] = probe_splice(p, app.ffprobe)
                changed = True
        if changed:
            self.video.set_meta(self.meta)
        failed = [p for p in paths if not self.meta.get(p)]
        if failed:
            messagebox.showerror(
                "读取失败",
                "无法读取以下视频的参数（文件可能损坏或不是有效视频）：\n\n" +
                "\n".join("· " + short(p, 80) for p in failed[:8]))
            return False
        return True

    def _build_job(self, paths, plan):
        app = self.app
        ext = self.out_ext()
        out, _ = self.out.get(paths[0], "_merged", ext)
        base = app._base()
        mode = self.mode.get()
        attempts = []
        cleanup = None

        copy_attempt = (mode == "copy") or (mode == "smart" and plan["can_copy"])
        encode_attempt = (mode == "encode") or (mode == "smart" and not plan["can_copy"])

        if copy_attempt:
            fd, listfile = tempfile.mkstemp(prefix="fftk_splice_", suffix=".txt")
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fp:
                fp.write(concat_list_text(paths))
            listpath = os.path.abspath(listfile)

            def cleanup_file(p=listpath):
                try:
                    os.remove(p)
                except Exception:
                    pass

            cleanup = cleanup_file
            tail = ["-max_muxing_queue_size", "4096"]
            if ext in MP4_FAMILY:
                tail += ["-movflags", "+faststart"]
            tail += [out]
            args = (base + ["-fflags", "+genpts", "-f", "concat", "-safe", "0",
                            "-i", listpath, "-map", "0:v:0", "-map", "0:a:0?",
                            "-c", "copy", "-avoid_negative_ts", "make_zero"] + tail)
            attempts.append(("无损直拼：流复制（不重编码）", args))

        if encode_attempt:
            fc = build_splice_filter(plan)
            audio = plan["has_audio_out"]

            def build(va):
                a = list(base)
                for p in paths:
                    a += ["-i", p]
                a += ["-filter_complex", fc, "-map", "[v]"]
                if audio:
                    a += ["-map", "[a]", "-c:a", "aac", "-b:a", "192k"]
                else:
                    a += ["-an"]
                a += va + ["-max_muxing_queue_size", "4096"]
                if ext in MP4_FAMILY:
                    a += ["-movflags", "+faststart"]
                return a + [out]

            attempts += app.hw_reencode(build, "重编码拼接")

        label = "拼接 %d 个片段" % len(paths)
        return (label, attempts, plan["total"], None, None, cleanup), out

    def execute(self):
        paths = self.video.all()
        if len(paths) < 2:
            messagebox.showwarning("片段不足", "视频拼接至少需要 2 个视频片段（例如：片头 + 正片）。")
            return
        app = self.app
        if not app.check_bin():
            return
        if not self._ensure_meta():
            return
        plan = splice_plan(paths, {p: self.meta.get(p) or {} for p in paths})
        self.plan = plan
        self._update_analysis()
        if not plan["ok"]:
            messagebox.showerror(
                "无法拼接",
                "以下文件不含视频画面，不能参与拼接：\n\n" +
                "\n".join("· " + short(p, 80) for p in plan["missing_video"][:8]))
            return
        mode = self.mode.get()
        if mode == "copy" and not plan["can_copy"]:
            if not messagebox.askyesno(
                    "确认无损直拼",
                    "检测到片段参数不一致：\n  · %s\n\n"
                    "无损直拼（流复制）可能失败，或出现花屏、音画不同步、时长异常。\n"
                    "建议使用「智能判断」或「强制重编码」。\n\n仍要尝试无损直拼吗？"
                    % "\n  · ".join(plan["reasons"])):
                return
        need_encode = (mode == "encode") or (mode == "smart" and not plan["can_copy"])
        if need_encode:
            need = ["libx264"] + (["aac"] if plan["has_audio_out"] else [])
            if not app.require_encoders(need, "视频拼接"):
                return
        try:
            job, out = self._build_job(paths, plan)
        except Exception as e:
            messagebox.showerror("输出路径 / 参数", str(e))
            return
        how = ("无损直拼" if (mode == "copy" or (mode == "smart" and plan["can_copy"]))
               else "重编码统一")
        for wmsg in plan["warnings"]:
            app.log("视频拼接提示：" + wmsg, "warn")
        app.log("视频拼接：%d 个片段，%s → %s" % (len(paths), how, out), "info")
        app.start_batch("视频拼接", [job])


# ==========================================================================
# 封装软字幕（MP4 / MKV 自动分支）
# ==========================================================================
class SubtitleTab(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent)
        self.app = app
        section(self, "选择文件（视频 + 字幕，可一次全拖进来）")
        row = ttk.Frame(self)
        row.pack(fill="x")
        self.video = DropZone(row, app, "视频文件（MP4 / MKV 等，可多个）", "video", False, self.preview)
        self.video.pack(side="left", fill="both", expand=True, padx=(0, 5))
        self.subs = DropZone(row, app, "字幕文件（可拖入多个）", "subtitle", False, self.preview)
        self.subs.pack(side="right", fill="both", expand=True, padx=(5, 0))

        section(self, "字幕选项")
        f = ttk.Frame(self)
        f.pack(fill="x", pady=4)
        ttk.Label(f, text="语言代码：").pack(side="left")
        self.lang = tk.StringVar(value="chi")
        ttk.Entry(f, textvariable=self.lang, width=8).pack(side="left")
        ttk.Label(f, text="(chi 中文 / eng 英文 / jpn 日文 / kor 韩文 / zho 中文ISO)",
                  foreground=MUTED).pack(side="left", padx=8)
        self.default_track = tk.BooleanVar(value=True)
        ttk.Checkbutton(f, text="设为默认字幕轨", variable=self.default_track).pack(side="left", padx=14)
        self.branch = ttk.Label(self, text="命令分支：等待选择视频文件…", foreground=WARN_C,
                                font=FONT_B)
        self.branch.pack(anchor="w", pady=(6, 0))
        hint(self, "自动识别容器：MP4/MOV/M4V → 字幕转 mov_text（tx3g）；MKV → SRT/ASS/WebVTT 直接封装。其它容器自动输出为 MKV。ASS 特效字幕进 MP4 会丢失样式，建议用 MKV。批量：可拖入多个视频，共用同一批字幕，逐个封装。")

        section(self, "选择输出位置")
        self.out = OutputSelector(self, app, self.preview)
        self.out.pack(fill="x")
        self.execute_btn = ttk.Button(self, text="▶  执行字幕封装", style="Accent.TButton",
                                      command=self.execute)
        self.execute_btn.pack(pady=14, ipadx=18)

    def out_ext(self, v=None):
        v = v or self.video.get()
        if not v:
            return ".mkv"
        e = ext_of(v)
        return e if e in SUB_CAPABLE else ".mkv"

    def branch_of(self, ext):
        if ext in MP4_FAMILY:
            return "mp4"
        if ext in MKV_FAMILY:
            return "mkv"
        return "mkv"

    def preview(self):
        n = self.video.count()
        self.execute_btn.configure(text=("▶  执行字幕封装（%d 个视频）" % n) if n > 1
                                   else "▶  执行字幕封装")
        v = self.video.get()
        if not v:
            self.branch.configure(text="命令分支：等待选择视频文件…", foreground=WARN_C)
            self.out.set_preview("—")
            return
        e = ext_of(v)
        b = self.branch_of(e)
        if e in MP4_FAMILY:
            txt = "命令分支：MP4 系列 → -c:s mov_text + -movflags +faststart（自动）"
        elif e in MKV_FAMILY:
            txt = "命令分支：MKV 系列 → -c copy 字幕直通（SRT / ASS / WebVTT 原样封装）"
        else:
            txt = "命令分支：%s 不支持软字幕 → 自动输出为 MKV 并直通字幕" % (e or "未知容器")
        self.branch.configure(text=txt + ("（批量：各文件按自身容器自动分支）" if n > 1 else ""),
                              foreground=OK_C if b == "mkv" else ACCENT)
        try:
            out, target = self.out.get(v, "_sub", self.out_ext())
            self.out.set_preview(("将生成 %d 个文件，例如 " % n if n > 1 else "") +
                                 (target if target else out))
        except Exception as ex:
            self.out.set_preview("（%s）" % ex)

    def _build_job(self, v, subs, reserved=()):
        ext = self.out_ext(v)
        out, inplace = self.out.get(v, "_sub", ext, reserved=reserved)
        app = self.app
        branch = self.branch_of(ext)
        # 已有字幕轨数量 → 新字幕在输出流中的起始序号
        existing = sum(1 for st in app.probe_streams(v) if st.get("codec_type") == "subtitle")
        lang = (self.lang.get().strip() or "und")[:3]

        ins = ["-i", v]
        maps = ["-map", "0"]
        for i, s in enumerate(subs):
            ins += ["-i", s]
            maps += ["-map", "%d:0" % (i + 1)]
        meta = []
        for i in range(len(subs)):
            meta += ["-metadata:s:s:%d" % (existing + i), "language=" + lang]
        if self.default_track.get() and subs:
            meta += ["-disposition:s:%d" % existing, "default"]

        if branch == "mp4":
            codec_part = ["-c", "copy", "-c:s", "mov_text"]
            tail = ["-movflags", "+faststart"] + meta + [out]
            attempts = [
                ("MP4 命令：流复制 + mov_text 字幕转换",
                 app._base() + ins + maps + codec_part + tail),
                ("MP4 命令兜底：音频转 AAC + mov_text",
                 app._base() + ins + maps +
                 ["-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-c:s", "mov_text",
                  "-max_muxing_queue_size", "4096"] + tail),
            ]
        else:
            codec_part = ["-c", "copy", "-c:s", "copy"]
            tail = meta + [out]
            attempts = [
                ("MKV 命令：字幕直通封装（-c copy）",
                 app._base() + ins + maps + codec_part + tail),
                ("MKV 命令兜底：音频转 AAC，字幕直通",
                 app._base() + ins + maps +
                 ["-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-c:s", "copy",
                  "-max_muxing_queue_size", "4096"] + tail),
            ]
        return ((short(os.path.basename(v), 44), attempts, app.probe_duration(v),
                 (out, inplace) if inplace else None, None), out)

    def execute(self):
        videos, subs = self.video.all(), list(self.subs.paths)
        if not videos:
            messagebox.showwarning("缺少文件", "请先选择（或拖入）视频文件。")
            return
        if not subs:
            messagebox.showwarning("缺少字幕", "请先拖入至少一个字幕文件（.srt / .ass / .ssa / .vtt …）。")
            return
        for s in subs:
            if not os.path.isfile(s):
                messagebox.showerror("文件不存在", s)
                return
        app = self.app
        jobs, reserved, targets = [], [], []
        try:
            for v in videos:
                job, out = self._build_job(v, subs, reserved)
                jobs.append(job)
                reserved.append(out)
                if job[3]:
                    targets.append(job[3][1])
        except Exception as e:
            messagebox.showerror("输出路径", str(e))
            return
        if targets and not app.confirm_overwrite(targets):
            return
        app.log("字幕封装：%d 个视频 × %d 条字幕（语言 %s）" %
                (len(videos), len(subs), self.lang.get().strip() or "und"), "info")
        for v in videos:
            b = self.branch_of(self.out_ext(v))
            app.log("  %s → %s 分支（源容器 %s）" %
                    (short(os.path.basename(v), 32),
                     "MP4/mov_text" if b == "mp4" else "MKV/直通",
                     ext_of(v) or "未知"), "info")
        if any(self.branch_of(self.out_ext(v)) == "mp4" for v in videos) and \
           any(ext_of(s) in (".ass", ".ssa") for s in subs):
            app.log("提示：ASS/SSA 特效字幕转入 MP4 会转换为纯文本 mov_text，样式会丢失；如需保留样式请改用 MKV。", "warn")
        app.start_batch("软字幕封装", jobs)


# ==========================================================================
# 问题视频检测及修复
# ==========================================================================
class RepairTab(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent)
        self.app = app
        section(self, "选择文件（可拖入 / 点击选择）")
        self.video = DropZone(self, app, "待检测的视频文件（可多个）", "video", False, self.preview)
        self.video.pack(fill="x")

        section(self, "修复方式")
        f = ttk.Frame(self)
        f.pack(fill="x", pady=4)
        self.mode = tk.StringVar(value="quick")
        ttk.Radiobutton(f, text="快速修复（重建容器 + 时间戳，不重编码，推荐先试）",
                        value="quick", variable=self.mode).pack(side="left")
        ttk.Radiobutton(f, text="深度修复（重新编码，能修解码错误但较慢）",
                        value="deep", variable=self.mode).pack(side="left", padx=18)

        section(self, "选择输出位置")
        self.out = OutputSelector(self, app, self.preview)
        self.out.pack(fill="x")

        bar = ttk.Frame(self)
        bar.pack(fill="x", pady=(12, 2))
        self.execute_btn = ttk.Button(bar, text="▶  一键检测并修复", style="Accent.TButton",
                                      command=self.execute)
        self.execute_btn.pack(side="left", ipadx=18)
        self.detect_btn = ttk.Button(bar, text="仅检测（不改动文件）", command=self.detect_only,
                                     width=20)
        self.detect_btn.pack(side="left", padx=10)
        self.report = tk.Text(self, height=7, bg=LOG_BG, fg="#cfd4de", font=MONO,
                              relief="flat", wrap="word")
        self.report.pack(fill="both", expand=True, pady=(8, 0))
        self.report.configure(state="disabled")
        hint(self, "检测内容：容器可解析性、流信息完整性、全量解码错误（坏帧 / 缺失 PPS / DTS 非单调等）。修复后会自动复检一次。批量：拖入多个视频会依次修复并汇总各文件的复检报告；「仅检测」同样支持多文件。")

    def set_report(self, text):
        self.report.configure(state="normal")
        self.report.delete("1.0", "end")
        self.report.insert("1.0", text)
        self.report.configure(state="disabled")

    def preview(self):
        n = self.video.count()
        self.execute_btn.configure(text=("▶  一键检测并修复（%d 个文件）" % n) if n > 1
                                   else "▶  一键检测并修复")
        p = self.video.get()
        if not p:
            self.out.set_preview("—")
            return
        try:
            out, target = self.out.get(p, "_fixed", ext_of(p))
            self.out.set_preview(("将生成 %d 个文件，例如 " % n if n > 1 else "") +
                                 (target if target else out))
        except Exception as e:
            self.out.set_preview("（%s）" % e)

    def detect_cmd(self, path):
        return [self.app.ffmpeg, "-nostdin", "-hide_banner", "-nostats",
                "-progress", "pipe:1", "-v", "warning", "-i", path,
                "-map", "0:v?", "-map", "0:a?", "-f", "null", "-"]

    def analyze(self, path, tag=""):
        """返回 (是否有问题, 报告文本, 错误行列表)"""
        app = self.app
        lines = ["── 检测 %s ──" % (tag or os.path.basename(path))]
        issues = []
        streams = app.probe_streams(path)
        if not streams:
            issues.append("容器无法解析或未找到任何流（文件可能损坏 / 缺少 moov 索引）")
        else:
            vids = [s for s in streams if s.get("codec_type") == "video"]
            auds = [s for s in streams if s.get("codec_type") == "audio"]
            lines.append("流信息：%d 视频 / %d 音频 / %d 字幕 / %d 其它" %
                         (len(vids), len(auds),
                          sum(1 for s in streams if s.get("codec_type") == "subtitle"),
                          sum(1 for s in streams if s.get("codec_type") not in
                              ("video", "audio", "subtitle"))))
            if not vids:
                issues.append("未检测到视频流")
            for s in vids[:3]:
                lines.append("  视频：%s  %sx%s  r_frame_rate=%s  duration=%s" %
                             (s.get("codec_name"), s.get("width"), s.get("height"),
                              s.get("r_frame_rate"), s.get("duration")))
        if app.ffprobe:
            code, o, _ = run_quiet([app.ffprobe, "-v", "error", "-show_entries",
                                    "format=duration", "-of", "default=nw=1:nk=1", path])
            d = o.strip()
            if code == 0 and (not d or d in ("N/A", "0.000000")):
                issues.append("时长元数据缺失或为 0（常见于未正常结束的录制文件）")
        code, out, err = run_quiet(self.detect_cmd(path), timeout=600)
        # run_quiet 会把 -progress 输出混进 stdout；错误在 stderr
        errlines = [l for l in err.splitlines() if l.strip()]
        noisy = [l for l in errlines if re.search(
            r"error|invalid|corrupt|missing|non-existing|non monoton|failed|"
            r"could not|unable|concealing|bad|invalid data|out of range|"
            r"错误|无效|损坏", l, re.I)]
        if code != 0:
            issues.append("全量解码校验未通过（退出码 %d）" % code)
        if noisy:
            issues.append("解码过程中发现 %d 条错误/警告" % len(noisy))
            lines += ["解码异常（最多列出 12 条）："] + ["  · " + short(l, 160) for l in noisy[:12]]
        else:
            lines.append("全量解码校验：通过，未发现解码错误")
        for i, x in enumerate(issues, 1):
            lines.insert(1, "  ⚠ 问题 %d：%s" % (i, x))
        if not issues:
            lines.insert(1, "  ✔ 未发现明显问题")
        return bool(issues), "\n".join(lines), noisy

    def detect_only(self):
        ps = self.video.all()
        if not ps:
            messagebox.showwarning("缺少文件", "请先选择（或拖入）视频文件。")
            return
        if self.app.busy or not self.app.check_bin():
            return
        self.app.busy = True
        self.app.set_execute_buttons("disabled")
        self.set_report("正在全量解码检测 %d 个文件，请稍候…" % len(ps))
        self.app.status.configure(text="检测中…（%d 个文件）" % len(ps), foreground=FG)

        def work():
            try:
                parts, bad_files = [], 0
                for i, p in enumerate(ps, 1):
                    bad, txt, _ = self.analyze(p, "原文件 [%d/%d] %s" %
                                               (i, len(ps), os.path.basename(p)))
                    parts.append(txt)
                    self.app.q.put(("report", "\n\n".join(parts)))
                    bad_files += 1 if bad else 0
                self.app.log("检测完成：%d 个文件，其中 %d 个发现问题" %
                             (len(ps), bad_files), "warn" if bad_files else "ok")
            except Exception:
                self.app.log(traceback.format_exc(), "err")
            finally:
                self.app.q.put(("detect_done",))

        threading.Thread(target=work, daemon=True).start()

    def _build_job(self, p, reports, reserved=()):
        ext = ext_of(p)
        out, inplace = self.out.get(p, "_fixed", ext, reserved=reserved)
        app = self.app
        base = app._base()
        pre = ["-fflags", "+genpts", "-err_detect", "ignore_err", "-i", p]
        post_common = ["-map", "0:v?", "-map", "0:a?"]
        if ext in SUB_CAPABLE:
            post_common += ["-map", "0:s?"]
        tail = ["-avoid_negative_ts", "make_zero", "-max_muxing_queue_size", "4096"]
        if ext in MP4_FAMILY:
            tail += ["-movflags", "+faststart"]
        tail += [out]

        if self.mode.get() == "quick":
            attempts = [
                ("快速修复：重建容器与时间戳，流复制",
                 base + pre + post_common +
                 ["-c", "copy"] + (["-c:s", subtitle_codec(ext)] if ext in SUB_CAPABLE else []) + tail),
                ("快速修复兜底：音频转 AAC",
                 base + pre + post_common +
                 ["-c:v", "copy", "-c:a", "aac", "-b:a", "192k"] +
                 (["-c:s", subtitle_codec(ext)] if ext in SUB_CAPABLE else []) + tail),
            ]
            if ext in MKV_FAMILY:
                attempts.append(
                    ("快速修复兜底：字幕转 SRT",
                     base + pre + post_common + ["-c", "copy", "-c:s", "srt"] + tail))
        else:
            sub_part = (["-c:s", "srt" if ext in MKV_FAMILY else "mov_text"]
                        if ext in SUB_CAPABLE else [])
            attempts = app.hw_reencode(
                lambda va: base + pre + post_common + va +
                           ["-c:a", "aac", "-b:a", "192k"] + sub_part + tail,
                "深度修复：全量重编码")
        def after(p=p, out=out, inplace=inplace):
            """在作业线程内串行复检，报告按顺序汇总到共享列表。"""
            try:
                bad0, t0, _ = self.analyze(p, "原文件（检测）")
                target = inplace if inplace else out
                bad1, t1, _ = self.analyze(target, "修复后（复检）")
                reports.append(
                    "── [%d] %s ──\n%s\n\n%s\n\n── 小结 ──\n%s" %
                    (len(reports) + 1, short(os.path.basename(p), 40), t0, t1,
                     ("%s；%s" %
                      ("原文件发现 %d 类问题" % t0.count("⚠") if bad0 else "原文件未发现明显问题",
                       "修复后仍有问题，建议改用「深度修复」" if bad1 else "修复后复检通过 ✔"))))
                self.app.q.put(("report", "\n\n".join(reports)))
                self.app.log("修复后复检：%s（成品：%s）" %
                             ("仍有告警" if bad1 else "通过 ✔", target),
                             "warn" if bad1 else "ok")
            except Exception:
                self.app.log(traceback.format_exc(), "err")

        return ((short(os.path.basename(p), 44), attempts, app.probe_duration(p),
                 (out, inplace) if inplace else None, after), out)

    def execute(self):
        videos = self.video.all()
        if not videos:
            messagebox.showwarning("缺少文件", "请先选择（或拖入）视频文件。")
            return
        if not self.app.check_bin():
            return
        reports = []
        jobs, reserved, targets = [], [], []
        try:
            for p in videos:
                job, out = self._build_job(p, reports, reserved)
                jobs.append(job)
                reserved.append(out)
                if job[3]:
                    targets.append(job[3][1])
        except Exception as e:
            messagebox.showerror("输出路径", str(e))
            return
        if targets and not self.app.confirm_overwrite(targets):
            return
        self.set_report("正在批量检测与修复，报告会陆续显示在这里…")
        self.app.log("开始检测与修复：%d 个文件（模式 %s）" %
                     (len(videos), "快速" if self.mode.get() == "quick" else "深度"), "info")
        self.app.start_batch("问题视频检测与修复", jobs)


# ==========================================================================
# 视频压缩 / 重新编码
# ==========================================================================
FPS_CHOICES = ["保持原始", "24 fps", "25 fps", "30 fps", "50 fps", "60 fps", "自定义…"]
SAMPLE_CHOICES = ["保持原始", "44100", "48000"]
CHANNEL_CHOICES = ["保持原始", "立体声 (2)", "单声道 (1)"]

COMPRESS_DEFAULTS = {
    "codec": COMPRESS_CODECS[0][0], "qmode": "crf", "crf": "23", "bitrate": "2000",
    "preset": "平衡", "twopass": False, "res": "保持原始", "res_w": "1920",
    "res_h": "1080", "allow_upscale": False, "fps": "保持原始", "fps_val": "30",
    "container": COMPRESS_CONTAINERS[0][0], "faststart": True,
    "acodec": AUDIO_CODECS[0][0], "abitrate": "128", "asample": "保持原始",
    "achannels": "保持原始",
}


class CompressTab(ttk.Frame):
    """视频压缩：编码器 / 质量或码率 / 预设 / 分辨率 / 帧率 / 音频 / 容器。"""
    def __init__(self, parent, app):
        super().__init__(parent)
        self.app = app
        d = dict(COMPRESS_DEFAULTS)
        d.update(app.cfg.get("compress") or {})
        self.v = {k: tk.BooleanVar(value=v) if isinstance(v, bool) else tk.StringVar(value=str(v))
                  for k, v in d.items()}
        self._info_path = None            # 已探测过源信息的路径，避免重复调用 ffprobe
        # 数值填写时实时刷新提示与命令要点
        for key in ("crf", "bitrate", "res_w", "res_h", "fps_val", "abitrate"):
            self.v[key].trace_add("write", lambda *a, k=key: self.preview())

        section(self, "选择文件（可一次拖入多个视频，共用下列参数依次批量压缩）")
        self.video = DropZone(self, app, "待压缩的视频文件（可多个）", "video", False, self.preview)
        self.video.pack(fill="x")

        section(self, "视频编码选项")
        cols = ttk.Frame(self)
        cols.pack(fill="x", pady=2)
        cols.columnconfigure(0, weight=1, uniform="cc")
        cols.columnconfigure(1, weight=1, uniform="cc")
        left = ttk.Frame(cols, padding=(0, 0, 16, 0))
        right = ttk.Frame(cols, padding=(16, 0, 0, 0))
        left.grid(row=0, column=0, sticky="nsew")
        right.grid(row=0, column=1, sticky="nsew")

        LW = 14                       # 每项标签宽度：两列控件起点对齐
        def item(parent, text, radio=None):
            f = ttk.Frame(parent)
            f.pack(fill="x", pady=5)
            if radio:
                w = ttk.Radiobutton(f, text=text, value=radio, width=LW,
                                    variable=self.v["qmode"], command=self.preview)
            else:
                w = ttk.Label(f, text=text, width=LW, anchor="w")
            w.pack(side="left")
            return f

        def put(f, w, pad=8):
            w.pack(side="left", padx=(pad, 0))
            return w

        # ---------------- 左列：编码、容器、两种质量模式 ----------------
        r = item(left, "视频编码：")
        self.codec_cb = put(r, ttk.Combobox(r, state="readonly", width=20,
                                            textvariable=self.v["codec"],
                                            values=[n for n, _, _ in COMPRESS_CODECS],
                                            font=FONT), 0)
        self.codec_cb.bind("<<ComboboxSelected>>", lambda e: self._codec_changed())

        r = item(left, "输出容器：")
        self.cont_cb = put(r, ttk.Combobox(r, state="readonly", width=15,
                                           textvariable=self.v["container"],
                                           values=[n for n, _ in COMPRESS_CONTAINERS],
                                           font=FONT), 0)
        self.cont_cb.bind("<<ComboboxSelected>>", lambda e: self.preview())
        self.faststart_cb = put(r, ttk.Checkbutton(r, text="MP4 加 faststart",
                                                   variable=self.v["faststart"],
                                                   command=self.preview), 16)

        r = item(left, "恒定速率因子", "crf")
        self.quality_entry = put(r, ttk.Entry(r, textvariable=self.v["crf"], width=6,
                                              font=FONT_NUM, justify="center"), 0)
        self.crf_badge = put(r, tk.Label(r, text="", font=FONT_S, bg=CARD2,
                                         fg=MUTED, padx=10, pady=3), 10)
        self.crf_range = put(r, ttk.Label(r, text="", foreground=MUTED,
                                          font=FONT_S), 12)

        r = item(left, "目标比特率", "bitrate")
        br_box = put(r, ttk.Frame(r), 0)
        self.br_entry = ttk.Entry(br_box, textvariable=self.v["bitrate"], width=6,
                                  font=FONT_NUM, justify="center")
        self.br_entry.pack(side="left")
        ttk.Label(br_box, text=" kbps").pack(side="left")
        self.twopass_cb = put(r, ttk.Checkbutton(r, text="2-pass（码率更准，耗时翻倍）",
                                                 variable=self.v["twopass"],
                                                 command=self.preview), 16)

        # ---------------- 右列：分辨率、帧率、音频 ----------------
        r = item(right, "分辨率：")
        self.res_cb = put(r, ttk.Combobox(r, state="readonly", width=16,
                                          textvariable=self.v["res"],
                                          values=[n for n, _ in RESOLUTIONS],
                                          font=FONT), 0)
        self.res_cb.bind("<<ComboboxSelected>>", lambda e: self.preview())
        res_box = put(r, ttk.Frame(r), 12)
        self.res_w = ttk.Entry(res_box, textvariable=self.v["res_w"], width=5,
                               font=FONT_NUM, justify="center")
        self.res_w.pack(side="left")
        ttk.Label(res_box, text=" × ").pack(side="left")
        self.res_h = ttk.Entry(res_box, textvariable=self.v["res_h"], width=5,
                               font=FONT_NUM, justify="center")
        self.res_h.pack(side="left")
        self.res_info = put(r, ttk.Label(r, text="源：—", foreground=MUTED,
                                         font=FONT_S), 12)

        r = item(right, "帧率：")
        self.fps_cb = put(r, ttk.Combobox(r, state="readonly", width=11,
                                          textvariable=self.v["fps"],
                                          values=FPS_CHOICES, font=FONT), 0)
        self.fps_cb.bind("<<ComboboxSelected>>", lambda e: self.preview())
        self.fps_entry = put(r, ttk.Entry(r, textvariable=self.v["fps_val"], width=6,
                                          font=FONT_NUM, justify="center"), 12)
        self.fps_info = put(r, ttk.Label(r, text="源：—", foreground=MUTED,
                                         font=FONT_S), 12)

        r = item(right, "音频编码：")
        self.acodec_cb = put(r, ttk.Combobox(r, state="readonly", width=14,
                                             textvariable=self.v["acodec"],
                                             values=[n for n, _ in AUDIO_CODECS],
                                             font=FONT), 0)
        ttk.Label(r, text="码率：").pack(side="left", padx=(14, 0))
        put(r, ttk.Entry(r, textvariable=self.v["abitrate"], width=5,
                         font=FONT_NUM, justify="center"), 0)
        ttk.Label(r, text=" kbps").pack(side="left")

        r = item(right, "采样率：")
        put(r, ttk.Combobox(r, state="readonly", width=9,
                            textvariable=self.v["asample"],
                            values=SAMPLE_CHOICES, font=FONT), 0)
        ttk.Label(r, text="声道：").pack(side="left", padx=(14, 0))
        put(r, ttk.Combobox(r, state="readonly", width=11,
                            textvariable=self.v["achannels"],
                            values=CHANNEL_CHOICES, font=FONT), 0)

        # ---------------- 跨整行：CRF 方向、刻度、建议 ----------------
        wide = ttk.Frame(self)
        wide.pack(fill="x", pady=(4, 0))
        dirf = tk.Frame(wide, bg=BG)
        dirf.pack(fill="x", pady=(2, 0))
        tk.Label(dirf, text="← 数值更小：画质更好、文件更大",
                 bg=BG, fg=MUTED, font=FONT_S).pack(side="left")
        tk.Label(dirf, text="数值更大：文件更小、画质略降 →",
                 bg=BG, fg=MUTED, font=FONT_S).pack(side="right")

        scale = tk.Frame(wide, bg=BG)
        scale.pack(fill="x", pady=(4, 0))
        for i in range(5):
            scale.columnconfigure(i, weight=1, uniform="crfseg")
        self.crf_seg = []
        for i in range(5):
            lab = tk.Label(scale, text="", font=FONT_S, bg=CARD2, fg=MUTED,
                           anchor="center", pady=4)
            lab.grid(row=0, column=i, sticky="ew", padx=(0 if i == 0 else 3, 0))
            self.crf_seg.append(lab)

        self.crf_advice = tk.Label(wide, text="", bg=CARD2, fg=FG, font=FONT_S,
                                   anchor="w", justify="left", wraplength=1500,
                                   padx=10, pady=6)
        self.crf_advice._wrap_base = 1500
        self.crf_advice.pack(fill="x", pady=(6, 4))
        self.crf_hint = self.crf_advice            # 兼容旧引用

        self.state = ttk.Label(self, text="", foreground=ACCENT, font=FONT_B)
        self.state.pack(anchor="w", pady=(8, 0))
        self.cmdprev = ttk.Label(self, text="", foreground=MUTED, wraplength=1500)
        self.cmdprev._wrap_fit = True
        self.cmdprev.pack(anchor="w", pady=(2, 0))
        h = hint(self, "恒定速率因子只保证画质、无法预知体积；要控制体积请用「目标比特率」（可勾 2-pass）。"
                       "0 才是真正无损；每 ±6 体积约翻倍/减半（经验规律，随画面复杂度变化）。硬件编码时数值为近似映射，刻度仅供参考。"
                       "硬件加速是右上角全局开关，失败会弹窗询问是否回退软件编码。")
        h.configure(wraplength=1500)
        h._wrap_base = 1500

        section(self, "选择输出位置")
        self.out = OutputSelector(self, app, self.preview)
        self.out.pack(fill="x")

        bar = ttk.Frame(self)
        bar.pack(fill="x", pady=(12, 2))
        self.execute_btn = ttk.Button(bar, text="▶  执行压缩", style="Accent.TButton",
                                      command=self.execute)
        self.execute_btn.pack(side="left", ipadx=20)
        ttk.Button(bar, text="保存当前配置", command=self.save_cfg, width=16).pack(side="left", padx=10)
        ttk.Button(bar, text="恢复默认", command=self.reset_cfg, width=12).pack(side="left")
        self._sync_widgets()
        self.preview()

    # ---------------------------- 配置 / 状态 ----------------------------
    def collect(self):
        return {k: (bool(v.get()) if isinstance(v, tk.BooleanVar) else v.get())
                for k, v in self.v.items()}

    def apply_cfg(self, d):
        for k, val in d.items():
            if k in self.v:
                try:
                    self.v[k].set(val)
                except Exception:
                    pass

    def save_cfg(self):
        self.app.cfg["compress"] = self.collect()
        try:
            with open(CONFIG_PATH, "w", encoding="utf-8") as fp:
                json.dump(self.app.cfg, fp, ensure_ascii=False, indent=2)
            self.app.log("压缩配置已保存，下次启动自动恢复。", "ok")
            messagebox.showinfo("已保存", "当前压缩参数已保存到配置文件，下次启动自动恢复。")
        except Exception as e:
            messagebox.showerror("保存失败", str(e))

    def reset_cfg(self):
        self.apply_cfg(COMPRESS_DEFAULTS)
        self._sync_widgets()
        self.preview()
        self.app.log("压缩参数已恢复默认。", "info")

    def _codec_changed(self):
        # 切换编码器时给出该编码器常用的 CRF 起点
        self.v["crf"].set(str(CODEC_DEFAULT_CRF.get(self.codec_key(), 23)))
        ext = dict((n, e) for n, _, e in COMPRESS_CODECS)[self.v["codec"].get()]
        label = dict((e, n) for n, e in COMPRESS_CONTAINERS).get(ext)
        if label:
            self.v["container"].set(label)
        self.preview()

    def _sync_widgets(self):
        """按当前模式启用/禁用紧跟的数值框，避免用户填了却不生效。"""
        crf_mode = self.v["qmode"].get() == "crf"
        self.quality_entry.configure(state="normal" if crf_mode else "disabled")
        self.br_entry.configure(state="disabled" if crf_mode else "normal")
        self.twopass_cb.configure(state="normal" if not crf_mode else "disabled")
        custom_res = self.v["res"].get() == "自定义宽高…"
        self.res_w.configure(state="normal" if custom_res else "disabled")
        self.res_h.configure(state="normal" if custom_res else "disabled")
        self.fps_entry.configure(state="normal" if self.v["fps"].get() == "自定义…" else "disabled")
        self.faststart_cb.configure(
            state="normal" if self.out_ext() in MP4_FAMILY else "disabled")
        self._update_crf_hint()

    def _update_crf_hint(self):
        """方向条 + 自适应刻度 + 档位徽章 + 可操作建议，随编码器与数值实时刷新。"""
        codec = self.codec_key()
        d = CODEC_DEFAULT_CRF.get(codec, 23)
        cmax = CODEC_CRF_MAX.get(codec, 51)
        self.crf_range.configure(text="CRF 0–%d，默认 %d" % (cmax, d))
        if self.v["qmode"].get() != "crf":
            self.crf_badge.configure(text="未启用", bg=CARD2, fg=MUTED)
            self.crf_hint.configure(text="当前使用「目标比特率」；切回「恒定速率因子」后以上刻度生效。")
            self._draw_crf_scale(d, cmax, -1)
            return
        try:
            v = int(float(self.v["crf"].get()))
        except (ValueError, TypeError):
            self.crf_badge.configure(text="请填数字", bg=CARD2, fg=MUTED)
            self.crf_hint.configure(text="请填写 0~%d 的数字（当前编码器推荐 %d）。" % (cmax, d))
            self._draw_crf_scale(d, cmax, -1)
            return
        v = max(0, min(cmax, v))
        idx = crf_tier(v, d)
        name, color, advice = CRF_TIERS[idx]
        self.crf_badge.configure(text=name, bg=color, fg=BG)
        self.crf_hint.configure(text="当前 %d：%s" % (v, advice))
        self._draw_crf_scale(d, cmax, idx)

    def _draw_crf_scale(self, default, cmax, active):
        """五段刻度：段边界与默认值随编码器变化，当前档位整段高亮。"""
        segs = crf_segments(default, cmax)
        for i, (a, b, label) in enumerate(segs):
            txt = ("%d–%d  %s" % (a, b, label)) if a <= b <= cmax else label
            color = CRF_TIERS[i][1] if i == active else CARD2
            fg = BG if i == active else MUTED
            self.crf_seg[i].configure(text=txt, bg=color, fg=fg)

    def _refresh_source_info(self):
        """文件变化时从全局原文件信息缓存读取分辨率 / 帧率，不再重复调用 ffprobe。"""
        p = self.video.get()
        if p == self._info_path:
            return
        self._info_path = p
        self.res_info.configure(text="源：—")
        self.fps_info.configure(text="源：—")
        info = getattr(self.app, "source_info", None) or {}
        if p and info.get("path") == p:
            self.res_info.configure(text="源：" + info.get("res", "—"))
            self.fps_info.configure(text="源：" + info.get("fps", "—"))

    def apply_source_info(self, path, info):
        """后台探测完成后由主程序回调：刷新分辨率 / 帧率提示。"""
        if path != self.video.get():
            return
        self._info_path = path
        self.res_info.configure(text="源：" + info.get("res", "—"))
        self.fps_info.configure(text="源：" + info.get("fps", "—"))

    def codec_key(self):
        return dict((n, k) for n, k, _ in COMPRESS_CODECS).get(self.v["codec"].get(),
                                                               COMPRESS_CODECS[0][1])

    def out_ext(self):
        return dict(COMPRESS_CONTAINERS).get(self.v["container"].get(), ".mp4")

    def preset_index(self):
        # 界面不再提供「编码预设」，固定使用「平衡」档
        return 2

    def _filters(self):
        f = []
        r = self.v["res"].get()
        if r == "自定义宽高…":
            try:
                w, h = int(self.v["res_w"].get()), int(self.v["res_h"].get())
                if w < 16 or h < 16:
                    raise ValueError
            except (ValueError, TypeError):
                raise ValueError("自定义分辨率请填写不小于 16 的整数宽高")
            f.append("scale=%d:%d:force_original_aspect_ratio=decrease:force_divisible_by=2" % (w, h))
        elif r != "保持原始":
            wh = dict(RESOLUTIONS).get(r)
            if wh:
                w, h = wh.split("x")
                if self.v["allow_upscale"].get():
                    f.append("scale=%s:%s:force_original_aspect_ratio=decrease:force_divisible_by=2"
                             % (w, h))
                else:
                    f.append("scale='min(%s,iw)':'min(%s,ih)':"
                             "force_original_aspect_ratio=decrease:force_divisible_by=2" % (w, h))
        return f

    def _fps_opt(self):
        v = self.v["fps"].get()
        if v == "保持原始":
            return []
        if v == "自定义…":
            try:
                x = float(self.v["fps_val"].get())
                if x <= 0 or x > 240:
                    raise ValueError
                return ["-r", ("%g" % x)]
            except (ValueError, TypeError):
                raise ValueError("自定义帧率请填写 0~240 之间的数字")
        return ["-r", v.split()[0]]

    def _video_args(self, hw=None):
        args, is_hw = encode_video_args(
            self.codec_key(), hw, self.preset_index(), self.v["qmode"].get(),
            self.v["crf"].get(), self.v["bitrate"].get())
        vf = self._filters()
        if vf:
            args += ["-vf", ",".join(vf)]
        args += self._fps_opt()
        return args, is_hw

    def _audio_args(self):
        ac = dict(AUDIO_CODECS).get(self.v["acodec"].get(), "copy")
        if ac == "copy":
            return ["-c:a", "copy"]
        try:
            br = max(16, int(self.v["abitrate"].get()))
        except (ValueError, TypeError):
            raise ValueError("音频比特率请填写整数（kbps）")
        args = ["-c:a", ac, "-b:a", "%dk" % br]
        if self.v["asample"].get() != "保持原始":
            args += ["-ar", self.v["asample"].get()]
        if self.v["achannels"].get() != "保持原始":
            args += ["-ac", "1" if "1" in self.v["achannels"].get() else "2"]
        return args

    def _maps(self, ext):
        m = ["-map", "0:v:0", "-map", "0:a?"]
        if ext in SUB_CAPABLE:
            m += ["-map", "0:s?"]
        return m

    def _sub_args(self, ext):
        if ext in MP4_FAMILY:
            return ["-c:s", "mov_text"]
        if ext in MKV_FAMILY:
            return ["-c:s", "copy"]
        return []                      # WebM 不保留非 WebVTT 字幕，避免失败

    def _tail(self, ext):
        t = ["-max_muxing_queue_size", "4096"]
        if ext in MP4_FAMILY and self.v["faststart"].get():
            t += ["-movflags", "+faststart"]
        return t

    def _update_state(self):
        hw = self.app.choose_hw_backend() if self.app.hw_enabled.get() else None
        codec = self.codec_key()
        enc = HW_ENCODER.get(codec, {}).get(hw) if hw else None
        if enc:
            txt = "当前编码：硬件加速 %s → %s（失败将弹窗询问是否回退软件编码）" % (hw.upper(), enc)
            color = OK_C
        elif hw:
            txt = "当前编码：%s 无对应硬件编码器，自动使用 CPU 软件编码" % codec
            color = WARN_C
        else:
            txt = "当前编码：CPU 软件编码 %s（勾选右上角「⚡ 硬件加速」可提速）" % codec
            color = ACCENT
        self.state.configure(text=txt, foreground=color)
        try:
            vargs, _ = self._video_args(hw)
            enc = vargs[1] if len(vargs) > 1 else "?"
            mode = ("恒定速率因子 %s" % self.v["crf"].get()
                    if self.v["qmode"].get() == "crf"
                    else "目标码率 %s kbps" % self.v["bitrate"].get())
            self.cmdprev.configure(text="命令要点：-c:v %s  ｜  %s" % (enc, mode))
        except Exception as e:
            self.cmdprev.configure(text="命令要点：（%s）" % e)

    def preview(self):
        self._sync_widgets()
        self._update_state()
        self._refresh_source_info()
        n = self.video.count()
        self.execute_btn.configure(text=("▶  执行压缩（%d 个文件）" % n) if n > 1
                                   else "▶  执行压缩")
        p = self.video.get()
        if not p:
            self.out.set_preview("—")
            return
        try:
            out, target = self.out.get(p, "_compressed", self.out_ext())
            self.out.set_preview(("将生成 %d 个文件，例如 " % n if n > 1 else "") +
                                 (target if target else out))
        except Exception as e:
            self.out.set_preview("（%s）" % e)

    # ---------------------------- 执行 ----------------------------
    def execute(self):
        inputs = self.video.all()
        if not inputs:
            messagebox.showwarning("缺少文件", "请先选择（或拖入）待压缩的视频文件。")
            return
        app = self.app
        if not app.check_bin():
            return
        ext = self.out_ext()
        codec = self.codec_key()
        acodec = dict(AUDIO_CODECS).get(self.v["acodec"].get(), "copy")
        need = [codec, "aac"]
        if acodec != "copy":
            need.append(acodec)
        if ext in MP4_FAMILY:
            need.append("mov_text")
        if not app.require_encoders(need, "视频压缩"):
            return
        if ext == ".webm" and acodec not in ("copy", "libopus"):
            messagebox.showwarning(
                "容器与音频不匹配",
                "WebM 容器只支持 Opus / Vorbis 音频。\n\n"
                "请把「输出容器」改成 MP4 / MKV，或把音频编码改成 Opus / 复制原音轨。")
            return
        try:
            # 参数合法性检查（构建一次即可，全批量共用同一套参数）
            hw = app.choose_hw_backend() if app.hw_enabled.get() else None
            self._video_args(hw)
            self._video_args(None)
            self._audio_args()
            self.out.get(inputs[0], "_compressed", ext)
        except ValueError as e:
            messagebox.showerror("参数有误", str(e))
            return
        except Exception as e:
            messagebox.showerror("输出路径", str(e))
            return
        jobs, reserved, targets, chains = [], [], [], []
        try:
            for i, inp in enumerate(inputs):
                job, out, ch = self._build_job(inp, reserved, i)
                jobs.append(job)
                reserved.append(out)
                chains.append(ch)
                if job[3]:
                    targets.append(job[3][1])
        except Exception as e:
            messagebox.showerror("输出路径 / 参数", str(e))
            return
        if targets and not app.confirm_overwrite(targets):
            return
        app.log("压缩：%d 个文件 → %s，%s" %
                (len(inputs), ext,
                 "CRF %s" % self.v["crf"].get() if self.v["qmode"].get() == "crf"
                 else "%s kbps" % self.v["bitrate"].get()), "info")
        app.start_batch("视频压缩 / 重新编码" + ("（2-pass）" if any(chains) else ""),
                        jobs, chain=any(chains))

    def _build_job(self, inp, reserved=(), idx=0):
        app = self.app
        ext = self.out_ext()
        codec = self.codec_key()
        out, inplace = self.out.get(inp, "_compressed", ext, reserved=reserved)
        hw = app.choose_hw_backend() if app.hw_enabled.get() else None
        vhw, is_hw = self._video_args(hw)
        vsw, _ = self._video_args(None)
        audio = self._audio_args()
        base = app._base()
        ins = ["-i", inp]
        maps = self._maps(ext)
        subs = self._sub_args(ext)
        tail = self._tail(ext)
        two = (self.v["twopass"].get() and self.v["qmode"].get() == "bitrate" and not is_hw)

        if two:
            # 每个文件独立的 2-pass 日志文件，避免批量时相互覆盖
            pfx = os.path.join(tempfile.gettempdir(), "fftk_pass_%d_%d" % (os.getpid(), idx))
            p1 = (base + ins + maps + vsw +
                  ["-pass", "1", "-passlogfile", pfx, "-an", "-sn",
                   "-f", "null", os.devnull])
            p2 = (base + ins + maps + vsw +
                  ["-pass", "2", "-passlogfile", pfx] + audio + subs + tail + [out])
            attempts = [("2-pass 第一遍：分析画面复杂度", p1),
                        ("2-pass 第二遍：按目标码率编码", p2)]
            if idx == 0:
                app.log("压缩模式：2-pass 目标码率 %s kbps（软件编码，批量共用参数）" %
                        self.v["bitrate"].get(), "info")
            return ((short(os.path.basename(inp), 44), attempts, app.probe_duration(inp),
                     (out, inplace) if inplace else None, None), out, True)

        attempts = []
        if is_hw:
            attempts.append(("硬件加速编码：%s" % HW_PROBE[hw],
                             base + ins + maps + vhw + audio + subs + tail + [out], True))
        attempts.append(("CPU 软件编码：%s" % codec,
                         base + ins + maps + vsw + audio + subs + tail + [out]))
        if self.v["twopass"].get() and is_hw and idx == 0:
            app.log("提示：硬件编码不支持标准 2-pass，本次已自动忽略该选项。", "warn")
        return ((short(os.path.basename(inp), 44), attempts, app.probe_duration(inp),
                 (out, inplace) if inplace else None, None), out, False)


# ==========================================================================
def main():
    if IS_WIN:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            try:
                ctypes.windll.user32.SetProcessDPIAware()
            except Exception:
                pass
    root = tk.Tk()
    if IS_WIN:
        # DPI 感知后 Tk 会按系统缩放放大字体（150% 屏上约 1.5 倍），
        # 固定为 96dpi 的 1.333 px/pt，保证布局与窗口尺寸精确匹配。
        try:
            root.tk.call("tk", "scaling", 1.6)
        except tk.TclError:
            pass
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
