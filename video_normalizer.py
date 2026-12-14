# -*- coding: utf-8 -*-
"""
视频工具箱 (Video Normalizer)

用法：设好目标分辨率 -> 保存设置 -> 选输入文件夹 -> 扫描
扫描后会分成三类：已合格 / 比例对但分辨率不符 / 比例不符
再点对应按钮做对应处理，最后整个文件夹输出。

依赖：ffmpeg + ffprobe 在 PATH 里（winget install Gyan.FFmpeg）
"""

import ctypes
import json
import math
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
import tkinter as tk
from contextlib import ExitStack
from fractions import Fraction
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from duration_stats import (
    DurationCancelled, calculate_total_video_duration, get_video_duration_with_ffmpeg,
    read_probe_metadata,
)
from folder_picker import choose_folder
from cover_editor import open_editor
from guided_tour import GuidedTour
from tutorial import LESSONS, open_tutorial, tour_steps
from update_ui import UpdateWindow
from video_concat import (
    ConcatCancelled, ConcatError, build_plan as build_concat_plan,
    concatenate, discover_episodes, explicit_episode_number,
)
from nvenc_support import (
    best_failure,
    classify_nvenc_runtime_failure,
    detect_nvenc,
    discover_backends,
    ffmpeg_version,
    query_nvidia_gpus,
)

FROZEN = getattr(sys, "frozen", False)
# 打包后：exe 所在目录（配置和自带的 ffmpeg 都放这儿，方便整个文件夹拷走）
# 源码运行：py 文件所在目录
APP_DIR = Path(sys.executable).resolve().parent if FROZEN else Path(__file__).resolve().parent
# 特意不叫 config.json：这个名字太通用，exe 放在别的程序旁边时会把人家的
# 配置当成自己的读进来，然后整份覆盖掉。
CONFIG_PATH = APP_DIR / "video_normalizer.config.json"
LEGACY_CONFIG_PATH = APP_DIR / "config.json"


def find_tool(name):
    """按 自带 -> 系统PATH 的顺序找 ffmpeg/ffprobe。

    打包版把 ffmpeg 放在 exe 旁边的 ffmpeg\\ 目录里，这样整个文件夹拷到
    任何一台 Windows 上都能直接跑，目标机器不用装任何东西。
    """
    exe = name + (".exe" if os.name == "nt" else "")
    cands = []
    if FROZEN:
        # onefile 必须优先使用自己内嵌、构建时已校验哈希的工具，不能被 EXE
        # 所在目录里碰巧存在的同名 ffmpeg 静默覆盖。onedir 的 _MEIPASS 内没有
        # 这棵目录，会自然继续找到 EXE 旁边随包发布的 ffmpeg。
        cands.append(Path(getattr(sys, "_MEIPASS", APP_DIR)) / "ffmpeg" / exe)
    cands.extend([APP_DIR / "vendor" / "ffmpeg" / exe,
                  APP_DIR / "ffmpeg" / exe, APP_DIR / exe])
    for c in cands:
        if c.is_file():
            return str(c)
    # 发布包缺文件时明确报错，不能静默混入 PATH 里的另一套未知版本。
    return None if FROZEN else shutil.which(name)

VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".avi", ".m4v", ".webm", ".flv", ".ts", ".wmv", ".mpg", ".mpeg"}

PRESETS = [
    ("竖屏 2K   1440x2560", 1440, 2560),
    ("竖屏 1080P 1080x1920", 1080, 1920),
    ("竖屏 4K   2160x3840", 2160, 3840),
    ("竖屏 720P  720x1280", 720, 1280),
    ("横屏 2K   2560x1440", 2560, 1440),
    ("横屏 1080P 1920x1080", 1920, 1080),
    ("横屏 4K   3840x2160", 3840, 2160),
    ("方形 1080x1080", 1080, 1080),
    ("自定义", 0, 0),
]

CPU_PRESET_LABELS = {"veryfast": "快速", "slow": "原版"}

DEFAULT_CONFIG = {
    "target_w": 1440,
    "target_h": 2560,
    "tolerance": 0.01,
    "codec": "h264",
    "sharpen": False,
    "fps": "",
    "use_nvenc": True,
    "cpu_preset": "veryfast",
    "bitrate_scale": 1.0,
    "fit": "pad",
    "copy_ok": True,
    "add_silent_audio": True,
    "in_dir": "",
    # 输出路径故意不持久化（保存时一律写空，读取时也强制清空）。
    # 它一旦被记住，换了输入文件夹之后还指着上一次那个不相干的目录，
    # 界面又提示「已指定输出路径，本项不生效」，结果这一批成品会静悄悄
    # 落到别的交付目录里。留空才会跟着输入文件夹走。
    "out_dir": "",
    # 输出留空时自动建在哪：sibling = 输入文件夹旁边(同级)，inside = 输入文件夹里面
    "out_mode": "sibling",
    # 首次启动弹一次上手引导，看过就不再弹
    "guide_seen": False,
}

# 自动建输出目录时的名字
AUTO_OUT_SUFFIX = "_输出"   # sibling 模式：<输入目录名>_输出
AUTO_OUT_INSIDE = "输出"    # inside 模式：输入目录\输出

# 码率系数：bit / 像素 / 帧。1440x2560@30fps 约合 20Mbps
BPP = 0.181

# 窗口/任务栏图标。内嵌 base64 而不是外挂 .ico：单文件 exe 解包后目录是
# 临时的，用户拷走 exe 时图标文件不会跟着走，只有内嵌才一定在。
# 图标由同目录的 make_icon.py 生成，改样式就重跑那个脚本再把这里替换掉。
ICON_B64 = {
    32: (
        "iVBORw0KGgoAAAANSUhEUgAAACAAAAAgCAYAAABzenr0AAAD1klEQVR42r2Xa1CMURjHz2flfs81l5CIPvHJBzMYt1l3kwYZ"
        "ERoZt7GN22BQw5gxg3GZInIpKhlETaQWm7YaXahF0W5vm00uteTL33nai3dfb7vva3Y6M8/n3/+5nHP+D2OiE3ayxX/qiWbt"
        "1ASrfkp8ky30uAWhxwRMPtqASUdMCDlcj5BDHzHxYB2CD3xA8P53mLDPiPF7qzEu7i3GaasQtKcSY3eXY8yu1xizswyjd5Ri"
        "1HaDbdS2Yn1gbJF25Fa9P5M7HK7hcIHDweHwIRwcDg4Hh2NEzAthxJbnGjk4ugAODsfwzYUYtumZRlx2oYvhGBadLwzd8MSf"
        "OXrugsdlfUVaSRuPVqQaKH7gVvF3hB2pVQyfuKcU13VNHZGisyClkKIR2y5XO+HgcAyJytMyx8C5Mid4teW3PRop2vFWaMes"
        "Ux8VZz7jcDmqTG14Y+ZhskeVqRXXCgQxHAHrc/VMOu2UOcF9XfYOAc8axHAErMuxMWnPqeyUua97bhdgFsMxOPIRmHTgqOdU"
        "djn4zAQjskq/4vRji9qBQ1X9D1zNN7vBB63NBpNOOw0c9Vwu87RXLXCe1/VtCD9rVASnsldyAclPTW7wQWsegEmvGk17ZwN3"
        "t+SvAOe5kNfoFU5ln6bVYXR0nht84Or7YGrueabhXwF0jIINkefedAqXlt0JHxBxjwtQMe2Zhi/wdJLzBQTFFiqG91+VBaZm"
        "2r0JoGNq/oXo8xWK4P3DM8HUXLWM4mYoPam6BoTEPvUI77cygwtQcc/VCKCTX2n1CO+74g6Ymkcm45VVnYAKq0d4n+W3wdS8"
        "cGoE3Co0Izgm1yO8z7JUMDXPa3rRZ6/geutPRJ0p85o5wXsvvckFqHjb04uaPMIv531C4MYcxfBei2+AqflY0vXyAmrMrYg4"
        "ZfA6cFJ4r0UpYHJmgv5zuec1XW/5B37uYZ3Xq0bwsJiHGBJxxw3eU3MNTJo5uRgyE3Jv+02d4AKX1X7DkvhiRXDKvLyuBUmP"
        "37nBeyxM5gIkZScB5GTkPpbpcXwOXjbixN33Xl84adkrnAJE8O4LroBJe04ejizU/3wsnnreIeCR0Q3efX4SmGNpcPWcDCQJ"
        "8CWcym4XUOMG95+XaGOOjcXVc3KvZJ9cwY0EmQn6z5XCaeCo5xXiqG1BYnaNGA6/uZf0zLEuuXpO1pncKxlI8nBko8jJyJmJ"
        "zjKnaad+dwQvO2VO8KiTBWI4/OZc1DLa1Rzrks/LLh04CVzoNvu8fU+kXa2L4eBw9/2QdjXHutQVmWtkN2Ta1Whdoo2FlgYf"
        "wm00cNRzV9kd5w+2egc82TnzawAAAABJRU5ErkJggg=="
    ),
    48: (
        "iVBORw0KGgoAAAANSUhEUgAAADAAAAAwCAYAAABXAvmHAAAFv0lEQVR42tWa61eUVRTGz2fveBcVL5AKaF7+gPioWamVmZlS"
        "aZhhXjIxbFQkM03TyihJUxNItDJSUFJ0DEVQUbHiLpfRZIxBGFwKiuk8nT3zzjA6552Zd+Yswb3W/v573rXnOefsZxhTqXGf"
        "NwSP3VivG7vhhn7MhjrTmM9MltHrazF63b94+tPrvI0YtbYGoz65hpFr/sHIj68iPP4KwlcbELa6GmFxVQhbVYHQlZcRuqIc"
        "I1aUYYSuFMM/KsHw5cUYFluEYR8W4qllf/P+CyExfyJk6SUEf1CA4CUXLUOXXDANff+8fsjifN2QReeCmbc1bpM5gMMncnhw"
        "eHB4cHg8RnhweHB4cHhweAxeeBaDF5xJHPReXoAn+AgOb2iH8ODwvHMNQfNPR7iDb2nH8ODwCIrOaQl691SEaGwMTwA8ODwG"
        "zjtpGDgvO8D5B5v4BMHzzsaAd/5IdHYbIfyqjEbEH27E6kNma8dlNCAuvd7aMfvrpMEvTq7C8n0GLN9bjdjUKlvvqbT20pTL"
        "IngMmHsC/aP0wUyxSiF8Q9MDN30fs3YY/Yaf9nUp6m//h/pbj/Y9Ry9NKhfBo//bx3VM8XmXsaEvT6C5lXdxuvJOa1dQNyOz"
        "8DbGran0e2xCYy4go6AeJ0sandqMbOpis1XAspRyETwC5xzTM+WQcpl5GhkSQNBtNfPOAgTwCJydZWJqJ6yzgLb6wWYXN9gE"
        "JJeJ4NFv9lELU3Mb+sE6BLSR2zgEJJWK4NHvrSNgalZJTmMVwGfeG/i4NCO2ZNVi/MZyaVaZXWQTEEMCBPB93/wdTM3nWwU0"
        "e4T/Od8Me1kswLp0owyfbxWwu0QI3/eNTBIgPqTI58kqyW08jU1TywM8WnmXb2Hy5lKf4WnmD+bXWgVEbysUwveJPAzm7oQl"
        "n/fGKpvvuQqw1xeZNT7B08wHR5/AlPXnVeH7RB7iAiRcD9wJoLpkuI1pXxVrglebeWf43rMywGTcbZpb3Auw19asGqnwvWem"
        "cwESDilvBVCVGpsQmVAkBb7X6wfBZBxSWgTYa9eJGoQsOOUXfK8ZB7gACYeULwKortTdwdzEQp/he772G5iME9ZXAfbam2NE"
        "+MJszfA9p6dxARKuB/4KoKq72cItM18TfI/pv3IBEu42MgRQHSkwaYLv8ep+MBkXM3kCajXBd5/2Cxcg4VYpa4Qmrz2jCb77"
        "Kz+BybgS+ysg9eQ1hM4/phm++9R9XICE+7zPNmpqxpyEAs1jY4cPmLoXTMZjxBcBO49dwaCoo37BB7ycygVIeElpEVBy7RZm"
        "bL6g2W1E8N1e2gMm4xnorYCEw9Wafd4dfLcXf+QCJLxhPQm4WNno0yHlCb7rlBQwT0sn2tt4eoy4E7AxrULz9cAOHzgzDRNX"
        "6lXhu05OJgHq6z7amNHSydNLqunufRfwnJIGTIg/6zM8ffm03Ku4cfMuor7ME8J3mZQEpjY2tKukFR9tyjy9pFJzrj/0qI/f"
        "V+7TxezRsdFfum4VsGjrOSF8l0m7uQCVmadFq12AN8/A2JQybDpQhWd0uVLgaWzsAhZ+e1YI3/mFH8DUfrC0IW4VIPcZ6O0P"
        "1lmACL7z87u4AFug5uI2rQLMbQJPM+8Q8M0ZIXyn53ZamJIGulgl7eZpJ0Nb4raAp5nXFxgVAXkieHSauMPElCjTxSodAorN"
        "SjfYusjWtHSivY2/8GSV5Db0tR9qDn9cEbAgIU8Ej44Tv9czJYd1sUpKRpxDBlF7Wjp58+XJ5wnSXUdvOS2CR8dnt+sYhchq"
        "Pk/JCO3mrZ1cZt0S06KVdpXu1n1ax4Z8nqySfqzW5jNPY0Nf3g08OkzYZgvAlRC5zdxG7ZBSGRs7fKIjpaQEXAmRnxR4Q4fx"
        "3z2c2lMCroTI7R2+hcOL03pKwJUQuT1/+Qi3/5egBJxC5PY48y5j464oRKYclqJMSgMpUHuM8BY6pMjnySodbiOo/wHtjHH5"
        "nVv9BQAAAABJRU5ErkJggg=="
    ),
    64: (
        "iVBORw0KGgoAAAANSUhEUgAAAEAAAABACAYAAACqaXHeAAAH0klEQVR42uWb+VeUVRjH359Rczd3xUhFI9HTyTp12o6UaYJr"
        "kiKLmCUCmimmpqIiGJGeg4qymWigueACYgopsikKogyLCIyyLzmKgEouPd3nnRl8R5j7vsO8lzPiPef7B3y+897nPvfO9+E4"
        "CWtsgMpy7K8qr7H+d2Ks/f9RWv9S20QEY7bUwBi/aqIqeNu3kpfV5gqw8iknKoO3NhFtLCUqgdEbbsNob9QtGLVeSVQMo9YV"
        "geVaVCGM/PkmUQGMXFMAI1bfIMqHEavyYPhPqFwYvjIH3vRS8LJYkU10HSyWX4M3fsxSa9nVpmHLMpXDfsiIGbY0w8t86RVL"
        "ztg1LuCuDYGPI/BA4IHAA4KbIDwQeCDwQOCBwIP5kstg7pkeN9Qz3cZw8N/umRH4cAIPLzE8DEV5XIIh7hfDh7inmUmFtyLw"
        "ig4ET5QGQxanKQYvTrWSAl/RAeGBwMNgt5SKwYuSrWifvaIDwwOBh0GLkhSDvk8ya63ghb8C8EDgiS6Et1btXxV4GPhdIgxc"
        "eN5GeM5Tj7p3/KthakgtL7vgGrDbXa3WLqKgKqJKsA2qgPe3lDKHt16dBZ/75YANLwXY+Gartfk6TPC5RpQFEzZlgcWSNBo8"
        "DFh4Pk7Y5FDh86oew90Hz0RVce8J2GwrZQb/0aZsKFf9C6rGJ6BqaE2Pm5Vd0gAWHqn64GHAt+dgwIK/LTlNh6f3s8dfXQr8"
        "3QdPeTnvrWT22c/ZWSAJXqvPNmbQ4KH/ggQvTtPe6t3zQgOOXG0UqAEOZ2pVz2tbgor5nvePKYMDabVqpdboKCq1GqJSqp8b"
        "sCGDBg/9XRNiOE1vr7fg4Z4XGmDqBS8qpUpgwBUaPPSfH6/kxC42WOx0DTDtai804FPvyzR46Df/bBMndtTpGtBg8kddVLLA"
        "gPXpNHjo53IGOLFzHo86rQG43039nBca8AkaQIFXGyDS5OA5r2uAYfCTthbD8oPlYB+kbJcmJzK58rkB69Kp8H2d/0ID6B0e"
        "NjnPDag3CP7X0zUgXDFZdfCBTz7TDk/HgLWXqPB9nU4DJ9beYoenPefVBkiD/3hLIbS2Gh49hTVHyli1ty8YcJEK39cpTm0A"
        "rbfH9hY7PDTAkHPedU8J0FZ8Th1M8MuVFR4Lnl90MQ9fducRWHokUuFfdzwFnJSLDba3hnZ4ruG3QWw9ffYf+Bwvkw1eW/Bm"
        "BmTC+JUpovBqAxjd6uaH3QKpK6XgPkz2z5EFXmzPC+H7zItFA9hcaQ0xQLsCYsvaFb6PQwxwrO7zLm0wAFemsh5mbFW0C3wf"
        "h5PEAEa9vUuYEoxZO86UMYfvPZc3gE1v7xJaDMauvPJGmBuoYAbfe84J4Fj19i4hRSDXCj9XDuZuF2SH7z3nODGAUW8vpwG4"
        "btU+BNcghazwvb45hgawudi4BMtrgHZFJVWApWeiLPC97IkBrG51zsGFwGrV1DWBe4jCaPhe9tFoAJsrrXPwTWC9HLZlGgXf"
        "c/ZRYgCj+7zzbvYGHE6tMAq+5+wjwLF6zHBqBwMOoQFGwPf4mjeAzUuO064C5gbM3ZphFHyPWYeBY/WM5bTrBjPw6ntN4Lb7"
        "utHwPWYdQgPYvOE5MjIg8kIZjFiUIAt895l/EgMYPWA6BuXL2wjVPACXwKtG73khfPeZB4Fj9XrruFM+A0LjS2DQgrOyw3ef"
        "wRvA5unacWee0eC5pfVgH5Bh9FGnD77b9APEAEbv9o47jDMgMFZpdJMjBt9tehRwrP60mLcjt03gGUV1YOub3i7w3aZFogFs"
        "/rFpiwFboguN7u0Nge86FQ1g9HfVvO05ksGTclVg432x3eG7Tv0DOKnJDAwnGPJ07bBdIelZfP2BAlludUJ4O+9EsHY7JQrf"
        "1W6/2gCxTI42loLhBKlP1w6BdAPOZNXCh6tSZYffGKmAO/eboLS2Ecydoqnwr9nuA07ss8dAkjaWgqkMqe/241dfahW8/uET"
        "WBGRL8tjRmuf/b6EYt4A1HtL4qjwGgPoex7TWNocDm+AAe/2vkd1H0aPpVfDuOXJzOBxz0cIDBjveYoK32VKBDFApOBhFK3Z"
        "gNQag/+0wJCCR1gu2Ppdke0Zi1bwWhhAge8yZS9wYtUeM3i6BqS1258Wban2EfFCA2Kp8F2++l1jAOWoa2GACcNjwYuIL2o2"
        "4F2PWCp858l7iAHqSQu95zwmMLU5PDTAlOGx4OkaEEOFJ2riNGMmepscjJ9qAweYwzNleCx4EWcFBrifpMFD50nhSk4zY6O3"
        "ycHsbbMBKdV8DI1XslqYyNAKwwms4fGcx6MuQqv4Yv5X50Xg9woNWHyCBg+dJoXFcJoBI70dHgaPW4uh6hOGE1jBY4enhZMi"
        "NIACD52+DPXicLqK1t5i6hqDx1LgMZYiNZnRls8e21vs8KTAZxWpoOe0/TR46DQxVD1Zppmu0tvkYOoag8eYvcX4KSYw8XzH"
        "HB5G0TCNhYEkKZkcY/c8trfY4eEZr1YsX+2x4OGex18dJQE+rnleAEfL2juZIfetTqTavwgPZhNDdMfpNKNlrwp8eIuZIZyr"
        "04yWdXR4hdkXwa3PEOJcnWa0rKPCVxB4+uwgztVpRss64i9vJWl6FOfqcLSsI+15vZ89beFoGU5XvcTwcS2qfVsWTlfhgBHO"
        "2OCYCU5amCB8E/b22N5ih9fc5Iis/wGRs8EnDPYmDwAAAABJRU5ErkJggg=="
    ),
}


CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

APP_NAME = "视频工具箱"
APP_VER = "Beta 1.3.3"
APP_AUTHOR = "Freegive"

_TMP_SEQ = 0
DPI_SCALE = 1.0     # 由 main 里的 enable_dpi_awareness() 填上
# ffmpeg 遇到源损坏时会在 error 级别刷这些，但退出码仍是 0。
# 实测 11 个健康素材转码 stderr 一个字节都没有，损坏源则必然命中，
# 所以这是个信噪比很高的判据——而且它能抓住「强制 CFR 时用重复帧
# 补满、时长和帧数都对得上」那种任何输出统计都看不出来的损坏。
DECODE_ERR_MARKS = (
    # 解码层
    "error while decoding", "invalid nal", "missing picture", "concealing",
    "decode_slice_header", "no frame", "could not find ref", "bytestream",
    "non-existing", "reference picture missing", "mmco",
    # 容器层（VFR mkv 被改坏时报的就是这一类，解码层反而不吭声）
    "exceeds containing", "master element", "invalid data found",
    "error splitting", "moov atom not found", "packet corrupt",
    "truncated", "corrupt", "damaged", "invalid atom size", "partial file",
)
TMP_RE = re.compile(r"^.+\.vn-[0-9]+-[0-9]+\.part$")


def work_area():
    """可用工作区（已排除任务栏）。DPI 感知打开后拿到的是物理像素。"""
    try:
        class _R(ctypes.Structure):
            _fields_ = [("l", ctypes.c_long), ("t", ctypes.c_long),
                        ("r", ctypes.c_long), ("b", ctypes.c_long)]
        r = _R()
        if ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(r), 0):
            return r.r - r.l, r.b - r.t
    except Exception:
        pass
    return 1920, 1040


def enable_dpi_awareness():
    """让窗口在 125%/150% 缩放的屏幕上保持清晰。

    不做这件事的话，Windows 会把整个窗口当图片放大，文字和控件全是糊的。
    必须在创建任何 tk 窗口之前调用。
    """
    if os.name != "nt":
        return 1.0
    try:
        # 2 = PROCESS_PER_MONITOR_DPI_AWARE
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            return 1.0
    try:
        dpi = ctypes.windll.gdi32.GetDeviceCaps(ctypes.windll.user32.GetDC(0), 88)
        return max(1.0, dpi / 96.0)
    except Exception:
        return 1.0


def run_hidden(args, timeout=None, **kw):
    """跑外部命令且不弹黑框。

    一定要给 timeout：探测阶段的 ffprobe 不记进 cur_proc，中止按钮够不着它，
    真卡住的话界面会永久停在忙碌状态。
    """
    return subprocess.run(
        args,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=CREATE_NO_WINDOW,
        timeout=timeout,
        **kw,
    )


def atomic_write(dest, produce):
    """先写临时文件，成功了再原子改名。

    直接写 dest 的话，中途关窗/断电会在输出目录留下一个「名字正常、大小正常、
    但 moov 没写完根本打不开」的文件；而复制那段的 `if dest.exists(): continue`
    会把这个坏文件永久保留下来，重跑多少次都跳过它。

    produce(tmp_path) 返回 True 表示产出成功。

    临时名带进程号和序号：固定叫 xxx.part 的话，输出目录里本来就有的同名文件
    会被直接删掉（哪怕这次转码立刻失败），同时开两个实例也会互相踩。
    """
    global _TMP_SEQ
    # 只替换本轮开始时的旧成品。生成期间另一实例刚写出的文件不能被覆盖。
    previous = _file_stamp(dest) if dest.exists() else None
    _TMP_SEQ += 1
    # 带 .vn- 这个专属标记：回收残骸时才能只认自己的，不会误删别人的 .part
    # （浏览器的断点续传文件就叫 xxx.part）
    suffix = f".vn-{os.getpid()}-{_TMP_SEQ}.part"
    # Windows 的 255 上限算的是 UTF-16 单元，不是 Python 的 len()。
    # 120 个 emoji 的名字 len() 只有 124，实际却占 244，加后缀就超了。
    def u16(t):
        return len(t.encode("utf-16-le", "surrogatepass")) // 2
    stem = dest.name
    while stem and u16(stem) + u16(suffix) > 255:
        stem = stem[:-1]
    tmp = dest.with_name((stem or "vn") + suffix)
    err = ""
    try:
        ok = produce(tmp)
    except BaseException:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        raise
    if ok and tmp.exists():
        try:
            if previous is not None:
                if _file_stamp(dest) != previous:
                    raise OSError(f"处理期间目标文件已变化，请核对后重试：{dest}")
                os.replace(tmp, dest)
            elif os.name == "nt":
                os.rename(tmp, dest)
            else:
                os.link(tmp, dest)
                tmp.unlink()
            return True, ""
        except OSError as e:
            # 目标被占用（播放器/资源管理器预览开着）时会走到这里。
            # 以前这个异常被吞掉，用户只看到「未知错误」，还不知道成品其实已经转好了。
            err = f"改名失败：{e}"
    try:
        if tmp.exists():
            tmp.unlink()
    except OSError:
        pass
    return False, err


def decode_damage(err_bytes):
    """从 ffmpeg 的 stderr 里认出「源损坏」。

    退出码完全靠不住：源损坏时 ffmpeg 照样返回 0。而强制统一帧率时它还会用
    重复帧把缺口补满，输出的时长和帧数都对得上 —— 任何输出统计都看不出来，
    只有这些解码报错能暴露。实测 11 个健康素材转码 stderr 一个字节都没有。
    """
    if not err_bytes:
        return ""
    text = err_bytes.decode("utf-8", "replace")
    if not any(m in text.lower() for m in DECODE_ERR_MARKS):
        return ""
    for line in text.strip().splitlines():
        if any(m in line.lower() for m in DECODE_ERR_MARKS):
            return line.strip()
    return ""


def ratio_text(w, h):
    """把 1440x2560 显示成 9:16。"""
    if w <= 0 or h <= 0:
        return "-"
    f = Fraction(w, h).limit_denominator(50)
    return f"{f.numerator}:{f.denominator}"


# ---------------------------------------------------------------- 界面设计令牌
# 颜色：浅色为主，只在状态和主操作上用彩色
C = {
    "bg":        "#F4F6F9",   # 窗口底色
    "card":      "#FFFFFF",   # 卡片/面板
    "line":      "#E3E7ED",   # 分隔线、边框
    "line2":     "#CFD5DE",   # 输入框边框
    "text":      "#1F2328",   # 正文
    "text2":     "#5B6470",   # 次要文字
    "text3":     "#8A93A0",   # 说明文字
    "accent":    "#0A66C2",   # 主色（主按钮、焦点、比例值）
    "accent_d":  "#08529B",   # 主色按下
    "accent_bg": "#EAF2FB",   # 主色淡底
    "ok":        "#1A7F37",   # 已合格
    "ok_bg":     "#E9F5EC",
    "warn":      "#B26A00",   # 分辨率不符
    "warn_bg":   "#FCF3E6",
    "err":       "#C0392B",   # 比例不符
    "err_bg":    "#FBECEA",
    "danger":    "#B3261E",   # 中止按钮
    "log_bg":    "#1B1F24",   # 日志底色
    "log_fg":    "#D5DBE3",
    "disabled":  "#AAB2BD",
}

# 字号（pt）。tk scaling 已按系统 DPI 设好，这里只管相对分级
# 字号写的是「100% 缩放下的像素数」，运行时乘系统缩放再取整。
#
# 为什么不用磅(pt)：磅会被 tk scaling 乘成小数像素，而微软雅黑只有 12~15px
# 这一段带 hinting、笔画锐利，16px 往上改用轮廓渲染就明显发虚。用磅的话
# 正文正好落在 16.7px 这个发虚区，整个界面看着就是糊的。
F = {
    "h1": 17,      # 窗口标题
    "h2": 13,      # 分区标题
    "num": 26,     # 三类统计的大数字（这个尺寸本来就该平滑，不受影响）
    "body": 12,    # 正文、输入框  -> 125% 下 15px，正好在锐利区
    "small": 11,   # 说明文字      -> 125% 下 14px
    "mono": 12,    # 日志
}

# 间距
SP = {"page": 10, "card": 12, "row": 7, "gap": 7, "tight": 3}
_SP_DONE = []


def scale_spacing():
    """把 SP 里的逻辑像素换算成物理像素。

    不做的话：字号跟着 DPI 长、留白不长，150% 的屏幕上界面会明显发挤。
    """
    if _SP_DONE:
        return
    for k in SP:
        SP[k] = max(1, int(round(SP[k] * DPI_SCALE)))
    _SP_DONE.append(True)


class CheckBox(tk.Frame):
    """自绘复选框。

    tkinter 原生的不能用：vista 主题下画出来是个 ✖，clam 下改了 indicator 颜色
    之后中文字体会渲染成 ☒。四种画法都实测过，只有自绘是干净的。
    """

    def __init__(self, master, text, variable, bg=None, command=None, font_size=None):
        bg = bg or C["card"]
        super().__init__(master, bg=bg)
        self.var = variable
        self.command = command
        self._enabled = True
        self.cv = tk.Canvas(self, width=16, height=16, bg=bg,
                            highlightthickness=0, cursor="hand2")
        self.cv.pack(side="left")
        self.lb = tk.Label(self, text=text, bg=bg, fg=C["text"],
                           font=ui_font(font_size or F["body"]), cursor="hand2")
        self.lb.pack(side="left", padx=(6, 0))
        for w in (self.cv, self.lb):
            w.bind("<Button-1>", self._toggle)
        try:
            self.var.trace_add("write", lambda *_: self._draw())
        except Exception:
            pass
        self._draw()

    def _toggle(self, _e=None):
        if not self._enabled:
            return
        self.var.set(not self.var.get())
        self._draw()
        if self.command:
            self.command()

    def state(self, spec=None):
        """兼容 ttk 的 .state(["disabled"]) 调用。"""
        if spec and "disabled" in spec:
            self._enabled = False
        elif spec and "!disabled" in spec:
            self._enabled = True
        self.lb.config(fg=C["text"] if self._enabled else C["disabled"],
                       cursor="hand2" if self._enabled else "arrow")
        self.cv.config(cursor="hand2" if self._enabled else "arrow")
        self._draw()
        return ()

    def _draw(self):
        c = self.cv
        c.delete("all")
        on = bool(self.var.get())
        if not self._enabled:
            fill, line = "#F0F2F5", C["disabled"]
            if on:
                c.create_rectangle(1, 1, 15, 15, fill=C["disabled"], outline=C["disabled"])
                c.create_line(4, 8, 7, 11, 12, 5, fill="#FFFFFF", width=2,
                              capstyle="round", joinstyle="round")
            else:
                c.create_rectangle(1, 1, 15, 15, fill=fill, outline=line)
            return
        if on:
            c.create_rectangle(1, 1, 15, 15, fill=C["accent"], outline=C["accent"])
            c.create_line(4, 8, 7, 11, 12, 5, fill="#FFFFFF", width=2,
                          capstyle="round", joinstyle="round")
        else:
            c.create_rectangle(1, 1, 15, 15, fill="#FFFFFF", outline=C["line2"])


class RadioBox(tk.Frame):
    """自绘单选框，理由同 CheckBox。"""

    def __init__(self, master, text, variable, value, bg=None, command=None):
        bg = bg or C["card"]
        super().__init__(master, bg=bg)
        self.var, self.value = variable, value
        self.command = command
        self._enabled = True
        self.cv = tk.Canvas(self, width=16, height=16, bg=bg,
                            highlightthickness=0, cursor="hand2")
        self.cv.pack(side="left")
        self.lb = tk.Label(self, text=text, bg=bg, fg=C["text"],
                           font=ui_font(F["body"]), cursor="hand2")
        self.lb.pack(side="left", padx=(6, 0))
        for w in (self.cv, self.lb):
            w.bind("<Button-1>", self._pick)
        try:
            self.var.trace_add("write", lambda *_: self._draw())
        except Exception:
            pass
        self._draw()

    def _pick(self, _e=None):
        if not self._enabled:
            return
        self.var.set(self.value)
        if self.command:
            self.command()

    def _draw(self):
        c = self.cv
        c.delete("all")
        on = self.var.get() == self.value
        ring = C["accent"] if on else C["line2"]
        c.create_oval(1, 1, 15, 15, fill="#FFFFFF", outline=ring, width=2 if on else 1)
        if on:
            c.create_oval(5, 5, 11, 11, fill=C["accent"], outline=C["accent"])


class FlatButton(tk.Frame):
    """自绘按钮，用来做出主/次/危险三级视觉分层。

    ttk 的按钮在 vista 主题下改不动配色，clam 下又和系统其它控件割裂，
    自绘反而最可控，也最容易做出"主操作一眼可见"的效果。
    """

    KINDS = {
        "primary": (C["accent"], "#FFFFFF", C["accent_d"], C["accent"]),
        "normal":  ("#FFFFFF", C["text"], "#F0F3F7", C["line2"]),
        "danger":  ("#FFFFFF", C["danger"], "#FBECEA", "#E3B8B4"),
    }

    def __init__(self, master, text, command=None, kind="normal",
                 bg=None, width=None, pady=7):
        outer = bg or C["card"]
        super().__init__(master, bg=outer)
        self.kind = kind
        self.command = command
        self._enabled = True
        fill, fg, self.hover, border = self.KINDS[kind]
        self.base = fill
        self.lb = tk.Label(self, text=text, bg=fill, fg=fg,
                           font=ui_font(F["body"], "bold" if kind == "primary" else "normal"),
                           padx=14, pady=pady, cursor="hand2",
                           highlightthickness=1, highlightbackground=border,
                           highlightcolor=border)
        if width:
            self.lb.config(width=width)
        self.lb.pack(fill="both", expand=True)
        self.lb.bind("<Button-1>", self._click)
        self.lb.bind("<Enter>", lambda _e: self._enabled and self.lb.config(bg=self.hover))
        self.lb.bind("<Leave>", lambda _e: self._enabled and self.lb.config(bg=self.base))

    def set_kind(self, kind):
        """运行时切换主/次级别。用来做「同一时刻只有一个实心按钮」。"""
        if kind == self.kind:
            return
        self.kind = kind
        fill, fg, self.hover, border = self.KINDS[kind]
        self.base = fill
        self.lb.config(font=ui_font(F["body"],
                                    "bold" if kind == "primary" else "normal"))
        self.config(state="normal" if self._enabled else "disabled")

    def _click(self, _e=None):
        if self._enabled and self.command:
            self.command()

    def config(self, **kw):
        """兼容现有逻辑里的 .config(state=...) 和 .cget("state")。"""
        if "state" in kw:
            self._enabled = kw.pop("state") != "disabled"
            fill, fg, self.hover, border = self.KINDS[self.kind]
            self.base = fill
            self.lb.config(bg=fill if self._enabled else "#F2F4F7",
                           fg=fg if self._enabled else C["disabled"],
                           highlightbackground=border if self._enabled else C["line"],
                           cursor="hand2" if self._enabled else "arrow")
        if "text" in kw:
            self.lb.config(text=kw.pop("text"))
        if kw:
            super().config(**kw)

    configure = config

    def cget(self, key):
        if key == "state":
            return "normal" if self._enabled else "disabled"
        return super().cget(key)


_FAM = []


def ui_font(size, weight="normal"):
    """系统自带的中文界面字体，字号按精确像素给。

    size 是 100% 缩放下的像素数，这里乘系统缩放并取整。
    负号是 tk 的约定：负数=像素，正数=磅。用像素能避开
    「磅 × scaling = 小数像素」带来的发虚。
    """
    import tkinter.font as tkfont
    if not _FAM:
        fams = set(tkfont.families())
        _FAM.append(next((f for f in ("Microsoft YaHei UI", "Microsoft YaHei",
                                      "Segoe UI", "Tahoma") if f in fams),
                         "TkDefaultFont"))
    return (_FAM[0], -max(9, int(round(size * DPI_SCALE))), weight)


class ScrollHost(tk.Frame):
    """内容比窗口大时出滚动条，够大时内层撑满。

    窗口最小尺寸现在会被夹到屏幕工作区内，小屏上必然出现「窗口比内容矮」，
    没有这层兜底的话底部的按钮会被直接切掉、够都够不着。
    """

    def __init__(self, master, bg):
        super().__init__(master, bg=bg)
        self.cv = tk.Canvas(self, bg=bg, highlightthickness=0)
        self.vs = ttk.Scrollbar(self, orient="vertical", command=self.cv.yview,
                                style="Vertical.TScrollbar")
        self.hs = ttk.Scrollbar(self, orient="horizontal", command=self.cv.xview,
                                style="Horizontal.TScrollbar")
        self.body = tk.Frame(self.cv, bg=bg)
        self.win = self.cv.create_window(0, 0, window=self.body, anchor="nw")
        self.cv.configure(yscrollcommand=self.vs.set, xscrollcommand=self.hs.set)
        self.cv.grid(row=0, column=0, sticky="nsew")
        self.rowconfigure(0, weight=1)
        self.columnconfigure(0, weight=1)
        self._shown = {"v": False, "h": False}
        self.body.bind("<Configure>", self._resync)
        self.cv.bind("<Configure>", self._resync)
        self.cv.bind("<Enter>", lambda _e: self.cv.bind_all("<MouseWheel>", self._wheel))
        self.cv.bind("<Leave>", lambda _e: self.cv.unbind_all("<MouseWheel>"))

    def _wheel(self, e):
        if self._shown["v"]:
            self.cv.yview_scroll(-1 if e.delta > 0 else 1, "units")

    def _resync(self, _e=None):
        rw, rh = self.body.winfo_reqwidth(), self.body.winfo_reqheight()
        cw, ch = self.cv.winfo_width(), self.cv.winfo_height()
        self.cv.itemconfigure(self.win, width=max(cw, rw), height=max(ch, rh))
        self.cv.configure(scrollregion=(0, 0, max(cw, rw), max(ch, rh)))
        for key, need, bar, grid in (("v", rh > ch + 2, self.vs, dict(row=0, column=1, sticky="ns")),
                                     ("h", rw > cw + 2, self.hs, dict(row=1, column=0, sticky="ew"))):
            if need and not self._shown[key]:
                bar.grid(**grid)
                self._shown[key] = True
            elif not need and self._shown[key]:
                bar.grid_forget()
                self._shown[key] = False


def _file_stamp(path):
    st = path.stat()
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns


class Job:
    """一个待处理文件的全部已知信息。"""

    STATUS_OK = "ok"
    STATUS_RES = "res"       # 比例对，分辨率不符
    STATUS_ASPECT = "aspect"  # 比例不符

    def __init__(self, path, rel, info):
        self.path = path
        self.rel = rel
        self.w = info["w"]          # 显示尺寸（已按旋转和 SAR 换算）
        self.h = info["h"]
        self.fps = info["fps"]
        self.vindex = info["vindex"]
        self.vcodec = info["vcodec"]
        self.acodecs = info["acodecs"]
        self.rotation = info["rotation"]
        self.square = info["square"]
        self.interlaced = info["interlaced"]
        self.duration = info["duration"]
        self.multi_video = info.get("multi_video", False)
        self.vfr = info.get("vfr", False)
        self.status = None
        self.dest = None    # 由 _plan_dests 统一分配，避免撞名互相覆盖
        self.source_stamp = None

    @property
    def has_audio(self):
        return bool(self.acodecs)


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self._ui_thread_id = threading.get_ident()
        self.title(APP_NAME)
        self._set_icon()
        # 跟随系统缩放。不设的话，125% 的屏幕上字会比系统标准小三分之一，
        # 整个界面显得又小又挤。
        try:
            self.tk.call("tk", "scaling", 96.0 * DPI_SCALE / 72.0)
        except Exception:
            pass
        # 尺寸按逻辑像素定义，再乘 DPI 并夹到实际工作区内。
        # 直接写死物理像素的话，1920x1080 的笔记本上窗口会比屏幕还高，
        # 而且 minsize 会让它缩不回来。
        aw, ah = work_area()
        def _px(v):
            return max(1, int(round(v * DPI_SCALE)))
        min_w, min_h = min(_px(1050), aw - 20), min(_px(660), ah - 20)
        def_w, def_h = min(_px(1180), aw - 40), min(_px(880), ah - 60)
        self.minsize(min_w, min_h)
        self.geometry(f"{def_w}x{def_h}+{max(0, (aw - def_w) // 2)}"
                      f"+{max(0, (ah - def_h) // 3)}")

        self.ffmpeg = find_tool("ffmpeg")
        self.ffprobe = find_tool("ffprobe")
        self.nvenc_ok = {"h264": False, "h265": False}
        self.nvenc_backend = {"h264": None, "h265": None}
        self.nvenc_profile = {"h264": "hq", "h265": "hq"}
        self.nvenc_detection = None
        self.gpu_info = []

        self.cfg = dict(DEFAULT_CONFIG)
        self.load_config()

        self.jobs = []          # 全部扫描到的 Job
        self.unreadable = []    # 探测失败、没进 jobs 的文件
        # 原 duration.py 的统计结果独立于转码清单，不能用 Job.duration 代替。
        self.duration_result = None
        self.scan_key = None    # 这批 jobs 是在什么设置下扫出来的
        self.worker = None
        self.cancel_flag = threading.Event()
        self.cur_proc = None
        self.msgq = queue.Queue()

        self._build_ui()
        try:
            self._apply_config_to_ui()
        except Exception as e:
            # 兜底：无论配置怎么坏，窗口必须能起来
            self.cfg = dict(DEFAULT_CONFIG)
            self._apply_config_to_ui()
            self._pending_log.append(f"[配置] 应用设置时出错（{type(e).__name__}: {e}），已全部重置为默认")
        self._pump_timer = self.after(100, self._pump)
        self._welcome_timer = None
        if not self.cfg.get("guide_seen"):
            self._welcome_timer = self.after(320, self._welcome)
        for line in self._pending_log:
            self.log(line)
        self._pending_log = []

        if not self.ffmpeg or not self.ffprobe:
            if FROZEN:
                self.log("[错误] 找不到 ffmpeg / ffprobe。")
                self.log(f"       打包版应在 {APP_DIR} 下有个 ffmpeg 文件夹，"
                         "里面放 ffmpeg.exe 和 ffprobe.exe。")
                self.log("       多半是只拷了 exe、没把整个文件夹一起拷过来。")
            else:
                self.log("[错误] 找不到 ffmpeg / ffprobe，请先安装：winget install Gyan.FFmpeg")
                self.log("       装好后重启本工具。")
        else:
            self.log("[环境] 正在后台实测显卡编码；检测期间可先使用 CPU")
            self.lbl_env.config(text="● ffmpeg 已就绪 · 正在检测显卡加速…", fg=C["text2"])
            threading.Thread(target=self._detect_nvenc_safe, daemon=True).start()

        self.protocol("WM_DELETE_WINDOW", self._on_close)

    # ---------------- 配置 ----------------

    # 配置里每个键允许的取值：坏值一律静默回落默认。
    # 不校验的话，config.json 里一个 "sharpen": "abc" 就能让 __init__ 抛 TclError，
    # 打包版没有控制台，表现为「双击 exe 什么都不出现」，用户完全没线索。
    CFG_RULES = {
        "target_w": lambda v: isinstance(v, int) and 2 <= v <= 16000 and v % 2 == 0,
        "target_h": lambda v: isinstance(v, int) and 2 <= v <= 16000 and v % 2 == 0,
        "tolerance": lambda v: isinstance(v, (int, float)) and 0 < float(v) <= 0.2,
        "codec": lambda v: v in ("h264", "h265"),
        "sharpen": lambda v: isinstance(v, bool),
        "fps": lambda v: isinstance(v, str),
        "use_nvenc": lambda v: isinstance(v, bool),
        "cpu_preset": lambda v: v in CPU_PRESET_LABELS,
        "bitrate_scale": lambda v: isinstance(v, (int, float)) and 0.1 <= float(v) <= 10,
        "fit": lambda v: v in ("pad", "crop", "stretch"),
        "copy_ok": lambda v: isinstance(v, bool),
        "add_silent_audio": lambda v: isinstance(v, bool),
        "in_dir": lambda v: isinstance(v, str),
        "out_dir": lambda v: isinstance(v, str),
        "out_mode": lambda v: v in ("sibling", "inside"),
        "guide_seen": lambda v: isinstance(v, bool),
    }

    def load_config(self):
        self._pending_log = []
        if not CONFIG_PATH.exists():
            # 老版本用的是 config.json，认一次并迁移过来，别让用户白设一遍
            if LEGACY_CONFIG_PATH.exists():
                try:
                    old = json.loads(LEGACY_CONFIG_PATH.read_text(encoding="utf-8"))
                    if isinstance(old, dict) and any(k in old for k in DEFAULT_CONFIG):
                        CONFIG_PATH.write_text(json.dumps(old, ensure_ascii=False, indent=2),
                                               encoding="utf-8")
                        self._pending_log.append(
                            f"[配置] 已从旧的 config.json 迁移到 {CONFIG_PATH.name}")
                except Exception:
                    pass
            if not CONFIG_PATH.exists():
                return
        try:
            saved = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if not isinstance(saved, dict):
                raise ValueError("配置不是一个对象")
        except Exception as e:
            # 打包版 sys.stdout 是 None，print 等于不存在。备份坏文件并留言，
            # 否则下一次保存会把它整份覆盖成默认值，原配置永远找不回来。
            bad = CONFIG_PATH.with_suffix(".json.bad")
            try:
                shutil.copy2(CONFIG_PATH, bad)
                self._pending_log.append(f"[配置] 读取失败（{e}），已备份为 {bad.name}，本次使用默认设置")
            except Exception:
                self._pending_log.append(f"[配置] 读取失败（{e}），本次使用默认设置")
            return
        dropped = []
        for k in DEFAULT_CONFIG:
            if k not in saved:
                continue
            v = saved[k]
            try:
                good = self.CFG_RULES[k](v)
            except Exception:
                good = False
            if good:
                self.cfg[k] = v
            else:
                dropped.append(k)
        if dropped:
            self._pending_log.append(f"[配置] 这些项的值不合法，已回落默认：{'、'.join(dropped)}")
        # 老配置里可能还留着上一次的绝对路径，一并清掉
        self.cfg["out_dir"] = ""

    def save_config(self, silent=False):
        if not self._collect_config_from_ui():
            return False
        try:
            # out_dir 不落盘：本次运行照旧用界面上填的值（self.cfg 里还是它），
            # 但不让它跨会话留下来指着上一批的输出目录
            to_save = dict(self.cfg)
            to_save["out_dir"] = ""
            CONFIG_PATH.write_text(
                json.dumps(to_save, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            if not silent:
                self.log(f"[设置] 已保存到 {CONFIG_PATH}")
            return True
        except Exception as e:
            messagebox.showerror("保存失败", str(e))
            return False

    def _collect_config_from_ui(self):
        """把界面上的值收回 self.cfg，顺便做校验。"""
        try:
            w = int(self.var_w.get())
            h = int(self.var_h.get())
        except ValueError:
            messagebox.showerror("目标分辨率不对", "宽和高都必须填整数。")
            return False
        if w <= 0 or h <= 0:
            messagebox.showerror("目标分辨率不对", "宽和高都必须大于 0。")
            return False
        if w % 2 or h % 2:
            messagebox.showerror("目标分辨率不对", "宽和高都必须是偶数，编码器要求。")
            return False
        try:
            tol = float(self.var_tol.get())
            if not (0 < tol <= 0.2) or tol != tol:
                raise ValueError
        except ValueError:
            messagebox.showerror("比例容差不对", "容差要填 0 到 0.2 之间的小数，例如 0.01。\n"
                                                "填太大会把明显不同比例的视频也当成「只是分辨率不符」，"
                                                "然后强行拉伸变形。")
            return False
        try:
            bs = float(self.var_bscale.get())
            if not (0.1 <= bs <= 10):
                raise ValueError
        except ValueError:
            messagebox.showerror("码率倍率不对", "要填 0.1 到 10 之间的小数，例如 1.0。\n"
                                                "负数或 0 会让 ffmpeg 直接报错，过大会撑爆缓冲区。")
            return False
        fps_s = self.var_fps.get().strip()
        if fps_s:
            try:
                # nan / inf 能过 float()，也能骗过 <=0 的判断，要到算码率时才炸
                f = float(fps_s)
                if not math.isfinite(f) or not (0 < f <= 240):
                    raise ValueError
            except ValueError:
                messagebox.showerror("帧率不对", "帧率留空表示不改，或填 0 到 240 之间的数，例如 30。")
                return False

        self.cfg.update(
            target_w=w,
            target_h=h,
            tolerance=tol,
            codec=self.var_codec.get(),
            sharpen=bool(self.var_sharpen.get()),
            fps=fps_s,
            use_nvenc=bool(self.var_nvenc.get()),
            cpu_preset=next(key for key, label in CPU_PRESET_LABELS.items()
                            if label == self.var_cpu_preset.get()),
            bitrate_scale=bs,
            fit=self.var_fit.get(),
            copy_ok=bool(self.var_copyok.get()),
            add_silent_audio=bool(self.var_silent.get()),
            in_dir=self.var_indir.get().strip(),
            out_dir=self.var_outdir.get().strip(),
            out_mode=self.var_outmode.get(),
        )
        return True

    def _apply_config_to_ui(self):
        c = self.cfg
        self.var_w.set(str(c["target_w"]))
        self.var_h.set(str(c["target_h"]))
        self.var_tol.set(str(c["tolerance"]))
        self.var_codec.set(c["codec"])
        self.var_sharpen.set(c["sharpen"])
        self.var_fps.set(c["fps"])
        self.var_nvenc.set(c["use_nvenc"])
        self.var_cpu_preset.set(CPU_PRESET_LABELS[c["cpu_preset"]])
        self.var_bscale.set(str(c["bitrate_scale"]))
        self.var_fit.set(c["fit"])
        self.var_copyok.set(c["copy_ok"])
        self.var_silent.set(c["add_silent_audio"])
        self.var_indir.set(c["in_dir"])
        self.var_outdir.set(c["out_dir"])
        self.var_outmode.set(c["out_mode"])
        self._sync_preset_from_size()
        self._update_ratio_label()
        self._update_outdir_hint()

    # ---------------- 界面 ----------------

    # ------------------------------------------------------------ 界面构建
    def _init_style(self):
        """ttk 部分的配色。只有 clam 主题的这些元素才改得动。"""
        st = ttk.Style()
        try:
            st.theme_use("clam")
        except Exception:
            pass
        body = ui_font(F["body"])

        st.configure("TEntry", fieldbackground="#FFFFFF", background="#FFFFFF",
                     bordercolor=C["line2"], lightcolor=C["line2"], darkcolor=C["line2"],
                     foreground=C["text"], insertcolor=C["text"], padding=5)
        st.map("TEntry",
               bordercolor=[("focus", C["accent"])],
               lightcolor=[("focus", C["accent"])],
               darkcolor=[("focus", C["accent"])])

        st.configure("TCombobox", fieldbackground="#FFFFFF", background="#FFFFFF",
                     bordercolor=C["line2"], lightcolor=C["line2"], darkcolor=C["line2"],
                     arrowcolor=C["text2"], foreground=C["text"], padding=4)
        st.map("TCombobox",
               fieldbackground=[("readonly", "#FFFFFF")],
               bordercolor=[("focus", C["accent"])],
               selectbackground=[("readonly", "#FFFFFF")],
               selectforeground=[("readonly", C["text"])])
        self.option_add("*TCombobox*Listbox.font", body)
        self.option_add("*TCombobox*Listbox.background", "#FFFFFF")
        self.option_add("*TCombobox*Listbox.selectBackground", C["accent"])

        st.configure("Treeview", background="#FFFFFF", fieldbackground="#FFFFFF",
                     foreground=C["text"], bordercolor=C["line"], borderwidth=0,
                     rowheight=int(26 * DPI_SCALE / 1.25) if DPI_SCALE > 1 else 26,
                     font=body)
        st.map("Treeview",
               background=[("selected", C["accent_bg"])],
               foreground=[("selected", C["text"])])
        st.configure("Treeview.Heading", background="#F7F9FB", foreground=C["text2"],
                     relief="flat", font=ui_font(F["small"]), padding=(6, 6))
        st.map("Treeview.Heading", background=[("active", "#EEF2F7")])

        st.configure("Horizontal.TScrollbar", background="#DDE2E9", troughcolor="#F4F6F9",
                     bordercolor="#F4F6F9", arrowcolor=C["text3"], relief="flat")
        st.configure("Vertical.TScrollbar", background="#DDE2E9", troughcolor="#F4F6F9",
                     bordercolor="#F4F6F9", arrowcolor=C["text3"], relief="flat")
        st.map("Vertical.TScrollbar", background=[("active", "#C6CDD6")])

        st.configure("Bar.Horizontal.TProgressbar", troughcolor="#E8ECF2",
                     background=C["accent"], bordercolor="#E8ECF2",
                     lightcolor=C["accent"], darkcolor=C["accent"], thickness=8)

    # -- 一些小零件 ------------------------------------------------
    def _card(self, master, **kw):
        f = tk.Frame(master, bg=C["card"], highlightthickness=1,
                     highlightbackground=C["line"], highlightcolor=C["line"], **kw)
        return f

    def _section_title(self, master, num, title, hint=""):
        bar = tk.Frame(master, bg=C["card"])
        bar.pack(fill="x", padx=SP["card"], pady=(SP["card"], SP["gap"]))
        if num:
            tk.Label(bar, text=num, bg=C["accent_bg"], fg=C["accent"],
                     font=ui_font(F["small"], "bold"), width=2).pack(side="left")
        tk.Label(bar, text=title, bg=C["card"], fg=C["text"],
                 font=ui_font(F["h2"], "bold")).pack(side="left", padx=(8, 0))
        if hint:
            tk.Label(bar, text=hint, bg=C["card"], fg=C["text3"],
                     font=ui_font(F["small"])).pack(side="left", padx=(10, 0))
        return bar

    def _lab(self, master, text, fg=None, size=None, bold=False, bg=None):
        return tk.Label(master, text=text, bg=bg or C["card"], fg=fg or C["text2"],
                        font=ui_font(size or F["body"], "bold" if bold else "normal"))

    PAGES = [
        ("norm", "规格统一", "把一个文件夹里分辨率不齐的视频，统一成同一规格"),
        ("rename", "批量改名", "给文件名加前缀、去掉指定内容，先预览再执行"),
        ("pack", "分卷打包", "按 EP 编号顺序打包成 zip，超过设定大小自动分卷"),
        ("maker", "批量制作封面", "给底图排版、编集号并导出封面"),
        ("cover", "加／去片头封面", "按序号一一配对，给片头加封面或从片头去掉封面"),
        ("concat", "多集拼接", "把同一文件夹里的多集视频，按集号顺序合成一个 MP4"),
        ("guide", "使用指南", "看视频、跟着引导操作，或查阅文字说明"),
    ]

    def _build_ui(self):
        self.configure(bg=C["bg"])
        self._init_style()

        # 左侧竖排导航 + 右侧内容区
        shell = tk.Frame(self, bg=C["bg"])
        shell.pack(fill="both", expand=True)

        nav = tk.Frame(shell, bg="#1F2733", width=int(178 * DPI_SCALE))
        nav.pack(side="left", fill="y")
        nav.pack_propagate(False)
        head = tk.Frame(nav, bg="#1F2733")
        head.pack(fill="x", padx=16, pady=(16, 14))
        if self.nav_logo is not None:
            tk.Label(head, image=self.nav_logo, bg="#1F2733").pack(side="left", padx=(0, 9))
        cap = tk.Frame(head, bg="#1F2733"); cap.pack(side="left")
        tk.Label(cap, text=APP_NAME, bg="#1F2733", fg="#FFFFFF",
                 font=ui_font(F["h2"], "bold")).pack(anchor="w")
        tk.Label(cap, text="Video Toolbox", bg="#1F2733", fg="#6B7686",
                 font=ui_font(F["small"])).pack(anchor="w")

        self.pages, self.nav_items, self.page_body = {}, {}, {}
        self.tour = GuidedTour(self)
        self.current_page = None
        self.lesson_actions = {}
        self.log_views = []      # 每页各有一个日志视图，log() 同时写进去
        body = tk.Frame(shell, bg=C["bg"])
        body.pack(side="left", fill="both", expand=True)

        for key, title, _hint in self.PAGES:
            item = tk.Label(nav, text="   " + title, bg="#1F2733", fg="#AEB6C2",
                            font=ui_font(F["body"]), anchor="w", padx=12, pady=9,
                            cursor="hand2")
            item.pack(fill="x", padx=6, pady=1)
            item.bind("<Button-1>", lambda _e, k=key: self._show_page(k))
            self.nav_items[key] = item
            host = ScrollHost(body, C["bg"])
            self.pages[key] = host
            self.page_body[key] = host.body

        sig = tk.Frame(nav, bg="#1F2733")
        sig.pack(side="bottom", fill="x", pady=(0, 12))
        tk.Frame(sig, bg="#2C3644", height=1).pack(fill="x", padx=16, pady=(0, 9))
        tk.Label(sig, text="by " + APP_AUTHOR, bg="#1F2733", fg="#8A94A3",
                 font=ui_font(F["small"], "bold")).pack(anchor="w", padx=16)
        tk.Label(sig, text=APP_VER, bg="#1F2733", fg="#5D6675",
                 font=ui_font(F["small"])).pack(anchor="w", padx=16)
        ttk.Button(sig, text="检查更新", command=self._open_update).pack(anchor="w", padx=16, pady=(4, 0))

        self.lbl_navtip = tk.Label(nav, text="", bg="#1F2733", fg="#6B7686",
                                   font=ui_font(F["small"]), wraplength=int(152 * DPI_SCALE),
                                   justify="left", anchor="sw")
        self.lbl_navtip.pack(side="bottom", anchor="w", padx=16, pady=(0, 12))

        self._build_page_norm(self.page_body["norm"])
        self._build_page_rename(self.page_body["rename"])
        self._build_page_pack(self.page_body["pack"])
        self._build_page_cover(self.page_body["cover"])
        self._build_page_maker(self.page_body["maker"])
        self._build_page_concat(self.page_body["concat"])
        self._build_page_guide(self.page_body["guide"])
        self._show_page("norm")
        self._sync_primary()

    def _open_update(self):
        if self.rn_recovery:
            self._show_page("rename")
            messagebox.showwarning("改名恢复未完成", "请先点击「继续恢复」，恢复完成后再更新。", parent=self)
            return
        if self.worker and self.worker.is_alive():
            messagebox.showinfo("检查更新", "请等当前文件处理任务结束后再更新。", parent=self)
            return
        UpdateWindow(self, APP_VER)

    def _build_page_maker(self, page):
        card = self._card(page)
        card.pack(fill="x", padx=SP["page"], pady=SP["page"])
        bar = self._section_title(card, "", "批量制作封面", "")
        self._lesson_buttons(bar, "maker")
        self._lab(card, "导入封面底图，设置剧名、集号和文件名，再批量导出。").pack(
            anchor="w", padx=SP["card"], pady=(0, SP["row"]))
        self.btn_maker = FlatButton(card, "打开封面编辑器", kind="primary", command=self._open_cover_editor)
        self.btn_maker.pack(anchor="w", padx=SP["card"], pady=(0, SP["row"]))
        self._lab(card, "编辑器在本机浏览器中打开，可离线使用。", size=F["small"], fg=C["text3"]).pack(
            anchor="w", padx=SP["card"], pady=(0, SP["card"]))

    def _open_cover_editor(self, *, guided=False):
        try:
            open_editor(guided=guided)
        except OSError as exc:
            messagebox.showerror("打开封面编辑器失败", str(exc), parent=self)

    def _set_icon(self):
        """窗口和任务栏图标。iconphoto 要留住 PhotoImage 引用，不然会被回收成空白。"""
        self._icons, self.nav_logo = [], None
        try:
            self._icons = [tk.PhotoImage(data=ICON_B64[k]) for k in (64, 32)]
            self.iconphoto(True, *self._icons)
        except Exception:
            self._icons = []
        try:
            # 导航栏那枚按屏幕缩放挑一档，缩放高的屏上用 32 会显得又小又糊
            k = 64 if DPI_SCALE >= 1.75 else (48 if DPI_SCALE >= 1.25 else 32)
            self.nav_logo = tk.PhotoImage(data=ICON_B64[k])
        except Exception:
            self.nav_logo = None

    # ---------------- 使用指南 ----------------
    # 每条：功能名、什么时候用、步骤、最容易踩的坑
    GUIDE = [
        ("批量制作封面", "同一张底图制作一季封面，或为多张底图分别排版", [
            "打开封面编辑器并导入底图",
            "设置集号、标题和文件名，按需要逐集调整",
            "核对预览，选择图片格式或分层 PSD 后导出",
        ], "要把做好的封面加到片头，请导出图片，再使用「加／去片头封面」按集号配对。"),
        ("多集拼接", "把一部剧的多集视频按顺序连成一个完整视频", [
            "选择放有分集视频的文件夹，只读取这一层，不包含子文件夹",
            "点「预览顺序」，核对集号、文件名、时长和拼接方式",
            "点「开始拼接」，默认在文件夹旁生成「文件夹名_拼接.mp4」",
            "可随时中止；完成后点「打开输出位置」找到成片",
        ], "优先识别 EP、Episode 或「第…集」，否则取文件名最后一组数字。"
           "无编号或重复编号会提示处理；已有输出不会被覆盖。规格不同会统一后拼接，耗时较长。"),
        ("规格统一", "一个文件夹里的视频分辨率参差不齐，交付前要统一成同一规格", [
            "在「目标规格」填最终要的宽高，比如 1440 × 2560，然后点「保存设置」",
            "填「输入文件夹」。「输出文件夹」留空会自动跟着输入新建，建在旁边还是里面可以选；它每次打开都是空的，不会记住上一次的路径",
            "点「扫描」，看清三个数字：已合格、分辨率不符、比例不符",
            "按分类点对应的按钮，或者直接「全部处理」",
        ], "分辨率不符 = 像素数不够，拉一下就行；比例不符 = 画幅本身不对，"
           "要么补黑边要么裁掉画面。两者后果完全不同，动手前先看清扫描结果。"),
        ("批量改名", "文件名要统一换个剧名、加前缀、或者重新排序号", [
            "选文件夹，再选一种改名方式",
            "「换名保号」是最常用的：名字换成新的，序号沿用原文件名里那个数字",
            "点「预览」，逐行核对新旧名字，不想改的行可以取消勾选",
            "确认无误再点「执行改名」。改完发现不对，可以「撤销上一次」",
        ], "「重新编号」会丢掉原来的序号、按排序重新分配，顺序一旦不对就是全体串号；"
           "「换名保号」不会。拿不准就用换名保号。"),
        ("分卷打包", "整季片子要发出去，但单个文件太大传不了", [
            "选文件夹，填「单卷大小」，比如 4 GB",
            "要跳过的集数填在「跳过」里，多个用逗号隔开",
            "点「预览分卷」，看清分成几卷、每卷装哪些集",
            "确认后点「开始打包」，zip 直接生成在同一个文件夹里",
        ], "分卷是按 EP 编号顺序装的，不是按文件名字典序，所以 EP2 不会跑到 EP10 后面。"),
        ("封面", "片头要加一张封面图，或者要把已经加上的封面去掉", [
            "选「加封面」或「去封面」，填封面帧数（一般就是 1 帧）",
            "选视频文件夹和封面文件夹，两边按名字里 EP 后面的序号自动配对",
            "点「配对预览」，逐行核对哪一集配了哪张图",
            "确认后点「开始处理」，输出永远是新目录，原视频不动",
        ], "默认的「无损」模式只编封面那几帧，原片一个比特都不重编，画质零损失、"
           "速度也快。遇到不支持的源会自动回退成整条重编码并在日志里说明原因。"),
    ]

    # 命名规范：配对和保号都靠它，写在指南最前面
    NAMING = [
        ("推荐这样命名", "剧名EP01.mp4  ／  剧名EP01.jpg",
         "序号紧跟 EP，两位补零。封面和视频用同一套序号，一一对应。"),
        ("这些也认", "EP01_1080p.mp4  ／  EP-01.mp4  ／  ep 01.mp4  ／  S02EP01.mp4",
         "只看 EP 后面紧跟的那组数字，后面再有别的数字也不受影响。"),
        ("这些会被拦下", "第01集_v2.mp4  ／  成片_final.mp4",
         "名字里没有 EP，配对没有依据。程序会标出来并且不处理，"
         "不会硬猜一个数字配上去。"),
        ("混着两种习惯怎么办", "标记框里填  EP,第",
         "多个标记用逗号隔开，EP01 和 第01集 就能同时认。"),
        ("已经命名乱了怎么办", "先去「批量改名」页 →「换名保号」",
         "它会沿用原名里的序号，把名字统一成 剧名EP01 这种，不会串号。"),
    ]

    GUIDE_COMMON = [
        "规格统一 / 分卷打包 / 封面 / 多集拼接 都只生成新文件，源文件一个字节不动。",
        "批量改名是唯一会动原文件的功能——它就是原地改名。所以那一页强制先预览，还留了「撤回上一次」。",
        "所有操作都是「先预览 / 先扫描，看清了再执行」，没有一步到位的按钮。",
        "跑到一半可以点「中止」，半成品会被清掉，不会在输出目录留下打不开的坏文件。",
        "每页下方的黑色日志区会记下每个文件的处理结果，出问题先看那里。",
        "封面的编码设置沿用「规格统一」页；多集拼接会自动判断能否直接拼接，需要统一时使用首集画幅与帧率。",
    ]

    def _play_lesson(self, chapter):
        try:
            open_tutorial(chapter)
        except OSError as exc:
            messagebox.showerror("无法播放教程", str(exc), parent=self)

    def _start_tour(self, key):
        self._show_page(key)
        if key == "maker":
            self._open_cover_editor(guided=True)
            return
        title = next(title for page, title, _ in self.PAGES if page == key)
        self.tour.start(tour_steps(self, key), title)

    def _lesson_buttons(self, parent, key, *, in_guide=False):
        box = tk.Frame(parent, bg=parent.cget("bg"))
        box.pack(side="right" if in_guide else "left", padx=(10, 0))
        play = "看视频" if not in_guide else f"播放  {LESSONS[key][0]}"
        video = self._help_button(box, play, lambda: self._play_lesson(key))
        video.pack(side="left", padx=(0, 8))
        steps = self._help_button(box, "操作引导", lambda: self._start_tour(key), tinted=True)
        steps.pack(side="left")
        self.lesson_actions[key, in_guide] = (video, steps)

    @staticmethod
    def _help_button(parent, label, command, *, tinted=False):
        return tk.Button(parent, text=label, font=ui_font(F["small"], "bold"), command=command,
                         relief="flat", bd=0, cursor="hand2", padx=10, pady=5,
                         bg=C["accent_bg"] if tinted else parent.cget("bg"), fg=C["accent"],
                         activebackground=C["accent_bg"], activeforeground=C["accent_d"])

    def _build_page_guide(self, page):
        head = tk.Frame(page, bg=C["bg"])
        head.pack(fill="x", padx=SP["page"], pady=(SP["page"], SP["gap"]))
        tk.Label(head, text="使用指南", bg=C["bg"], fg=C["text"],
                 font=ui_font(F["h1"], "bold")).pack(side="left")
        self.guide_toggle = self._help_button(head, "查看文字说明", self._toggle_guide)
        self.guide_toggle.pack(side="right")
        self.guide_video = tk.Frame(page, bg=C["bg"])
        self.guide_video.pack(fill="x")
        video_bar = self._card(self.guide_video)
        video_bar.pack(fill="x", padx=SP["page"], pady=(0, SP["gap"]))
        self.full_tutorial = FlatButton(video_bar, "播放完整教程   11:37", kind="primary",
                                        command=lambda: self._play_lesson("all"))
        self.full_tutorial.pack(side="right", padx=SP["card"], pady=SP["card"])
        self._lab(video_bar, "视频教程", size=F["h2"], bold=True, fg=C["text"]).pack(
            anchor="w", padx=SP["card"], pady=(SP["card"], 4))
        self._lab(video_bar, "中文旁白和字幕 · 1.3.1 实机录制 · 在浏览器中离线播放",
                  size=F["small"]).pack(anchor="w", padx=SP["card"], pady=(0, SP["card"]))
        lessons = self._card(self.guide_video)
        lessons.pack(fill="x", padx=SP["page"], pady=(0, SP["gap"]))
        for key, title, _ in self.PAGES:
            if key not in LESSONS:
                continue
            if lessons.winfo_children():
                tk.Frame(lessons, bg=C["line"], height=1).pack(fill="x", padx=SP["card"])
            row = tk.Frame(lessons, bg=C["card"])
            row.pack(fill="x", padx=SP["card"], pady=SP["row"] + 3)
            self._lesson_buttons(row, key, in_guide=True)
            name = self._lab(row, title, bold=True, fg=C["text"])
            name.config(width=16, anchor="w")
            name.pack(side="left")
            self._lab(row, LESSONS[key][1], size=F["small"]).pack(side="left", padx=14)
        more = tk.Frame(self.guide_video, bg=C["bg"])
        more.pack(fill="x", padx=SP["page"], pady=(0, SP["page"]))
        for name, key in (("启动与版本", "intro"), ("使用指南与检查更新", "guide")):
            self._help_button(more, name, lambda k=key: self._play_lesson(k)).pack(side="left")
        self.guide_text = tk.Frame(page, bg=C["bg"])
        self._build_text_guide(self.guide_text)

    def _toggle_guide(self):
        if self.guide_video.winfo_manager():
            self.guide_video.pack_forget()
            self.guide_text.pack(fill="x")
            self.guide_toggle.config(text="返回视频与操作引导")
        else:
            self.guide_text.pack_forget()
            self.guide_video.pack(fill="x")
            self.guide_toggle.config(text="查看文字说明")
        self.pages["guide"].cv.yview_moveto(0)

    def _build_text_guide(self, page):
        card = self._card(page)
        card.pack(fill="x", padx=SP["page"], pady=(0, SP["gap"]))
        self._section_title(card, "0", "文件命名规范",
                            "「封面」和「换名保号」都靠序号，先把名字理顺最省事")
        for cap, sample, why in self.NAMING:
            row = tk.Frame(card, bg=C["card"])
            row.pack(fill="x", padx=SP["card"], pady=(0, 7))
            tk.Label(row, text=cap, bg=C["card"], fg=C["text"], width=15, anchor="w",
                     font=ui_font(F["small"], "bold")).pack(side="left")
            box = tk.Frame(row, bg=C["card"]); box.pack(side="left", fill="x", expand=True)
            tk.Label(box, text=sample, bg=C["accent_bg"], fg=C["accent"], padx=8, pady=3,
                     font=ui_font(F["small"]), anchor="w").pack(anchor="w")
            tk.Label(box, text=why, bg=C["card"], fg=C["text3"], anchor="w",
                     justify="left", font=ui_font(F["small"]),
                     wraplength=int(700 * DPI_SCALE)).pack(anchor="w", pady=(2, 0))
        tk.Label(card, text=self.NAME_TIPS, bg=C["card"], fg=C["text3"], anchor="w",
                 justify="left", font=ui_font(F["small"]),
                 wraplength=int(860 * DPI_SCALE)).pack(
            fill="x", padx=SP["card"], pady=(4, SP["card"]))

        for i, (name, when, steps, trap) in enumerate(self.GUIDE):
            card = self._card(page)
            card.pack(fill="x", padx=SP["page"], pady=(0, SP["gap"]))
            self._section_title(card, str(i + 1), name, when)
            box = tk.Frame(card, bg=C["card"])
            box.pack(fill="x", padx=SP["card"], pady=(0, SP["row"]))
            for j, st in enumerate(steps):
                row = tk.Frame(box, bg=C["card"])
                row.pack(fill="x", pady=(0, 3))
                tk.Label(row, text="%d" % (j + 1), bg=C["accent_bg"], fg=C["accent"],
                         font=ui_font(F["small"], "bold"), width=2).pack(
                    side="left", padx=(0, 9))
                tk.Label(row, text=st, bg=C["card"], fg=C["text2"],
                         font=ui_font(F["body"]), anchor="w", justify="left",
                         wraplength=int(760 * DPI_SCALE)).pack(side="left", fill="x")
            tk.Label(card, text="容易踩的坑：" + trap, bg=C["warn_bg"], fg=C["warn"],
                     font=ui_font(F["small"]), anchor="w", justify="left", padx=10, pady=6,
                     wraplength=int(820 * DPI_SCALE)).pack(
                fill="x", padx=SP["card"], pady=(0, SP["card"]))

        card = self._card(page)
        card.pack(fill="x", padx=SP["page"], pady=(0, SP["page"]))
        self._section_title(card, "★", "所有功能都适用", "")
        box = tk.Frame(card, bg=C["card"])
        box.pack(fill="x", padx=SP["card"], pady=(0, SP["card"]))
        for t in self.GUIDE_COMMON:
            row = tk.Frame(box, bg=C["card"])
            row.pack(fill="x", pady=(0, 3))
            tk.Label(row, text="·", bg=C["card"], fg=C["accent"],
                     font=ui_font(F["body"], "bold"), width=2).pack(side="left")
            tk.Label(row, text=t, bg=C["card"], fg=C["text2"], font=ui_font(F["body"]),
                     anchor="w", justify="left",
                     wraplength=int(800 * DPI_SCALE)).pack(side="left", fill="x")

    def _welcome(self):
        """第一次打开时介绍各个功能。"""
        # 主窗口没显示出来时不弹（自动化跑用例时会走到这里），
        # 否则会冒出一个抓着焦点的模态框、主窗口却看不见
        try:
            if self.state() == "withdrawn":
                return
        except Exception:
            return
        try:
            top = tk.Toplevel(self)
        except Exception:
            return
        top.title("欢迎使用 " + APP_NAME)
        top.configure(bg=C["card"])
        top.resizable(False, False)
        top.transient(self)

        pad = int(26 * DPI_SCALE)
        wrap = tk.Frame(top, bg=C["card"])
        wrap.pack(fill="both", expand=True, padx=pad, pady=pad)

        hd = tk.Frame(wrap, bg=C["card"]); hd.pack(fill="x", pady=(0, 4))
        if self.nav_logo is not None:
            tk.Label(hd, image=self.nav_logo, bg=C["card"]).pack(side="left", padx=(0, 12))
        cap = tk.Frame(hd, bg=C["card"]); cap.pack(side="left")
        tk.Label(cap, text=APP_NAME, bg=C["card"], fg=C["text"],
                 font=ui_font(F["h1"], "bold")).pack(anchor="w")
        tk.Label(cap, text="%s   by %s" % (APP_VER, APP_AUTHOR), bg=C["card"],
                 fg=C["text3"], font=ui_font(F["small"])).pack(anchor="w")

        tk.Frame(wrap, bg=C["line"], height=1).pack(fill="x", pady=(14, 14))
        tk.Label(wrap, text="从左侧选择需要的功能。", bg=C["card"],
                 fg=C["text2"], font=ui_font(F["body"]), anchor="w").pack(
            fill="x", pady=(0, 10))

        for key, title, hint in self.PAGES:
            if key == "guide":
                continue
            row = tk.Frame(wrap, bg=C["card"])
            row.pack(fill="x", pady=(0, 7))
            tk.Label(row, text=title, bg=C["accent_bg"], fg=C["accent"], padx=9, pady=3,
                     font=ui_font(F["small"], "bold"), width=6).pack(side="left")
            tk.Label(row, text=hint, bg=C["card"], fg=C["text2"], font=ui_font(F["body"]),
                     anchor="w", justify="left",
                     wraplength=int(420 * DPI_SCALE)).pack(side="left", padx=(12, 0))

        tk.Label(wrap, text="除「批量改名」是原地改名外，其余功能都只往新目录写，源文件不动；每一步都是先预览、看清了再执行。",
                 bg=C["ok_bg"], fg=C["ok"], font=ui_font(F["small"]), anchor="w",
                 justify="left", padx=10, pady=7,
                 wraplength=int(500 * DPI_SCALE)).pack(fill="x", pady=(12, 0))

        btns = tk.Frame(wrap, bg=C["card"]); btns.pack(fill="x", pady=(18, 0))

        def close(goto=None):
            self.cfg["guide_seen"] = True
            try:
                CONFIG_PATH.write_text(
                    json.dumps(self.cfg, ensure_ascii=False, indent=2), encoding="utf-8")
            except Exception:
                pass
            try:
                top.grab_release()
            except Exception:
                pass
            top.destroy()
            if goto:
                self._show_page(goto)

        FlatButton(btns, "直接开始", kind="primary", width=9, pady=6,
                   command=close).pack(side="right")
        FlatButton(btns, "跟着操作", kind="normal", width=9, pady=6,
                   command=lambda: close("guide")).pack(side="right", padx=(0, 10))
        def watch():
            close("guide")
            self._play_lesson("all")
        FlatButton(btns, "看视频教程", kind="normal", width=10, pady=6,
                   command=watch).pack(side="right", padx=(0, 10))

        top.protocol("WM_DELETE_WINDOW", close)
        top.update_idletasks()
        w, h = top.winfo_reqwidth(), top.winfo_reqheight()
        x = self.winfo_rootx() + max(0, (self.winfo_width() - w) // 2)
        y = self.winfo_rooty() + max(0, (self.winfo_height() - h) // 3)
        top.geometry("%dx%d+%d+%d" % (w, h, x, y))
        try:
            top.grab_set()
        except Exception:
            pass

    def _show_page(self, key):
        if key != self.current_page:
            self.tour.stop()
            self.current_page = key
        if key == "guide" and self.guide_text.winfo_manager():
            self._toggle_guide()
        for k, pg in self.pages.items():
            if k == key:
                pg.pack(fill="both", expand=True)
            else:
                pg.pack_forget()
        for k, item in self.nav_items.items():
            on = k == key
            item.config(bg=C["accent"] if on else "#1F2733",
                        fg="#FFFFFF" if on else "#AEB6C2",
                        font=ui_font(F["body"], "bold" if on else "normal"))
        self.lbl_navtip.config(text=next(h for k, _t, h in self.PAGES if k == key))

    def _build_page_norm(self, page):
        # ================= 顶部标题条 =================
        head = tk.Frame(page, bg=C["bg"])
        head.pack(fill="x", padx=SP["page"], pady=(SP["page"], SP["gap"]))
        tk.Label(head, text="规格统一", bg=C["bg"], fg=C["text"],
                 font=ui_font(F["h1"], "bold")).pack(side="left")
        self._lesson_buttons(head, "norm")
        self.lbl_env = tk.Label(head, text="", bg=C["bg"], fg=C["text3"],
                                font=ui_font(F["small"]))
        self.lbl_env.pack(side="right")

        # ================= 上半：两栏设置 =================
        top = tk.Frame(page, bg=C["bg"])
        top.pack(fill="x", padx=SP["page"])
        top.columnconfigure(0, weight=1, uniform="t")
        top.columnconfigure(1, weight=1, uniform="t")

        # ---------- 左：目标规格 ----------
        f1 = self._card(top)
        f1.grid(row=0, column=0, sticky="nsew", padx=(0, SP["gap"] // 2))
        bar = self._section_title(f1, "1", "目标规格", "所有视频最终统一成这个规格")
        self.btn_save = FlatButton(bar, "保存设置", command=lambda: self.save_config(),
                                   kind="normal", pady=4)
        self.btn_save.pack(side="right")

        r = tk.Frame(f1, bg=C["card"]); r.pack(fill="x", padx=SP["card"], pady=(0, SP["row"]))
        self._lab(r, "预设").pack(side="left")
        self.var_preset = tk.StringVar()
        self.cb_preset = ttk.Combobox(r, textvariable=self.var_preset, width=21,
                                      state="readonly", font=ui_font(F["body"]),
                                      values=[p[0] for p in PRESETS])
        self.cb_preset.pack(side="left", padx=(6, 14))
        self.cb_preset.bind("<<ComboboxSelected>>", self._on_preset)
        self._lab(r, "宽").pack(side="left")
        self.var_w = tk.StringVar()
        e = ttk.Entry(r, textvariable=self.var_w, width=6, font=ui_font(F["body"]))
        e.pack(side="left", padx=(5, 3))
        e.bind("<KeyRelease>", lambda _e: (self._update_ratio_label(),
                                           self._sync_preset_from_size(),
                                           self._invalidate_scan()))
        self._lab(r, "×", fg=C["text3"]).pack(side="left")
        self.var_h = tk.StringVar()
        e = ttk.Entry(r, textvariable=self.var_h, width=6, font=ui_font(F["body"]))
        e.pack(side="left", padx=(3, 10))
        e.bind("<KeyRelease>", lambda _e: (self._update_ratio_label(),
                                           self._sync_preset_from_size(),
                                           self._invalidate_scan()))
        self.lbl_ratio = tk.Label(r, text="-", bg=C["accent_bg"], fg=C["accent"],
                                  font=ui_font(F["body"], "bold"), padx=9, pady=3)
        self.lbl_ratio.pack(side="left")

        r = tk.Frame(f1, bg=C["card"]); r.pack(fill="x", padx=SP["card"], pady=(0, SP["row"]))
        self.norm_encoding = r
        self._lab(r, "比例容差").pack(side="left")
        self.var_tol = tk.StringVar()
        e = ttk.Entry(r, textvariable=self.var_tol, width=6, font=ui_font(F["body"]))
        e.pack(side="left", padx=(6, 14))
        e.bind("<KeyRelease>", self._invalidate_scan)
        self._lab(r, "编码").pack(side="left")
        self.var_codec = tk.StringVar()
        ttk.Combobox(r, textvariable=self.var_codec, width=6, state="readonly",
                     font=ui_font(F["body"]), values=["h264", "h265"]).pack(
            side="left", padx=(6, 14))
        self._lab(r, "统一帧率").pack(side="left")
        self.var_fps = tk.StringVar()
        ttk.Entry(r, textvariable=self.var_fps, width=5,
                  font=ui_font(F["body"])).pack(side="left", padx=(6, 4))
        self._lab(r, "留空=不改", fg=C["text3"], size=F["small"]).pack(side="left")

        r = tk.Frame(f1, bg=C["card"]); r.pack(fill="x", padx=SP["card"], pady=(0, SP["row"]))
        self._lab(r, "码率倍率").pack(side="left")
        self.var_bscale = tk.StringVar()
        ttk.Entry(r, textvariable=self.var_bscale, width=5,
                  font=ui_font(F["body"])).pack(side="left", padx=(6, 4))
        self._lab(r, "糊调大 / 大调小", fg=C["text3"], size=F["small"]).pack(
            side="left", padx=(0, 14))
        self.var_sharpen = tk.BooleanVar()
        CheckBox(r, "轻度锐化", self.var_sharpen).pack(side="left")

        r = tk.Frame(f1, bg=C["card"]); r.pack(fill="x", padx=SP["card"], pady=(0, SP["row"]))
        self._lab(r, "CPU 编码速度").pack(side="left")
        self.var_cpu_preset = tk.StringVar(value=CPU_PRESET_LABELS["veryfast"])
        ttk.Combobox(r, textvariable=self.var_cpu_preset, width=7, state="readonly",
                     font=ui_font(F["body"]), values=list(CPU_PRESET_LABELS.values())).pack(
            side="left", padx=(6, 0))

        r = tk.Frame(f1, bg=C["card"]); r.pack(fill="x", padx=SP["card"], pady=(0, SP["card"]))
        self.var_nvenc = tk.BooleanVar()
        self.chk_nvenc = CheckBox(r, "显卡加速（NVENC）", self.var_nvenc)
        self.chk_nvenc.pack(side="left", padx=(0, 16))
        self.var_silent = tk.BooleanVar()
        CheckBox(r, "给无音轨的文件补静音轨", self.var_silent).pack(side="left")

        # ---------- 右：输入 / 输出 ----------
        f2 = self._card(top)
        f2.grid(row=0, column=1, sticky="nsew", padx=(SP["gap"] // 2, 0))
        self._section_title(f2, "2", "输入 / 输出", "输出目录留空时自动生成")

        for label, var, cmd in (("输入文件夹", "var_indir", self._pick_indir),
                                ("输出文件夹", "var_outdir", self._pick_outdir)):
            r = tk.Frame(f2, bg=C["card"])
            if var == "var_indir":
                self.norm_input = r
            else:
                self.norm_output = r
            r.pack(fill="x", padx=SP["card"], pady=(0, SP["row"]))
            self._lab(r, label, size=F["small"]).pack(side="left")
            setattr(self, var, tk.StringVar())
            ent = ttk.Entry(r, textvariable=getattr(self, var), font=ui_font(F["body"]))
            ent.pack(side="left", fill="x", expand=True, padx=(8, 6))
            FlatButton(r, "浏览", command=cmd, kind="normal", pady=4).pack(side="left")

        r = tk.Frame(f2, bg=C["card"]); r.pack(fill="x", padx=SP["card"], pady=(0, SP["tight"]))
        self._lab(r, "留空时", size=F["small"]).pack(side="left", padx=(0, 8))
        self.var_outmode = tk.StringVar()
        RadioBox(r, "建在旁边（同级）", self.var_outmode, "sibling").pack(side="left", padx=(0, 12))
        RadioBox(r, "建在里面", self.var_outmode, "inside").pack(side="left")

        r = tk.Frame(f2, bg=C["card"]); r.pack(fill="x", padx=SP["card"], pady=(0, SP["row"]))
        self.lbl_outhint = tk.Label(r, text="", bg=C["card"], fg=C["text3"],
                                    font=ui_font(F["small"]), anchor="w",
                                    justify="left")
        self.lbl_outhint.pack(fill="x", padx=(52, 0))
        # 这里显示的是完整输出路径，用户的目录名动辄七八十个字符。
        # 不限宽的话 Label 会按整行文字去要宽度，把整页撑到屏幕外面
        # （实测一条 130 字符的路径能把这一页要到 2744px）。
        # 按自己实际分到的宽度折行，页面宽度就不再被它牵着走。
        def _wrap(e, _lb=self.lbl_outhint):
            w = max(120, e.width - 4)
            if _lb.winfo_pixels(_lb.cget("wraplength") or 0) != w:
                _lb.configure(wraplength=w)
        self.lbl_outhint.bind("<Configure>", _wrap)
        for variable in (self.var_indir, self.var_outdir, self.var_outmode):
            variable.trace_add("write", self._directory_changed)

        r = tk.Frame(f2, bg=C["card"]); r.pack(fill="x", padx=SP["card"], pady=(0, SP["card"]))
        self.var_copyok = tk.BooleanVar()
        CheckBox(r, "已合格的文件也复制到输出目录（输出目录 = 完整一套）",
                 self.var_copyok).pack(side="left")

        # ================= 中部：扫描与三类结果 =================
        f3 = self._card(page)
        f3.pack(fill="x", padx=SP["page"], pady=(SP["gap"], 0))
        bar = self._section_title(f3, "3", "扫描与处理", "按分类分别处理，或一键全部处理")
        self.lbl_total = tk.Label(bar, text="尚未扫描", bg=C["card"], fg=C["text3"],
                                  font=ui_font(F["small"]))
        self.lbl_total.pack(side="right")
        self.btn_scan = FlatButton(bar, "扫描输入文件夹", command=self.on_scan,
                                   kind="primary", pady=5)
        self.btn_scan.pack(side="right", padx=(0, 12))

        self.lbl_duration = tk.Label(
            f3, text="时长统计（原脚本）：尚未统计", bg=C["card"], fg=C["text3"],
            font=ui_font(F["small"]), anchor="w")
        self.lbl_duration.pack(fill="x", padx=SP["card"], pady=(0, SP["gap"]))

        cards = tk.Frame(f3, bg=C["card"])
        cards.pack(fill="x", padx=SP["card"], pady=(0, SP["row"]))
        for i in range(3):
            cards.columnconfigure(i, weight=1, uniform="c")

        def stat_card(col, key, title, desc):
            box = tk.Frame(cards, bg=C[key + "_bg"], highlightthickness=1,
                           highlightbackground=C[key + "_bg"])
            box.grid(row=0, column=col, sticky="nsew",
                     padx=(0 if col == 0 else 6, 0 if col == 2 else 6))
            hd = tk.Frame(box, bg=C[key + "_bg"])
            hd.pack(fill="x", padx=11, pady=(8, 0))
            tk.Label(hd, text="●", bg=C[key + "_bg"], fg=C[key],
                     font=ui_font(F["small"])).pack(side="left")
            tk.Label(hd, text=title, bg=C[key + "_bg"], fg=C["text"],
                     font=ui_font(F["body"], "bold")).pack(side="left", padx=(5, 0))
            num = tk.Label(box, text="—", bg=C[key + "_bg"], fg=C["text3"],
                           font=ui_font(F["num"], "bold"))
            num.pack(anchor="w", padx=11, pady=(0, 0))
            tk.Label(box, text=desc, bg=C[key + "_bg"], fg=C["text2"],
                     font=ui_font(F["small"]), anchor="w", justify="left").pack(
                anchor="w", padx=11, pady=(0, 6))
            return box, num

        box_ok, self.lbl_ok = stat_card(0, "ok", "已合格", "尺寸合格，输出时再核对编码和帧率")
        box_res, self.lbl_res = stat_card(1, "warn", "分辨率不符", "比例是对的，直接缩放到目标")
        box_asp, self.lbl_asp = stat_card(2, "err", "比例不符", "需要决定怎么塞进目标画幅")

        r = tk.Frame(box_res, bg=C["warn_bg"]); r.pack(fill="x", padx=11, pady=(0, 10))
        self.btn_res = FlatButton(r, "改分辨率", command=self.on_fix_res,
                                  kind="normal", bg=C["warn_bg"], pady=4)
        self.btn_res.pack(side="left")
        self.btn_res.config(state="disabled")

        r = tk.Frame(box_asp, bg=C["err_bg"]); r.pack(fill="x", padx=11, pady=(0, 3))
        self.var_fit = tk.StringVar()
        self.norm_fit = r
        for txt, val in (("补黑边", "pad"), ("裁切", "crop"), ("拉伸", "stretch")):
            RadioBox(r, txt, self.var_fit, val, bg=C["err_bg"]).pack(side="left", padx=(0, 10))
        r = tk.Frame(box_asp, bg=C["err_bg"]); r.pack(fill="x", padx=11, pady=(0, 10))
        self.btn_asp = FlatButton(r, "改比例", command=self.on_fix_aspect,
                                  kind="normal", bg=C["err_bg"], pady=4)
        self.btn_asp.pack(side="left")
        self.btn_asp.config(state="disabled")

        # 让三张卡等高
        for b in (box_ok, box_res, box_asp):
            b.grid_configure(sticky="nsew")

        # ---------- 执行行 ----------
        r = tk.Frame(f3, bg=C["card"]); r.pack(fill="x", padx=SP["card"], pady=(0, SP["card"]))
        self.btn_all = FlatButton(r, "全部处理（分辨率 + 比例）",
                                  command=self.on_fix_all, kind="normal")
        self.btn_all.pack(side="left")
        self.btn_cancel = FlatButton(r, "中止", command=self.on_cancel, kind="danger")
        self.btn_cancel.pack(side="left", padx=(8, 14))
        self.btn_cancel.config(state="disabled")
        self.btn_all.config(state="disabled")
        self.lbl_prog = tk.Label(r, text="", bg=C["card"], fg=C["text2"],
                                 font=ui_font(F["small"]), width=10, anchor="e")
        self.lbl_prog.pack(side="right")
        self.pbar = ttk.Progressbar(r, mode="determinate",
                                    style="Bar.Horizontal.TProgressbar")
        self.pbar.pack(side="left", fill="x", expand=True, padx=(0, 10), pady=(6, 0))

        # ============ 文件列表 + 日志（左右并排，分隔条可拖）============
        # 原来日志压在底部只剩几行高，跑批时最需要盯的东西反而最挤。
        split = ttk.PanedWindow(page, orient="horizontal")
        split.pack(fill="both", expand=True, padx=SP["page"], pady=(SP["gap"], SP["page"]))

        f4 = self._card(split)
        split.add(f4, weight=3)
        bar = tk.Frame(f4, bg=C["card"])
        bar.pack(fill="x", padx=SP["card"], pady=(SP["gap"] + 2, 6))
        tk.Label(bar, text="文件列表", bg=C["card"], fg=C["text"],
                 font=ui_font(F["h2"], "bold")).pack(side="left")
        for key, txt in (("err", "比例不符"), ("warn", "分辨率不符"), ("ok", "已合格")):
            tk.Label(bar, text=txt, bg=C["card"], fg=C[key],
                     font=ui_font(F["small"])).pack(side="right", padx=(10, 0))
            tk.Label(bar, text="●", bg=C["card"], fg=C[key],
                     font=ui_font(F["small"])).pack(side="right")

        wrap = tk.Frame(f4, bg=C["card"])
        wrap.pack(fill="both", expand=True, padx=SP["card"], pady=(0, SP["card"]))
        cols = ("file", "res", "ratio", "status")
        self.tree = ttk.Treeview(wrap, columns=cols, show="headings", height=5)
        for c, t, w, mn, anc in (("file", "文件", 260, 150, "w"),
                                 ("res", "分辨率", 92, 80, "center"),
                                 ("ratio", "比例", 66, 56, "center"),
                                 ("status", "状态", 148, 120, "w")):
            self.tree.heading(c, text=t, anchor=anc)
            self.tree.column(c, width=int(w * DPI_SCALE), minwidth=int(mn * DPI_SCALE),
                             anchor=anc, stretch=(c == "file"))
        vs = ttk.Scrollbar(wrap, orient="vertical", command=self.tree.yview,
                           style="Vertical.TScrollbar")
        self.tree.configure(yscrollcommand=vs.set)
        self.tree.pack(side="left", fill="both", expand=True)
        vs.pack(side="left", fill="y")
        self.tree.tag_configure("ok", foreground=C["ok"])
        self.tree.tag_configure("res", foreground=C["warn"])
        self.tree.tag_configure("aspect", foreground=C["err"])
        self.tree.tag_configure("odd", background="#FAFBFD")
        # 列表空着时给句提示，比一片空白友好
        self.lbl_empty = tk.Label(
            wrap, bg="#FFFFFF", fg=C["text3"], font=ui_font(F["small"]),
            text="还没有扫描" + "\n\n"
                 + "设好上面的目标规格和输入文件夹，点右上角「扫描输入文件夹」" + "\n"
                 + "这里会逐个列出每个文件的分辨率、比例和该怎么处理")
        self.lbl_empty.place(relx=0.5, rely=0.5, anchor="center")

        # ---------------- 日志（并排在右侧）----------------
        f5 = tk.Frame(split, bg=C["log_bg"], highlightthickness=1,
                      highlightbackground=C["line"])
        split.add(f5, weight=2)
        bar = tk.Frame(f5, bg=C["log_bg"])
        bar.pack(fill="x", padx=10, pady=(8, 4))
        tk.Label(bar, text="日志", bg=C["log_bg"], fg="#8A93A0",
                 font=ui_font(F["small"], "bold")).pack(side="left")
        for cap, cmd in (("清空", self._log_clear), ("复制全部", self._log_copy)):
            lb = tk.Label(bar, text=cap, bg=C["log_bg"], fg="#7E8896",
                          font=ui_font(F["small"]), cursor="hand2", padx=6)
            lb.pack(side="right")
            lb.bind("<Button-1>", lambda _e, c=cmd: c())
            lb.bind("<Enter>", lambda e: e.widget.config(fg="#D5DBE3"))
            lb.bind("<Leave>", lambda e: e.widget.config(fg="#7E8896"))
        wrap = tk.Frame(f5, bg=C["log_bg"])
        wrap.pack(fill="both", expand=True, padx=10, pady=(0, 10))
        self.txt = tk.Text(wrap, height=5, width=28, wrap="none", bg=C["log_bg"], fg=C["log_fg"],
                           insertbackground=C["log_fg"], relief="flat",
                           font=("Consolas", -max(9, int(round(F["mono"] * DPI_SCALE)))),
                           padx=6, pady=4,
                           selectbackground="#2D3742", highlightthickness=0)
        ls = ttk.Scrollbar(wrap, orient="vertical", command=self.txt.yview,
                           style="Vertical.TScrollbar")
        self.txt.configure(yscrollcommand=ls.set, state="disabled")
        self.log_views.append(self.txt)
        self.txt.tag_configure("bad", foreground="#FF8A80")
        self.txt.tag_configure("warn", foreground="#FFCC80")
        self.txt.tag_configure("good", foreground="#9BE7A6")
        self.txt.pack(side="left", fill="both", expand=True)
        ls.pack(side="left", fill="y")

    # ================================================================
    #  批量改名
    # ================================================================
    # 冒号原来漏了：Windows 上 os.rename 会直接失败，而两阶段改名的第一阶段
    # 一失败就整批中断、留一地临时名文件。
    RENAME_BAD = '\\/*?"<>|:'
    # 这些名字在 Windows 上要么改不了、要么产生一个删都删不掉的文件
    RENAME_RESERVED = frozenset(
        ["CON", "PRN", "AUX", "NUL"]
        + ["COM%d" % i for i in range(1, 10)]
        + ["LPT%d" % i for i in range(1, 10)])
    NUM_RE = re.compile(r"\d+")

    # 「序号取」的三种口径。默认认标记，因为「最后一组数字」会被清晰度、
    # 版本号、(2) 这类尾巴带偏，而且错了不报错、只是悄悄配到别的集。
    WHICH_MARK, WHICH_LAST, WHICH_FIRST = "标记后的数字", "最后一组数字", "第一组数字"
    WHICH_VALUES = [WHICH_MARK, WHICH_LAST, WHICH_FIRST]
    _MARK_CACHE = {}

    # 命名规范（界面上原样展示给用户，别在这里和 UI 各写一份）
    NAME_RULE = "剧名EP01.mp4"
    NAME_TIPS = (
        "命名规范：序号紧跟标记，推荐 %s。"
        "EP01_1080p、EP-01、ep 01、S02EP01 都认；"
        "没有标记的（如 第01集_v2）会被拦下，不会瞎配。" % NAME_RULE)

    @classmethod
    def _mark_re(cls, marker):
        """标记 + 可有可无的分隔符 + 数字。EP01 / ep_01 / EP 1 / EP-001 都认。

        标记可以写多个（逗号或空格隔开），因为同一批素材里
        「剧名EP01」和「第01集」两种习惯常常混着出现。
        """
        r = cls._MARK_CACHE.get(marker)
        if r is None:
            parts = [p for p in re.split(r"[,，、；;\s]+", marker) if p]
            if not parts:
                return None
            # 长的排前面：写「EP,E」时不能让 E 先匹配掉 EP01 里的 E
            parts.sort(key=len, reverse=True)
            r = re.compile("(?:%s)[\\s_\\-.·]*(\\d+)"
                           % "|".join(re.escape(p) for p in parts), re.IGNORECASE)
            cls._MARK_CACHE[marker] = r
        return r

    def _pick_number(self, stem, which, marker="EP"):
        """按选定口径从文件名里挑出序号，返回数字字符串或 None。"""
        if which == self.WHICH_MARK:
            m = marker.strip()
            if not m:
                return None
            rx = self._mark_re(m)
            if rx is None:
                return None
            found = rx.findall(stem)
            # 一个名字里出现多次标记时取最后一次：「S02EP05」这种前面那个是季
            return found[-1] if found else None
        nums = self.NUM_RE.findall(stem)
        if not nums:
            return None
        return nums[-1] if which == self.WHICH_LAST else nums[0]

    RN_MODES = [
        ("prefix", "加前缀 / 后缀",
         "在原名前面或后面接一段文字，原名一个字不动"),
        ("replace", "查找替换",
         "把名字里的某段文字换成另一段。替换成留空 = 直接删掉"),
        ("keepnum", "换名保号",
         "把名字换成新的，序号沿用原文件名里的那个数字 —— 不会串号"),
        ("renumber", "重新编号",
         "按排序重新分配序号。原来的序号会被丢弃，务必先看预览核对顺序"),
        ("folder", "带上文件夹名",
         "把上一层文件夹名拼进文件名，摊平到一个目录时不会重名"),
    ]

    @staticmethod
    def natural_key(name):
        """自然排序：EP2 排在 EP10 前面，而不是字典序的 EP10 在前。

        重新编号时排序错了就是全体串号，这个函数是那条功能的地基。
        """
        return [int(t) if t.isdigit() else t.lower()
                for t in re.split(r"(\d+)", name)]

    def _build_page_rename(self, page):
        head = tk.Frame(page, bg=C["bg"])
        head.pack(fill="x", padx=SP["page"], pady=(SP["page"], SP["gap"]))
        tk.Label(head, text="批量改名", bg=C["bg"], fg=C["text"],
                 font=ui_font(F["h1"], "bold")).pack(side="left")
        self._lesson_buttons(head, "rename")
        tk.Label(head, text="先预览再执行，执行完还能一键撤回", bg=C["bg"], fg=C["text3"],
                 font=ui_font(F["small"])).pack(side="left", padx=(10, 0), pady=(5, 0))

        # ---------------- 1 选文件夹 ----------------
        f1 = self._card(page)
        f1.pack(fill="x", padx=SP["page"])
        self._section_title(f1, "1", "选文件夹", "")
        self.rename_scope = f1

        r = tk.Frame(f1, bg=C["card"]); r.pack(fill="x", padx=SP["card"], pady=(0, SP["row"]))
        self._lab(r, "文件夹", size=F["small"]).pack(side="left")
        self.var_rn_dir = tk.StringVar()
        ttk.Entry(r, textvariable=self.var_rn_dir, font=ui_font(F["body"])).pack(
            side="left", fill="x", expand=True, padx=(8, 6))
        FlatButton(r, "浏览", kind="normal", pady=4, command=self._rn_pick).pack(side="left")

        r = tk.Frame(f1, bg=C["card"]); r.pack(fill="x", padx=SP["card"], pady=(0, SP["card"]))
        self.var_rn_recur = tk.BooleanVar(value=False)
        CheckBox(r, "含子文件夹", self.var_rn_recur).pack(side="left", padx=(0, 16))
        self.var_rn_dirs = tk.BooleanVar(value=False)
        CheckBox(r, "也改文件夹名", self.var_rn_dirs).pack(side="left", padx=(0, 16))
        self.var_rn_vid = tk.BooleanVar(value=True)
        CheckBox(r, "只处理视频文件", self.var_rn_vid).pack(side="left", padx=(0, 16))
        self.var_rn_case = tk.BooleanVar(value=False)
        CheckBox(r, "区分大小写", self.var_rn_case).pack(side="left")

        # ---------------- 2 改名方式 ----------------
        f2 = self._card(page)
        f2.pack(fill="x", padx=SP["page"], pady=(SP["gap"], 0))
        self._section_title(f2, "2", "改名方式", "选一种，下面填对应的内容")
        self.rename_rules = f2

        r = tk.Frame(f2, bg=C["card"]); r.pack(fill="x", padx=SP["card"], pady=(0, SP["row"]))
        self.var_rn_mode = tk.StringVar(value="prefix")
        for key, title, _hint in self.RN_MODES:
            RadioBox(r, title, self.var_rn_mode, key,
                     command=self._rn_mode_changed).pack(side="left", padx=(0, 14))

        self.lbl_rn_hint = tk.Label(f2, text="", bg=C["accent_bg"], fg=C["accent"],
                                    font=ui_font(F["small"]), anchor="w",
                                    padx=10, pady=5)
        self.lbl_rn_hint.pack(fill="x", padx=SP["card"], pady=(0, SP["row"]))

        # 每种方式一组参数，切换时只显示对应那一组
        self.rn_panels = {}
        holder = tk.Frame(f2, bg=C["card"])
        holder.pack(fill="x", padx=SP["card"], pady=(0, SP["card"]))
        self.rn_holder = holder

        # --- 加前缀 / 后缀 ---
        pn = tk.Frame(holder, bg=C["card"]); self.rn_panels["prefix"] = pn
        self._lab(pn, "前缀", size=F["small"]).pack(side="left")
        self.var_rn_prefix = tk.StringVar()
        ttk.Entry(pn, textvariable=self.var_rn_prefix, width=24,
                  font=ui_font(F["body"])).pack(side="left", padx=(8, 16))
        self._lab(pn, "后缀", size=F["small"]).pack(side="left")
        self.var_rn_suffix = tk.StringVar()
        ttk.Entry(pn, textvariable=self.var_rn_suffix, width=24,
                  font=ui_font(F["body"])).pack(side="left", padx=(8, 12))
        self._lab(pn, "后缀加在扩展名前面", fg=C["text3"], size=F["small"]).pack(side="left")

        # --- 查找替换 ---
        pn = tk.Frame(holder, bg=C["card"]); self.rn_panels["replace"] = pn
        self._lab(pn, "查找", size=F["small"]).pack(side="left")
        self.var_rn_find = tk.StringVar()
        ttk.Entry(pn, textvariable=self.var_rn_find, width=26,
                  font=ui_font(F["body"])).pack(side="left", padx=(8, 16))
        self._lab(pn, "替换成", size=F["small"]).pack(side="left")
        self.var_rn_repl = tk.StringVar()
        ttk.Entry(pn, textvariable=self.var_rn_repl, width=26,
                  font=ui_font(F["body"])).pack(side="left", padx=(8, 16))
        self.var_rn_regex = tk.BooleanVar(value=False)
        CheckBox(pn, "用正则", self.var_rn_regex).pack(side="left", padx=(0, 12))
        self._lab(pn, "多条用换行或英文逗号隔开", fg=C["text3"], size=F["small"]).pack(side="left")

        # --- 换名保号 ---
        pn = tk.Frame(holder, bg=C["card"]); self.rn_panels["keepnum"] = pn
        self._lab(pn, "新名字", size=F["small"]).pack(side="left")
        self.var_rn_tpl = tk.StringVar()
        ttk.Entry(pn, textvariable=self.var_rn_tpl, width=28,
                  font=ui_font(F["body"])).pack(side="left", padx=(8, 8))
        self._lab(pn, "# 代表序号，不写 # 就接在末尾", fg=C["text3"],
                  size=F["small"]).pack(side="left", padx=(0, 16))
        self._lab(pn, "序号位数", size=F["small"]).pack(side="left")
        self.var_rn_pad = tk.StringVar(value="0")
        ttk.Entry(pn, textvariable=self.var_rn_pad, width=4,
                  font=ui_font(F["body"])).pack(side="left", padx=(8, 6))
        self._lab(pn, "0=保持原样", fg=C["text3"], size=F["small"]).pack(side="left", padx=(0, 16))
        self._lab(pn, "序号取", size=F["small"]).pack(side="left")
        # 改名页默认「最后一组数字」而不是标记：这里的源文件名本来就是乱的
        # （乱才要改名），默认要标记会把 aaaa1.mp4 这种直接拦死。而且改名有
        # 逐行的新旧名预览，取错号一眼能看见；封面配对没有这层保护，所以那边
        # 默认是标记。
        self.var_rn_which = tk.StringVar(value=self.WHICH_LAST)
        ttk.Combobox(pn, textvariable=self.var_rn_which, width=12, state="readonly",
                     font=ui_font(F["body"]),
                     values=self.WHICH_VALUES).pack(side="left", padx=(8, 6))
        self.var_rn_marker = tk.StringVar(value="EP")
        self.ent_rn_marker = ttk.Entry(pn, textvariable=self.var_rn_marker, width=6,
                                       font=ui_font(F["body"]))
        self.ent_rn_marker.pack(side="left", padx=(0, 10))
        self.lbl_rn_rule = tk.Label(pn, text="", bg=C["card"], fg=C["text3"],
                                    font=ui_font(F["small"]))
        self.lbl_rn_rule.pack(side="left")
        self.var_rn_which.trace_add("write", lambda *_: self._rn_mark_state())

        # --- 重新编号 ---
        pn = tk.Frame(holder, bg=C["card"]); self.rn_panels["renumber"] = pn
        self._lab(pn, "新名字", size=F["small"]).pack(side="left")
        self.var_rn_tpl2 = tk.StringVar()
        ttk.Entry(pn, textvariable=self.var_rn_tpl2, width=24,
                  font=ui_font(F["body"])).pack(side="left", padx=(8, 14))
        self._lab(pn, "从", size=F["small"]).pack(side="left")
        self.var_rn_start = tk.StringVar(value="1")
        ttk.Entry(pn, textvariable=self.var_rn_start, width=5,
                  font=ui_font(F["body"])).pack(side="left", padx=(6, 4))
        self._lab(pn, "开始，位数", size=F["small"]).pack(side="left")
        self.var_rn_pad2 = tk.StringVar(value="2")
        ttk.Entry(pn, textvariable=self.var_rn_pad2, width=4,
                  font=ui_font(F["body"])).pack(side="left", padx=(6, 14))
        self._lab(pn, "排序按", size=F["small"]).pack(side="left")
        self.var_rn_sort = tk.StringVar(value="名称（自然序）")
        ttk.Combobox(pn, textvariable=self.var_rn_sort, width=14, state="readonly",
                     font=ui_font(F["body"]),
                     values=["名称（自然序）", "原有序号", "修改时间"]).pack(
            side="left", padx=(8, 0))

        # --- 带上文件夹名 ---
        pn = tk.Frame(holder, bg=C["card"]); self.rn_panels["folder"] = pn
        self.var_rn_fpos = tk.StringVar(value="pre")
        RadioBox(pn, "加在前面", self.var_rn_fpos, "pre").pack(side="left", padx=(0, 12))
        RadioBox(pn, "加在后面", self.var_rn_fpos, "post").pack(side="left", padx=(0, 18))
        self._lab(pn, "连接符", size=F["small"]).pack(side="left")
        self.var_rn_sep = tk.StringVar(value="_")
        ttk.Entry(pn, textvariable=self.var_rn_sep, width=6,
                  font=ui_font(F["body"])).pack(side="left", padx=(8, 12))
        self._lab(pn, "例：第01集\\01.mp4 → 第01集_01.mp4", fg=C["text3"],
                  size=F["small"]).pack(side="left")

        # ---------------- 3 预览与执行 ----------------
        f3 = self._card(page)
        f3.pack(fill="both", expand=True, padx=SP["page"], pady=(SP["gap"], SP["page"]))
        bar = self._section_title(f3, "3", "预览与执行", "只有勾上的才会改")
        self.lbl_rn_stat = tk.Label(bar, text="尚未预览", bg=C["card"], fg=C["text3"],
                                    font=ui_font(F["small"]))
        self.lbl_rn_stat.pack(side="right")
        self.btn_rn_prev = FlatButton(bar, "预览", kind="primary", pady=5,
                                      command=self._rn_preview)
        self.btn_rn_prev.pack(side="right", padx=(0, 12))

        wrap = tk.Frame(f3, bg=C["card"])
        wrap.pack(fill="both", expand=True, padx=SP["card"], pady=(0, SP["row"]))
        cols = ("chk", "old", "new")
        self.tree_rn = ttk.Treeview(wrap, columns=cols, show="headings", height=10)
        for c, t, w, anc in (("chk", "改", 40, "center"), ("old", "现在的名字", 300, "w"),
                             ("new", "改成", 300, "w")):
            self.tree_rn.heading(c, text=t, anchor=anc)
            self.tree_rn.column(c, width=int(w * DPI_SCALE), anchor=anc,
                                stretch=(c != "chk"))
        vs = ttk.Scrollbar(wrap, orient="vertical", command=self.tree_rn.yview,
                           style="Vertical.TScrollbar")
        self.tree_rn.configure(yscrollcommand=vs.set)
        self.tree_rn.pack(side="left", fill="both", expand=True)
        vs.pack(side="left", fill="y")
        self.tree_rn.tag_configure("changed", foreground=C["text"])
        self.tree_rn.tag_configure("same", foreground=C["text3"])
        self.tree_rn.tag_configure("bad", foreground=C["err"])
        self.tree_rn.bind("<Button-1>", self._rn_click)

        r = tk.Frame(f3, bg=C["card"]); r.pack(fill="x", padx=SP["card"], pady=(0, SP["card"]))
        self.btn_rn_go = FlatButton(r, "执行改名", kind="normal", command=self._rn_apply)
        self.btn_rn_go.pack(side="left")
        self.btn_rn_go.config(state="disabled")
        self.btn_rn_undo = FlatButton(r, "撤回上一次", kind="danger", command=self._rn_undo)
        self.btn_rn_undo.pack(side="left", padx=(8, 14))
        self.btn_rn_undo.config(state="disabled")
        FlatButton(r, "全选", kind="normal", pady=5,
                   command=lambda: self._rn_check_all(True)).pack(side="left")
        FlatButton(r, "全不选", kind="normal", pady=5,
                   command=lambda: self._rn_check_all(False)).pack(side="left", padx=(6, 0))
        self.lbl_rn_msg = tk.Label(r, text="", bg=C["card"], fg=C["text2"],
                                   font=ui_font(F["small"]))
        self.lbl_rn_msg.pack(side="right")

        self.rn_plan = []
        self.rn_checked = {}
        self.rn_history = []
        self.rn_recovery = []
        self.rn_vars = [value for key, value in vars(self).items() if key.startswith("var_rn_")]
        for variable in self.rn_vars:
            variable.trace_add("write", self._rn_invalidate)
        self._rn_mode_changed()

    def _rn_mode_changed(self):
        mode = self.var_rn_mode.get()
        for k, pn in self.rn_panels.items():
            pn.pack_forget()
        self.rn_panels[mode].pack(fill="x", anchor="w")
        self.lbl_rn_hint.config(
            text=next(h for k, _t, h in self.RN_MODES if k == mode))

    def _rn_pick(self):
        d = choose_folder(self, title="选择要改名的文件夹", initialdir=self.var_rn_dir.get())
        if d:
            self.var_rn_dir.set(os.path.normpath(d))

    # ---------------- 各种改名方式的核心算法 ----------------
    @staticmethod
    def _ireplace(s, old, new=""):
        low_s, low_old = s.lower(), old.lower()
        out, i, n = [], 0, len(old)
        while True:
            idx = low_s.find(low_old, i)
            if idx == -1:
                out.append(s[i:]); break
            out.append(s[i:idx]); out.append(new); i = idx + n
        return "".join(out)

    def _rn_mark_state(self):
        try:
            on = self.var_rn_which.get() == self.WHICH_MARK
            self.ent_rn_marker.config(state="normal" if on else "disabled")
            self.lbl_rn_rule.config(
                text=("只认标记后面那组数字，EP01_1080p 取 01 不取 1080"
                      if on else "从文件名里挑数字，可能被清晰度、版本号带偏"))
        except Exception:
            pass

    def _rn_pick_number(self, stem):
        """从名字里挑出序号。返回 (数字字符串, 原始位数) 或 None。"""
        return self._pick_number(stem, self.var_rn_which.get(),
                                 self.var_rn_marker.get())

    @staticmethod
    def _apply_tpl(tpl, num_txt):
        """把序号填进模板。# 是占位符，没写 # 就接在末尾。"""
        if "#" in tpl:
            return tpl.replace("#", num_txt)
        return tpl + num_txt

    def _rn_build(self, items):
        """算出每个文件的新名字。返回 [(parent, old, new, is_dir, note)]。"""
        mode = self.var_rn_mode.get()
        out = []

        if mode == "renumber":
            # 先定顺序再编号。顺序错了就是全体串号，所以排序依据要让用户看得见。
            how = self.var_rn_sort.get()
            if how == "原有序号":
                def key(it):
                    n = self._rn_pick_number(Path(it[1]).stem)
                    return (0, int(n)) if n is not None else (1, 0)
            elif how == "修改时间":
                def key(it):
                    try:
                        return (os.path.getmtime(os.path.join(it[0], it[1])),)
                    except OSError:
                        return (0,)
            else:
                def key(it):
                    return (self.natural_key(it[1]),)
            items = sorted(items, key=key)
            try:
                start = int(self.var_rn_start.get())
                pad = max(0, int(self.var_rn_pad2.get()))
            except ValueError:
                return None, "「从几开始」和「位数」都要填整数。"
            tpl = self.var_rn_tpl2.get()
            for i, (parent, old, is_dir) in enumerate(items):
                stem, ext = (old, "") if is_dir else os.path.splitext(old)
                num = str(start + i).zfill(pad)
                new = (self._apply_tpl(tpl, num) if tpl else num) + ext
                out.append((parent, old, new, is_dir, ""))
            return out, ""

        for parent, old, is_dir in items:
            stem, ext = (old, "") if is_dir else os.path.splitext(old)
            note = ""

            if mode == "prefix":
                new_stem = self.var_rn_prefix.get() + stem + self.var_rn_suffix.get()

            elif mode == "replace":
                pairs = self._rn_pairs()
                new_stem = stem
                for find, repl in pairs:
                    if not find:
                        continue
                    if self.var_rn_regex.get():
                        try:
                            flags = 0 if self.var_rn_case.get() else re.IGNORECASE
                            new_stem = re.sub(find, repl, new_stem, flags=flags)
                        except re.error as e:
                            return None, f"正则写错了：{e}"
                    elif self.var_rn_case.get():
                        new_stem = new_stem.replace(find, repl)
                    else:
                        new_stem = self._ireplace(new_stem, find, repl)

            elif mode == "keepnum":
                num = self._rn_pick_number(stem)
                if num is None:
                    out.append((parent, old, old, is_dir,
                                self._no_num_hint(self.var_rn_which.get(),
                                                  self.var_rn_marker.get()) + "，跳过"))
                    continue
                try:
                    pad = max(0, int(self.var_rn_pad.get()))
                except ValueError:
                    return None, "「序号位数」要填整数，0 表示保持原样。"
                num_txt = num.zfill(pad) if pad else num
                tpl = self.var_rn_tpl.get()
                new_stem = self._apply_tpl(tpl, num_txt) if tpl else num_txt

            elif mode == "folder":
                fname = os.path.basename(parent.rstrip("\\/"))
                sep = self.var_rn_sep.get()
                new_stem = (fname + sep + stem) if self.var_rn_fpos.get() == "pre" \
                    else (stem + sep + fname)
            else:
                new_stem = stem

            out.append((parent, old, new_stem + ext, is_dir, note))
        return out, ""

    def _rn_pairs(self):
        """查找替换支持多条：查找框和替换框都按行/逗号切开一一对应。"""
        def split(t):
            res = []
            for line in t.split("\n"):
                for piece in line.split(","):
                    res.append(piece)
            return [p for p in res if p != ""] or [""]
        finds = split(self.var_rn_find.get())
        repls = split(self.var_rn_repl.get())
        if self.var_rn_repl.get() == "":
            repls = [""] * len(finds)
        while len(repls) < len(finds):
            repls.append("")
        return list(zip(finds, repls))

    def _rn_gather(self, folder):
        items = []
        if self.var_rn_recur.get():
            for r_, dirs, files in os.walk(folder, topdown=False):
                items += [(r_, f, False) for f in files]
                if self.var_rn_dirs.get():
                    items += [(r_, d, True) for d in dirs]
        else:
            for e in sorted(os.listdir(folder), key=self.natural_key):
                full = os.path.join(folder, e)
                isd = os.path.isdir(full)
                if isd and not self.var_rn_dirs.get():
                    continue
                items.append((folder, e, isd))
        if self.var_rn_vid.get():
            items = [it for it in items
                     if it[2] or Path(it[1]).suffix.lower() in VIDEO_EXTS]
        return items

    def _rn_invalidate(self, *_):
        self.rn_key = None
        self.rn_plan.clear()
        self.rn_checked.clear()
        self.tree_rn.delete(*self.tree_rn.get_children())
        self.btn_rn_go.config(state="disabled")
        self.btn_rn_go.set_kind("normal")
        self.btn_rn_prev.set_kind("primary")
        self.lbl_rn_stat.config(text="请重新预览", fg=C["text3"])

    @staticmethod
    def _rn_stamp(path):
        st = path.lstat()
        # 子文件改名会改变父目录的修改时间；目录只验证身份。
        return (st.st_dev, st.st_ino, st.st_mode,
                None if path.is_dir() else (st.st_size, st.st_mtime_ns))

    def _rn_snapshot(self, items):
        return {Path(parent) / name: self._rn_stamp(Path(parent) / name)
                for parent, name, _ in items}

    def _rn_preview(self, keep_msg=False):
        self._rn_invalidate()
        folder = self.var_rn_dir.get().strip()
        if not folder or not os.path.isdir(folder):
            messagebox.showwarning("提示", "请先选一个存在的文件夹。")
            return

        try:
            items = self._rn_gather(folder)
            self.rn_snapshot = self._rn_snapshot(items)
        except OSError as exc:
            messagebox.showerror("无法读取改名目录", str(exc))
            return
        if not items:
            messagebox.showinfo("没有文件", "这个文件夹里没有符合条件的文件。")
            return
        built, err = self._rn_build(items)
        if err:
            messagebox.showerror("参数不对", err)
            return

        # 冲突检查：同一个目录里两个文件算出同一个新名字，或者算出的名字
        # 撞上目录里已有的、这批不打算改的文件。任一情况都不能放行。
        by_dir = {}
        for parent, old, new, is_dir, _n in built:
            by_dir.setdefault(parent.lower(), {}).setdefault(new.lower(), []).append(old)
        moving = {(p.lower(), o.lower()) for p, o, n, d, _ in built if n != o}

        n_change = n_same = n_bad = 0
        for parent, old, new, is_dir, note in built:
            bad = ""
            if note:
                bad = note
            elif new == old:
                pass
            elif not new.strip() or new.strip() in (".", ".."):
                bad = "改完是空名"
            elif any(c in new for c in self.RENAME_BAD):
                bad = "含禁止字符 " + "".join(c for c in self.RENAME_BAD if c in new)
            elif new != new.rstrip(" ."):
                # Windows 会把结尾的空格和点悄悄吃掉，改出来的名字和预览对不上
                bad = "结尾有空格或点"
            elif Path(new).stem.upper() in self.RENAME_RESERVED:
                bad = "是 Windows 保留设备名"
            elif len(by_dir[parent.lower()][new.lower()]) > 1:
                bad = "和同目录另一个文件重名"
            elif (os.path.exists(os.path.join(parent, new))
                  and (parent.lower(), new.lower()) not in moving):
                bad = "目录里已经有这个名字了"

            if bad:
                it = self.tree_rn.insert("", "end", values=("", old, "⚠ " + bad),
                                         tags=("bad",))
                self.rn_checked[it] = False
                n_bad += 1
            elif new == old:
                it = self.tree_rn.insert("", "end", values=("", old, "（无变化）"),
                                         tags=("same",))
                self.rn_checked[it] = False
                n_same += 1
            else:
                it = self.tree_rn.insert("", "end", values=("☑", old, new), tags=("changed",))
                self.rn_checked[it] = True
                self.rn_plan.append({"item": it, "parent": parent, "old": old,
                                     "new": new, "is_dir": is_dir})
                n_change += 1

        parts = [f"共 {len(built)} 个", f"{n_change} 个会改"]
        if n_same:
            parts.append(f"{n_same} 个无变化")
        if n_bad:
            parts.append(f"{n_bad} 个有问题")
        self.lbl_rn_stat.config(text=" · ".join(parts),
                                fg=C["err"] if n_bad else
                                (C["text2"] if n_change else C["text3"]))
        self.rn_key = tuple(v.get() for v in self.rn_vars)
        available = not self.rn_recovery and not (self.worker and self.worker.is_alive())
        self.btn_rn_go.config(state="normal" if n_change and available else "disabled")
        self.btn_rn_go.set_kind("primary" if n_change else "normal")
        self.btn_rn_prev.set_kind("normal" if n_change else "primary")
        if not keep_msg:
            self.lbl_rn_msg.config(text="")

    def _rn_click(self, event):
        if self.tree_rn.identify_region(event.x, event.y) != "cell":
            return
        if self.tree_rn.identify_column(event.x) != "#1":
            return
        it = self.tree_rn.identify_row(event.y)
        if not it or not any(p["item"] == it for p in self.rn_plan):
            return
        self.rn_checked[it] = not self.rn_checked[it]
        vals = list(self.tree_rn.item(it, "values"))
        vals[0] = "☑" if self.rn_checked[it] else "☐"
        self.tree_rn.item(it, values=vals)

    def _rn_check_all(self, on):
        for pl in self.rn_plan:
            self.rn_checked[pl["item"]] = on
            vals = list(self.tree_rn.item(pl["item"], "values"))
            vals[0] = "☑" if on else "☐"
            self.tree_rn.item(pl["item"], values=vals)

    def _rn_steps(self, todo):
        # 只看最终勾选的源文件。取消一行后，目标名可能重新被占用。
        moving = {Path(p["parent"]) / p["old"] for p in todo}
        groups = {}
        for p in todo:
            parent = Path(p["parent"])
            src, dst = parent / p["old"], parent / p["new"]
            if dst not in moving and os.path.lexists(dst):
                raise FileExistsError(f"目标已被占用，请检查勾选范围或重新预览。\n{dst}")
            groups.setdefault(parent, []).append((src, dst, self.rn_snapshot[src]))

        steps = []
        self._rn_seq = getattr(self, "_rn_seq", 0) + 1
        # 每个目录内完成两阶段改名后再改父目录，逆序执行即可还原嵌套路径。
        for parent in sorted(groups, key=lambda path: len(path.parts), reverse=True):
            batch = groups[parent]
            if not any(dst in moving for _, dst, _ in batch):
                steps.extend(batch)
                continue
            final = []
            for i, (src, dst, stamp) in enumerate(batch):
                tmp = parent / f".vnren-{os.getpid()}-{self._rn_seq}-{i}.tmp"
                if os.path.lexists(tmp):
                    raise FileExistsError(f"临时名称已被占用：{tmp}")
                steps.append((src, tmp, stamp))
                final.append((tmp, dst, stamp))
            steps.extend(final)
        return steps

    @classmethod
    def _rn_move(cls, src, dst, stamp):
        if cls._rn_stamp(src) != stamp:
            raise OSError(f"文件已发生变化：{src}")
        if os.path.lexists(dst):
            raise FileExistsError(f"名称已被占用：{dst}")
        os.rename(src, dst)

    def _rn_execute(self, steps, undo=False):
        # 正向提交、撤回都记录每一次成功移动。出错时先撤销已提交的目标名，
        # 再恢复临时名，避免 01→02→03 这类链条的回滚互相占位。
        inverse = []
        try:
            for src, dst, stamp in steps:
                self._rn_move(src, dst, stamp)
                inverse.append((dst, src, stamp))
        except OSError as exc:
            self.rn_recovery = inverse
            if self._rn_recover():
                status = "撤回失败，可重试" if undo else "改好 0 个 / 失败，已回滚"
                self.lbl_rn_msg.config(text=status, fg=C["err"])
                messagebox.showerror(status, f"{exc}\n本次没有任何文件被改动。")
            return None
        return list(reversed(inverse))

    def _rn_recover(self):
        while self.rn_recovery:
            src, dst, stamp = self.rn_recovery[-1]
            try:
                self._rn_move(src, dst, stamp)
            except OSError as exc:
                self._rn_invalidate()
                self.btn_rn_undo.config(state="normal", text="继续恢复")
                self.lbl_rn_msg.config(text="恢复中断，请解除占用后重试", fg=C["err"])
                messagebox.showerror("恢复中断", f"{exc}\n待恢复：{src}\n原位置：{dst}\n"
                                     "解除占用后，点击「继续恢复」。")
                return False
            self.rn_recovery.pop()
        self.btn_rn_undo.config(text="撤回上一次", state="normal" if self.rn_history else "disabled")
        return True

    def _rn_apply(self):
        if self.rn_recovery or (self.worker and self.worker.is_alive()):
            messagebox.showwarning("暂时无法改名", "请先完成正在进行的任务或恢复操作。")
            return
        todo = [p for p in self.rn_plan if self.rn_checked.get(p["item"])]
        if not todo:
            messagebox.showinfo("没有勾选", "请先预览并勾选要改名的内容。")
            return
        folder = self.var_rn_dir.get().strip()
        if not messagebox.askokcancel("确认改名", f"将修改以下目录中的 {len(todo)} 个名字：\n{folder}\n"
                                     "执行后可以点「撤回上一次」还原。"):
            return
        try:
            if (self.rn_key != tuple(v.get() for v in self.rn_vars)
                    or self._rn_snapshot(self._rn_gather(folder)) != self.rn_snapshot):
                raise OSError("改名设置或目录内容已变化。")
            steps = self._rn_steps(todo)
        except OSError as exc:
            self._rn_invalidate()
            messagebox.showwarning("请重新预览", str(exc))
            return

        history = self._rn_execute(steps)
        if history is None:
            return
        self.rn_history = history
        self.rn_history_count = len(todo)
        detail = "（两阶段改名）" if len(steps) > len(todo) else ""
        self.lbl_rn_msg.config(text=f"改好 {len(todo)} 个{detail}", fg=C["ok"])
        self.btn_rn_undo.config(state="normal")
        self._rn_preview(keep_msg=True)

    def _rn_undo(self):
        if self.worker and self.worker.is_alive():
            messagebox.showwarning("暂时无法撤回", "请先完成正在进行的任务。")
            return
        if self.rn_recovery:
            if self._rn_recover():
                self.lbl_rn_msg.config(text="已恢复到操作前", fg=C["ok"])
            return
        if not self.rn_history or self._rn_execute(self.rn_history, undo=True) is None:
            return
        self.rn_history.clear()
        self.btn_rn_undo.config(state="disabled")
        self.lbl_rn_msg.config(text=f"已还原 {self.rn_history_count} 个", fg=C["text2"])
        self._rn_preview(keep_msg=True)

    # ================================================================
    #  分卷打包
    # ================================================================
    def _build_page_pack(self, page):
        head = tk.Frame(page, bg=C["bg"])
        head.pack(fill="x", padx=SP["page"], pady=(SP["page"], SP["gap"]))
        tk.Label(head, text="分卷打包", bg=C["bg"], fg=C["text"],
                 font=ui_font(F["h1"], "bold")).pack(side="left")
        self._lesson_buttons(head, "pack")
        tk.Label(head, text="按 EP、Episode 或第几集排序，按大小分卷", bg=C["bg"],
                 fg=C["text3"], font=ui_font(F["small"])).pack(
            side="left", padx=(10, 0), pady=(5, 0))

        f1 = self._card(page)
        f1.pack(fill="x", padx=SP["page"])
        self._section_title(f1, "1", "选文件夹与规则", "")

        r = tk.Frame(f1, bg=C["card"]); r.pack(fill="x", padx=SP["card"], pady=(0, SP["row"]))
        self._lab(r, "文件夹", size=F["small"]).pack(side="left")
        self.var_pk_dir = tk.StringVar()
        self.pack_input = r
        ttk.Entry(r, textvariable=self.var_pk_dir, font=ui_font(F["body"])).pack(
            side="left", fill="x", expand=True, padx=(8, 6))
        FlatButton(r, "浏览", kind="normal", pady=4, command=self._pk_pick).pack(side="left")

        r = tk.Frame(f1, bg=C["card"]); r.pack(fill="x", padx=SP["card"], pady=(0, SP["row"]))
        self._lab(r, "范围", size=F["small"]).pack(side="left", padx=(0, 8))
        self.var_pk_mode = tk.StringVar(value="single")
        self.pack_scope = r
        RadioBox(r, "就打包这个文件夹", self.var_pk_mode, "single").pack(side="left", padx=(0, 14))
        RadioBox(r, "把每个子文件夹各打成一套", self.var_pk_mode, "batch").pack(side="left")

        r = tk.Frame(f1, bg=C["card"]); r.pack(fill="x", padx=SP["card"], pady=(0, SP["card"]))
        self._lab(r, "每卷上限", size=F["small"]).pack(side="left")
        self.var_pk_size = tk.StringVar(value="1.9")
        self.pack_options = r
        ttk.Entry(r, textvariable=self.var_pk_size, width=6,
                  font=ui_font(F["body"])).pack(side="left", padx=(8, 4))
        self._lab(r, "GB", fg=C["text3"], size=F["small"]).pack(side="left", padx=(0, 16))
        self._lab(r, "跳过 EP", size=F["small"]).pack(side="left")
        self.var_pk_skip = tk.StringVar(value="99")
        ttk.Entry(r, textvariable=self.var_pk_skip, width=6,
                  font=ui_font(F["body"])).pack(side="left", padx=(8, 4))
        self._lab(r, "留空=一个都不跳", fg=C["text3"], size=F["small"]).pack(
            side="left", padx=(0, 16))
        self.var_pk_store = tk.BooleanVar(value=False)
        CheckBox(r, "不压缩（更快，视频本来也压不动）", self.var_pk_store).pack(side="left")

        f2 = self._card(page)
        f2.pack(fill="both", expand=True, padx=SP["page"], pady=(SP["gap"], 0))
        bar = self._section_title(f2, "2", "预览分卷与执行", "先看清分成几卷再打")
        self.lbl_pk_stat = tk.Label(bar, text="尚未预览", bg=C["card"], fg=C["text3"],
                                    font=ui_font(F["small"]))
        self.lbl_pk_stat.pack(side="right")
        self.btn_pk_prev = FlatButton(bar, "预览分卷", kind="primary", pady=5,
                                      command=self._pk_preview)
        self.btn_pk_prev.pack(side="right", padx=(0, 12))

        wrap = tk.Frame(f2, bg=C["card"])
        wrap.pack(fill="both", expand=True, padx=SP["card"], pady=(0, SP["row"]))
        cols = ("zip", "eps", "n", "size")
        self.tree_pk = ttk.Treeview(wrap, columns=cols, show="headings", height=9)
        for c, t, w, anc in (("zip", "会生成的 zip", 340, "w"), ("eps", "EP 范围", 130, "center"),
                             ("n", "文件数", 86, "center"), ("size", "大小", 100, "e")):
            self.tree_pk.heading(c, text=t, anchor=anc)
            self.tree_pk.column(c, width=int(w * DPI_SCALE), anchor=anc, stretch=(c == "zip"))
        vs = ttk.Scrollbar(wrap, orient="vertical", command=self.tree_pk.yview,
                           style="Vertical.TScrollbar")
        self.tree_pk.configure(yscrollcommand=vs.set)
        self.tree_pk.pack(side="left", fill="both", expand=True)
        vs.pack(side="left", fill="y")
        self.tree_pk.tag_configure("head", foreground=C["accent"])
        self.tree_pk.tag_configure("notice", foreground=C["warn"])

        r = tk.Frame(f2, bg=C["card"]); r.pack(fill="x", padx=SP["card"], pady=(0, SP["card"]))
        self.btn_pk_go = FlatButton(r, "开始打包", kind="normal", command=self._pk_start)
        self.btn_pk_go.pack(side="left")
        self.btn_pk_go.config(state="disabled")
        self.btn_pk_cancel = FlatButton(r, "中止", kind="danger", command=self.on_cancel)
        self.btn_pk_cancel.pack(side="left", padx=(8, 14))
        self.btn_pk_cancel.config(state="disabled")
        self.lbl_pk_prog = tk.Label(r, text="", bg=C["card"], fg=C["text2"],
                                    font=ui_font(F["small"]), width=10, anchor="e")
        self.lbl_pk_prog.pack(side="right")
        self.pbar_pk = ttk.Progressbar(r, mode="determinate",
                                       style="Bar.Horizontal.TProgressbar")
        self.pbar_pk.pack(side="left", fill="x", expand=True, padx=(0, 10), pady=(6, 0))

        # 打包页自己也要有日志。原来日志控件长在「规格统一」页上，
        # 打包时用户留在本页，只能看见进度条，出了什么事一无所知。
        lg = tk.Frame(page, bg=C["log_bg"], highlightthickness=1,
                      highlightbackground=C["line"])
        lg.pack(fill="x", padx=SP["page"], pady=(SP["gap"], SP["page"]))
        bar2 = tk.Frame(lg, bg=C["log_bg"])
        bar2.pack(fill="x", padx=10, pady=(8, 4))
        tk.Label(bar2, text="日志", bg=C["log_bg"], fg="#8A93A0",
                 font=ui_font(F["small"], "bold")).pack(side="left")
        for cap, cmd in (("清空", self._log_clear), ("复制全部", self._log_copy)):
            lb = tk.Label(bar2, text=cap, bg=C["log_bg"], fg="#7E8896",
                          font=ui_font(F["small"]), cursor="hand2", padx=6)
            lb.pack(side="right")
            lb.bind("<Button-1>", lambda _e, c=cmd: c())
        w2 = tk.Frame(lg, bg=C["log_bg"])
        w2.pack(fill="x", padx=10, pady=(0, 10))
        self.txt_pk = tk.Text(w2, height=6, width=28, wrap="none", bg=C["log_bg"],
                              fg=C["log_fg"], relief="flat", padx=6, pady=4,
                              font=("Consolas", -max(9, int(round(F["mono"] * DPI_SCALE)))),
                              highlightthickness=0)
        s2 = ttk.Scrollbar(w2, orient="vertical", command=self.txt_pk.yview,
                           style="Vertical.TScrollbar")
        self.txt_pk.configure(yscrollcommand=s2.set, state="disabled")
        self.txt_pk.pack(side="left", fill="both", expand=True)
        s2.pack(side="left", fill="y")
        for t, col in (("bad", "#FF8A80"), ("warn", "#FFCC80"), ("good", "#9BE7A6")):
            self.txt_pk.tag_configure(t, foreground=col)
        self.log_views.append(self.txt_pk)

        self.pk_plan = []

    def _pk_pick(self):
        d = choose_folder(self, title="选择要打包的文件夹", initialdir=self.var_pk_dir.get())
        if d:
            self.var_pk_dir.set(os.path.normpath(d))

    @staticmethod
    def _pk_snapshot(folder, mode):
        folders = [Path(folder)]
        if mode == "batch":
            folders = sorted(path for path in Path(folder).iterdir() if path.is_dir())
        snapshot = {}
        for root in folders:
            files = {}
            with os.scandir(root) as entries:
                for entry in entries:
                    if entry.name.lower().endswith(".zip") or not entry.is_file():
                        continue
                    stat = entry.stat()
                    files[entry.name] = (stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_size)
            snapshot[str(root)] = files
        return snapshot

    @staticmethod
    def _pk_zip_bytes(item, limit, store):
        name, _, _, size = item
        # ZIP 局部文件头和中央目录均含文件名；压缩模式为 deflate 最坏膨胀量留空间。
        overhead = 30 + 46 + 2 * len(name.encode("utf-8"))
        if not store:
            overhead += (size >> 12) + (size >> 14) + (size >> 25) + 13
        if size * 1.05 > zipfile.ZIP64_LIMIT or limit > zipfile.ZIP64_LIMIT:
            overhead += 48
        return size + overhead

    def _pk_scan_folder(self, folder, files, limit, skip_ep):
        got, notices = [], []
        numbers = set()
        for name, stamp in sorted(files.items()):
            try:
                ep = explicit_episode_number(Path(name).stem)
            except ConcatError:
                notices.append((name, "集号冲突，未计入"))
                continue
            if ep is None:
                notices.append((name, "无集号，未计入"))
                continue
            if ep == skip_ep:
                notices.append((name, f"已跳过 EP{ep}"))
                continue
            if ep in numbers:
                notices.append((name, f"同号 EP{ep}，已计入"))
            numbers.add(ep)
            got.append((name, os.path.join(folder, name), ep, stamp[3]))
        got.sort(key=lambda item: item[2])

        # 大跨度跳号只列范围，不按集数创建数组。用户主动跳过的集号单列。
        ordered = sorted(numbers)
        for left, right in zip(ordered, ordered[1:]):
            bounds = [left, right]
            if skip_ep is not None and left < skip_ep < right:
                bounds.insert(1, skip_ep)
            for lo, hi in zip(bounds, bounds[1:]):
                if hi > lo + 1:
                    missing = str(lo + 1) if hi == lo + 2 else f"{lo + 1}～{hi - 1}"
                    notices.append((f"请核对缺集：EP{missing}", "集号不连续"))

        store = self.var_pk_store.get()
        trailer = 22 + (76 if limit > zipfile.ZIP64_LIMIT or len(got) > 65535 else 0)
        vols, cur, bound = [], [], trailer
        for item in got:
            cost = self._pk_zip_bytes(item, limit, store)
            if cur and bound + cost > limit:
                vols.append(cur)
                cur, bound = [], trailer
            if trailer + cost > limit:
                notices.append((item[0], "单集可能超限"))
            cur.append(item)
            bound += cost
        if cur:
            vols.append(cur)
        return vols, notices

    def _pk_invalidate(self, why=""):
        """作废上一次的分卷计划。

        原来几处校验失败是直接 return 的，pk_plan 还留着上一轮的内容、
        「开始打包」按钮也还亮着 —— 点下去会按旧计划打进旧目录。
        """
        self.pk_plan.clear()
        self.tree_pk.delete(*self.tree_pk.get_children())
        self.btn_pk_go.config(state="disabled")
        self.btn_pk_go.set_kind("normal")
        self.btn_pk_prev.set_kind("primary")
        if why:
            self.lbl_pk_stat.config(text=why, fg=C["warn"])

    def _pk_key(self):
        return (self.var_pk_dir.get().strip(), self.var_pk_size.get().strip(),
                self.var_pk_skip.get().strip(), self.var_pk_mode.get())

    def _pk_preview(self):
        self._pk_invalidate()
        folder = self.var_pk_dir.get().strip()
        if not folder or not os.path.isdir(folder):
            messagebox.showwarning("提示", "请先选一个存在的文件夹。")
            return
        try:
            limit = float(self.var_pk_size.get()) * 1024 ** 3
            if not (0.001 <= limit / 1024 ** 3 <= 100):
                raise ValueError
        except ValueError:
            messagebox.showerror("每卷上限不对", "填 0.001 到 100 之间的数字，单位 GB。\n"
                                                "常用 1.9（网盘单文件上限），发邮件可以填 0.02。")
            return
        skip_raw = self.var_pk_skip.get().strip()
        try:
            skip_ep = int(skip_raw) if skip_raw else None
        except ValueError:
            messagebox.showerror("跳过 EP 不对", "填一个整数，或者留空表示不跳过。")
            return

        try:
            self.pk_snapshot = self._pk_snapshot(folder, self.var_pk_mode.get())
        except OSError as exc:
            messagebox.showerror("无法读取打包目录", str(exc))
            return
        if not self.pk_snapshot:
            messagebox.showwarning("提示", "这个文件夹下面没有子文件夹。")
            return

        total_files = total_size = warnings = 0
        self.pk_limit = int(limit)
        self.pk_store = self.var_pk_store.get()
        self.pk_oversize = []
        for fd, files in self.pk_snapshot.items():
            vols, notices = self._pk_scan_folder(fd, files, self.pk_limit, skip_ep)
            base = Path(fd).name
            if len(self.pk_snapshot) > 1:
                self.tree_pk.insert("", "end", tags=("head",),
                                    values=(f"{base}\\", f"{len(vols)} 卷", "", ""))
            for name, reason in notices:
                self.tree_pk.insert("", "end", tags=("notice",), values=(name, reason, "", ""))
                if reason == "单集可能超限":
                    self.pk_oversize.append(name)
            warnings += len(notices)
            counts = {}
            for vol in vols:
                first, last = vol[0][2], vol[-1][2]
                sz = sum(v[3] for v in vol)
                stem = f"{base}{first:03d}-{last:03d}"
                counts[stem] = counts.get(stem, 0) + 1
                suffix = f"_{counts[stem]}" if counts[stem] > 1 else ""
                zname = f"{stem}{suffix}.zip"
                self.tree_pk.insert("", "end", values=(
                    zname, f"EP{first:03d} ~ EP{last:03d}", str(len(vol)),
                    f"{sz / 1024 ** 3:.2f} GB"))
                self.pk_plan.append({"folder": fd, "zip": os.path.join(fd, zname),
                                     "files": vol, "size": sz})
                total_files += len(vol)
                total_size += sz
        self.pk_key = self._pk_key()
        n = len(self.pk_plan)
        summary = f"{n} 卷 · {total_files} 个文件 · {total_size / 1024 ** 3:.2f} GB" if n else "无可打包的文件"
        if warnings:
            summary += f" · {warnings} 条提示"
        self.lbl_pk_stat.config(text=summary, fg=C["warn"] if warnings or not n else C["text2"])
        self.btn_pk_go.config(state="normal" if n else "disabled")
        self.btn_pk_go.set_kind("primary" if n else "normal")
        self.btn_pk_prev.set_kind("normal" if n else "primary")

    def _pk_start(self):
        if (self.worker and self.worker.is_alive()) or not self.pk_plan:
            return
        store = self.var_pk_store.get()
        if self.pk_key != self._pk_key() or (self.pk_store and not store):
            messagebox.showwarning("设置已变", "预览之后设置改过了，请先重新「预览分卷」。")
            self._pk_invalidate("设置改过了，请重新预览")
            return
        folder, _, _, mode = self.pk_key
        try:
            if self._pk_snapshot(folder, mode) != self.pk_snapshot:
                raise OSError("文件或目录发生变化，请重新预览分卷。")
        except OSError as exc:
            self._pk_invalidate("文件已变，请重新预览")
            messagebox.showwarning("打包清单已变化", str(exc))
            return
        if self.pk_oversize and not messagebox.askokcancel(
                "单集可能超限", "以下文件单独成卷也可能超过上限：\n"
                + "\n".join(self.pk_oversize[:5]) + "\n仍要保留完整文件并继续打包吗？"):
            return
        exist = [p["zip"] for p in self.pk_plan if os.path.exists(p["zip"])]
        if exist and not messagebox.askokcancel(
                "有同名 zip 已存在",
                f"输出目录里已经有 {len(exist)} 个同名 zip：\n"
                + "\n".join(os.path.basename(z) for z in exist[:5])
                + ("\n..." if len(exist) > 5 else "")
                + "\n\n继续会覆盖它们，确定吗？"):
            return
        self.cancel_flag.clear()
        self._show_page("pack")
        self._set_busy(True)
        self.worker = threading.Thread(target=self._pk_thread,
                                       args=(list(self.pk_plan), self.pk_key, self.pk_snapshot,
                                             self.pk_limit, store, set(exist)), daemon=True)
        self.worker.start()

    def _pk_thread(self, plan, key, snapshot, limit, store, overwrite):
        self.msgq.put(("busy", True))
        folder, _, _, mode = key
        comp = zipfile.ZIP_STORED if store else zipfile.ZIP_DEFLATED
        total = sum(len(p["files"]) for p in plan)
        done = ok = fail = 0
        try:
            self.log(f"===== 分卷打包：{len(plan)} 卷，共 {total} 个文件 =====")
            self.msgq.put(("pk_progress", (0, total)))
            # 各目标目录本地暂存，整批复核后再发布。原片变化、取消或报错时仅清理本次暂存。
            with ExitStack() as stack:
                staging = {}
                pending = []
                for pl in plan:
                    if self.cancel_flag.is_set():
                        return
                    dest = Path(pl["zip"])
                    if dest.parent not in staging:
                        staging[dest.parent] = Path(stack.enter_context(
                            tempfile.TemporaryDirectory(prefix=".vn-pack-", dir=dest.parent)))
                    tmp = staging[dest.parent] / f"{len(pending)}.zip"
                    self.log(f"[打包] {dest.name}  {len(pl['files'])} 个文件")
                    with zipfile.ZipFile(tmp, "w", comp, compresslevel=None if store else 1) as zf:
                        for fname, fpath, _ep, _sz in pl["files"]:
                            if self.cancel_flag.is_set():
                                return
                            zf.write(fpath, arcname=fname)
                            done += 1
                            self.msgq.put(("pk_progress", (done, total)))
                    if tmp.stat().st_size > limit:
                        if len(pl["files"]) > 1:
                            raise OSError(f"{dest.name} 超过单卷上限，请重新预览。")
                        self.log(f"[注意] {dest.name} 单集超限，已按确认保留完整文件。")
                    pending.append((tmp, dest))
                if self.cancel_flag.is_set():
                    return
                if self._pk_snapshot(folder, mode) != snapshot:
                    raise OSError("打包期间素材已变化，请重新预览。")
                for tmp, dest in pending:
                    if self.cancel_flag.is_set():
                        return
                    if str(dest) in overwrite:
                        os.replace(tmp, dest)
                    else:
                        os.rename(tmp, dest)
                    ok += 1
                    self.log(f"      OK  {dest.name}  {dest.stat().st_size / 1024 ** 3:.2f} GB")
        except Exception as e:
            fail = len(plan) - ok
            self.log(f"[错误] 打包失败：{type(e).__name__}: {e}")
        finally:
            tail = "已中止" if self.cancel_flag.is_set() else "完成"
            self.log(f"===== 分卷打包 {tail}：成功 {ok} 卷 / 失败 {fail} 卷 =====")
            self.msgq.put(("busy", False))

    # ================================================================
    #  多集拼接
    # ================================================================

    def _build_page_concat(self, page):
        self.cg_plan = None
        self.cg_key = None
        self.cg_output = None
        self.cg_busy = False
        head = tk.Frame(page, bg=C["bg"])
        head.pack(fill="x", padx=SP["page"], pady=(SP["page"], SP["gap"]))
        self._lab(head, "多集拼接", size=F["h1"], bold=True,
                  fg=C["text"], bg=C["bg"]).pack(side="left")
        self._lesson_buttons(head, "concat")
        self._lab(head, "按集号顺序，合成一个完整 MP4", size=F["small"],
                  fg=C["text3"], bg=C["bg"]).pack(side="left", padx=12)

        f1 = self._card(page)
        f1.pack(fill="x", padx=SP["page"])
        self._section_title(f1, "1", "选择分集视频", "只读取当前文件夹，源视频保持原样")
        self.var_cg_dir = tk.StringVar()
        self.var_cg_out = tk.StringVar()
        self.cg_inputs = []
        for caption, var, command in (
                ("视频文件夹", self.var_cg_dir, self._cg_pick),
                ("输出 MP4", self.var_cg_out, self._cg_pick_output)):
            row = tk.Frame(f1, bg=C["card"])
            row.pack(fill="x", padx=SP["card"], pady=(0, SP["row"]))
            self._lab(row, caption, size=F["small"]).pack(side="left")
            entry = ttk.Entry(row, textvariable=var, font=ui_font(F["body"]))
            entry.pack(side="left", fill="x", expand=True, padx=(8, 6))
            button = FlatButton(row, "浏览", pady=4, command=command)
            button.pack(side="left")
            self.cg_inputs.extend((entry, button))
        self.lbl_cg_out = self._lab(f1, "输出留空：在视频文件夹旁生成「文件夹名_拼接.mp4」",
                                   size=F["small"], fg=C["text3"])
        self.lbl_cg_out.pack(anchor="w", padx=SP["card"], pady=(0, 5))
        self._lab(f1, "排序示例：EP1 → EP2 → EP10；支持「第1集」和纯数字文件名。",
                  size=F["small"], fg=C["text3"]).pack(
                      anchor="w", padx=SP["card"], pady=(0, SP["card"]))

        f2 = self._card(page)
        f2.pack(fill="both", expand=True, padx=SP["page"], pady=(SP["gap"], 0))
        bar = self._section_title(f2, "2", "核对顺序", "无编号或重复编号会提示处理")
        self.btn_cg_prev = FlatButton(bar, "预览顺序", kind="primary", pady=5,
                                      command=self._cg_preview)
        self.btn_cg_prev.pack(side="right")
        self.lbl_cg_stat = self._lab(f2, "尚未预览", size=F["small"], fg=C["text3"])
        self.lbl_cg_stat.pack(fill="x", padx=SP["card"], pady=(0, 8))
        wrap = tk.Frame(f2, bg=C["card"])
        wrap.pack(fill="both", expand=True, padx=SP["card"], pady=(0, SP["row"]))
        self.tree_cg = ttk.Treeview(wrap, columns=("order", "episode", "name", "duration"),
                                    show="headings", height=8)
        for col, title, width, anchor in (
                ("order", "顺序", 55, "center"), ("episode", "集号", 65, "center"),
                ("name", "视频文件名", 460, "w"), ("duration", "时长", 100, "e")):
            self.tree_cg.heading(col, text=title, anchor=anchor)
            self.tree_cg.column(col, width=int(width * DPI_SCALE), minwidth=40,
                                anchor=anchor, stretch=(col == "name"))
        scroll = ttk.Scrollbar(wrap, orient="vertical", command=self.tree_cg.yview)
        self.tree_cg.configure(yscrollcommand=scroll.set)
        self.tree_cg.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self.lbl_cg_mode = self._lab(f2, "规格一致直接拼接；规格不同先统一画幅、帧率和音频。",
                                    size=F["small"], fg=C["text3"])
        self.lbl_cg_mode.config(wraplength=int(730 * DPI_SCALE), justify="left", anchor="w")
        self.lbl_cg_mode.pack(fill="x", padx=SP["card"], pady=(0, SP["row"]))
        row = tk.Frame(f2, bg=C["card"])
        row.pack(fill="x", padx=SP["card"], pady=(0, SP["row"]))
        self.btn_cg_go = FlatButton(row, "开始拼接", command=self._cg_start)
        self.btn_cg_go.pack(side="left")
        self.btn_cg_go.config(state="disabled")
        self.btn_cg_cancel = FlatButton(row, "中止", kind="danger", command=self.on_cancel)
        self.btn_cg_cancel.pack(side="left", padx=8)
        self.btn_cg_cancel.config(state="disabled")
        self.btn_cg_open = FlatButton(row, "打开输出位置", command=self._cg_open_output)
        self.btn_cg_open.pack(side="right")
        self.btn_cg_open.config(state="disabled")
        self.pbar_cg = ttk.Progressbar(f2, maximum=100, mode="determinate",
                                       style="Bar.Horizontal.TProgressbar")
        self.pbar_cg.pack(fill="x", padx=SP["card"], pady=(0, 6))
        self.lbl_cg_prog = self._lab(f2, "", size=F["small"], fg=C["text2"])
        self.lbl_cg_prog.pack(fill="x", padx=SP["card"], pady=(0, SP["card"]))

        lg = tk.Frame(page, bg=C["log_bg"], highlightthickness=1,
                      highlightbackground=C["line"])
        lg.pack(fill="x", padx=SP["page"], pady=(SP["gap"], SP["page"]))
        self.txt_cg = tk.Text(lg, height=6, width=28, wrap="word", bg=C["log_bg"],
                              fg=C["log_fg"], relief="flat", padx=10, pady=8,
                              font=("Consolas", -max(9, int(round(F["mono"] * DPI_SCALE)))),
                              highlightthickness=0, state="disabled")
        scroll = ttk.Scrollbar(lg, orient="vertical", command=self.txt_cg.yview)
        self.txt_cg.configure(yscrollcommand=scroll.set)
        self.txt_cg.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        for tag, color in (("bad", "#FF8A80"), ("warn", "#FFCC80"), ("good", "#9BE7A6")):
            self.txt_cg.tag_configure(tag, foreground=color)
        self.log_views.append(self.txt_cg)
        for var in (self.var_cg_dir, self.var_cg_out):
            var.trace_add("write", self._cg_invalidate)

    def _cg_settings_key(self):
        return (self.var_cg_dir.get().strip(), self.var_cg_out.get().strip())

    def _cg_destination(self):
        folder, output = self._cg_settings_key()
        if not folder:
            raise ConcatError("请先选择视频文件夹。")
        source = Path(folder).resolve()
        if output:
            dest = Path(output)
            return (dest if dest.is_absolute() else source.parent / dest).resolve()
        return source.parent / (source.name + "_拼接.mp4")

    def _cg_invalidate(self, *_):
        self.cg_plan = self.cg_key = None
        self.cg_output = None
        self.tree_cg.delete(*self.tree_cg.get_children())
        self.btn_cg_go.config(state="disabled")
        self.btn_cg_go.set_kind("normal")
        self.btn_cg_open.config(state="disabled")
        self.btn_cg_prev.set_kind("primary")
        self.lbl_cg_stat.config(text="请预览顺序", fg=C["text3"])
        self.lbl_cg_mode.config(text="规格一致直接拼接；规格不同先统一画幅、帧率和音频。")
        self.pbar_cg.configure(value=0)
        self.lbl_cg_prog.config(text="")
        try:
            dest = self._cg_destination()
            self.lbl_cg_out.config(text="→ " + self._short_path(dest, 76))
        except (ConcatError, OSError, ValueError):
            self.lbl_cg_out.config(text="输出留空：在视频文件夹旁生成「文件夹名_拼接.mp4」")

    def _cg_pick(self):
        folder = choose_folder(self, title="选择同一部剧的分集视频文件夹",
                               initialdir=self.var_cg_dir.get())
        if folder:
            self.var_cg_dir.set(os.path.normpath(folder))
            self.var_cg_out.set("")

    def _cg_pick_output(self):
        try:
            dest = self._cg_destination()
        except (ConcatError, OSError, ValueError) as e:
            messagebox.showwarning("选择输出", str(e))
            return
        output = filedialog.asksaveasfilename(title="保存拼接视频（请选择新文件名）",
                    initialdir=str(dest.parent), initialfile=dest.name,
                    defaultextension=".mp4", filetypes=[("MP4 视频", "*.mp4")])
        if output:
            self.var_cg_out.set(os.path.normpath(output))

    def _cg_preview(self):
        if self.worker and self.worker.is_alive():
            return
        if not self.ffmpeg or not self.ffprobe:
            messagebox.showerror("缺少组件", "找不到 ffmpeg / ffprobe，请运行环境自检。")
            return
        key = self._cg_settings_key()
        if not key[0] or not Path(key[0]).is_dir():
            messagebox.showwarning("选择文件夹", "请选择有效的视频文件夹。")
            return
        self._cg_invalidate()
        self.cancel_flag.clear()
        self._set_busy(True)
        self.lbl_cg_stat.config(text="正在读取分集信息…")
        self.worker = threading.Thread(target=self._cg_preview_thread, args=(key,), daemon=True)
        self.worker.start()

    def _cg_preview_thread(self, key):
        try:
            episodes = discover_episodes(key[0])
            plan = build_concat_plan(episodes, ffprobe=self.ffprobe,
                                     cancel_event=self.cancel_flag, log=self.log)
            if self.cancel_flag.is_set():
                raise ConcatCancelled("已中止预览")
            self.msgq.put(("cg_plan", (key, plan)))
        except ConcatCancelled:
            self.msgq.put(("cg_status", ("预览已中止", False)))
        except Exception as e:
            self.log(f"[拼接预览失败] {e}")
            self.msgq.put(("cg_status", ("预览失败，请查看日志", True)))
        finally:
            self.msgq.put(("busy", False))

    @staticmethod
    def _cg_duration(seconds):
        seconds = int(round(seconds))
        hours, remainder = divmod(seconds, 3600)
        minutes, secs = divmod(remainder, 60)
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"

    def _cg_render_plan(self, key, plan):
        if key != self._cg_settings_key():
            return
        self.cg_key, self.cg_plan = key, plan
        self.tree_cg.delete(*self.tree_cg.get_children())
        for i, clip in enumerate(plan.clips, 1):
            self.tree_cg.insert("", "end", values=(i, clip.number, clip.path.name,
                                                    self._cg_duration(clip.duration)))
        gaps = any(b.number != a.number + 1 for a, b in zip(plan.clips, plan.clips[1:]))
        tail = " · 集号有跳号，请核对是否缺集" if gaps else ""
        self.lbl_cg_stat.config(text=f"{len(plan.clips)} 集 · 预计总时长 {self._cg_duration(plan.duration)}{tail}",
                                fg=C["warn"] if gaps else C["text2"])
        if plan.copy_compatible:
            mode = "直接拼接 · 视频和音频无需重新编码"
        else:
            mode = f"统一后拼接 · {plan.width}×{plan.height} · {plan.fps:g} fps · H.264 / AAC。{plan.reason}"
        self.lbl_cg_mode.config(text=mode)
        self.log(f"[多集拼接] 预览 {len(plan.clips)} 集，{mode}")
        self.btn_cg_go.set_kind("primary")
        self.btn_cg_prev.set_kind("normal")

    def _cg_start(self):
        if (self.worker and self.worker.is_alive()) or self.cg_plan is None:
            return
        if self.cg_key != self._cg_settings_key():
            self._cg_invalidate()
            return
        try:
            dest = self._cg_destination()
            if dest.suffix.lower() != ".mp4":
                raise ConcatError("输出文件请使用 .mp4 后缀。")
            if dest.exists():
                raise ConcatError("输出文件已存在，请选择另一个文件名。")
            current = discover_episodes(self.cg_key[0])
            if [(e.path.resolve(), e.number) for e in current] != [
                    (c.path.resolve(), c.number) for c in self.cg_plan.clips]:
                self._cg_invalidate()
                raise ConcatError("文件夹内容已改变，请重新预览顺序。")
        except (ConcatError, OSError, ValueError) as e:
            messagebox.showwarning("无法开始拼接", str(e))
            return
        self.cancel_flag.clear()
        self.cg_output = None
        self.btn_cg_open.config(state="disabled")
        self.pbar_cg.configure(value=0)
        self._set_busy(True)
        self.worker = threading.Thread(target=self._cg_thread, args=(self.cg_plan, dest), daemon=True)
        self.worker.start()

    def _cg_thread(self, plan, dest):
        self.log(f"===== 多集拼接：{len(plan.clips)} 集 → {dest} =====")
        try:
            result = concatenate(plan, dest, ffmpeg=self.ffmpeg, ffprobe=self.ffprobe,
                                 cancel_event=self.cancel_flag, log=self.log,
                                 progress=lambda percent, message: self.msgq.put(
                                     ("cg_progress", (percent, message))))
            self.log(f"[拼接完成] {result}")
            self.msgq.put(("cg_done", result))
        except ConcatCancelled:
            self.log("[拼接已中止] 临时文件已清理。")
            self.msgq.put(("cg_status", ("已中止，未生成成片", False)))
        except Exception as e:
            self.log(f"[拼接失败] {e}")
            self.msgq.put(("cg_status", ("拼接失败，请查看日志", True)))
        finally:
            self.msgq.put(("busy", False))

    def _cg_open_output(self):
        if self.cg_output and Path(self.cg_output).is_file():
            try:
                os.startfile(str(Path(self.cg_output).parent))
            except OSError as e:
                messagebox.showerror("无法打开输出位置", str(e))

    # ================================================================
    #  封面（加 / 去）
    # ================================================================
    IMG_EXTS = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}

    def _build_page_cover(self, page):
        head = tk.Frame(page, bg=C["bg"])
        head.pack(fill="x", padx=SP["page"], pady=(SP["page"], SP["gap"]))
        tk.Label(head, text="封面", bg=C["bg"], fg=C["text"],
                 font=ui_font(F["h1"], "bold")).pack(side="left")
        self._lesson_buttons(head, "cover")
        tk.Label(head, text="按序号一一配对，加在片头或从片头去掉", bg=C["bg"],
                 fg=C["text3"], font=ui_font(F["small"])).pack(
            side="left", padx=(10, 0), pady=(5, 0))
        self.lbl_cv_env = tk.Label(head, text="编码设置沿用「规格统一」页",
                                   bg=C["bg"], fg=C["text3"], font=ui_font(F["small"]))
        self.lbl_cv_env.pack(side="right")

        # ---------------- 1 做什么 ----------------
        f1 = self._card(page)
        f1.pack(fill="x", padx=SP["page"])
        self._section_title(f1, "1", "做什么", "")

        r = tk.Frame(f1, bg=C["card"]); r.pack(fill="x", padx=SP["card"], pady=(0, SP["row"]))
        self.var_cv_op = tk.StringVar(value="add")
        self.cover_mode = r
        RadioBox(r, "加封面", self.var_cv_op, "add",
                 command=self._cv_op_changed).pack(side="left", padx=(0, 18))
        RadioBox(r, "去封面", self.var_cv_op, "del",
                 command=self._cv_op_changed).pack(side="left", padx=(0, 26))
        self._lab(r, "封面帧数", size=F["small"]).pack(side="left")
        self.var_cv_frames = tk.StringVar(value="1")
        ttk.Entry(r, textvariable=self.var_cv_frames, width=5,
                  font=ui_font(F["body"])).pack(side="left", padx=(8, 6))
        # 用变量回调而不是按键事件：程序里 set() 改值时也能跟着刷新
        self.var_cv_frames.trace_add("write", lambda *_: self._cv_update_secs())
        self.lbl_cv_secs = tk.Label(r, text="", bg=C["card"], fg=C["text3"],
                                    font=ui_font(F["small"]))
        self.lbl_cv_secs.pack(side="left", padx=(0, 20))
        self._lab(r, "序号取", size=F["small"]).pack(side="left")
        self.var_cv_which = tk.StringVar(value=self.WHICH_MARK)
        cb = ttk.Combobox(r, textvariable=self.var_cv_which, width=12, state="readonly",
                          font=ui_font(F["body"]), values=self.WHICH_VALUES)
        cb.pack(side="left", padx=(8, 6))
        self.var_cv_marker = tk.StringVar(value="EP")
        self.ent_cv_marker = ttk.Entry(r, textvariable=self.var_cv_marker, width=5,
                                       font=ui_font(F["body"]))
        self.ent_cv_marker.pack(side="left")
        self.var_cv_which.trace_add("write", lambda *_: self._cv_mark_state())

        r = tk.Frame(f1, bg=C["card"]); r.pack(fill="x", padx=SP["card"], pady=(0, SP["row"]))
        self._lab(r, "画质", size=F["small"]).pack(side="left", padx=(0, 8))
        self.var_cv_quality = tk.StringVar(value="lossless")
        self.cover_quality = r
        RadioBox(r, "无损（原片不重编码，推荐）", self.var_cv_quality, "lossless").pack(
            side="left", padx=(0, 14))
        RadioBox(r, "整条重编码", self.var_cv_quality, "reencode").pack(side="left")
        tk.Label(r, text="无损模式自动读取原片编码参数；遇到不支持的源会自动回退重编码",
                 bg=C["card"], fg=C["text3"], font=ui_font(F["small"])).pack(
            side="left", padx=(14, 0))

        self.lbl_cv_hint = tk.Label(f1, text="", bg=C["accent_bg"], fg=C["accent"],
                                    font=ui_font(F["small"]), anchor="w", padx=10, pady=5)
        self.lbl_cv_hint.pack(fill="x", padx=SP["card"], pady=(0, 5))
        # 命名规范直接摆在输入区，别等出了问题再去日志里找原因
        self.lbl_cv_rule = tk.Label(f1, text=self.NAME_TIPS, bg=C["card"], fg=C["text3"],
                                    font=ui_font(F["small"]), anchor="w", justify="left",
                                    wraplength=int(880 * DPI_SCALE))
        self.lbl_cv_rule.pack(fill="x", padx=SP["card"], pady=(0, SP["card"]))

        # ---------------- 2 选文件夹 ----------------
        f2 = self._card(page)
        f2.pack(fill="x", padx=SP["page"], pady=(SP["gap"], 0))
        self._section_title(f2, "2", "选文件夹", "输出永远是新目录，原视频不动")

        for cap, var, cmd, attr in (
                ("视频文件夹", "var_cv_vdir", self._cv_pick_v, "row_vid"),
                ("封面文件夹", "var_cv_cdir", self._cv_pick_c, "row_cover"),
                ("输出文件夹", "var_cv_odir", self._cv_pick_o, "row_out")):
            r = tk.Frame(f2, bg=C["card"])
            r.pack(fill="x", padx=SP["card"], pady=(0, SP["row"]))
            if attr:
                setattr(self, attr, r)
            self._lab(r, cap, size=F["small"]).pack(side="left")
            setattr(self, var, tk.StringVar())
            ttk.Entry(r, textvariable=getattr(self, var), font=ui_font(F["body"])).pack(
                side="left", fill="x", expand=True, padx=(8, 6))
            FlatButton(r, "浏览", kind="normal", pady=4, command=cmd).pack(side="left")

        r = tk.Frame(f2, bg=C["card"]); r.pack(fill="x", padx=SP["card"], pady=(0, SP["card"]))
        self.var_cv_recur = tk.BooleanVar(value=False)
        CheckBox(r, "含子文件夹", self.var_cv_recur).pack(side="left", padx=(0, 18))
        self.var_cv_over = tk.BooleanVar(value=False)
        CheckBox(r, "输出已存在时覆盖", self.var_cv_over).pack(side="left", padx=(0, 18))
        self.row_fit = tk.Frame(r, bg=C["card"])
        self.row_fit.pack(side="left")
        self._lab(self.row_fit, "封面画幅", size=F["small"]).pack(side="left", padx=(0, 8))
        self.var_cv_fit = tk.StringVar(value="pad")
        RadioBox(self.row_fit, "补黑边（不裁画面）", self.var_cv_fit, "pad").pack(
            side="left", padx=(0, 12))
        RadioBox(self.row_fit, "裁切填满", self.var_cv_fit, "crop").pack(side="left")

        # ---------------- 3 配对预览与执行 ----------------
        f3 = self._card(page)
        f3.pack(fill="both", expand=True, padx=SP["page"], pady=(SP["gap"], 0))
        bar = self._section_title(f3, "3", "配对与执行", "先看清哪一集配了哪张封面")
        self.lbl_cv_stat = tk.Label(bar, text="尚未配对", bg=C["card"], fg=C["text3"],
                                    font=ui_font(F["small"]))
        self.lbl_cv_stat.pack(side="right")
        self.btn_cv_prev = FlatButton(bar, "配对预览", kind="primary", pady=5,
                                      command=self._cv_preview)
        self.btn_cv_prev.pack(side="right", padx=(0, 12))

        wrap = tk.Frame(f3, bg=C["card"])
        wrap.pack(fill="both", expand=True, padx=SP["card"], pady=(0, SP["row"]))
        cols = ("num", "video", "cover", "state")
        self.tree_cv = ttk.Treeview(wrap, columns=cols, show="headings", height=8)
        for c, t, w, anc in (("num", "序号", 60, "center"), ("video", "视频", 260, "w"),
                             ("cover", "配到的封面", 220, "w"), ("state", "状态", 160, "w")):
            self.tree_cv.heading(c, text=t, anchor=anc)
            self.tree_cv.column(c, width=int(w * DPI_SCALE), anchor=anc,
                                stretch=(c == "video"))
        vs = ttk.Scrollbar(wrap, orient="vertical", command=self.tree_cv.yview,
                           style="Vertical.TScrollbar")
        self.tree_cv.configure(yscrollcommand=vs.set)
        self.tree_cv.pack(side="left", fill="both", expand=True)
        vs.pack(side="left", fill="y")
        self.tree_cv.tag_configure("ok", foreground=C["ok"])
        self.tree_cv.tag_configure("bad", foreground=C["err"])
        self.tree_cv.tag_configure("warn", foreground=C["warn"])

        # 配不上的时候，问题和下一步就写在列表底下，不用去日志里翻
        self.lbl_cv_trouble = tk.Label(f3, text="", bg=C["warn_bg"], fg=C["warn"],
                                       font=ui_font(F["small"]), anchor="w",
                                       justify="left", padx=10, pady=6,
                                       wraplength=int(880 * DPI_SCALE))

        r = tk.Frame(f3, bg=C["card"]); r.pack(fill="x", padx=SP["card"], pady=(0, SP["card"]))
        self.btn_cv_go = FlatButton(r, "开始处理", kind="normal", command=self._cv_start)
        self.btn_cv_go.pack(side="left")
        self.btn_cv_go.config(state="disabled")
        self.btn_cv_cancel = FlatButton(r, "中止", kind="danger", command=self.on_cancel)
        self.btn_cv_cancel.pack(side="left", padx=(8, 14))
        self.btn_cv_cancel.config(state="disabled")
        self.lbl_cv_prog = tk.Label(r, text="", bg=C["card"], fg=C["text2"],
                                    font=ui_font(F["small"]), width=10, anchor="e")
        self.lbl_cv_prog.pack(side="right")
        self.pbar_cv = ttk.Progressbar(r, mode="determinate",
                                       style="Bar.Horizontal.TProgressbar")
        self.pbar_cv.pack(side="left", fill="x", expand=True, padx=(0, 10), pady=(6, 0))

        # 本页的日志
        lg = tk.Frame(page, bg=C["log_bg"], highlightthickness=1,
                      highlightbackground=C["line"])
        lg.pack(fill="x", padx=SP["page"], pady=(SP["gap"], SP["page"]))
        b2 = tk.Frame(lg, bg=C["log_bg"]); b2.pack(fill="x", padx=10, pady=(8, 4))
        tk.Label(b2, text="日志", bg=C["log_bg"], fg="#8A93A0",
                 font=ui_font(F["small"], "bold")).pack(side="left")
        for cap, cmd in (("清空", self._log_clear), ("复制全部", self._log_copy)):
            lb = tk.Label(b2, text=cap, bg=C["log_bg"], fg="#7E8896",
                          font=ui_font(F["small"]), cursor="hand2", padx=6)
            lb.pack(side="right")
            lb.bind("<Button-1>", lambda _e, c=cmd: c())
        w2 = tk.Frame(lg, bg=C["log_bg"]); w2.pack(fill="x", padx=10, pady=(0, 10))
        self.txt_cv = tk.Text(w2, height=5, width=28, wrap="none", bg=C["log_bg"],
                              fg=C["log_fg"], relief="flat", padx=6, pady=4,
                              font=("Consolas", -max(9, int(round(F["mono"] * DPI_SCALE)))),
                              highlightthickness=0)
        s2 = ttk.Scrollbar(w2, orient="vertical", command=self.txt_cv.yview,
                           style="Vertical.TScrollbar")
        self.txt_cv.configure(yscrollcommand=s2.set, state="disabled")
        self.txt_cv.pack(side="left", fill="both", expand=True)
        s2.pack(side="left", fill="y")
        for t, col in (("bad", "#FF8A80"), ("warn", "#FFCC80"), ("good", "#9BE7A6")):
            self.txt_cv.tag_configure(t, foreground=col)
        self.log_views.append(self.txt_cv)

        self.cv_plan = []
        self._cv_op_changed()

    def _cv_op_changed(self):
        add = self.var_cv_op.get() == "add"
        if add:
            # 插回「输出文件夹」之前，保持 视频 / 封面 / 输出 的顺序
            self.row_cover.pack(fill="x", padx=SP["card"], pady=(0, SP["row"]),
                                before=self.row_out)
            self.row_fit.pack(side="left")
            self.lbl_cv_hint.config(
                text="把封面图接在片头。视频和封面按序号一一配对，"
                     "1 / 01 / 001 算同一集（按数值比，不按文字比）")
        else:
            self.row_cover.pack_forget()
            self.row_fit.pack_forget()
            self.lbl_cv_hint.config(
                text="从片头去掉指定帧数。用的就是上面那个「封面帧数」，"
                     "加的时候填几，去的时候就填几")
        self._cv_update_secs()

    def _cv_update_secs(self):
        try:
            n = int(self.var_cv_frames.get())
        except ValueError:
            self.lbl_cv_secs.config(text="要填整数")
            return
        self.lbl_cv_secs.config(
            text=f"帧　（24fps 约 {n / 24:.2f} 秒，30fps 约 {n / 30:.2f} 秒）")

    def _cv_pick_v(self):
        d = choose_folder(self, title="选择视频文件夹", initialdir=self.var_cv_vdir.get())
        if d:
            self.var_cv_vdir.set(os.path.normpath(d))

    def _cv_pick_c(self):
        d = choose_folder(self, title="选择封面文件夹", initialdir=self.var_cv_cdir.get())
        if d:
            self.var_cv_cdir.set(os.path.normpath(d))

    def _cv_pick_o(self):
        d = choose_folder(self, title="选择输出文件夹", initialdir=self.var_cv_odir.get(),
                          allow_create=True)
        if d:
            self.var_cv_odir.set(os.path.normpath(d))

    def _cv_num(self, stem):
        """取出用于配对的序号。返回 int 或 None。

        必须按数值比，不能按字符串比：EP1 和 封面01 是同一集，
        字符串上却对不上。
        """
        pick = self._pick_number(stem, self.var_cv_which.get(),
                                 self.var_cv_marker.get())
        if pick is None:
            return None
        try:
            return int(pick)
        except ValueError:
            return None

    def _num_trouble_hint(self, n_bad, which, marker):
        """有文件取不到号时，告诉用户下一步能干什么，而不是只说「没有编号」。"""
        if which == self.WHICH_MARK:
            m = marker.strip() or "EP"
            return ("有 %d 个文件名里没有「%s」编号。三条路：① 去「批量改名」页用"
                    "「换名保号」把它们统一成 %s 这种；② 标记框里补上别的写法"
                    "（多个用逗号隔开，如 %s,第）；③ 把「序号取」改成"
                    "「%s」（注意这样会被清晰度、版本号带偏）。"
                    % (n_bad, m, self.NAME_RULE, m, self.WHICH_LAST))
        return ("有 %d 个文件名里一个数字都没有。去「批量改名」页把它们统一成 %s 这种，"
                "配对才有依据。" % (n_bad, self.NAME_RULE))

    def _no_num_hint(self, which, marker):
        """没取到号时的说法要跟着口径走，不然用户看不懂为什么「明明有数字」。"""
        if which == self.WHICH_MARK:
            return "文件名里没有 %s 编号" % (marker.strip() or "标记")
        return "文件名里没有数字"

    def _cv_mark_state(self):
        """只有「标记后的数字」这一档需要填标记，其余档位把输入框灰掉。"""
        try:
            on = self.var_cv_which.get() == self.WHICH_MARK
            self.ent_cv_marker.config(state="normal" if on else "disabled")
            self.lbl_cv_rule.config(
                text=self.NAME_TIPS if on else
                "当前口径是「%s」：只从文件名里的数字挑，"
                "遇到 EP01_1080p 这种会取到 1080。拿不准就用「%s」。"
                % (self.var_cv_which.get(), self.WHICH_MARK))
        except Exception:
            pass

    def _cv_key(self):
        """决定这份配对计划还算不算数的那些输入。

        规格统一页有 scan_key 这道闸，封面页原来没有：预览完再把「加封面」
        切成「去封面」、或者改掉帧数/文件夹，点开始会拿旧计划按新参数跑 ——
        add→del 这个方向尤其安静，界面上一点征兆都没有。
        """
        return (self.var_cv_op.get(), self.var_cv_frames.get().strip(),
                self.var_cv_vdir.get().strip(), self.var_cv_cdir.get().strip(),
                self.var_cv_which.get(), self.var_cv_marker.get().strip(),
                bool(self.var_cv_recur.get()))

    def _cv_preview(self):
        vdir = self.var_cv_vdir.get().strip()
        if not vdir or not os.path.isdir(vdir):
            messagebox.showwarning("提示", "请先选视频文件夹。")
            return
        try:
            frames = int(self.var_cv_frames.get())
            if not (1 <= frames <= 3000):
                raise ValueError
        except ValueError:
            messagebox.showerror("封面帧数不对", "填 1 到 3000 之间的整数。")
            return
        adding = self.var_cv_op.get() == "add"
        cover_nonum = []          # 封面里取不到序号的，要报出来

        root = Path(vdir)
        vids = sorted((p for p in (root.rglob("*") if self.var_cv_recur.get()
                                   else root.iterdir())
                       if p.is_file() and p.suffix.lower() in VIDEO_EXTS),
                      key=lambda p: self.natural_key(p.name))
        if not vids:
            messagebox.showinfo("没有视频", "这个文件夹里没有视频文件。")
            return

        self.cv_source_paths = {p.resolve() for p in vids}
        covers = {}
        dup_cover = {}
        if adding:
            cdir = self.var_cv_cdir.get().strip()
            if not cdir or not os.path.isdir(cdir):
                messagebox.showwarning("提示", "加封面要选封面文件夹。")
                return
            croot = Path(cdir)
            for p in sorted((q for q in (croot.rglob("*") if self.var_cv_recur.get()
                                         else croot.iterdir())
                             if q.is_file() and q.suffix.lower() in self.IMG_EXTS),
                            key=lambda q: self.natural_key(q.name)):
                n = self._cv_num(p.stem)
                if n is None:
                    # 不能默默跳过：封面命名不合规是「全都配不上」最常见的原因
                    cover_nonum.append(p.name)
                    continue
                if n in covers:
                    dup_cover.setdefault(n, [covers[n].name]).append(p.name)
                else:
                    covers[n] = p

        self.tree_cv.delete(*self.tree_cv.get_children())
        self.cv_plan.clear()
        n_cover_total = len(covers) + len(dup_cover) + len(cover_nonum)
        n_ok = n_miss = n_bad = 0
        seen_v = {}
        for v in vids:
            num = self._cv_num(v.stem)
            num_txt = "—" if num is None else str(num)
            if num is None:
                self.tree_cv.insert("", "end", tags=("bad",),
                                    values=(num_txt, v.name, "", self._no_num_hint(
                                        self.var_cv_which.get(),
                                        self.var_cv_marker.get())))
                n_bad += 1
                continue
            if num in seen_v:
                self.tree_cv.insert("", "end", tags=("bad",),
                                    values=(num_txt, v.name, "",
                                            f"和 {seen_v[num]} 序号重复"))
                n_bad += 1
                continue
            seen_v[num] = v.name

            if not adding:
                self.tree_cv.insert("", "end", tags=("ok",),
                                    values=(num_txt, v.name, "—",
                                            f"去掉开头 {frames} 帧"))
                self.cv_plan.append({"video": v, "cover": None, "num": num})
                n_ok += 1
                continue

            if num in dup_cover:
                self.tree_cv.insert("", "end", tags=("bad",),
                                    values=(num_txt, v.name,
                                            " / ".join(dup_cover[num]),
                                            "有多张封面同号，先处理掉"))
                n_bad += 1
            elif num in covers:
                self.tree_cv.insert("", "end", tags=("ok",),
                                    values=(num_txt, v.name, covers[num].name, "已配对"))
                self.cv_plan.append({"video": v, "cover": covers[num], "num": num})
                n_ok += 1
            else:
                self.tree_cv.insert("", "end", tags=("warn",),
                                    values=(num_txt, v.name, "", "没找到同号封面"))
                n_miss += 1

        parts = [f"共 {len(vids)} 个视频", f"{n_ok} 个可处理"]
        if n_miss:
            parts.append(f"{n_miss} 个没配上封面")
        if n_bad:
            parts.append(f"{n_bad} 个有问题")
        self.cv_key = self._cv_key()
        if adding and n_cover_total:
            parts.append(f"封面 {n_cover_total} 张")
        self.lbl_cv_stat.config(text=" · ".join(parts),
                                fg=C["err"] if n_bad else
                                (C["warn"] if n_miss else C["text2"]))

        which, marker = self.var_cv_which.get(), self.var_cv_marker.get()
        tips = []
        if n_bad:
            no_num = sum(1 for i in self.tree_cv.get_children()
                         if "没有" in str(self.tree_cv.item(i, "values")[3]))
            if no_num:
                tips.append("视频：" + self._num_trouble_hint(no_num, which, marker))
        if cover_nonum:
            tips.append("封面：%s 例：%s"
                        % (self._num_trouble_hint(len(cover_nonum), which, marker),
                           "、".join(cover_nonum[:3])))
        if tips:
            self.lbl_cv_trouble.config(text="\n".join(tips))
            self.lbl_cv_trouble.pack(fill="x", padx=SP["card"], pady=(0, SP["row"]),
                                     before=self.btn_cv_go.master)
        else:
            self.lbl_cv_trouble.pack_forget()
        self.btn_cv_go.config(state="normal" if n_ok else "disabled")
        self.btn_cv_go.set_kind("primary" if n_ok else "normal")
        self.btn_cv_prev.set_kind("normal" if n_ok else "primary")

    def _cv_out_dir(self):
        out = self.var_cv_odir.get().strip()
        if out:
            return Path(out)
        v = Path(self.var_cv_vdir.get().strip())
        tail = "_带封面" if self.var_cv_op.get() == "add" else "_去封面"
        return v.parent / (v.name + tail)

    def _cv_start(self):
        if self.worker and self.worker.is_alive():
            return
        if not self.cv_plan:
            return
        if getattr(self, "cv_key", None) != self._cv_key():
            messagebox.showwarning("设置已变", "配对之后设置改过了，请先重新「配对预览」。")
            self.cv_plan.clear()
            self.btn_cv_go.config(state="disabled")
            self.btn_cv_go.set_kind("normal")
            self.btn_cv_prev.set_kind("primary")
            self.lbl_cv_stat.config(text="设置改过了，请重新配对", fg=C["warn"])
            return
        # 帧数要在置忙之前解析。原来是在 _set_busy(True) 之后才 int()，
        # 非法值直接抛异常、线程根本没起来，busy 却再也清不掉 —— 界面永久卡死。
        try:
            cv_frames = int(self.var_cv_frames.get())
            if not (1 <= cv_frames <= 3000):
                raise ValueError
        except ValueError:
            messagebox.showerror("封面帧数不对", "填 1 到 3000 之间的整数。")
            return
        out_dir = self._cv_out_dir()
        try:
            if out_dir.resolve() == Path(self.var_cv_vdir.get()).resolve():
                messagebox.showerror("输出目录", "输出目录不能和视频目录相同。")
                return
            if self.var_cv_over.get():
                for item in self.cv_plan:
                    dest = out_dir / item["video"].with_suffix(".mp4").name
                    if dest.resolve() in self.cv_source_paths:
                        messagebox.showerror("输出与原片重合", f"将覆盖原始视频，请更换输出文件夹。\n{dest}")
                        return
            out_dir.mkdir(parents=True, exist_ok=True)
        except Exception as e:
            messagebox.showerror("输出目录", f"建不了输出目录：{e}")
            return
        if not self._collect_config_from_ui():
            return
        self.cancel_flag.clear()
        self._set_busy(True)
        snap = dict(self.cfg)
        snap["cv_frames"] = cv_frames
        snap["cv_op"] = self.var_cv_op.get()
        snap["cv_fit"] = self.var_cv_fit.get()
        snap["cv_quality"] = self.var_cv_quality.get()
        snap["cv_over"] = self.var_cv_over.get()
        self.worker = threading.Thread(
            target=self._cv_thread, args=(list(self.cv_plan), out_dir, snap), daemon=True)
        self.worker.start()

    def _cv_thread(self, plan, out_dir, cfg):
        self.msgq.put(("busy", True))
        ok = fail = skipped = 0
        adding = cfg["cv_op"] == "add"
        try:
            self.log("")
            self.log(f"===== {'加封面' if adding else '去封面'}："
                     f"{len(plan)} 个 -> {out_dir.resolve()} =====")
            self.msgq.put(("cv_progress", (0, len(plan))))
            for i, pl in enumerate(plan, 1):
                if self.cancel_flag.is_set():
                    self.log("[中止] 已停止，剩余文件未处理。")
                    break
                v = pl["video"]
                dest = out_dir / (v.stem + ".mp4")
                if dest.exists() and not cfg.get("cv_over"):
                    # 默认不覆盖：这一页的产出目录常常就是上一轮的产出目录，
                    # 静默盖掉等于把上一轮的成品无声无息换掉
                    skipped += 1
                    self.log(f"[{i}/{len(plan)}] {v.name}  [已存在] 输出目录里已经有"
                             f"同名文件，跳过（要覆盖就勾上「输出已存在时覆盖」）")
                    self.msgq.put(("cv_progress", (i, len(plan))))
                    continue
                try:
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    if self._cv_one(pl, dest, cfg, i, len(plan)):
                        ok += 1
                    elif not self.cancel_flag.is_set():
                        fail += 1
                except Exception as e:
                    if not self.cancel_flag.is_set():
                        fail += 1
                        self.log(f"  [失败] {v.name}：{type(e).__name__}: {e}")
                self.msgq.put(("cv_progress", (i, len(plan))))
        except Exception as e:
            self.log(f"[错误] 处理失败：{type(e).__name__}: {e}")
        finally:
            tail = "已中止" if self.cancel_flag.is_set() else "完成"
            self.log(f"===== {'加封面' if adding else '去封面'} {tail}："
                     f"成功 {ok} / 失败 {fail}"
                     + (f" / 跳过 {skipped}（输出已存在）" if skipped else "")
                     + " =====")
            self.log(f"输出目录：{out_dir.resolve()}")
            self.msgq.put(("busy", False))

    # ---------- 加/去封面：先试无损，不行再整条重编码 ----------

    # 无损路径只覆盖这两种编码；vp9/av1/prores 之类直接走重编码
    CV_VENC = {"h264": "libx264", "hevc": "libx265"}
    CV_AENC = {"aac": "aac", "mp3": "libmp3lame", "ac3": "ac3", "eac3": "eac3",
               "opus": "libopus", "vorbis": "libvorbis"}
    X264_PROFILE = {"baseline": "baseline", "constrained baseline": "baseline",
                    "main": "main", "high": "high", "high 10": "high10",
                    "high 4:2:2": "high422", "high 4:4:4 predictive": "high444"}
    X265_PROFILE = {"main": "main", "main 10": "main10", "main 12": "main12"}
    CV_PROBE = ("stream=index,codec_type,codec_name,profile,level,pix_fmt,width,height,"
                "r_frame_rate,time_base,bit_rate,sample_rate,channels,channel_layout,"
                "color_range,color_space,color_transfer,color_primaries"
                ":stream_disposition=attached_pic:format=bit_rate,duration")

    @staticmethod
    def _rate(text, default=0.0):
        t = str(text or "").strip()
        try:
            if "/" in t:
                a, b = t.split("/")
                return float(a) / float(b) if float(b) else default
            return float(t)
        except (ValueError, ZeroDivisionError):
            return default

    def _cv_tmp(self, dest, tag):
        """中间文件也用 .vn-<pid>-<序号>.part 这套命名，好让残骸回收认得出来。"""
        self._cv_seq = getattr(self, "_cv_seq", 0) + 1
        return dest.with_name("%s.%s.vn-%d-%d.part"
                              % (dest.stem[:80], tag, os.getpid(), self._cv_seq))

    def _cv_srcparams(self, path, metadata=None):
        """把原片的编码参数原样读出来。

        无损拼接成立的前提是两段的解码参数完全一致：编码器、profile、level、
        像素格式、色彩标记、分辨率、帧率、时间基。mp4 的解码配置取自第一段，
        差一项就可能让播放器拿封面的参数去解正片，画面当场花掉。
        """
        if metadata is None:
            try:
                metadata = read_probe_metadata(path, ffprobe=self.ffprobe, entries=self.CV_PROBE,
                                               cancel_event=self.cancel_flag, timeout=60)
            except (OSError, subprocess.SubprocessError, ValueError):
                return None
        streams = metadata.get("streams") or []
        vids = [x for x in streams if x.get("codec_type") == "video"
                and not (x.get("disposition") or {}).get("attached_pic")]
        auds = [x for x in streams if x.get("codec_type") == "audio"]
        if len(vids) != 1:
            return None
        v, fmt = vids[0], (metadata.get("format") or {})

        def num(x, d=0):
            try:
                return int(x)
            except (TypeError, ValueError):
                return d

        tb = (v.get("time_base") or "1/12800").split("/")
        a0 = auds[0] if auds else {}
        return {
            "vcodec": (v.get("codec_name") or "").lower(),
            "profile": (v.get("profile") or "").strip(),
            "level": num(v.get("level")),
            "pix_fmt": (v.get("pix_fmt") or "").strip(),
            "w": num(v.get("width")), "h": num(v.get("height")),
            "rfr": (v.get("r_frame_rate") or "").strip(),
            "timescale": num(tb[-1], 12800),
            "vbitrate": num(v.get("bit_rate")),
            "color_range": (v.get("color_range") or "").strip(),
            "color_space": (v.get("color_space") or "").strip(),
            "color_trc": (v.get("color_transfer") or "").strip(),
            "color_prim": (v.get("color_primaries") or "").strip(),
            # 1 条视频 + 最多 1 条音频以外还有别的流（时间码/数据/字幕）时，
            # concat 会因为「两段流数量对不上」直接打不开
            "extra": len(streams) - len(vids) - len(auds),
            "naud": len(auds),
            "acodec": (a0.get("codec_name") or "").lower(),
            "arate": num(a0.get("sample_rate"), 48000),
            "ach": num(a0.get("channels"), 2),
            "alayout": (a0.get("channel_layout") or "").strip(),
            "abitrate": num(a0.get("bit_rate")),
            "fmt_bitrate": num(fmt.get("bit_rate")),
        }

    def _cv_why_not_lossless(self, sp, info):
        """返回空串表示可以走无损，否则是不能走的原因（要写进日志给用户看）。"""
        if sp is None:
            return "读不出编码参数"
        if sp["vcodec"] not in self.CV_VENC:
            return "编码是 %s" % (sp["vcodec"] or "未知")
        if sp["extra"] > 0 or sp["naud"] > 1:
            return "含多余的流（多音轨/字幕/时间码）"
        if sp["naud"] == 1 and sp["acodec"] not in self.CV_AENC:
            return "音频是 %s" % (sp["acodec"] or "未知")
        if info["rotation"] % 360 != 0:
            return "带旋转标记"
        if not info["square"]:
            return "非方形像素"
        if sp["w"] <= 0 or sp["h"] <= 0 or self._rate(sp["rfr"]) <= 0:
            return "尺寸或帧率读不出"
        return ""

    def _cv_desc(self, sp):
        lv = ("@%.1f" % (sp["level"] / 10.0)) if sp["vcodec"] == "h264" and sp["level"] else ""
        kb = sp["vbitrate"] or max(0, sp["fmt_bitrate"] - sp["abitrate"])
        return "%s %s%s %s%s" % (sp["vcodec"], sp["profile"] or "-", lv,
                                 sp["pix_fmt"] or "-",
                                 (" %dkbps" % (kb // 1000)) if kb else "")

    def _cv_cover_args(self, sp, cover, frames, fit, out):
        """按原片参数编封面片段——这里每一项都是为了和原片对齐，不是随手写的默认值。"""
        w, h = sp["w"], sp["h"]
        fitv = ("scale=%d:%d:force_original_aspect_ratio=decrease:force_divisible_by=2,"
                "pad=%d:%d:(ow-iw)/2:(oh-ih)/2:color=black" % (w, h, w, h)
                if fit == "pad" else
                "scale=%d:%d:force_original_aspect_ratio=increase:force_divisible_by=2,"
                "crop=%d:%d" % (w, h, w, h))
        pix = sp["pix_fmt"] or "yuv420p"
        rng = sp["color_range"] if sp["color_range"] in ("tv", "pc") else "tv"
        # jpg/png 进来是全范围(yuvj)，不显式转到原片的范围，封面会比正片亮一截
        vf = "%s,setsar=1,scale=out_range=%s,format=%s" % (fitv, rng, pix)
        fps = self._rate(sp["rfr"]) or 25.0
        dur = frames / fps
        has_a = sp["naud"] == 1
        a = [self.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
             "-loop", "1", "-framerate", sp["rfr"], "-i", str(cover)]
        if has_a:
            lay = sp["alayout"] or ("stereo" if sp["ach"] == 2 else "mono")
            a += ["-f", "lavfi", "-t", "%.6f" % dur,
                  "-i", "anullsrc=channel_layout=%s:sample_rate=%d" % (lay, sp["arate"])]
        a += ["-map", "0:v:0"] + (["-map", "1:a:0"] if has_a else [])
        # 封面就几帧，crf 16 的代价是几 KB，换来一张几乎无损的静图
        a += ["-vf", vf, "-frames:v", str(frames), "-c:v", self.CV_VENC[sp["vcodec"]],
              "-preset", "medium", "-crf", "16", "-pix_fmt", pix]
        prof = (self.X264_PROFILE if sp["vcodec"] == "h264"
                else self.X265_PROFILE).get(sp["profile"].lower(), "")
        if prof:
            a += ["-profile:v", prof]
        # level 只对 h264 直传：ffprobe 给 hevc 的是 general_level_idc（level×30），
        # 原样塞给 libx265 会被当成非法值
        if sp["vcodec"] == "h264" and sp["level"] > 0:
            a += ["-level", str(sp["level"])]
        for opt, val in (("-color_range", rng), ("-colorspace", sp["color_space"]),
                         ("-color_trc", sp["color_trc"]),
                         ("-color_primaries", sp["color_prim"])):
            if val and val.lower() not in ("unknown", "reserved", "n/a", ""):
                a += [opt, val]
        if sp["vcodec"] == "hevc":
            a += ["-tag:v", "hvc1"]
        a += ["-video_track_timescale", str(sp["timescale"] or 12800)]
        if has_a:
            a += ["-c:a", self.CV_AENC[sp["acodec"]],
                  "-ar", str(sp["arate"]), "-ac", str(sp["ach"])]
            if sp["abitrate"] > 0:
                a += ["-b:a", "%dk" % max(32, sp["abitrate"] // 1000)]
        a += ["-movflags", "+faststart", "-f", "mp4", str(out)]
        return a

    def _cv_head_ok(self, path, seconds=3.0):
        """只解开头几秒。封面和原片的解码参数对不上，花屏就出在这个接缝上。"""
        rc, err = self._run_killable(
            [self.ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", str(path),
             "-map", "0:v:0", "-t", "%.2f" % seconds, "-f", "null", "-"])
        if rc != 0:
            return "开头解不出来"
        dmg = decode_damage(err)
        return ("开头解码报错：%s" % dmg) if dmg else ""

    def _cv_add_lossless(self, pl, dest, cfg, sp, frames):
        """只编封面那几帧，原片一个比特都不动，用 concat 直接拼上去。

        校验两件事，任一不过就回退重编码：帧数正好多 frames、接缝处能正常解码。
        """
        v = pl["video"]
        st, _, src_pkts = self._video_stats(v)
        if st != "ok" or not src_pkts:
            return False, "原片帧数读不出"
        clip = self._cv_tmp(dest, "cover")
        lst = self._cv_tmp(dest, "list")
        try:
            rc, _ = self._run_killable(
                self._cv_cover_args(sp, pl["cover"], frames, cfg["cv_fit"], clip),
                watch=clip)
            if rc != 0 or not clip.exists():
                return False, "封面片段编不出来"

            def q(p):
                return str(Path(p).resolve()).replace("'", "'\\''")

            lst.write_text("file '%s'\nfile '%s'\n" % (q(clip), q(v)), encoding="utf-8")
            reason = "拼接失败"

            def produce(tmp):
                nonlocal reason
                rc2, e2 = self._run_killable(
                    [self.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                     "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy",
                     "-movflags", "+faststart", "-f", "mp4", str(tmp)], watch=tmp)
                if rc2 != 0 or decode_damage(e2):
                    return False
                # 先验临时文件。中止或校验失败时，已有成品仍在原来的位置。
                st2, _, out_pkts = self._video_stats(tmp)
                if st2 != "ok" or out_pkts is None:
                    reason = "产出读不出"
                    return False
                if out_pkts != src_pkts + frames:
                    reason = "帧数 %d，应为 %d" % (out_pkts, src_pkts + frames)
                    return False
                reason = self._cv_head_ok(tmp)
                return not reason and not self.cancel_flag.is_set()

            good, rn_err = atomic_write(dest, produce)
            return good, "" if good else (rn_err or reason)
        finally:
            for p in (clip, lst):
                try:
                    if p.exists():
                        p.unlink()
                except OSError:
                    pass

    def _cv_cut_point(self, video, vindex, frames):
        """取第一帧保留画面的显示时间。FFmpeg 默认以容器起点为零。"""
        # 解码少量额外的包以消化 B 帧重排，按显示帧取号，避免用平均帧率推算。
        rc, out = self._run_killable(
            [self.ffprobe, "-v", "error", "-select_streams", str(vindex),
             "-read_intervals", f"%+#{frames + 18}",
             "-show_entries", "frame=key_frame,best_effort_timestamp_time:format=start_time",
             "-of", "csv=p=0", str(video)],
            capture=True)
        rows = [row for row in out.splitlines() if row.strip()]
        if rc != 0 or len(out) >= 65536 or len(rows) < frames + 2:
            return None
        try:
            key, pts, *_ = rows[frames].split(b",")
            start = float(rows[-1]) if rows[-1] != b"N/A" else 0.0
            cut = float(pts) - start
        except ValueError:
            return None
        if key not in (b"0", b"1") or not math.isfinite(cut) or cut < 0:
            return None
        return cut, key == b"1"

    def _cv_del_lossless(self, v, dest, cut_point, frames):
        """直接复制要求切点为关键帧，完成后复核包数。"""
        if cut_point is None:
            return False, "读不出开头帧时间"
        cut_t, is_key = cut_point
        if not is_key:
            return False, "第 %d 帧不是关键帧" % (frames + 1)
        st, _, src_pkts = self._video_stats(v)
        if st != "ok" or not src_pkts:
            return False, "原片帧数读不出"

        reason = "切除失败"
        def produce(tmp):
            nonlocal reason
            rc2, e2 = self._run_killable(
                [self.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                 "-ss", "%.6f" % cut_t, "-i", str(v), "-c", "copy",
                 "-avoid_negative_ts", "make_zero",
                 "-movflags", "+faststart", "-f", "mp4", str(tmp)], watch=tmp)
            if rc2 != 0 or decode_damage(e2):
                return False
            st2, _, out_pkts = self._video_stats(tmp)
            if st2 != "ok" or out_pkts is None:
                reason = "产出读不出"
                return False
            if out_pkts != src_pkts - frames:
                reason = "帧数 %d，应为 %d" % (out_pkts, src_pkts - frames)
                return False
            return not self.cancel_flag.is_set()

        good, rn_err = atomic_write(dest, produce)
        return good, "" if good else (rn_err or reason)

    def _cv_one(self, pl, dest, cfg, idx, total):
        v = pl["video"]
        # 一次读取主画面与封面编码参数。旧探针遇到不支持的组合时保留分开读取。
        metadata = self._probe_metadata(v, self.cancel_flag, extra_entries=self.CV_PROBE +
                                        ":stream_tags=rotate")
        info = self._video_info(metadata) if metadata is not None else self._probe(v, self.cancel_flag)
        if info is None:
            self.log("[%d/%d] %s  读不出视频流，跳过" % (idx, total, v.name))
            return False
        w, h, fps = info["w"], info["h"], max(info["fps"], 1.0)
        frames = cfg["cv_frames"]
        adding = cfg["cv_op"] == "add"
        dur = frames / fps
        what = ("加 %d 帧封面（%.2f 秒）" % (frames, dur) if adding
                else "去掉开头 %d 帧" % frames)
        self.log("[%d/%d] %s  %dx%d @%.4gfps  %s" % (idx, total, v.name, w, h, fps, what))

        sp = self._cv_srcparams(v, metadata)
        cut_point = None
        if cfg.get("cv_quality", "lossless") == "lossless":
            why = self._cv_why_not_lossless(sp, info)
            if why:
                self.log("      无损模式用不了（%s），改为整条重编码" % why)
            else:
                if adding:
                    self.log("      原片 %s → 封面按同参数编码，原片直接拷贝" % self._cv_desc(sp))
                    ok, why2 = self._cv_add_lossless(pl, dest, cfg, sp, frames)
                else:
                    self.log("      正在检查去封面的切点，关键帧可以直接复制视频")
                    cut_point = self._cv_cut_point(v, info["vindex"], frames)
                    ok, why2 = self._cv_del_lossless(v, dest, cut_point, frames)
                if ok:
                    self.log("      OK  无损完成，原片未重编码  %.1f MB"
                             % (dest.stat().st_size / 1048576))
                    return True
                if self.cancel_flag.is_set():
                    return False
                self.log("      无损没通过校验（%s），改为整条重编码" % why2)
        return self._cv_reencode(pl, dest, cfg, info, sp, frames, adding, cut_point)

    def _cv_reencode(self, pl, dest, cfg, info, sp, frames, adding, cut_point=None):
        """兜底路径：整条重编码。码率照着原片来，别把高码率的源压下去。"""
        v = pl["video"]
        w, h, fps = info["w"], info["h"], max(info["fps"], 1.0)
        has_audio = bool(info["acodecs"])
        dur = frames / fps

        est = (w * h * fps * BPP / 1000.0 * (0.7 if cfg["codec"] == "h265" else 1.0)
               * cfg["bitrate_scale"])
        src_kbps = 0.0
        if sp:
            src_kbps = (sp["vbitrate"] or max(0, sp["fmt_bitrate"] - sp["abitrate"])) / 1000.0
        kbps = max(200, min(int(round(max(est, src_kbps * 1.1))), self.MAX_KBPS))
        use_nv = (cfg["use_nvenc"] and self.nvenc_ok.get(cfg["codec"], False)
                  and self.nvenc_backend.get(cfg["codec"]) is not None)
        nv_enc = "hevc_nvenc" if cfg["codec"] == "h265" else "h264_nvenc"
        nv_common = (["-profile:v", "main", "-tag:v", "hvc1"]
                     if cfg["codec"] == "h265" else ["-profile:v", "high"])
        nv_hq_args = ["-c:v", nv_enc, "-preset", "p6", "-tune", "hq", "-rc", "vbr",
                      "-cq", "19", "-b:v", "%dk" % kbps,
                      "-maxrate", "%dk" % int(kbps * 1.5),
                      "-bufsize", "%dk" % (kbps * 2), "-bf", "3"] + nv_common
        nv_safe_args = ["-c:v", nv_enc, "-preset", "p4", "-rc", "vbr",
                        "-cq", "19", "-b:v", "%dk" % kbps,
                        "-maxrate", "%dk" % int(kbps * 1.5),
                        "-bufsize", "%dk" % (kbps * 2), "-bf", "0"] + nv_common
        cpu_enc = "libx265" if cfg["codec"] == "h265" else "libx264"
        preset = "medium" if cfg.get("cpu_preset") == "slow" else "veryfast"
        cpu_enc_args = ["-c:v", cpu_enc, "-preset", preset, "-crf", "19"]
        cpu_enc_args += (["-tag:v", "hvc1"] if cfg["codec"] == "h265"
                         else ["-profile:v", "high"])

        if adding:
            fitv = ("scale=%d:%d:force_original_aspect_ratio=decrease:"
                    "force_divisible_by=2,pad=%d:%d:(ow-iw)/2:(oh-ih)/2:color=black"
                    % (w, h, w, h)) if cfg["cv_fit"] == "pad" else (
                "scale=%d:%d:force_original_aspect_ratio=increase:"
                "force_divisible_by=2,crop=%d:%d" % (w, h, w, h))
            fc = ("[0:v]%s,setsar=1,format=yuv420p,fps=%s[cv];"
                  "[1:%d]scale=%d:%d,setsar=1,format=yuv420p,fps=%s[mv];"
                  "[cv][mv]concat=n=2:v=1:a=0[outv]" % (fitv, fps, info["vindex"], w, h, fps))
            in_args = ["-loop", "1", "-framerate", "%s" % fps, "-t", "%.4f" % dur,
                       "-i", str(pl["cover"]), "-i", str(v)]
            if has_audio:
                fc += (";anullsrc=channel_layout=stereo:sample_rate=48000,"
                       "atrim=0:%.4f,asetpts=PTS-STARTPTS[ca];"
                       "[1:a]aformat=channel_layouts=stereo:sample_rates=48000,"
                       "asetpts=PTS-STARTPTS[ma];[ca][ma]concat=n=2:v=0:a=1[outa]" % dur)
                maps = ["-map", "[outv]", "-map", "[outa]"]
            else:
                fc += ";anullsrc=channel_layout=stereo:sample_rate=48000[outa]"
                maps = ["-map", "[outv]", "-map", "[outa]", "-shortest"]
        else:
            fc = (f"[0:{info['vindex']}]trim=start_frame={frames},setpts=PTS-STARTPTS,"
                  "setsar=1,format=yuv420p[outv]")
            in_args = ["-i", str(v)]
            if has_audio:
                if cut_point is None:
                    cut_point = self._cv_cut_point(v, info["vindex"], frames)
                if cut_point is None:
                    self.log("      失败（无法确认第一帧保留画面的时间，请核对片长和帧数）")
                    return False
                cut = cut_point[0]
                # 保留音轨相对于画面的延迟，给晚开始的音轨补上开头的静音。
                fc += (f";[0:a:0]atrim=start={cut:.6f},asetpts=PTS-{cut:.6f}/TB,"
                       "aresample=48000:first_pts=0,aformat=channel_layouts=stereo[outa]")
                maps = ["-map", "[outv]", "-map", "[outa]"]
            else:
                maps = ["-map", "[outv]"]

        err_box = {}

        def produce(tmp):
            def make_args(executable, hardware, profile):
                enc_args = ((nv_safe_args if profile == "safe" else nv_hq_args)
                            if hardware else cpu_enc_args)
                return ([executable, "-hide_banner", "-loglevel", "error", "-y"] +
                        in_args + ["-filter_complex", fc] + maps + enc_args +
                        ["-c:a", "aac", "-b:a", "192k", "-ac", "2", "-ar", "48000",
                         "-movflags", "+faststart", "-f", "mp4", str(tmp)])

            rc, err = self._run_encode_with_nvenc_fallback(
                cfg["codec"], use_nv, tmp, make_args,
            )
            if rc != 0:
                lines = err.decode("utf-8", "replace").strip().splitlines()
                err_box["msg"] = "exit %d：%s" % (rc, lines[-1] if lines else "未知错误")
                return False
            dmg = decode_damage(err)
            if dmg:
                err_box["msg"] = "源文件有损坏：%s" % dmg
                return False
            # 核对帧数真的变了，别让「跑完了」当成「做对了」。
            # 判据用源片的实际包数，不用 时长×帧率 去估 —— 估出来误差大到
            # 只能当软提示，而软提示等于坏片照样按成功交付。
            sst, _, spkts = self._video_stats(v, info["vindex"])
            st, _, opkts = self._video_stats(tmp)
            if st != "ok" or not opkts:
                err_box["msg"] = "产出帧数无法校验"
                return False
            want = frames if adding else -frames
            if (sst == "ok" and st == "ok" and spkts and opkts
                    and not info["vfr"]):
                # 变帧率的源经过 fps= 滤镜帧数本来就会变，那种只提示不拦
                delta = opkts - spkts
                if delta != want:
                    err_box["msg"] = "帧数 %d，应为 %d" % (opkts, spkts + want)
                    return False
            elif st == "ok" and opkts and info["duration"] > 0:
                delta = opkts - (info["duration"] * fps)
                if abs(delta - want) > max(3, frames * 0.5):
                    self.log("      注意：帧数变化 %+.0f，预期 %+d" % (delta, want))
            return not self.cancel_flag.is_set()

        good, rename_err = atomic_write(dest, produce)
        if good:
            self.log("      OK  重编码完成  %.1f MB" % (dest.stat().st_size / 1048576))
            return True
        if self.cancel_flag.is_set():
            return False
        self.log("      失败（%s）" % (rename_err or err_box.get("msg", "未知错误")))
        return False

    def _run_encode_with_nvenc_fallback(self, codec, use_nv, tmp, make_args):
        """运行一次编码；NVENC 环境失效时同一文件立即改用 CPU 重试。

        启动探针只能证明“刚才那一帧”可用。驱动重启、远程桌面切换、显存不足
        或并发会话耗尽都可能让正式任务中途失效，所以运行路径还要再兜一层。
        """
        backend = self.nvenc_backend.get(codec) if use_nv else None
        executable = backend.path if backend else self.ffmpeg
        profile = self.nvenc_profile.get(codec, "hq")

        def retry_cpu(note=None):
            if note:
                self.log(note)
            try:
                Path(tmp).unlink()
            except OSError:
                pass
            if self.cancel_flag.is_set():
                return rc, b"cancelled"
            return self._run_killable(make_args(self.ffmpeg, False, "cpu"), watch=tmp)

        rc, err = self._run_killable(make_args(executable, use_nv, profile), watch=tmp)
        failure = classify_nvenc_runtime_failure(err) if use_nv and rc != 0 else None
        if not use_nv or rc == 0 or err in (b"cancelled", b"stalled"):
            return rc, err
        if failure is None:
            if backend and backend.backend_id == "compat":
                return retry_cpu(
                    "      兼容引擎无法处理本素材的解码/滤镜/封装，当前文件改用新版引擎 CPU 重试"
                )
            return rc, err

        label = backend.label if backend else "NVENC 引擎"
        if profile == "hq" and failure.code == "encoder_options":
            self.log(f"      {label}不支持当前高质量参数，改试显卡兼容参数档")
            try:
                Path(tmp).unlink()
            except OSError:
                pass
            rc, err = self._run_killable(make_args(executable, True, "safe"), watch=tmp)
            if rc == 0:
                self.nvenc_profile[codec] = "safe"
                self.log("      显卡兼容参数档可用；后续同格式继续使用显卡")
                return rc, err
            if err in (b"cancelled", b"stalled"):
                return rc, err
            safe_failure = classify_nvenc_runtime_failure(err)
            if safe_failure is None:
                if backend and backend.backend_id == "compat":
                    return retry_cpu(
                        "      兼容引擎的显卡安全档无法处理本素材，当前文件改用新版引擎 CPU 重试"
                    )
                # 新版引擎自身的源解码、滤镜、封装或文件系统错误，换同一
                # 引擎的 CPU 编码通常不会修好。
                return rc, err
            failure = safe_failure

        self.log(f"      {label}运行中失效：{failure.summary}")
        if failure.detail:
            self.log(f"      驱动/编码器原始提示：{failure.detail}")
        self.log("      当前文件自动改用 CPU 重试；本次运行后续同格式也改用 CPU")
        self.nvenc_ok[codec] = False
        self.nvenc_backend[codec] = None
        self._publish_nvenc_state()
        return retry_cpu()

    def _publish_nvenc_state(self):
        """把当前每格式选择汇总到顶部状态；只经消息队列触碰 Tk 控件。"""
        codec_names = {"h264": "H.264", "h265": "H.265"}
        if any(self.nvenc_ok.values()):
            usable = "、".join(codec_names[k] for k, v in self.nvenc_ok.items() if v)
            labels = []
            for codec in ("h264", "h265"):
                backend = self.nvenc_backend.get(codec)
                if backend and backend.label not in labels:
                    labels.append(backend.label)
            engine_text = " / ".join(labels)
            self.msgq.put(("nvenc_state", {
                "text": f"● ffmpeg 已就绪 · 显卡加速可用（{usable}，{engine_text}）",
                "fg": C["ok"], "enabled": True,
            }))
        else:
            self.msgq.put(("nvenc_state", {
                "text": "● ffmpeg 已就绪 · 无显卡加速，用 CPU 编码",
                "fg": C["warn"], "enabled": False,
            }))

    def _detect_nvenc_safe(self):
        try:
            self._detect_nvenc()
        except Exception as exc:
            self.log(f"[环境] 显卡检测异常（{type(exc).__name__}: {exc}），本次改用 CPU")
            self.msgq.put(("nvenc_state", {
                "text": "● ffmpeg 已就绪 · 显卡检测异常，用 CPU 编码",
                "fg": C["warn"], "enabled": False,
            }))

    def _detect_nvenc(self):
        """发布版按内置新版 -> 内置兼容版的顺序，逐格式实际试编一帧。"""
        backends = discover_backends(
            APP_DIR,
            frozen=FROZEN,
            meipass=getattr(sys, "_MEIPASS", None),
        )
        self.gpu_info, gpu_error = query_nvidia_gpus()
        if self.gpu_info:
            for gpu in self.gpu_info:
                self.log(f"[环境] NVIDIA 显卡：{gpu.name} · 驱动 {gpu.driver}")
        elif gpu_error:
            self.log(f"[环境] {gpu_error}")

        self.nvenc_detection = detect_nvenc(backends)
        codec_names = {"h264": "H.264", "h265": "H.265"}
        for codec in ("h264", "h265"):
            selected = self.nvenc_detection.selected.get(codec)
            if selected:
                self.nvenc_ok[codec] = True
                self.nvenc_backend[codec] = selected.backend
                self.nvenc_profile[codec] = selected.args_profile or "hq"
                api = f"，驱动接口 API {selected.driver_api}" if selected.driver_api else ""
                minimum = (f"，该引擎标称最低驱动 {selected.backend.minimum_driver}"
                           if selected.backend.minimum_driver else "")
                profile = "高质量参数档" if selected.args_profile == "hq" else "兼容参数档"
                self.log(f"[环境] {codec_names[codec]} NVENC 实测可用："
                         f"{selected.backend.label} · {profile}{api}{minimum}")
                if selected.hq_failure:
                    self.log(f"       高质量参数不受支持，已自动降为兼容档："
                             f"{selected.hq_failure.summary}")
                earlier = self.nvenc_detection.attempts.get(codec, [])[:-1]
                if earlier:
                    reason = earlier[-1].failure
                    if reason:
                        self.log(f"       已自动避开前一个引擎：{reason.summary}")
            else:
                failure = best_failure(self.nvenc_detection, codec)
                reason = failure.summary if failure else "没有找到可启动的 NVENC 引擎"
                self.log(f"[环境] {codec_names[codec]} NVENC 不可用：{reason}；将用 CPU")
                if failure and failure.detail:
                    self.log(f"       原始提示：{failure.detail}")

        if any(self.nvenc_ok.values()):
            if not all(self.nvenc_ok.values()):
                bad = "、".join(codec_names[k] for k, v in self.nvenc_ok.items() if not v)
                self.log(f"       {bad} 将自动使用 CPU，不影响其他格式")
        else:
            self.log("[环境] 没有可用的 NVENC；不是必须装 Studio 驱动，将自动使用 CPU 编码。")
        self._publish_nvenc_state()

    def _on_preset(self, _e=None):
        name = self.var_preset.get()
        for n, w, h in PRESETS:
            if n == name and w:
                self.var_w.set(str(w))
                self.var_h.set(str(h))
                break
        self._update_ratio_label()
        self._invalidate_scan()

    def _sync_preset_from_size(self):
        try:
            w, h = int(self.var_w.get()), int(self.var_h.get())
        except ValueError:
            return
        for n, pw, ph in PRESETS:
            if pw == w and ph == h:
                self.var_preset.set(n)
                return
        self.var_preset.set("自定义")

    def _update_ratio_label(self):
        try:
            w, h = int(self.var_w.get()), int(self.var_h.get())
            self.lbl_ratio.config(text=ratio_text(w, h))
        except ValueError:
            self.lbl_ratio.config(text="-")

    def _pick_indir(self):
        d = choose_folder(self, title="选择输入文件夹", initialdir=self.var_indir.get())
        if d:
            self.var_indir.set(os.path.normpath(d))

    def _pick_outdir(self):
        d = choose_folder(self, title="选择输出文件夹", initialdir=self.var_outdir.get(),
                          allow_create=True)
        if d:
            self.var_outdir.set(os.path.normpath(d))

    def _directory_changed(self, *_):
        self._update_outdir_hint()
        self._invalidate_scan()

    @staticmethod
    def _auto_out_dir(in_s, out_s, mode):
        """填了输出路径就用填的；留空则按「留空时」的选择自动生成。"""
        if out_s:
            # 填相对路径时按进程当前目录解析，文件会落到谁也想不到的地方；
            # 挂到输入目录下更符合直觉。
            p = Path(out_s)
            if not p.is_absolute():
                p = (Path(in_s) / p) if in_s else p.absolute()
            return p
        if not in_s:
            return None
        in_dir = Path(in_s)
        if mode == "inside":
            return in_dir / AUTO_OUT_INSIDE
        return in_dir.parent / (in_dir.name + AUTO_OUT_SUFFIX)

    def _compute_out_dir(self):
        """主线程用：直接读界面上的值，用于实时显示提示。"""
        return self._auto_out_dir(self.var_indir.get().strip(),
                                  self.var_outdir.get().strip(),
                                  self.var_outmode.get())

    def _out_dir_from_cfg(self):
        """后台线程用：只读 self.cfg 这个普通字典。

        tkinter 的变量不保证线程安全，后台线程一律不碰界面对象。
        """
        return self._auto_out_dir(self.cfg["in_dir"],
                                  self.cfg["out_dir"].strip(),
                                  self.cfg["out_mode"])

    @staticmethod
    def _short_path(p, limit=56):
        """把长路径缩成一行放得下的样子：盘符 + … + 末两级。

        多层素材目录的完整路径可能包含七八十个字符。
        原样塞进 Label，它会按整行文字去要宽度，把整页撑到屏幕外面
        —— 实测一条 130 字符的路径能让这一页要到 2744px。
        """
        t = str(p)
        if len(t) <= limit:
            return t
        parts = Path(t).parts
        if len(parts) >= 3:
            tail = "\\".join(parts[-2:])
            head = parts[0].rstrip("\\/")
            short = f"{head}\\…\\{tail}"
            if len(short) <= limit:
                return short
            # 末两级本身就超长，只留最后一级
            short = f"{head}\\…\\{parts[-1]}"
            if len(short) <= limit:
                return short
        return "…" + t[-(limit - 1):]

    def _update_outdir_hint(self):
        """在界面上直接显示「留空的话会建到哪儿」，省得靠猜。"""
        if self.var_outdir.get().strip():
            self.lbl_outhint.config(text="（已指定输出路径，本项不生效）")
            return
        d = self._compute_out_dir()
        self.lbl_outhint.config(
            text=f"→ {self._short_path(d)}" if d else "→ 先选输入文件夹")

    def log(self, s):
        # 主线程日志直接落控件：启动配置告警和按钮回调不应依赖“刚好过了
        # 100ms”才可见。工作线程仍只写队列，绝不跨线程操作 Tk。
        if (threading.get_ident() == getattr(self, "_ui_thread_id", None)
                and hasattr(self, "log_views")):
            self._append_log(s)
            return
        self.msgq.put(("log", s))

    def _append_log(self, s):
        self._append_logs([s])

    def _append_logs(self, lines):
        # Tk 可以在一次 insert 中给每行保留自己的颜色，四个视图只各滚动一次。
        parts = []
        for line in lines:
            parts.extend((line + "\n", self._log_tag(line) or ()))
        for view in self.log_views:
            view.configure(state="normal")
            view.insert("end", *parts)
            view.see("end")
            view.configure(state="disabled")

    def _ui_messages(self):
        logs = []
        progress = {}
        # 限制单次消费量，让绘制和中止按钮在长队列中也有机会响应。
        for _ in range(128):
            try:
                kind, payload = self.msgq.get_nowait()
            except queue.Empty:
                break
            if kind == "log":
                logs.append(payload)
                continue
            if kind in ("progress", "cv_progress", "pk_progress", "cg_progress"):
                progress[kind] = payload
                continue
            if logs:
                self._append_logs(logs)
                logs.clear()
            yield from progress.items()
            progress.clear()
            yield kind, payload
        if logs:
            self._append_logs(logs)
        yield from progress.items()

    def _pump(self):
        """主线程里消费子线程发来的消息。"""
        # 整个循环体裹一层：这里但凡漏出一个异常，末尾的 after 就不会执行，
        # 消息泵永久停摆——界面看起来就是日志不动、进度条卡住、按钮一直灰着。
        try:
            for kind, payload in self._ui_messages():
                if kind == "progress":
                    done, total = payload
                    self.pbar.configure(maximum=max(total, 1), value=done)
                    self.lbl_prog.config(text=f"{done}/{total}")
                elif kind == "cv_progress":
                    done, total = payload
                    self.pbar_cv.configure(maximum=max(total, 1), value=done)
                    self.lbl_cv_prog.config(text=f"{done}/{total}")
                elif kind == "pk_progress":
                    done, total = payload
                    self.pbar_pk.configure(maximum=max(total, 1), value=done)
                    self.lbl_pk_prog.config(text=f"{done}/{total}")
                elif kind == "cg_plan":
                    self._cg_render_plan(*payload)
                elif kind == "cg_progress":
                    percent, message = payload
                    self.pbar_cg.configure(value=max(0, min(100, percent)))
                    self.lbl_cg_prog.config(text=f"{percent:.0f}% · {message}")
                elif kind == "cg_status":
                    message, failed = payload
                    self.lbl_cg_prog.config(text=message, fg=C["warn"] if failed else C["text2"])
                    if self.cg_plan is None:
                        self.lbl_cg_stat.config(text=message)
                elif kind == "cg_done":
                    self.cg_output = Path(payload)
                    self.pbar_cg.configure(value=100)
                    self.lbl_cg_prog.config(text="拼接完成 · " + self._short_path(payload, 65), fg=C["ok"])
                    self.btn_cg_open.config(state="normal")
                elif kind == "scan_done":
                    self._render_scan()
                elif kind == "nvenc_state":
                    self.lbl_env.config(text=payload["text"], fg=payload["fg"])
                    if payload["enabled"]:
                        self.chk_nvenc.state(["!disabled"])
                    else:
                        self.var_nvenc.set(False)
                        self.chk_nvenc.state(["disabled"])
                elif kind == "busy":
                    self._set_busy(payload)
        except Exception as e:
            try:
                self.txt.configure(state="normal")
                self.txt.insert("end", f"[界面异常] {type(e).__name__}: {e}\n")
                self.txt.see("end")
                self.txt.configure(state="disabled")
            except Exception:
                pass
        finally:
            self._pump_timer = self.after(100 if self.msgq.empty() else 1, self._pump)

    def _set_busy(self, busy):
        state = "disabled" if busy else "normal"
        self.btn_rn_go.config(state="normal" if not busy and self.rn_plan and not self.rn_recovery else "disabled")
        can_undo = self.rn_history or self.rn_recovery
        self.btn_rn_undo.config(state="normal" if not busy and can_undo else "disabled")
        if hasattr(self, "btn_cg_cancel"):
            self.cg_busy = busy
            for widget in self.cg_inputs:
                widget.config(state=state)
            self.btn_cg_prev.config(state=state)
            self.btn_cg_cancel.config(state="normal" if busy else "disabled")
            self.btn_cg_go.config(state="normal" if not busy and self.cg_plan is not None else "disabled")
            self.btn_cg_open.config(state="normal" if not busy and self.cg_output else "disabled")
        self.btn_scan.config(state=state)
        self.btn_save.config(state=state)
        self.btn_cancel.config(state="normal" if busy else "disabled")
        # 打包页用同一套 worker/cancel_flag，按钮状态一起管
        if hasattr(self, "btn_cv_cancel"):
            self.btn_cv_cancel.config(state="normal" if busy else "disabled")
            self.btn_cv_go.config(state="disabled" if busy else
                                  ("normal" if self.cv_plan else "disabled"))
        if hasattr(self, "btn_pk_cancel"):
            self.btn_pk_cancel.config(state="normal" if busy else "disabled")
            self.btn_pk_go.config(state="disabled" if busy else
                                  ("normal" if self.pk_plan else "disabled"))
        if busy:
            self.btn_res.config(state="disabled")
            self.btn_asp.config(state="disabled")
            self.btn_all.config(state="disabled")
        else:
            self._update_action_buttons()

    def _settings_key(self):
        """决定「这份扫描结果还算不算数」的几个输入。"""
        return (self.cfg["in_dir"], self.cfg["target_w"], self.cfg["target_h"],
                self.cfg["tolerance"], self._out_dir_from_cfg())

    def _invalidate_scan(self, _e=None):
        """改了目标规格或输入目录之后，旧清单立刻作废。

        不作废的话：拿 A 目录的清单往 B 的输出目录里转，或者按旧分类
        套新目标分辨率把画面拍扁，日志还一路写着 OK。
        """
        if not self.jobs and self.scan_key is None:
            return
        try:
            w, h = int(self.var_w.get()), int(self.var_h.get())
            tol = float(self.var_tol.get())
        except ValueError:
            w = h = tol = None
        now = (self.var_indir.get().strip(), w, h, tol, self._compute_out_dir())
        if self.scan_key is not None and now == self.scan_key:
            return
        self.jobs = []
        self.unreadable = []
        self.duration_result = None
        self.scan_key = None
        self.tree.delete(*self.tree.get_children())
        self.lbl_total.config(text="设置已变，请重新扫描", fg=C["warn"])
        self.lbl_duration.config(text="时长统计：设置已变，请重新扫描", fg=C["warn"])
        for lb in (self.lbl_ok, self.lbl_res, self.lbl_asp):
            lb.config(text="—", fg=C["text3"])
        self._toggle_empty_hint()
        self._update_action_buttons()

    def _container_work(self):
        """勾了「已合格也复制」时，这些文件本身就是要产出的活。

        以前只数非 mp4 的，于是「整个文件夹都已合格且都是 mp4」时三个按钮全灰，
        那个勾选框在最常见的情形下反而点不动。
        """
        if not self.var_copyok.get():
            return 0
        return sum(1 for j in self.jobs if j.status == Job.STATUS_OK)

    def _sync_primary(self):
        """同一时刻只留一个实心按钮，指着下一步该点哪。

        没扫描 -> 主按钮是「扫描」；扫完有活干 -> 主按钮换成「全部处理」。
        两个都实心的话，第一次用的人不知道该点哪个。
        """
        has_work = bool(self.jobs) and (
            any(j.status in (Job.STATUS_RES, Job.STATUS_ASPECT) for j in self.jobs)
            or self._container_work())
        self.btn_scan.set_kind("normal" if has_work else "primary")
        self.btn_all.set_kind("primary" if has_work else "normal")

    def _update_action_buttons(self):
        n_res = sum(1 for j in self.jobs if j.status == Job.STATUS_RES)
        n_asp = sum(1 for j in self.jobs if j.status == Job.STATUS_ASPECT)
        self.btn_res.config(state="normal" if n_res else "disabled")
        self.btn_asp.config(state="normal" if n_asp else "disabled")
        # 全是「已合格的 mkv/webm」时，前两个按钮都是灰的，但换壳/重编码这活还得干，
        # 否则三个按钮全灰、工具看起来完全没反应。
        self.btn_all.config(
            state="normal" if (n_res or n_asp or self._container_work()) else "disabled")
        self._sync_primary()

    # ---------------- 扫描 ----------------

    def on_scan(self):
        if not self.ffmpeg or not self.ffprobe:
            messagebox.showerror("缺少 ffmpeg", "请先安装 ffmpeg 并重启本工具。")
            return
        if not self._collect_config_from_ui():
            return
        in_dir = self.cfg["in_dir"]
        if not in_dir or not os.path.isdir(in_dir):
            messagebox.showerror("输入文件夹", "请先选一个存在的输入文件夹。")
            return
        out_dir = self._out_dir_from_cfg()
        if out_dir is not None:
            try:
                o, i = out_dir.resolve(), Path(in_dir).resolve()
                if o == i:
                    messagebox.showerror("输出目录", "输出目录不能和输入目录相同，会覆盖原文件。")
                    return
                if i.is_relative_to(o):
                    messagebox.showerror(
                        "输出目录",
                        f"输出目录是输入目录的上级：\n{o}\n\n"
                        "这样转出来的文件会混进素材里，下次扫描分不清哪些是原始素材。\n"
                        "请换一个输出目录。")
                    return
            except (OSError, ValueError):
                pass
        if self.worker and self.worker.is_alive():
            return
        self.save_config(silent=True)
        self.cancel_flag.clear()
        self.duration_result = None
        self.lbl_duration.config(text="时长统计（原脚本）：正在统计…", fg=C["text2"])
        # 同步禁用按钮：busy 消息要等到下一轮 _pump（最多 100ms）才生效，
        # 这段窗口里连点两下会起两个线程，两边都往 cur_proc 上写。
        self._set_busy(True)
        self.worker = threading.Thread(target=self._scan_thread, daemon=True)
        self.worker.start()

    def _scan_thread(self):
        self.msgq.put(("busy", True))
        self.duration_result = None
        try:
            root = Path(self.cfg["in_dir"])
            self.log("[时长] 按原 duration.py 规则统计：读取整个文件时长，"
                     "包含输入目录内的输出子文件夹，不按物理文件去重")
            # 输出目录若就在输入目录里面，必须把上一轮的成品排除掉，
            # 否则会把自己的输出当成新素材再转一遍。
            out_dir = self._out_dir_from_cfg()
            # 只有「输出在输入里面」才需要排除。输出等于输入、或输出是输入的上级时，
            # 无脑排除会把所有文件吃掉，界面静默显示「共 0 个」，三个按钮全灰。
            exclude_root = None
            if out_dir is not None:
                try:
                    o, i = out_dir.resolve(), root.resolve()
                    if o != i and o.is_relative_to(i):
                        exclude_root = o
                except (OSError, ValueError):
                    pass
            candidates = []
            for p in root.rglob("*"):
                if self.cancel_flag.is_set():
                    raise DurationCancelled()
                if p.suffix.lower() not in VIDEO_EXTS or not p.is_file():
                    continue
                candidates.append(p)
            files, excluded, seen = [], 0, set()
            stamps = {}
            for p in sorted(candidates):
                if self.cancel_flag.is_set():
                    raise DurationCancelled()
                if exclude_root is not None:
                    try:
                        if p.resolve().is_relative_to(exclude_root):
                            excluded += 1
                            continue
                    except (OSError, ValueError):
                        pass
                # junction / 符号链接会让同一个物理文件被走到两次，转两遍出两份
                try:
                    stamp = _file_stamp(p)
                    stamps[p] = stamp
                    ident = stamp[:2] if stamp[1] else str(p.resolve()).lower()
                except OSError:
                    ident = str(p).lower()
                if ident in seen:
                    continue
                seen.add(ident)
                files.append(p)

            # 两份清单的筛选口径不同。只为交集保存本轮的选流结果，其他文件
            # 仍按各自原有规则读取；音轨比视频长时统计的必须是容器时长。
            transcode_files = set(files)
            shared_info = {}

            def read_duration(path, cancel_event):
                if path in transcode_files:
                    metadata = self._probe_metadata(path, cancel_event)
                    shared_info[path] = self._video_info(metadata) if metadata is not None else None
                    if metadata is not None:
                        try:
                            return float(metadata["format"]["duration"])
                        except (KeyError, TypeError, ValueError) as exc:
                            self.log(f"[时长] 文件处理失败：{path}；{exc}")
                            return 0.0
                # 只有时长统计需要它，或详细查询失败但独立时长查询仍可能成功。
                return get_video_duration_with_ffmpeg(
                    path, ffprobe=self.ffprobe, cancel_event=cancel_event, log=self.log)

            duration_result = calculate_total_video_duration(
                root, ffprobe=self.ffprobe, cancel_event=self.cancel_flag,
                progress=lambda done, total: self.msgq.put(("progress", (done, total))),
                log=self.log, read_duration=read_duration,
                max_workers=min(4, os.cpu_count() or 1))
            if self.cancel_flag.is_set():
                raise DurationCancelled()
            self.log(f"[扫描] {root}  共 {len(files)} 个视频文件")
            if excluded:
                self.log(f"       （已排除输出目录 {out_dir.name}\\ 里的 {excluded} 个文件）")
            self.msgq.put(("progress", (0, len(files))))

            tw, th = self.cfg["target_w"], self.cfg["target_h"]
            tar = tw / th
            tol = self.cfg["tolerance"]

            jobs, unreadable = [], []
            aborted = False
            for i, p in enumerate(files, 1):
                if self.cancel_flag.is_set():
                    aborted = True
                    self.log("[扫描] 已中止，清单不完整，按钮保持禁用；请重新扫描")
                    break
                info = shared_info.pop(p) if p in shared_info else self._probe(p, self.cancel_flag)
                if info is None:
                    unreadable.append(p)
                    self.log(f"  [跳过] 读不出视频流：{p.name}")
                else:
                    j = Job(p, str(p.relative_to(root)), info)
                    j.source_stamp = stamps.get(p)
                    if j.multi_video:
                        self.log(f"  [多视频流] {p.name} 有不止一条视频流，"
                                 f"已选用 {j.w}x{j.h} 那条作为主画面")
                    w, h = j.w, j.h
                    if w == tw and h == th:
                        # 只表示「分辨率和比例合格」。是原样复制还是必须重编码
                        # （旋转标记 / 非方形像素 / 帧率不符 / 缺音轨 / 编码不适合 mp4），
                        # 由 _ok_action 在处理阶段逐个判定并写进日志。
                        j.status = Job.STATUS_OK
                    elif abs(w / h - tar) <= tol:
                        j.status = Job.STATUS_RES
                    else:
                        j.status = Job.STATUS_ASPECT
                    jobs.append(j)
                self.msgq.put(("progress", (i, len(files))))

            if aborted or self.cancel_flag.is_set():
                # 半截清单绝不能当成一次完整扫描：否则界面显示「共 2 个」、
                # 计数齐全、按钮可点，接着就静默地只处理这 2 个。
                self.jobs = []
                self.scan_key = None
                self.unreadable = []
                self.duration_result = None
            else:
                self.jobs = jobs
                self.unreadable = unreadable
                self.duration_result = duration_result
                self.scan_key = self._settings_key()
            self.msgq.put(("scan_done", None))
        except DurationCancelled:
            self.jobs = []
            self.unreadable = []
            self.duration_result = None
            self.scan_key = None
            self.log("[扫描] 已中止，未发布不完整的时长统计或转码清单；请重新扫描")
            self.msgq.put(("scan_done", None))
        except Exception as e:
            # 出错后清空，别让上一轮的旧清单留着被误用
            self.jobs = []
            self.unreadable = []
            self.duration_result = None
            self.scan_key = None
            self.log(f"[错误] 扫描失败：{e}")
            self.msgq.put(("scan_done", None))
        finally:
            self.msgq.put(("busy", False))

    @staticmethod
    def _rotation_of(stream):
        """取出视频流的旋转角度，取不到当 0。

        手机拍的竖屏视频常常是「存成 1920x1080 + 旋转 90 度」，
        ffprobe 报的 width/height 是存储尺寸而不是看到的尺寸。
        新版 ffmpeg 放在 side_data_list.rotation，老版放在 tags.rotate。
        """
        for sd in stream.get("side_data_list") or []:
            if "rotation" in sd:
                try:
                    return int(round(float(sd["rotation"])))
                except (TypeError, ValueError):
                    pass
        try:
            return int(round(float((stream.get("tags") or {}).get("rotate", 0))))
        except (TypeError, ValueError):
            return 0

    # 详细版取旋转，精简版是兜底：老一点的 ffprobe 不认 stream_side_data 这个
    # section，会直接 exit 1，那样每个文件都会被判成「读不出视频流」、扫描出 0 个。
    PROBE_FULL = ("stream=index,codec_type,codec_name,width,height,r_frame_rate,"
                  "avg_frame_rate,sample_aspect_ratio,field_order,duration"
                  ":stream_disposition=default,attached_pic"
                  ":format=duration:stream_tags=rotate:stream_side_data=rotation")
    PROBE_LITE = ("stream=index,codec_type,codec_name,width,height,r_frame_rate,"
                  "avg_frame_rate,sample_aspect_ratio,field_order,duration"
                  ":stream_disposition=default,attached_pic:format=duration")

    def _probe_metadata(self, path, cancel_event=None, *, extra_entries=""):
        for entries in (self.PROBE_FULL, self.PROBE_LITE):
            if extra_entries:
                entries = f"{entries}:{extra_entries}"
            try:
                return read_probe_metadata(path, ffprobe=self.ffprobe, entries=entries,
                                           cancel_event=cancel_event, timeout=60)
            except subprocess.CalledProcessError:
                continue
            except (OSError, subprocess.TimeoutExpired, ValueError):
                break
        return None

    def _probe(self, path, cancel_event=None):
        metadata = self._probe_metadata(path, cancel_event)
        return self._video_info(metadata) if metadata is not None else None

    def _video_info(self, data):
        try:
            streams = data.get("streams", [])
            vids = [s for s in streams
                    if s.get("codec_type") == "video"
                    and not (s.get("disposition") or {}).get("attached_pic")]
            if not vids:
                return None
            # 有多条正片视频流时(比如带低码率代理流的 mkv)，第一条不一定是主画面。
            # 判据用「像素面积最大」，default 标记只在面积相同时做裁决 —— 因为封装器
            # 通常是无脑把第一条标成 default 的，实测带代理流的 mkv 里 320x180 的
            # 代理流就带着 default，光认这个标记反而会选中代理流。
            def pick(s):
                d = (s.get("disposition") or {})
                return (int(s.get("width") or 0) * int(s.get("height") or 0),
                        1 if d.get("default") else 0,
                        -int(s.get("index") or 0))
            v = max(vids, key=pick)
            multi_video = len(vids) > 1
            w, h = int(v.get("width", 0)), int(v.get("height", 0))
            if w <= 0 or h <= 0:
                return None
            # 非方形像素：按显示宽换算，否则 DV/DVD 这类源会被判错再被 setsar=1 固化变形
            sar = (v.get("sample_aspect_ratio") or "").strip()
            square = sar in ("", "0:1", "1:1", "N/A")
            if not square:
                try:
                    num, den = (int(x) for x in sar.split(":"))
                    if num > 0 and den > 0:
                        w = max(2, int(round(w * num / den / 2)) * 2)
                    else:
                        square = True
                except (ValueError, ZeroDivisionError):
                    square = True
            # 按显示尺寸而不是存储尺寸来判断。ffmpeg 解码时会自动应用旋转，
            # 不换过来的话：竖屏手机视频会被当成横屏，而「存成竖屏尺寸的
            # 横屏视频」会被误判成比例正确，然后被 scale 强行拉变形。
            rotation = self._rotation_of(v)
            if rotation % 180 == 90:
                w, h = h, w

            def rate(key, default=0.0):
                s = v.get(key) or ""
                if "/" in s:
                    a, b = s.split("/")
                    try:
                        if float(b) != 0:
                            return float(a) / float(b)
                    except ValueError:
                        pass
                return default

            # avg 优先：可变帧率的源 r_frame_rate 可能报成极大值，按它算码率会撑爆缓冲区
            avg = rate("avg_frame_rate")
            rfr = rate("r_frame_rate")
            fps = avg or rfr or 30.0
            # 只挡真正离谱的值。原来上限写 1000，合法的 1000fps 高速摄影会被
            # 清洗成 30，之后校验按 30 去推算帧数，正常成品反被判成丢帧删掉。
            if not (0 < fps <= 2400):
                fps = 30.0
            # 平均帧率相同不代表就是恒定帧率。前半 60fps、后半 15fps 的片子
            # 平均正好 30，只看平均会被当成「已经是 30fps」原样放过。
            vfr = bool(avg and rfr and abs(avg - rfr) / max(avg, rfr) > 0.02)
            auds = [s for s in streams if s.get("codec_type") == "audio"]
            dur = 0.0
            for cand in (v.get("duration"), (data.get("format") or {}).get("duration")):
                try:
                    dur = float(cand)
                    if dur > 0:
                        break
                except (TypeError, ValueError):
                    dur = 0.0
            return {
                "w": w, "h": h, "fps": fps,
                "vindex": int(v.get("index", 0)),
                "vcodec": (v.get("codec_name") or "").lower(),
                "acodecs": [(s.get("codec_name") or "").lower() for s in auds],
                "rotation": rotation,
                "square": square,
                "interlaced": (v.get("field_order") or "progressive").lower()
                              not in ("progressive", "unknown", ""),
                "duration": dur,
                "multi_video": multi_video,
                "vfr": vfr,
            }
        except Exception:
            return None

    def _log_clear(self):
        for v in self.log_views:
            v.configure(state="normal")
            v.delete("1.0", "end")
            v.configure(state="disabled")

    def _log_copy(self):
        try:
            self.clipboard_clear()
            src = self.log_views[0] if self.log_views else self.txt
            self.clipboard_append(src.get("1.0", "end").rstrip())
            self.log("[提示] 日志已复制到剪贴板")
        except Exception:
            pass

    # 行首那个方括号标签决定这行是什么颜色
    LOG_TAGS = (("bad", ("失败", "错误", "损坏", "复制失败")),
                ("warn", ("中止", "已存在", "注意", "重名", "提示", "跳过", "清理")),
                ("good", ("完成", "OK", "复制", "换壳", "重编码")))

    def _log_tag(self, line):
        head = line.strip()[:16]
        for tag, keys in self.LOG_TAGS:
            if any(k in head for k in keys):
                return tag
        return ""

    def _toggle_empty_hint(self):
        if self.tree.get_children():
            self.lbl_empty.place_forget()
        else:
            self.lbl_empty.place(relx=0.5, rely=0.5, anchor="center")

    def _render_scan(self):
        # 扫描期间输入仍可能被编辑；旧目录的异步结果不能冒充新目录的统计。
        if getattr(self, "scan_key", None) is not None:
            self._invalidate_scan()
            if self.scan_key is None:
                return
        self.tree.delete(*self.tree.get_children())
        tw, th = self.cfg["target_w"], self.cfg["target_h"]
        n_ok = n_res = n_asp = 0
        n_row = 0
        for j in self.jobs:
            if j.status == Job.STATUS_OK:
                n_ok += 1
                stxt, tag = "已合格", "ok"
            elif j.status == Job.STATUS_RES:
                n_res += 1
                direction = "需放大" if (j.w * j.h) < (tw * th) else "需缩小"
                stxt, tag = f"分辨率不符（{direction}）", "res"
            else:
                n_asp += 1
                stxt, tag = "比例不符", "aspect"
            self.tree.insert("", "end", tags=(tag,) + (("odd",) if n_row % 2 else ()),
                             values=(j.rel, f"{j.w}×{j.h}", ratio_text(j.w, j.h), stxt))
            n_row += 1

        self.lbl_total.config(
            text=f"转码清单 {len(self.jobs)} 个   目标 {tw}×{th}（{ratio_text(tw, th)}）",
            fg=C["text2"])
        if self.duration_result is None:
            self.lbl_duration.config(text="时长统计：未完成，请重新扫描", fg=C["warn"])
        else:
            total_sec, info = self.duration_result
            count = len(info)
            avg = total_sec / count if count else 0.0
            # 原始总秒数来自原脚本累加；只在最终显示时换算为两位小数分钟。
            dur_txt = (f"时长统计（原脚本）：共 {count} 个 · 总时长 {total_sec / 60:.2f} 分钟"
                       f"（单集均 {avg / 60:.2f} 分钟）")
            self.lbl_duration.config(text=dur_txt, fg=C["text2"])
            self.log("[时长] " + dur_txt)
        for lb, n, key in ((self.lbl_ok, n_ok, "ok"), (self.lbl_res, n_res, "warn"),
                           (self.lbl_asp, n_asp, "err")):
            lb.config(text=str(n), fg=C[key] if n else C["text3"])
        self.log(f"[扫描] 完成：已合格 {n_ok} / 分辨率不符 {n_res} / 比例不符 {n_asp}")
        self.pbar.configure(value=0)
        self.lbl_prog.config(text="")
        self._toggle_empty_hint()
        self._update_action_buttons()

    # ---------------- 处理 ----------------

    def on_fix_res(self):
        self._start_process([Job.STATUS_RES], "改分辨率")

    def on_fix_aspect(self):
        self._start_process([Job.STATUS_ASPECT], "改比例")

    def on_fix_all(self):
        # 允许目标为空：可能只是要把已合格的 mkv/webm 统一成 mp4
        self._start_process([Job.STATUS_RES, Job.STATUS_ASPECT], "全部处理",
                            allow_empty=bool(self._container_work()))

    def on_cancel(self):
        self.cancel_flag.set()
        self._kill_current()
        self.log("[中止] 正在停止...")

    def _kill_current(self):
        """杀掉正在跑的 ffmpeg。

        先取到本地变量再用：后台线程随时可能把 self.cur_proc 置回 None，
        直接 self.cur_proc.poll() 会撞上 NoneType。
        """
        p = self.cur_proc
        if p is None:
            return
        try:
            if p.poll() is None:
                p.kill()
        except Exception:
            pass

    def _start_process(self, statuses, label, allow_empty=False):
        if self.worker and self.worker.is_alive():
            return
        if not self._collect_config_from_ui():
            return
        out_dir = self._resolve_out_dir()
        if out_dir is None:
            return
        if self.scan_key is None or self.scan_key != self._settings_key():
            messagebox.showwarning("请重新扫描", "请按当前输入、输出和目标规格重新扫描。")
            self._invalidate_scan()
            return
        targets = [j for j in self.jobs if j.status in statuses]
        if not targets and not allow_empty:
            messagebox.showinfo("没有可处理的文件", "这一类当前是 0 个。")
            return
        self.save_config(silent=True)
        self.cancel_flag.clear()
        self._set_busy(True)   # 同理，别留下连点两下的窗口
        # 用快照跑：转码链路是逐文件重读配置的，跑批途中改了宽高/编码/补边方式，
        # 同一批会产出两种规格且界面零提示。
        snap = dict(self.cfg)
        self.worker = threading.Thread(
            target=self._process_thread,
            args=(targets, out_dir, label, snap, tuple(self.jobs), tuple(self.unreadable)),
            daemon=True)
        self.worker.start()

    def _resolve_out_dir(self):
        in_dir = Path(self.cfg["in_dir"])
        out_dir = self._out_dir_from_cfg()
        if out_dir is None:
            messagebox.showerror("输出目录", "请先选输入文件夹。")
            return None
        try:
            o, i = out_dir.resolve(), in_dir.resolve()
            if o == i:
                messagebox.showerror("输出目录", "输出目录不能和输入目录相同，会覆盖原文件。")
                return None
            # 扫描时拦过一次，但用户扫完还能再改输出目录。这里不再查一遍的话，
            # 产出会直接写进素材树里，下一轮扫描又把它们当成新素材。
            if i.is_relative_to(o):
                messagebox.showerror(
                    "输出目录",
                    f"输出目录是输入目录的上级：\n{o}\n\n"
                    "产出会写进素材树里，下次扫描还会被当成新素材。请换一个。")
                return None
        except (OSError, RuntimeError, ValueError) as exc:
            messagebox.showerror("输出目录", f"无法核对输入和输出路径：{exc}")
            return None
        return o

    def _plan_dests(self, out_dir, jobs):
        """给每个文件算好输出路径，撞名的自动错开。

        输出一律是 .mp4，所以同目录下的 clip.mp4 和 clip.mov 会算出同一个
        目标名，后转的会把先转的悄悄盖掉。这里提前查重，撞了就带上原扩展名
        （clip.mov -> clip_mov.mp4），并在日志里说明，绝不静默覆盖。
        """
        used, renamed = {}, []
        natives = [j for j in jobs if Path(j.rel).suffix.lower() == ".mp4"]
        others = [j for j in jobs if Path(j.rel).suffix.lower() != ".mp4"]
        # 先让所有原生 .mp4 把自己的名字占住，再处理需要改名的。
        # 分两趟是因为改名结果（clip_mov.mp4）可能正好是另一个真实文件的名字，
        # 同一趟内按 stem 分组比较是发现不了的。
        for j in sorted(natives, key=lambda x: x.rel.lower()):
            key = str(Path(j.rel).with_suffix(".mp4")).lower()
            used[key] = j
            j.dest = out_dir / Path(j.rel).with_suffix(".mp4")

        for j in sorted(others, key=lambda x: x.rel.lower()):
            rel = Path(j.rel)
            base = rel.with_suffix(".mp4")
            key = str(base).lower()          # Windows 文件名不区分大小写
            if key in used:
                alt = rel.with_name(f"{rel.stem}_{rel.suffix.lstrip('.').lower()}.mp4")
                n = 2
                while str(alt).lower() in used:
                    alt = rel.with_name(f"{rel.stem}_{rel.suffix.lstrip('.').lower()}{n}.mp4")
                    n += 1
                renamed.append((j.rel, str(alt)))
                base = alt
                key = str(alt).lower()
            used[key] = j
            j.dest = out_dir / base
        # 还有一种撞法：clip.mov 的输出是 out\clip.mp4，而 clip.mp4\ 又是个目录，
        # 里面的文件要输出到 out\clip.mp4\xxx.mp4。一个路径既要当文件又要当目录，
        # 必然少一个成品。把当成目录用的那个名字让出来。
        dirs = set()
        for j in jobs:
            for parent in j.dest.parents:
                dirs.add(str(parent).lower())
        for j in jobs:
            if str(j.dest).lower() not in dirs:
                continue
            alt = j.dest.with_name(j.dest.stem + "_file.mp4")
            n = 2
            while str(alt).lower() in dirs or str(alt.relative_to(out_dir)).lower() in used:
                alt = j.dest.with_name(f"{j.dest.stem}_file{n}.mp4")
                n += 1
            renamed.append((j.rel, alt.name))
            used[str(alt.relative_to(out_dir)).lower()] = j
            j.dest = alt

        for src, dst in renamed:
            self.log(f"  [重名] {src} 的输出会和别人撞名，改存为 {dst}")
        return renamed

    def _check_destinations(self, jobs, unreadable, out_dir, in_dir, targets):
        # 输出在输入树内时，扫描会排除该目录。不能据此假设里面的同名文件是旧成品。
        sources = {j.path.resolve() for j in jobs}
        sources.update(path.resolve() for path in unreadable)
        nested = out_dir.is_relative_to(in_dir.resolve())
        replacing = set(targets)
        destinations = set()
        for job in jobs:
            if self.cancel_flag.is_set():
                return
            if _file_stamp(job.path) != job.source_stamp:
                raise ValueError(f"扫描后素材已变化，请重新扫描：{job.rel}")
            dest = job.dest.resolve()
            if dest in sources or not dest.is_relative_to(out_dir):
                raise ValueError(f"输出路径与原片重合或指向其他目录，请更换输出位置：{dest}")
            if dest in destinations:
                raise ValueError(f"多份成品指向同一路径，请检查文件名：{dest}")
            destinations.add(dest)
            if nested and job in replacing and dest.exists():
                raise ValueError(f"输入目录下已有同名视频，请改用空的输出文件夹：{dest}")

    @staticmethod
    def _check_job_input(job, out_dir, in_dir):
        # 大批次可能耗时数小时，轮到本集时再次核对素材与实际写入位置。
        if _file_stamp(job.path) != job.source_stamp:
            raise ValueError(f"扫描后素材已变化，请重新扫描：{job.rel}")
        resolved = job.dest.resolve()
        if not resolved.is_relative_to(out_dir):
            raise ValueError(f"输出目录已变化：{job.dest}")
        if resolved.exists() and resolved.is_relative_to(in_dir):
            raise ValueError(f"输入目录中已有同名文件：{job.dest}")

    def _process_thread(self, targets, out_dir, label, cfg, jobs, unreadable):
        self.msgq.put(("busy", True))
        ok = fail = skipped = copied = remuxed = recoded = silent = 0
        oks = [j for j in jobs if j.status == Job.STATUS_OK] if cfg["copy_ok"] else []
        total = len(targets) + len(oks)
        aborted = False
        try:
            self.log("")
            self.log(f"===== {label}：{len(targets)} 个文件 -> {out_dir.resolve()} =====")
            self._plan_dests(out_dir, jobs)
            in_dir = Path(cfg["in_dir"]).resolve()
            self._check_destinations(jobs, unreadable, out_dir, in_dir, targets)
            if self.cancel_flag.is_set():
                return
            out_dir.mkdir(parents=True, exist_ok=True)
            # 清掉以前异常退出留下的临时残骸。只认本工具自己的命名格式
            # （xxx.vn-<pid>-<n>.part），绝不碰别人的 .part —— 浏览器的断点续传
            # 文件就叫这个后缀，无差别删除等于删用户数据。
            # 一小时内动过的也跳过：那多半是另一个正在跑的实例。
            stale = 0
            cutoff = time.time() - 3600
            for leftover in out_dir.rglob("*.part"):
                if not TMP_RE.match(leftover.name):
                    continue
                try:
                    st = leftover.stat()
                    # Windows 上 st_ctime 是创建时间，不会被 copystat 改写；
                    # min(..., now) 顺带挡住相机时钟错乱写出的「未来时间」，
                    # 否则那种残骸会被永远当成「刚动过」而一直留着。
                    if min(getattr(st, "st_ctime", st.st_mtime),
                           st.st_mtime, time.time()) > cutoff:
                        continue
                    leftover.unlink()
                    stale += 1
                except OSError:
                    pass
            if stale:
                self.log(f"  [清理] 删掉 {stale} 个上次残留的临时文件")
            done = 0
            self.msgq.put(("progress", (0, total)))

            for j in targets:
                if self.cancel_flag.is_set():
                    break
                done += 1
                # 每个文件独立兜底：以前 mkdir 之类的异常落在循环外，
                # 一个文件出错会让整批停摆，连汇总行都不打。
                try:
                    self._check_job_input(j, out_dir, in_dir)
                    j.dest.parent.mkdir(parents=True, exist_ok=True)
                    mode = "res" if j.status == Job.STATUS_RES else cfg["fit"]
                    if self._transcode(j, j.dest, mode, done, total, cfg):
                        ok += 1
                    elif not self.cancel_flag.is_set():
                        fail += 1     # 被用户中止的那个不算「失败」
                except Exception as e:
                    if not self.cancel_flag.is_set():
                        fail += 1
                        self.log(f"  [失败] {j.rel}：{type(e).__name__}: {e}")
                self.msgq.put(("progress", (done, total)))

            # 已合格的文件也搬过去，凑成完整一套
            for j in oks:
                if self.cancel_flag.is_set():
                    break
                done += 1
                try:
                    if j.dest.exists():
                        # 不能闷声跳过：输出目录里那份可能是上一轮的旧规格
                        skipped += 1
                        self.log(f"  [已存在] {j.dest.name} 已在输出目录，跳过未覆盖")
                        self.msgq.put(("progress", (done, total)))
                        continue
                    self._check_job_input(j, out_dir, in_dir)
                    j.dest.parent.mkdir(parents=True, exist_ok=True)
                    action, why = self._ok_action(j, cfg)
                    if action == "copy":
                        if self._copy_file(j.path, j.dest):
                            copied += 1
                        elif not self.cancel_flag.is_set():
                            fail += 1
                            self.log(f"  [复制失败] {j.rel}")
                    elif action == "silent":
                        if self._remux_to_mp4(j.path, j.dest, j, add_silence=True):
                            silent += 1
                        elif not self.cancel_flag.is_set() and j.dest.exists():
                            fail += 1
                            self.log(f"  [失败] {j.dest.name} 在处理期间已被其他任务写入")
                        elif not self.cancel_flag.is_set():
                            self.log(f"  [提示] {j.rel} 直接补静音失败，改用重编码")
                            if self._transcode(j, j.dest, "res", done, total, cfg):
                                recoded += 1
                            elif not self.cancel_flag.is_set():
                                fail += 1
                    elif action == "remux":
                        # 编码本来就能装进 mp4：只换壳不重编码，画质无损
                        if self._remux_to_mp4(j.path, j.dest, j):
                            remuxed += 1
                        elif not self.cancel_flag.is_set():
                            # 回退成原格式时目标名变成 clip.mkv —— 这个名字没经过
                            # _plan_dests 查重，输出目录里本来就有的 clip.mkv 会被
                            # os.replace 无声盖掉。所以这里必须再查一次。
                            alt = j.dest.with_suffix(j.path.suffix)
                            if alt.exists():
                                skipped += 1
                                self.log(f"  [已存在] {j.rel} 换壳失败，"
                                         f"而 {alt.name} 已在输出目录，跳过未覆盖")
                            elif self._copy_file(j.path, alt):
                                copied += 1
                                self.log(f"  [提示] {j.rel} 换 mp4 容器失败，"
                                         f"已原样保留为 {alt.name}")
                            elif not self.cancel_flag.is_set():
                                fail += 1
                                self.log(f"  [失败] {j.rel} 换壳和复制都没成功")
                    else:
                        self.log(f"  [重编码] {j.rel} 分辨率虽然合格，但{why}，改为重新编码")
                        if self._transcode(j, j.dest, "res", done, total, cfg):
                            recoded += 1
                        elif not self.cancel_flag.is_set():
                            fail += 1
                except Exception as e:
                    if not self.cancel_flag.is_set():
                        fail += 1
                        self.log(f"  [失败] {j.rel}：{type(e).__name__}: {e}")
                self.msgq.put(("progress", (done, total)))

            if copied:
                self.log(f"[复制] 已合格文件 {copied} 个已原样复制到输出目录")
            if remuxed:
                self.log(f"[换壳] 已合格但非 mp4 的 {remuxed} 个已无损转成 mp4（未重新编码）")
            if recoded:
                self.log(f"[重编码] 尺寸合格的文件中有 {recoded} 个已按目标规格重新编码")
            if silent:
                self.log(f"[补静音] {silent} 个已复制原视频流并补入 AAC 静音轨")
            if unreadable:
                self.log(f"[注意] 有 {len(unreadable)} 个文件读不出视频流，"
                         f"没有出现在输出目录里")
        except Exception as e:
            aborted = True
            fail = total - ok - copied - remuxed - recoded - silent - skipped
            self.log(f"[错误] 处理失败：{type(e).__name__}: {e}")
        finally:
            # 汇总行放 finally：出了任何岔子也要让用户看到这批到底是什么结果
            succeeded = ok + copied + remuxed + recoded + silent
            parts = [f"成功 {succeeded}", f"失败 {fail}"]
            if skipped:
                parts.append(f"跳过 {skipped}")
            if self.cancel_flag.is_set():
                left = max(0, total - succeeded - fail - skipped)
                parts.append(f"中止时还剩 {left} 个未处理")
                self.log(f"===== {label} 已中止：{' / '.join(parts)} =====")
            elif aborted:
                self.log(f"===== {label} 未完成：{' / '.join(parts)} =====")
            else:
                self.log(f"===== {label} 完成：{' / '.join(parts)} =====")
            self.log(f"输出目录：{out_dir}")
            self.msgq.put(("busy", False))

    # mp4 里放着能被主流播放器/剪辑软件正常打开的编码。
    # ffmpeg 其实允许把 vp9/opus 塞进 mp4 且不报错，但那种文件剪映、
    # Premiere、Windows 照片多半打不开——扩展名骗人比报错更糟。
    MP4_SAFE_VIDEO = {"h264", "hevc", "av1", "mpeg4"}
    MP4_SAFE_AUDIO = {"aac", "mp3", "ac3", "eac3", "alac"}

    def _mp4_safe(self, job):
        if job.vcodec and job.vcodec not in self.MP4_SAFE_VIDEO:
            return False
        # 要看全部音轨。只查第一条的话，「首轨 aac + 次轨 opus」的 mkv 会被判成安全，
        # 然后 -map 0:a? 把 opus 一起换壳进 mp4，正好造出想避免的那种文件。
        return all(c in self.MP4_SAFE_AUDIO for c in job.acodecs if c)

    def _ok_action(self, job, cfg):
        """分辨率合格的文件该怎么处理：原样复制 / 换壳 / 重编码。

        尺寸合格后还需检查编码、画面方向、帧率等。仅缺音轨时可以直接复制视频流。
        """
        if job.rotation % 360 != 0:
            return "recode", "带旋转标记，-c copy 没法把旋转烘进像素"
        if not job.square:
            return "recode", "非方形像素(SAR≠1)，和同批 1:1 的输出不是同一规格"
        if job.interlaced:
            return "recode", "隔行素材，需要去交错"
        fps_s = cfg["fps"].strip()
        if fps_s:
            try:
                want = float(fps_s)
                if job.vfr:
                    return "recode", "是变帧率(VFR)，原样复制出来不会变成恒定帧率"
                # 允许 29.97 与 30000/1001 的舍入差，不把它当成 30 fps。
                if not math.isclose(job.fps, want, rel_tol=0.00001):
                    return "recode", f"帧率 {job.fps:.4g} 和统一帧率 {fps_s} 对不上"
            except ValueError:
                pass
        required_codec = "hevc" if cfg["codec"] == "h265" else "h264"
        if job.vcodec != required_codec:
            return "recode", f"视频编码 {job.vcodec} 和目标 {cfg['codec']} 不一致"
        if not self._mp4_safe(job):
            codecs = "/".join([job.vcodec] + [c for c in job.acodecs if c])
            return "recode", f"{codecs} 装进 mp4 兼容性差"
        if cfg["add_silent_audio"] and not job.has_audio:
            return "silent", "只需补静音轨"
        if job.multi_video:
            return "remux", "只保留选定的主画面"
        if job.path.suffix.lower() == ".mp4":
            return "copy", ""
        return "remux", ""

    def _copy_file(self, src, dest):
        """分块复制，中途可中止。

        shutil.copy2 是一口气拷完的，几十 GB 的文件点了中止也得等它拷完。
        """
        def produce(tmp):
            try:
                with open(src, "rb") as fi, open(tmp, "wb") as fo:
                    while True:
                        if self.cancel_flag.is_set():
                            return False
                        chunk = fi.read(4 << 20)
                        if not chunk:
                            break
                        fo.write(chunk)
                return True
            except Exception as e:
                self.log(f"      复制出错：{e}")
                return False
        ok, err = atomic_write(dest, produce)
        if err:
            self.log(f"      {err}")
        if ok:
            # 时间戳落地之后再抄。放在改名之前的话，还在写的临时文件会顶着
            # 源文件的旧时间，被另一个实例的残骸清理当成陈旧文件删掉。
            try:
                shutil.copystat(src, dest)
            except OSError:
                pass
        return ok

    STALL_SECS = 900     # 输出文件 15 分钟没长大，才算真的挂死

    @staticmethod
    def _io_mark(proc):
        """读子进程的累计 I/O 量，用来判断它到底还在不在干活。

        比盯输出文件可靠：
        - `+faststart` 收尾时是在固定长度内搬移数据，文件大小不变，
          而 Windows 的 last-write time 在句柄关闭前也可能一直是旧值，
          光看 (size, mtime) 会把正常工作的 ffmpeg 当成卡死；
        - ffprobe -count_packets 根本不写文件，只有读 I/O 在动。
        """
        if os.name != "nt":
            return None
        try:
            class _IOC(ctypes.Structure):
                _fields_ = [(n, ctypes.c_ulonglong) for n in
                            ("r_ops", "w_ops", "o_ops", "r_bytes", "w_bytes", "o_bytes")]
            c = _IOC()
            if ctypes.windll.kernel32.GetProcessIoCounters(int(proc._handle), ctypes.byref(c)):
                return (c.r_bytes, c.w_bytes, c.o_bytes, c.r_ops, c.w_ops)
        except Exception:
            return None
        return None

    def _run_killable(self, args, watch=None, capture=False):
        """跑一个能被「中止」按钮随时杀掉的子进程。

        两点讲究：
        - 卡死判据是「多久没进展」而不是「一共跑了多久」。用固定总时长上限的话，
          一小时的片子用 CPU 编码本来就要跑很久，会被当成挂死强杀掉。
        - 起进程之前再查一次取消标志：否则「用户中止 -> 主线程发现 cur_proc 还是
          空的 -> 什么都没杀 -> 这边接着把 ffmpeg 起起来」，中止就落空了。

        返回 (returncode, 输出字节)。capture=True 收 stdout，否则收 stderr。
        """
        if self.cancel_flag.is_set():
            return 1, b"cancelled"
        try:
            sink = tempfile.TemporaryFile()
            proc = subprocess.Popen(
                args,
                stdout=sink if capture else subprocess.DEVNULL,
                stderr=subprocess.DEVNULL if capture else sink,
                creationflags=CREATE_NO_WINDOW)
        except Exception as e:
            return 1, str(e).encode()

        self.cur_proc = proc
        stopped = None
        last_mark, last_move = None, time.monotonic()
        try:
            while proc.poll() is None:
                if self.cancel_flag.is_set():
                    stopped = b"cancelled"
                    break
                # 两个信号取并集，任一个在动就算有进展：
                # - 纯 CPU 编码阶段 I/O 计数可能长时间不变（输入早读完了）；
                # - +faststart 原地搬移时文件大小和 mtime 又可能都不变。
                # 只用其中一个都会误杀正在正常工作的 ffmpeg。
                fmark = None
                if watch is not None:
                    try:
                        st = watch.stat()
                        fmark = (st.st_size, st.st_mtime_ns)
                    except OSError:
                        fmark = None
                iomark = self._io_mark(proc)
                mark = (iomark, fmark) if (iomark is not None or fmark is not None) else None
                if mark is not None:
                    if mark != last_mark:
                        last_mark, last_move = mark, time.monotonic()
                    elif time.monotonic() - last_move > self.STALL_SECS:
                        stopped = b"stalled"
                        break
                # Windows 等待进程句柄，短片和探测完成时立即继续。
                try:
                    proc.wait(timeout=0.25)
                except subprocess.TimeoutExpired:
                    pass
            if stopped is None and self.cancel_flag.is_set():
                stopped = b"cancelled"
            if stopped is not None:
                try:
                    proc.kill()
                    proc.wait(timeout=10)
                except Exception:
                    pass
                return 1, stopped
            # 只取末尾：严重损坏的长片会刷出海量逐包错误，整份读回来能把内存打爆，
            # 而我们只需要最后那一行报错。
            sink.seek(0, os.SEEK_END)
            size = sink.tell()
            sink.seek(max(0, size - 65536))
            return proc.returncode, sink.read()
        except Exception as e:
            return 1, str(e).encode()
        finally:
            self.cur_proc = None
            try:
                sink.close()
            except Exception:
                pass

    def _video_stats(self, path, index=None):
        """拿到某条视频流的 (时长, 包数)。

        不能用容器总时长当参照：
        - 视频只剩 0.4 秒但音频还有 1 秒时，容器时长仍是 1 秒 —— 截断被放过；
        - mkv 里视频流没有独立 duration、字幕拖到 10 秒时，容器就是 10 秒 ——
          正常输出反而被判成不完整。
        两种情况我都实测过。所以只认视频流自己的时长，拿不到就数包。
        """
        sel = "v:0" if index is None else f"{index}"
        args = [self.ffprobe, "-v", "error", "-select_streams", sel,
                "-count_packets", "-show_entries",
                "stream=duration,nb_read_packets", "-of", "json", str(path)]
        rc, out = self._run_killable(args, capture=True)
        # 分清三件事，后果完全不同：
        #   bad     文件本身读不了（ffprobe 跑完了但报错）-> 产出有问题，要拦
        #   unknown 探测自己被中止/判卡死杀掉了 -> 无从判断，不能拿它当证据
        #   empty   能读，但里面确实没有视频流/一帧都没有 -> 要拦
        if rc != 0:
            killed = out in (b"cancelled", b"stalled")
            return ("unknown" if killed else "bad"), None, None
        try:
            st = json.loads(out.decode("utf-8", "replace")).get("streams") or []
            if not st:
                return "empty", None, None
            dur = st[0].get("duration")
            dur = float(dur) if dur not in (None, "N/A") else None
            pkts = st[0].get("nb_read_packets")
            pkts = int(pkts) if pkts not in (None, "N/A") else None
            if pkts == 0:
                return "empty", dur, 0
            return "ok", dur, pkts
        except Exception:
            return "unknown", None, None

    def _verify_output(self, out_path, job, fps_forced):
        """转完之后核对产出是不是完整的。

        ffmpeg 退出 0 完全不代表内容完整：源损坏/截断时它照样成功，只是悄悄
        少写一半帧（实测源 2.00 秒 60 帧 -> 输出 1.03 秒 31 帧，退出码 0）。
        比时长能抓住截断，比包数还能抓住中段丢帧。
        """
        src_state, src_dur, src_pkts = self._video_stats(job.path, job.vindex)
        out_state, out_dur, out_pkts = self._video_stats(out_path)

        # 源明明有视频流，产出却一条都读不出来 —— 空文件，绝不能放过。
        # 实测过 261 字节、没有任何视频流的 mp4 就这么落盘成了「成功」。
        if out_state == "empty":
            return False, "产出里读不到视频流或一帧都没有，是个空文件"
        if out_state == "bad":
            # 我们刚写出来的文件，ffprobe 却读不了 —— 那它就是坏的
            return False, "产出读不出来，不是个有效的视频文件"
        if out_state == "unknown" or self.cancel_flag.is_set():
            return False, "输出校验未完成"

        if src_state == "ok":
            # 视频流自己没有时长时，用「包数 ÷ 帧率」推，比拿容器总时长靠谱得多
            ref_dur = src_dur
            if not ref_dur and src_pkts and job.fps > 0:
                ref_dur = src_pkts / job.fps
            if ref_dur and out_dur:
                tol = max(0.5, min(ref_dur * 0.02, 2.0))
                if out_dur + tol < ref_dur:
                    return False, (f"输出视频只有 {out_dur:.2f} 秒，源是 {ref_dur:.2f} 秒，"
                                   f"源文件可能已损坏")
            if src_pkts and out_pkts:
                if fps_forced:
                    base = ref_dur * fps_forced if ref_dur else \
                        src_pkts * min(1.0, fps_forced / max(job.fps, 1e-6))
                    expect, slack = base, 0.97
                else:
                    expect, slack = src_pkts, 0.98
                if out_pkts < expect * slack - 1:
                    return False, (f"输出只有 {out_pkts} 帧，按源推算应有约 {expect:.0f} 帧，"
                                   f"中间可能丢帧")
        return True, ""

    def _remux_to_mp4(self, src, dest, job=None, *, add_silence=False):
        """复制选中的视频流，按需添加静音或带上原音轨。"""
        def produce(tmp):
            # 映射和扫描时选中的是同一条流。写死 0:V:0 的话，多视频流文件会
            # 按第二条流判定「合格」，却把第一条流原样搬进输出。
            vmap = f"0:{job.vindex}" if job is not None else "0:V:0"
            args = [self.ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", str(src)]
            if add_silence:
                args += ["-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000",
                         "-map", vmap, "-map", "1:a:0", "-c:v", "copy", "-c:a", "aac", "-shortest"]
            else:
                args += ["-map", vmap, "-map", "0:a?", "-c", "copy"]
            if job is not None and job.vcodec == "hevc":
                args += ["-tag:v", "hvc1"]
            args += ["-movflags", "+faststart", "-f", "mp4", str(tmp)]
            rc, err = self._run_killable(args, watch=tmp)
            if rc != 0:
                return False
            damage = decode_damage(err)
            if damage:
                self.log(f"      源文件有损坏，不做换壳：{damage}")
                return False
            if job is not None:
                good, why = self._verify_output(tmp, job, None)
                if not good:
                    self.log(f"      换壳结果不完整：{why}")
                    return False
            return True
        ok, err = atomic_write(dest, produce)
        if err:
            self.log(f"      {err}")
        return ok

    def _build_vf(self, mode, cfg, job=None):
        tw, th = cfg["target_w"], cfg["target_h"]
        if mode == "res":
            # 比例已经对，直接等比缩放到目标尺寸，不裁不补
            vf = f"scale={tw}:{th}:flags=lanczos"
        elif mode == "crop":
            vf = (f"scale={tw}:{th}:force_original_aspect_ratio=increase:"
                  f"force_divisible_by=2:flags=lanczos,crop={tw}:{th}")
        elif mode == "stretch":
            vf = f"scale={tw}:{th}:flags=lanczos"
        else:  # pad
            vf = (f"scale={tw}:{th}:force_original_aspect_ratio=decrease:"
                  f"force_divisible_by=2:flags=lanczos,"
                  f"pad={tw}:{th}:(ow-iw)/2:(oh-ih)/2:color=black")
        if cfg["sharpen"]:
            vf += ",unsharp=5:5:0.55:5:5:0.0"
        # 前面挂一个方形像素归一，非 1:1 的源(DV/DVD 这类)才有实际作用
        head = "scale='trunc(iw*sar/2)*2':ih,"
        if job is not None and job.interlaced:
            # 隔行源不去交错直接缩放会出梳齿
            head = "yadif=mode=0:deint=0," + head
        return head + vf + ",setsar=1,format=yuv420p"

    # 码率封顶：bufsize 超过 2^31 bit 时 ffmpeg 直接报 "out of range" 整批失败
    MAX_KBPS = 400000

    def _transcode(self, job, dest, mode, idx, total, cfg):
        tw, th = cfg["target_w"], cfg["target_h"]
        fps_s = cfg["fps"].strip()
        # 帧率既要有下限也要有上限：某些源(录屏/旧版 ffmpeg)会把 r_frame_rate
        # 报成 1000 甚至 2000，按它算码率会把 bufsize 撑爆，整批 exit 127。
        fps = float(fps_s) if fps_s else min(max(job.fps, 24.0), 120.0)

        kbps = tw * th * fps * BPP / 1000.0
        if cfg["codec"] == "h265":
            kbps *= 0.7
        kbps = int(round(kbps * cfg["bitrate_scale"]))
        kbps = max(200, min(kbps, self.MAX_KBPS))
        maxrate, bufsize = int(kbps * 1.5), int(kbps * 2)

        use_nv = (cfg["use_nvenc"] and self.nvenc_ok.get(cfg["codec"], False)
                  and self.nvenc_backend.get(cfg["codec"]) is not None)
        nv_enc = "hevc_nvenc" if cfg["codec"] == "h265" else "h264_nvenc"
        nv_hq_args = ["-c:v", nv_enc, "-preset", "p6", "-tune", "hq", "-rc", "vbr", "-cq", "19",
                      "-b:v", f"{kbps}k", "-maxrate", f"{maxrate}k", "-bufsize", f"{bufsize}k",
                      "-bf", "3", "-rc-lookahead", "20", "-spatial-aq", "1", "-aq-strength", "8"]
        nv_safe_args = ["-c:v", nv_enc, "-preset", "p4", "-rc", "vbr", "-cq", "19",
                        "-b:v", f"{kbps}k", "-maxrate", f"{maxrate}k", "-bufsize", f"{bufsize}k",
                        "-bf", "0"]
        # 不再写死 -level 5.1：2K/4K 配上高帧率会超出 5.1 的宏块率上限，
        # NVENC 会直接 "Invalid Level" 拒绝，整批 100% 失败。交给编码器自选。
        nv_common = (["-profile:v", "main", "-tag:v", "hvc1"] if cfg["codec"] == "h265"
                     else ["-profile:v", "high"])
        nv_hq_args += nv_common
        nv_safe_args += nv_common

        cpu_enc = "libx265" if cfg["codec"] == "h265" else "libx264"
        # CPU 走的是 CRF 恒定质量，码率倍率对它本来完全没作用（实测倍率 1 和 10
        # 出来的码率一模一样）。折算成 CRF：倍率翻倍 ≈ CRF 减 6。
        try:
            crf = 18 - 6 * math.log2(max(cfg["bitrate_scale"], 0.1))
        except ValueError:
            crf = 18
        crf = max(12, min(30, int(round(crf))))
        preset = cfg.get("cpu_preset", "veryfast")
        cpu_enc_args = ["-c:v", cpu_enc, "-preset", preset, "-crf", str(crf),
                        "-maxrate", f"{maxrate}k", "-bufsize", f"{bufsize}k"]
        cpu_enc_args += (["-tag:v", "hvc1"] if cfg["codec"] == "h265"
                         else ["-profile:v", "high"])
        enc = nv_enc if use_nv else cpu_enc

        in_args = ["-i", str(job.path)]
        # 按探测时选中的那条流的绝对索引来映射，和分类依据保持一致：
        # 多条视频流时 v:0 不一定是主画面
        map_args = ["-map", f"0:{job.vindex}"]
        if cfg["add_silent_audio"] and not job.has_audio:
            in_args += ["-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000"]
            map_args += ["-map", "1:a:0", "-shortest"]
        else:
            map_args += ["-map", "0:a?"]

        # mode_txt 放在 try 之前会因为 fit 值非法直接抛 KeyError 打断整批
        mode_txt = {"res": "缩放", "pad": "补黑边", "crop": "裁切",
                    "stretch": "拉伸"}.get(mode, mode)
        if use_nv:
            profile_text = "高质量档" if self.nvenc_profile[cfg["codec"]] == "hq" else "兼容档"
            engine = f"{self.nvenc_backend[cfg['codec']].label} · {profile_text}"
        else:
            engine = f"CPU · {CPU_PRESET_LABELS[preset]}"
        self.log(f"[{idx}/{total}] {job.rel}  {job.w}x{job.h} -> {tw}x{th} "
                 f"({mode_txt}, {kbps}kbps, {enc} · {engine})")

        err_box = {}

        def produce(tmp):
            def make_args(executable, hardware, profile):
                enc_args = ((nv_safe_args if profile == "safe" else nv_hq_args)
                            if hardware else cpu_enc_args)
                return ([executable, "-hide_banner", "-loglevel", "error", "-y"] + in_args +
                        ["-vf", self._build_vf(mode, cfg, job)] +
                        (["-r", str(fps)] if fps_s else []) + enc_args +
                        ["-c:a", "aac", "-b:a", "192k", "-ac", "2", "-ar", "48000"] +
                        map_args + ["-movflags", "+faststart", "-f", "mp4", str(tmp)])

            rc, err = self._run_encode_with_nvenc_fallback(
                cfg["codec"], use_nv, tmp, make_args,
            )
            if rc != 0:
                lines = err.decode("utf-8", "replace").strip().splitlines()
                if err == b"stalled":
                    err_box["msg"] = "判定为卡死：15 分钟没有任何读写和文件变化"
                elif err == b"cancelled":
                    err_box["msg"] = "已中止"
                else:
                    err_box["msg"] = f"exit {rc}：{lines[-1] if lines else '未知错误'}"
                return False
            damage = decode_damage(err)
            if damage:
                err_box["msg"] = f"源文件有损坏，成品不可信：{damage}"
                return False
            if err.strip():
                # 不在已知损坏特征里，不拦，但要让用户看见 ffmpeg 说了什么
                first = err.decode("utf-8", "replace").strip().splitlines()[0]
                self.log(f"      注意：ffmpeg 有提示（未判定为损坏）：{first}")
            # ffmpeg 退出 0 不代表内容完整：源损坏时它会照样成功但少写一半帧
            good, why = self._verify_output(tmp, job, float(fps_s) if fps_s else None)
            if not good:
                err_box["msg"] = why
                return False
            return True

        # 写临时文件、成功才改名：中途关窗不会在输出目录留下打不开的半成品，
        # 也不会毁掉上一轮已经转好的那份。
        ok, rename_err = atomic_write(dest, produce)
        if ok:
            self.log(f"      OK  {dest.stat().st_size / 1048576:.1f} MB")
            return True
        if self.cancel_flag.is_set():
            return False
        self.log(f"      失败（{rename_err or err_box.get('msg', '未知错误')}）")
        return False

    # ---------------- 关闭 ----------------

    def destroy(self):
        self.tour.stop()
        for timer in (self._pump_timer, self._welcome_timer):
            if timer is not None:
                self.after_cancel(timer)
        super().destroy()

    def _on_close(self):
        if self.rn_recovery:
            self._show_page("rename")
            if not messagebox.askyesno(
                    "改名恢复未完成",
                    "还有文件需要恢复原名。关闭会丢失本次恢复记录。\n"
                    "选择「否」可返回并点击「继续恢复」。仍要关闭吗？",
                    default="no", parent=self):
                return
        if self.worker and self.worker.is_alive():
            if not messagebox.askokcancel("还在处理中", "任务还没跑完，确定要退出吗？"):
                return
            self.cancel_flag.set()
            self._kill_current()
            # 等一下后台线程：不等的话解释器直接 finalize，
            # 临时文件来不及清理，输出目录会留下 .part 残骸
            try:
                self.worker.join(timeout=3)
            except Exception:
                pass
        self.save_config(silent=True)
        self.destroy()


def self_check():
    """--check：在一台新电脑上排查「为什么打不开 / 为什么转不了」。

    打包版是无控制台的窗口程序，print 看不见，所以结果同时写成
    txt 并弹窗显示。
    """
    L = []
    rc = 0
    L.append(f"{APP_NAME} {APP_VER}   by {APP_AUTHOR}")
    L.append("环境自检")
    L.append(f"  运行方式 : {'打包版 exe' if FROZEN else '源码'}")
    L.append(f"  程序目录 : {APP_DIR}")
    L.append(f"  配置文件 : {CONFIG_PATH}  ({'已存在' if CONFIG_PATH.exists() else '首次运行时创建'})")
    ff, fp = find_tool("ffmpeg"), find_tool("ffprobe")
    L.append(f"  ffmpeg   : {ff or '× 没找到'}")
    L.append(f"  ffprobe  : {fp or '× 没找到'}")

    if not ff or not fp:
        L.append("")
        L.append("  找不到 ffmpeg。打包版应在 exe 旁边有个 ffmpeg 文件夹，")
        L.append("  里面放 ffmpeg.exe 和 ffprobe.exe。多半是只拷了 exe。")
        L.append("  源码版请先安装：winget install Gyan.FFmpeg")
        rc = 1
    else:
        try:
            ff_run = run_hidden([ff, "-version"], timeout=5)
            fp_run = run_hidden([fp, "-version"], timeout=5)
            if ff_run.returncode or fp_run.returncode:
                raise RuntimeError("ffmpeg/ffprobe 启动后返回错误")
            ver = ff_run.stdout.decode("utf-8", "replace").splitlines()
            pver = fp_run.stdout.decode("utf-8", "replace").splitlines()
            L.append(f"  ffmpeg 版本 : {ver[0] if ver else '?'}")
            L.append(f"  ffprobe 版本: {pver[0] if pver else '?'}")

            gpus, gpu_error = query_nvidia_gpus()
            if gpus:
                for gpu in gpus:
                    L.append(f"  NVIDIA 显卡 : {gpu.name}  /  驱动 {gpu.driver}")
            else:
                L.append(f"  NVIDIA 显卡 : 未识别（{gpu_error or '以试编码结果为准'}）")

            backends = discover_backends(
                APP_DIR,
                frozen=FROZEN,
                meipass=getattr(sys, "_MEIPASS", None),
            )
            L.append("")
            L.append("NVENC 候选引擎（依次尝试）")
            if backends:
                for backend in backends:
                    meta = []
                    if backend.required_api:
                        meta.append(f"编译 API {backend.required_api}")
                    if backend.minimum_driver:
                        meta.append(f"标称最低 Windows 驱动 {backend.minimum_driver}")
                    suffix = f"（{'，'.join(meta)}）" if meta else ""
                    L.append(f"  - {backend.label}{suffix}")
                    L.append(f"    {backend.path}")
                    L.append(f"    {ffmpeg_version(backend)}")
            else:
                L.append("  × 没有找到任何 FFmpeg 编码候选")

            detection = detect_nvenc(backends)
            codec_names = {"h264": "H.264", "h265": "H.265"}
            L.append("")
            L.append("NVENC 实际一帧编码")
            for codec in ("h264", "h265"):
                chosen = detection.selected.get(codec)
                if chosen:
                    api = f"；驱动接口 API {chosen.driver_api}" if chosen.driver_api else ""
                    profile = "高质量参数档" if chosen.args_profile == "hq" else "兼容参数档"
                    L.append(f"  ✓ {codec_names[codec]}：{chosen.backend.label} · {profile}{api}")
                    if chosen.hq_failure:
                        L.append(f"      高质量档失败后兼容档成功：{chosen.hq_failure.summary}")
                else:
                    failure = best_failure(detection, codec)
                    reason = failure.summary if failure else "没有可用引擎"
                    L.append(f"  - {codec_names[codec]}：不可用（{reason}），正式任务使用 CPU")
                for attempt in detection.attempts.get(codec, []):
                    if attempt.ok:
                        break
                    failure = attempt.failure
                    L.append(f"      × {attempt.backend.label}："
                             f"{failure.summary if failure else '失败'}")

            L.append("")
            if detection.selected:
                L.append("  自检通过：CPU 编码可用，以上勾选格式也可用显卡加速。")
            else:
                L.append("  自检通过：CPU 编码可用；没有 NVENC 时只是速度较慢，不影响使用。")
            L.append("  Game Ready 与 Studio 驱动都可以；关键是驱动版本和显卡代际，不是名称。")
        except Exception as e:
            L.append(f"  × ffmpeg 跑不起来：{e}")
            rc = 1

    text = "\n".join(L)
    try:
        (APP_DIR / "自检报告.txt").write_text(text, encoding="utf-8")
    except Exception:
        pass
    if sys.stdout is not None:
        try:
            print(text)
        except Exception:
            pass
    if FROZEN:
        root = tk.Tk(); root.withdraw()
        if rc:
            messagebox.showerror("环境自检 — 有问题", text)
        else:
            messagebox.showinfo("环境自检 — 正常", text)
        root.destroy()
    return rc


if __name__ == "__main__":
    DPI_SCALE = enable_dpi_awareness()
    scale_spacing()
    if "--check" in sys.argv:
        sys.exit(self_check())
    App().mainloop()
