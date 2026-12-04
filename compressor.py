"""ALiaoSha-Image-Squeeze 压缩核心：参数化压缩 + 质量指标统计。

本文件为独立实现，不使用 GPL 项目的代码。
依赖：Pillow、numpy；可选外部工具：MozJPEG cjpeg/jpegtran（JPG）、oxipng（PNG 无损）。
外部工具缺失或失败时自动回退到 Pillow，保证功能始终可用。
"""

from __future__ import annotations

import math
import os
import subprocess
import sys
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Dict, Optional

import numpy as np
from PIL import Image, ImageSequence, PngImagePlugin

try:
    import oxipng  # pyoxipng：PNG 无损再优化
except ImportError:  # 打包环境缺少时静默回退
    oxipng = None


def _no_console_window() -> dict:
    """Windows 上隐藏子进程控制台窗口，避免压缩/预览时 cmd 窗口一闪一闪。

    外部编码器 cjpeg / jpegtran 是控制台程序，从图形界面启动时会附带弹出
    黑色命令行窗口；CREATE_NO_WINDOW（不创建控制台窗口）让它们完全在后台运行。
    """
    if os.name == "nt":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
    return {}


# MozJPEG 静态编码器；PyInstaller 打包时随 exe 一起放进临时目录
CJPEG_FILENAME = "cjpeg-static.exe"
# 静态版 jpegtran-static.exe 在部分 Windows 环境会被安全软件拒绝执行（WinError 5），
# 改用 MozJPEG 动态版 + 同目录 jpeg62.dll；功能相同（DCT 系数级无损）。
JPEGTRAN_FILENAME = "jpegtran-shared.exe"


def _resource_path(relative: str) -> str:
    """兼容源码运行与 PyInstaller 单文件打包后的资源路径。"""
    base = getattr(sys, "_MEIPASS", None)
    if not base:
        base = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(base, relative)

# 支持的输入格式
INPUT_EXTENSIONS = {
    ".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff", ".bmp", ".gif", ".ico"
}

# 输出格式到 Pillow 保存格式与扩展名的映射
FORMAT_MAP = {
    "PNG": ("PNG", ".png"),
    "JPG": ("JPEG", ".jpg"),
    "WebP": ("WEBP", ".webp"),
    "TIFF": ("TIFF", ".tiff"),
    "ICO": ("ICO", ".ico"),
    "GIF": ("GIF", ".gif"),
}

# ICO 可用尺寸档位
ICO_SIZES = [16, 32, 48, 64, 128, 256]

# PNG 调色板颜色档位（画质模式的固定映射）
COLOR_STEPS = [8, 16, 32, 64, 128, 256]
# 自动挑最优的 PNG 档位：固定档 + 10%~90% 比例档 + 512（Pillow 上限 256，
# 这里 512 表示“不量化、保留全色”，避免误标成 512 色）。
PNG_AUTO_STEPS = [8, 16, 32, 64, 128, 256, 512]
# 自动挑最优的 JPG 档位：网页版同款 11 档质量 × 色度采样开/关
JPG_AUTO_QUALITIES = [30, 40, 50, 60, 70, 75, 80, 85, 90, 95, 100]
JPG_AUTO_SUBSAMPLINGS = ["4:4:4", "4:2:0"]
# 大小模式 TIFF 遍历的压缩算法（质量二分对无损 TIFF 无意义）
TIFF_SEARCH_METHODS = ["Deflate", "LZW", "PackBits", "不压缩"]
TIFF_SEARCH_DEFLATE_LEVELS = [0, 4, 6, 9]
# 大小模式容差：输出与上限差在 2% 以内即停止搜索（原版同款策略）
SIZE_TOLERANCE = 0.02

# 能真正做到像素级零误差的格式。JPG 本身是有损编码，但如果源文件就是 JPG
# 且用 jpegtran 做 DCT 系数拷贝，也能做到像素零误差（见 can_coefficient_lossless_jpeg）。
# GIF（最多 256 色）、ICO（正方形画布 + 尺寸档位）在标准定义下无法无损。
LOSSLESS_NATIVE_FORMATS = ("PNG", "WebP", "TIFF")

SOURCE_FORMAT = {
    ".jpg": "JPG", ".jpeg": "JPG", ".png": "PNG", ".webp": "WebP",
    ".tif": "TIFF", ".tiff": "TIFF", ".ico": "ICO", ".gif": "GIF",
}


def format_size(size: int) -> str:
    """把字节数格式化为易读字符串，例如 640.55 KB。"""
    if size is None:
        return "-"
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            if unit == "B":
                return f"{int(value)} B"
            return f"{value:.2f} {unit}"
        value /= 1024
    return f"{value:.2f} GB"


def accept_size(target: Optional[int], size: int) -> bool:
    """大小模式判定：目标内，或超出不足 2%（原版容差策略）均视为达标。"""
    if target is None:
        return True
    return size <= target * (1 + SIZE_TOLERANCE)


def has_jpegtran() -> bool:
    """外部 jpegtran 是否存在（系数级无损需要它）。"""
    return os.path.isfile(_resource_path(JPEGTRAN_FILENAME))


def can_coefficient_lossless_jpeg(settings: Settings, source: Path) -> bool:
    """源 JPG + 输出 JPG + 不缩放 + 有 jpegtran 时，可做 DCT 系数级无损。"""
    return (
        settings.mode == "lossless"
        and resolve_format(settings, source) == "JPG"
        and Path(source).suffix.lower() in (".jpg", ".jpeg")
        and settings.resize_mode == "保持原始尺寸"
        and has_jpegtran()
    )


def compress_lossless_jpeg(source: Path, settings: Settings) -> Optional[bytes]:
    """用 jpegtran 拷贝 DCT 系数：像素零误差，通常体积还会略降。

    失败返回 None，让调用方回退到“最高画质重新编码”的老路径。
    """
    if not can_coefficient_lossless_jpeg(settings, source):
        return None
    args = [_resource_path(JPEGTRAN_FILENAME), "-copy", "all", "-optimize"]
    if settings.jpeg_progressive:
        args.append("-progressive")
    args.append(str(source))
    try:
        result = subprocess.run(
            args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120,
            **_no_console_window()
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0 or not result.stdout:
        return None
    return result.stdout


@dataclass
class Settings:
    """压缩参数，界面上的所有控件都写回到这里。"""

    mode: str = "quality"            # quality（画质模式） / size（大小模式） / lossless（无损模式）
    quality: int = 60                # 画质模式专用：1-100
    max_output_size: int = 500       # 大小模式专用：输出上限数值
    size_unit: str = "KB"            # 大小模式专用：B / KB / MB / %
    output_format: str = "PNG"       # PNG / JPG / WebP / TIFF / 和输入保持一致

    jpeg_subsampling: str = "自动"   # 自动 / 4:4:4 / 4:2:2 / 4:2:0
    jpeg_progressive: bool = True
    auto_best: bool = False          # 画质模式：PNG/JPG 自动试多档，按 RMSE + 体积挑推荐
    preserve_animation: bool = True  # WebP 输出：GIF/APNG/WebP 源保留动画帧
    png_optimize_level: int = 3      # 0-10，仅无损模式 + PNG 有效
    tiff_method: str = "LZW"         # LZW / Deflate / PackBits / 不压缩
    tiff_level: int = 4              # 0-9
    ico_size: int = 64               # ICO 图标边长：16/32/48/64/128/256
    gif_colors: int = 256            # GIF 调色板颜色数 2-256

    # 图片尺寸：与原版一致的 7 种调整方式
    # 保持原始尺寸 / 指定像素 / 百分比 / 短边 / 长边 / 宽度 / 高度
    resize_mode: str = "保持原始尺寸"
    resize_width: int = 0            # 指定像素/宽度：目标像素
    resize_height: int = 0           # 指定像素/高度：目标像素
    resize_percent_width: int = 100  # 百分比：宽百分比
    resize_percent_height: int = 100 # 百分比：高百分比
    resize_edge: int = 0             # 短边/长边：目标边长像素
    do_not_enlarge: bool = False     # 不要放大：目标尺寸不超过原图
    keep_aspect_ratio: bool = False  # 保持长宽比：百分比模式下以宽度为准

    lossless: bool = False           # 兼容旧字段：实际无损由 mode == "lossless" 决定
    keep_metadata: bool = True

    same_folder: bool = True
    output_folder: str = ""
    keep_structure: bool = True
    skip_if_bigger: bool = True
    move_original: bool = False
    keep_dates: bool = False         # 兼容旧字段：实际由下面三个独立开关决定
    keep_created: bool = False       # 保留创建时间
    keep_modified: bool = False      # 保留修改时间
    keep_accessed: bool = False      # 保留访问时间

    suffix: str = "_squeezed"
    use_suffix: bool = True  # 关闭时输出文件名不追加后缀，同目录输出会覆盖源文件

    def target_bytes(self, original_size: int) -> Optional[int]:
        """只在大小模式返回输出上限字节数；画质模式返回 None，保证体积设置不参与。"""
        if self.mode != "size":
            return None
        if self.size_unit == "%":
            return max(1, int(original_size * self.max_output_size / 100))
        factor = {"B": 1, "KB": 1024, "MB": 1024 ** 2}.get(self.size_unit, 1024)
        return max(1, int(self.max_output_size * factor))


def colors_for_quality(quality: int) -> int:
    """把 1-100 的质量映射到 PNG 调色板颜色数（8 到 256）。"""
    q = max(1, min(100, int(quality)))
    index = int(round((q - 1) / 99 * (len(COLOR_STEPS) - 1)))
    return COLOR_STEPS[index]


def count_unique_colors(image: Image.Image) -> int:
    """统计图像中不同颜色的数量（RGB 空间）。"""
    colors = image.convert("RGB").getcolors(maxcolors=1 << 24)
    return len(colors) if colors is not None else 0


def _png_compress_level(level: int) -> int:
    return max(0, min(9, int(round(level * 0.9))))


def _subsampling_code(name: str) -> int:
    return {"自动": -1, "4:4:4": 0, "4:2:2": 1, "4:2:0": 2}.get(name, -1)


def _encode_jpeg_mozjpeg(image: Image.Image, settings: Settings, quality: int) -> Optional[bytes]:
    """用 MozJPEG 编码 JPG，成功返回字节；失败返回 None 让调用方回退 Pillow。"""
    cjpeg = _resource_path(CJPEG_FILENAME)
    if not os.path.isfile(cjpeg):
        return None
    ppm = BytesIO()
    image.save(ppm, format="PPM")
    subsampling = _subsampling_code(settings.jpeg_subsampling)
    # MozJPEG 不传 -sample 时默认 4:4:4，体积偏大；自动档显式用 4:2:0。
    # 1=4:2:2，2=4:2:0，-1=自动（按 4:2:0）。
    sample = {0: "1x1", 1: "2x1"}.get(subsampling, "2x2")
    args = [cjpeg, "-quality", str(quality), "-sample", sample]
    if settings.jpeg_progressive:
        args.append("-progressive")
    try:
        result = subprocess.run(
            args,
            input=ppm.getvalue(),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=120,
            **_no_console_window()
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0 or not result.stdout:
        return None
    return result.stdout


def _optimize_png_oxipng(data: bytes, level: int) -> bytes:
    """用 oxipng 对 PNG 字节做无损再优化；失败时返回原字节。"""
    if oxipng is None:
        return data
    try:
        # oxipng 的 level 0-6；按界面优化级别 0-10 映射
        ox_level = max(0, min(6, int(round(level * 0.6))))
        return oxipng.optimize_from_memory(data, level=ox_level)
    except Exception:
        return data


def _tiff_compression(name: str) -> Optional[str]:
    return {
        "LZW": "lzw",
        "Deflate": "deflate",
        "PackBits": "packbits",
        "不压缩": None,
    }.get(name, "lzw")


def read_animation(source: Path, max_frames: int = 120) -> Optional[dict]:
    """读取 GIF / APNG / 动画 WebP 的逐帧数据；静态图返回 None。

    只保存展示必需的信息：帧图像、每帧时长、循环次数、背景色。
    """
    source = Path(source)
    if source.suffix.lower() not in (".gif", ".webp", ".png"):
        return None
    try:
        with Image.open(source) as image:
            if getattr(image, "n_frames", 1) <= 1:
                return None
            frames = []
            durations = []
            for index, frame in enumerate(ImageSequence.Iterator(image)):
                if index >= max_frames:
                    break
                frame.load()
                frames.append(frame.copy())
                duration = frame.info.get("duration", 0)
                durations.append(int(duration) if duration else 100)
            loop = int(image.info.get("loop", 0) or 0)
            background = image.info.get("background")
    except Exception:
        return None
    if len(frames) < 2:
        return None
    return {
        "frames": frames,
        "durations": durations,
        "loop": loop,
        "background": background,
        "truncated": getattr(image, "n_frames", len(frames)) > len(frames),
    }


def resize_for_output(image: Image.Image, settings: "Settings") -> Image.Image:
    """按原版 7 种调整方式计算输出尺寸，使用 Lanczos 重采样。"""
    mode = settings.resize_mode
    if mode == "保持原始尺寸":
        return image

    width, height = image.size
    if mode == "指定像素":
        # 指定像素：宽高独立设置，缺少的一边按原图尺寸处理（不做比例换算）
        target_w = int(settings.resize_width) if settings.resize_width > 0 else width
        target_h = int(settings.resize_height) if settings.resize_height > 0 else height
    elif mode == "百分比":
        pw = max(1, int(settings.resize_percent_width))
        ph = pw if settings.keep_aspect_ratio else max(1, int(settings.resize_percent_height))
        target_w = max(1, round(width * pw / 100))
        target_h = max(1, round(height * ph / 100))
    elif mode in ("短边", "长边"):
        edge = max(1, int(settings.resize_edge))
        if mode == "短边":
            if width <= height:
                target_w, target_h = edge, max(1, round(height * edge / width))
            else:
                target_w, target_h = max(1, round(width * edge / height)), edge
        else:
            if width >= height:
                target_w, target_h = edge, max(1, round(height * edge / width))
            else:
                target_w, target_h = max(1, round(width * edge / height)), edge
    elif mode == "宽度":
        target_w = max(1, int(settings.resize_width))
        target_h = max(1, round(height * target_w / width))
    elif mode == "高度":
        target_h = max(1, int(settings.resize_height))
        target_w = max(1, round(width * target_h / height))
    else:
        return image

    if settings.do_not_enlarge:
        target_w = min(target_w, width)
        target_h = min(target_h, height)
    target = (max(1, target_w), max(1, target_h))
    if target == image.size:
        return image
    return image.resize(target, Image.Resampling.LANCZOS)


def _metadata_kwargs(image: Image.Image, keep: bool) -> dict:
    """保留常见的元数据（icc 色彩配置、dpi、gamma 等）。"""
    if not keep:
        return {}
    info = image.info or {}
    kwargs: dict = {}
    if info.get("icc_profile"):
        kwargs["icc_profile"] = info["icc_profile"]
    if info.get("dpi"):
        kwargs["dpi"] = info["dpi"]
    if info.get("gamma"):
        kwargs["gamma"] = info["gamma"]
    if info.get("transparency") is not None:
        kwargs["transparency"] = info["transparency"]
    return kwargs


def resolve_format(settings: Settings, source: Path) -> str:
    """确定实际输出格式。"""
    if settings.output_format == "和输入保持一致":
        ext = source.suffix.lower()
        if ext == ".jpg":
            return "JPG"
        if ext == ".png":
            return "PNG"
        if ext == ".webp":
            return "WebP"
        if ext in (".tif", ".tiff"):
            return "TIFF"
        if ext == ".ico":
            return "ICO"
        if ext == ".gif":
            return "GIF"
        return "PNG"
    return settings.output_format


def resolve_lossless_format(settings: Settings, source: Path) -> tuple[str, str, str]:
    """无损模式下确定输出格式与「变大跳过」策略。

    尊重用户选的输出格式，绝不擅自改成别的格式。
    用户说的「格式 A 改成格式 B 要无损」是指源图格式 A → 用户选的输出格式 B
    这种跨格式转换要零误差；程序不能替用户改格式。

    返回 (格式, 提示, 跳过策略)。跳过策略四种：
    - ignore：PNG / WebP / TIFF 能像素级零误差，变大照常保存；
    - coeff ：源 JPG 不缩放 + jpegtran 系数拷贝，像素零误差，变大照常保存；
    - force ：JPG / GIF / ICO 做不到零误差，按本身格式最高质量输出，变大则跳过；
    - normal：非无损模式，跟随用户的 skip_if_bigger 设置。
    """
    fmt = resolve_format(settings, source)
    if settings.mode != "lossless":
        return fmt, "", "normal"
    if can_coefficient_lossless_jpeg(settings, source):
        return fmt, "JPG 系数级无损（DCT 系数拷贝，像素零误差）", "coeff"
    if fmt in LOSSLESS_NATIVE_FORMATS:
        return fmt, "", "ignore"
    return (
        fmt,
        f"{fmt} 本身无法像素级零误差，已按最高画质输出",
        "force",
    )


def _png_encode_bytes(
    base: Image.Image,
    source_image: Image.Image,
    colors: Optional[int],
    has_alpha: bool,
    settings: Settings,
    meta: dict,
) -> bytes:
    """PNG 单档编码。colors=None 表示不量化（无损 / 512 原色档）。"""
    if colors is None:
        out = base
    else:
        colors = max(2, min(256, int(colors)))
        need_quantize = has_alpha or count_unique_colors(base) > colors
        if need_quantize:
            dither = Image.Dither.FLOYDSTEINBERG if settings.quality < 90 else Image.Dither.NONE
            method = Image.Quantize.FASTOCTREE if has_alpha else Image.Quantize.MEDIANCUT
            out = base.quantize(colors=colors, method=method, dither=dither)
        else:
            out = base
    save_kwargs = {"format": "PNG", "optimize": True}
    if settings.mode == "lossless":
        save_kwargs["compress_level"] = _png_compress_level(settings.png_optimize_level)
    if settings.keep_metadata:
        pnginfo = PngImagePlugin.PngInfo()
        for key, value in (source_image.info or {}).items():
            if isinstance(value, str) and key not in ("icc_profile", "gamma", "dpi"):
                pnginfo.add_text(str(key), value)
        save_kwargs["pnginfo"] = pnginfo
    save_kwargs.update(meta)
    buffer = BytesIO()
    out.save(buffer, **save_kwargs)
    return buffer.getvalue()


def _jpeg_encode_bytes(base: Image.Image, settings: Settings, quality: int,
                       subsampling: Optional[str] = None) -> bytes:
    """JPG 单档编码；自动挑档时可临时覆盖色度采样。"""
    out = base.convert("RGB")
    trial = Settings(**vars(settings))
    if subsampling:
        trial.jpeg_subsampling = subsampling
    moz = _encode_jpeg_mozjpeg(out, trial, quality)
    if moz is not None:
        return moz
    buffer = BytesIO()
    out.save(
        buffer, format="JPEG", quality=quality, optimize=True,
        progressive=trial.jpeg_progressive,
        subsampling=_subsampling_code(trial.jpeg_subsampling),
    )
    return buffer.getvalue()


def _auto_best_encode(base: Image.Image, source_image: Image.Image, fmt: str,
                      settings: Settings, has_alpha: bool, meta: dict,
                      source_size: Optional[int] = None) -> tuple[bytes, dict]:
    """画质模式“自动挑最优”：试多档后按 RMSE + 体积评分，返回推荐字节与候选表。"""
    candidates = []
    data_by_index = []
    if fmt == "PNG":
        # 8 个固定档（含 0=自动、512=原色）+ 10%~90% 比例档 = 17 档，
        # 与网页版档位数量对齐。比例按调色板上限 256 计算，避免大图全挤到 256。
        steps = [0] + list(PNG_AUTO_STEPS)
        steps += [max(2, min(256, int(256 * ratio / 100))) for ratio in range(10, 100, 10)]
        for colors in steps:
            if colors == 0:
                label = "自动"
            elif colors >= 512:
                label = "原色"
            else:
                label = f"{colors} 色"
            data = _png_encode_bytes(
                base, source_image, None if colors in (0, 512) else colors,
                has_alpha, settings, meta
            )
            with Image.open(BytesIO(data)) as decoded:
                decoded.load()
                metrics = compute_metrics(base, decoded)
            candidates.append({
                "label": label, "size": len(data),
                "rmse": metrics["rmse"], "max_error": metrics["max_error"],
            })
            data_by_index.append(data)
    else:
        for quality in JPG_AUTO_QUALITIES:
            for sub in JPG_AUTO_SUBSAMPLINGS:
                data = _jpeg_encode_bytes(base, settings, quality, sub)
                with Image.open(BytesIO(data)) as decoded:
                    decoded.load()
                    metrics = compute_metrics(base, decoded)
                candidates.append({
                    "label": f"q{quality} / {sub}", "size": len(data),
                    "rmse": metrics["rmse"], "max_error": metrics["max_error"],
                })
                data_by_index.append(data)

    max_size = max((c["size"] for c in candidates), default=1) or 1
    max_rmse = max((c["rmse"] for c in candidates), default=0) or 1
    for candidate in candidates:
        score = candidate["rmse"] / max_rmse + candidate["size"] / max_size
        # 默认“变大就跳过”，因此超过源文件体积的档位降权，推荐更可用的结果。
        if source_size and candidate["size"] > source_size:
            score += 1.0
        candidate["score"] = round(score, 4)
    best_index = min(range(len(candidates)), key=lambda i: candidates[i]["score"])
    candidates[best_index]["recommended"] = True
    info = {
        "strategy": f"auto_best_{fmt.lower()}",
        "candidates": candidates,
        "recommended_label": candidates[best_index]["label"],
    }
    return data_by_index[best_index], info


def compress_to_bytes(
    image: Image.Image,
    fmt: str,
    settings: Settings,
    quality: Optional[int] = None,
    with_info: bool = False,
    animation: Optional[dict] = None,
    source_size: Optional[int] = None,
) -> bytes:
    """把一张 PIL 图像按指定格式与质量压缩为字节。

    with_info=True 时返回 (字节, 信息字典)，供自动挑档与大小模式展示策略。
    """
    lossless_active = settings.mode == "lossless"
    # 尊重用户选的输出格式，绝不擅自改成别的格式。
    # 源图格式 A → 用户选的输出格式 B（如 JPG→PNG）这种跨格式转换，
    # 只要 B 是原生无损格式就天然零误差，无需改格式（此时 fmt 已经是 B）。
    # 若 B 本身无法零误差（JPG/GIF/ICO），按各自最高画质输出，
    # 是否跳过变大的文件由 compress_file 决定。
    if lossless_active and fmt in ("JPG", "GIF"):
        settings = Settings(**vars(settings))
        if fmt == "JPG":
            settings.quality = 100
            settings.jpeg_subsampling = "4:4:4"
        else:
            settings.gif_colors = 256
    q = settings.quality if quality is None else quality
    q = max(1, min(100, int(q)))
    # 图片尺寸缩放：三个模式都生效，属于输出参数而非画质参数。
    image = resize_for_output(image, settings)
    # RGBA/LA 本身就是带透明通道的模式；P 模式则要看 transparency 信息。
    # 旧判断要求所有模式都带 transparency，导致 RGBA/LA 被错误转成 RGB 并丢透明。
    has_alpha = image.mode in ("RGBA", "LA") or (
        image.mode == "P" and "transparency" in image.info
    )
    base = image.convert("RGBA" if has_alpha else "RGB")
    meta = _metadata_kwargs(image, settings.keep_metadata)
    buffer = BytesIO()
    info: dict = {"strategy": "quality", "candidates": []}

    # 画质模式自动挑最优：PNG 试 17 档颜色，JPG 试 11 档质量 × 2 种色度采样
    if settings.auto_best and settings.mode == "quality" and fmt in ("PNG", "JPG"):
        data, extra = _auto_best_encode(
            base, image, fmt, settings, has_alpha, meta, source_size
        )
        info.update(extra)
        return (data, info) if with_info else data

    if fmt == "PNG":
        # 无损是独立模式；画质/大小模式都是有损，不读无损开关。
        colors = None if lossless_active else colors_for_quality(q)
        data = _png_encode_bytes(base, image, colors, has_alpha, settings, meta)
        if lossless_active:
            # oxipng 做无损再优化，通常能比 Pillow 再小 10-20%
            data = _optimize_png_oxipng(data, settings.png_optimize_level)
        buffer = BytesIO(data)
        info["strategy"] = "lossless" if lossless_active else "palette"

    elif fmt == "JPG":
        buffer = BytesIO(_jpeg_encode_bytes(base, settings, q))

    elif fmt == "WebP":
        # WebP 有原生无损档：lossless=True 时像素完全一致，quality 被忽略。
        save_kwargs = {"format": "WEBP", "method": 6}
        if lossless_active:
            save_kwargs["lossless"] = True
        else:
            save_kwargs["quality"] = q
        if animation and settings.preserve_animation:
            # 动图：逐帧缩放、保留帧延迟与循环次数，不再只取第一帧
            frames = []
            for frame in animation["frames"]:
                resized = frame
                if frame.size != base.size:
                    resized = frame.resize(base.size, Image.Resampling.LANCZOS)
                alpha = resized.mode in ("RGBA", "LA") or (
                    resized.mode == "P" and "transparency" in resized.info
                )
                frames.append(resized.convert("RGBA" if alpha else "RGB"))
            save_kwargs.update({
                "save_all": True,
                "append_images": frames[1:],
                "duration": animation["durations"][:len(frames)],
                "loop": animation["loop"],
            })
            background = animation.get("background")
            if isinstance(background, str):
                save_kwargs["background"] = background
            elif isinstance(background, (tuple, list)) and len(background) >= 3:
                save_kwargs["background"] = tuple(background[:3])
            save_kwargs.update(meta)
            frames[0].save(buffer, **save_kwargs)
            info["strategy"] = "animated_webp"
            info["animated_frames"] = len(frames)
            info["animation_truncated"] = bool(animation.get("truncated"))
        else:
            save_kwargs.update(meta)
            base.save(buffer, **save_kwargs)

    elif fmt == "TIFF":
        save_kwargs = {
            "format": "TIFF",
            "compression": _tiff_compression(settings.tiff_method),
        }
        if settings.tiff_method == "Deflate":
            save_kwargs["compressionlevel"] = max(0, min(9, settings.tiff_level))
        save_kwargs.update(meta)
        base.save(buffer, **save_kwargs)

    elif fmt == "ICO":
        # ICO 图标：按设定边长等比缩放，保留透明通道
        ico_source = image.copy()
        if ico_source.mode not in ("RGB", "RGBA"):
            ico_source = ico_source.convert(
                "RGBA" if "A" in ico_source.getbands() else "RGB"
            )
        side = int(settings.ico_size) if settings.ico_size in ICO_SIZES else 64
        ico_source.thumbnail((side, side), Image.Resampling.LANCZOS)
        # 居中放到正方形透明画布，符合 ICO 规范
        canvas = Image.new("RGBA", (side, side), (0, 0, 0, 0))
        offset = ((side - ico_source.width) // 2, (side - ico_source.height) // 2)
        if ico_source.mode == "RGBA":
            canvas.paste(ico_source, offset)
        else:
            canvas.paste(ico_source.convert("RGBA"), offset)
        canvas.save(buffer, format="ICO", sizes=[(side, side)])

    elif fmt == "GIF":
        # GIF 调色板：按设定颜色数量化，支持透明
        colors = max(2, min(256, int(settings.gif_colors)))
        gif_source = image.copy()
        if gif_source.mode not in ("RGB", "RGBA"):
            gif_source = gif_source.convert(
                "RGBA" if "A" in gif_source.getbands() else "RGB"
            )
        if gif_source.mode == "RGBA":
            out = gif_source.quantize(colors=colors, method=Image.Quantize.FASTOCTREE)
        else:
            out = gif_source.quantize(colors=colors, method=Image.Quantize.MEDIANCUT)
        out.save(buffer, format="GIF", optimize=True)

    else:
        raise ValueError(f"不支持的输出格式: {fmt}")

    return (buffer.getvalue(), info) if with_info else buffer.getvalue()


def fit_to_target(
    image: Image.Image,
    fmt: str,
    settings: Settings,
    target: int,
    with_info: bool = False,
) -> bytes:
    """大小模式：在 2% 容差内挑尽量小的输出。

    - JPG / PNG / WebP：二分搜索最大可用质量；
    - TIFF：遍历 Deflate / LZW / PackBits / 不压缩取最小（质量二分对无损 TIFF 无效）；
    - GIF / ICO：质量参数不起作用的格式只编码一次。

    大小模式只读取目标大小与格式参数；画质模式的质量数值与无损模式都不参与。
    """
    settings = Settings(**vars(settings))
    settings.mode = "size"
    settings.lossless = False
    settings.auto_best = False
    limit = target * (1 + SIZE_TOLERANCE)
    info: dict = {"strategy": "quality_binary", "candidates": [], "tolerance": SIZE_TOLERANCE}

    def finish(data: bytes):
        return (data, info) if with_info else data

    if fmt == "TIFF":
        best = None
        best_method = ""
        for method in TIFF_SEARCH_METHODS:
            for level in (TIFF_SEARCH_DEFLATE_LEVELS if method == "Deflate" else [0]):
                trial = Settings(**vars(settings))
                trial.tiff_method = method
                trial.tiff_level = level
                data = compress_to_bytes(image, fmt, trial, 100)
                if best is None or len(data) < len(best):
                    best, best_method = data, f"{method} level {level}"
        info["strategy"] = "tiff_traversal"
        info["recommended_label"] = best_method
        return finish(best)

    if fmt in ("GIF", "ICO"):
        info["strategy"] = "fixed_quality"
        return finish(compress_to_bytes(image, fmt, settings, 100))

    best = compress_to_bytes(image, fmt, settings, 100)
    if len(best) <= limit:
        return finish(best)
    low, high, best = 1, 100, None
    while low <= high:
        mid = (low + high) // 2
        data = compress_to_bytes(image, fmt, settings, mid)
        if len(data) <= limit:
            best = data
            low = mid + 1
        else:
            high = mid - 1
    if best is not None:
        return finish(best)
    return finish(compress_to_bytes(image, fmt, settings, 1))


def compute_metrics(original: Image.Image, compressed: Image.Image) -> Dict[str, float]:
    """计算最大误差、RMSE（均方根误差）与压缩后独特颜色数。"""
    left = np.asarray(original.convert("RGB"), dtype=np.int16)
    right_image = compressed.convert("RGB")
    if right_image.size != original.size:
        right_image = right_image.resize(original.size, Image.Resampling.LANCZOS)
    right = np.asarray(right_image, dtype=np.int16)
    diff = right - left
    rmse = float(np.sqrt(np.mean(diff.astype(np.float64) ** 2)))
    max_error = int(np.max(np.abs(diff))) if diff.size else 0
    return {
        "max_error": max_error,
        "rmse": round(rmse, 2),
        "unique_colors": count_unique_colors(right_image),
    }


def output_path_for(source: Path, settings: Settings, fmt: str) -> Path:
    """计算输出路径。

    use_suffix=False 时不追加后缀；此时若输出到源目录且格式一致，
    target 会与 source 相同，即直接替换源文件（界面需先弹窗确认）。
    """
    pillow_format, ext = FORMAT_MAP.get(fmt, ("PNG", ".png"))
    del pillow_format
    suffix = settings.suffix if settings.use_suffix else ""
    name = source.stem + suffix + ext
    if settings.same_folder:
        return source.with_name(name)
    folder = Path(settings.output_folder) if settings.output_folder else source.parent
    if settings.keep_structure:
        try:
            relative = source.parent.relative_to(folder)
            folder = folder / relative
        except ValueError:
            pass
    return folder / name


def _copy_file_times(source: Path, target: Path, stat_result,
                     keep_created: bool = False, keep_modified: bool = False,
                     keep_accessed: bool = False) -> None:
    """按三个独立开关把源文件的创建/修改/访问时间复制到目标文件。

    Windows 上创建时间需要 pywin32；读取源文件属性时用 FILE_READ_ATTRIBUTES
    而不是 GENERIC_READ，避免读操作本身改写访问时间。
    """
    if not (keep_created or keep_modified or keep_accessed):
        return
    # Windows：一次读取源文件的三个时间，一次写入目标文件。
    # 不能再混用 os.utime(stat_result) 与 SetFileTime(GetFileTime)：
    # 两者读取时间点的不同会造成访问时间差几十到几百毫秒的竞态。
    if os.name == "nt":
        try:
            import win32file
            share = win32file.FILE_SHARE_READ | win32file.FILE_SHARE_WRITE
            src_handle = win32file.CreateFile(
                str(source), 0x80,  # FILE_READ_ATTRIBUTES
                share, None, win32file.OPEN_EXISTING,
                win32file.FILE_ATTRIBUTE_NORMAL, None,
            )
            try:
                # GetFileTime 返回顺序是（创建时间, 访问时间, 修改时间）
                created, accessed, modified = win32file.GetFileTime(src_handle)
            finally:
                src_handle.Close()
            dst_handle = win32file.CreateFile(
                str(target), 0x100,  # FILE_WRITE_ATTRIBUTES
                share, None, win32file.OPEN_EXISTING,
                win32file.FILE_ATTRIBUTE_NORMAL, None,
            )
            try:
                win32file.SetFileTime(
                    dst_handle,
                    created if keep_created else None,
                    accessed if keep_accessed else None,
                    modified if keep_modified else None,
                )
            finally:
                dst_handle.Close()
            return
        except Exception:
            pass
    # 非 Windows / pywin32 缺失时的回退：只能设置访问与修改时间。
    try:
        target_stat = target.stat()
        atime = stat_result.st_atime if keep_accessed else target_stat.st_atime
        mtime = stat_result.st_mtime if keep_modified else target_stat.st_mtime
        os.utime(target, (atime, mtime))
    except OSError:
        pass


def compress_file(source: Path, settings: Settings, progress=None,
                  output_source: Optional[Path] = None) -> dict:
    """压缩单个文件，返回给界面显示所需的所有信息。

    progress: 可选回调 progress(percent: int, text: str)，用于界面显示分阶段进度。
              默认 None，不影响已有调用。
    output_source: 可选。覆盖模式下 source 是临时目录里的原图备份，
                   这里传真正的目标源文件，用于计算输出路径与文件时间。
                   不传时等价于 source（兼容原有调用）。
    """
    def report(percent: int, text: str):
        if progress is not None:
            try:
                progress(percent, text)
            except Exception:
                pass

    source = Path(source)
    real_source = Path(output_source) if output_source else source
    report(5, "读取图片")
    stat = source.stat()
    fmt, format_note, skip_policy = resolve_lossless_format(settings, source)
    target = settings.target_bytes(stat.st_size)
    report(15, "准备参数")

    # 原版策略：大小模式下原图本身已达标、且不改尺寸/格式时直接复制，避免画质损失。
    direct_copy = (
        settings.mode == "size"
        and target is not None
        and settings.resize_mode == "保持原始尺寸"
        and SOURCE_FORMAT.get(source.suffix.lower()) == fmt
        and stat.st_size <= target
    )

    animation = None
    if settings.preserve_animation and fmt == "WebP":
        animation = read_animation(source)

    # jpegtran 系数级无损：源 JPG → JPG 且尺寸不变
    coeff_data = None
    if skip_policy == "coeff":
        coeff_data = compress_lossless_jpeg(source, settings)
        if coeff_data is not None:
            skip_policy = "ignore"
            format_note = "JPG 系数级无损（jpegtran，像素零误差）"
        else:
            skip_policy = "force"
            format_note = "jpegtran 不可用，已回退 JPG 最高画质（非无损）"

    report(30, "压缩渲染")
    info: dict = {}
    with Image.open(source) as img:
        img.load()
        original = img.copy()
        if direct_copy:
            data = source.read_bytes()
            info = {"strategy": "direct_copy"}
        elif coeff_data is not None:
            data = coeff_data
            info = {"strategy": "coeff_lossless"}
        elif target is not None:
            data, info = fit_to_target(img, fmt, settings, target, with_info=True)
        else:
            data, info = compress_to_bytes(
                img, fmt, settings, with_info=True, animation=animation,
                source_size=stat.st_size,
            )

    report(80, "计算质量指标")
    with Image.open(BytesIO(data)) as compressed:
        compressed.load()
        metrics = compute_metrics(original, compressed)
        new_size = compressed.size

    # 2% 容差内视为达标；超过容差才明确提示，避免"500KB 上限却输出 510KB"的误解。
    over_limit = target is not None and len(data) > target * (1 + SIZE_TOLERANCE)
    within_tolerance = (
        target is not None and target < len(data) <= target * (1 + SIZE_TOLERANCE)
    )
    notes = [part for part in (format_note,) if part]
    if direct_copy:
        notes.append(f"原图已达标（≤{format_size(target)}），直接复制，未重编码")
    if within_tolerance:
        notes.append(
            f"上限 {format_size(target)}，容差内实际 {format_size(len(data))}"
            f"（+{int(SIZE_TOLERANCE * 100)}%）"
        )
    if over_limit:
        notes.append(
            f"超上限：目标 {format_size(target)}，最低画质实际 {format_size(len(data))}"
        )
    if info.get("strategy") == "tiff_traversal":
        notes.append("TIFF 已遍历压缩算法取最小")
    if str(info.get("strategy", "")).startswith("auto_best"):
        notes.append(f"自动挑最优：推荐 {info.get('recommended_label')}")
    if info.get("animated_frames"):
        notes.append(f"动画 WebP：保留 {info['animated_frames']} 帧")
    if info.get("animation_truncated"):
        notes.append("动画帧数过多，仅处理前 120 帧")

    # 变大跳过策略：coeff / ignore 都保证零误差，照常保存；force 强制跳过。
    skip_bigger = (
        skip_policy == "force"
        or (skip_policy == "normal" and settings.skip_if_bigger)
    )
    result = {
        "path": str(real_source),
        "format": fmt,
        "original_size": stat.st_size,
        "compressed_size": len(data),
        "saved_percent": max(
            0.0, (1 - len(data) / stat.st_size) * 100
        ) if stat.st_size else 0.0,
        "original_dimensions": original.size,
        "compressed_dimensions": new_size,
        "data": data,
        "output_path": None,
        "info": "；".join(notes),
        "status": "copied" if direct_copy else "compressed",
        "target_size": target,
        "over_limit": over_limit,
        "metrics": metrics,
        "candidates": info.get("candidates", []),
        "strategy": info.get("strategy"),
        "recommended_label": info.get("recommended_label", ""),
        "animation_frames": info.get("animated_frames", 0),
    }

    if skip_bigger and not direct_copy and len(data) >= stat.st_size:
        result["status"] = "skipped"
        result["info"] = "；".join(["跳过：压缩后的文件尺寸大"] + notes)
        return result

    report(90, "写出文件")
    out = output_path_for(real_source, settings, fmt)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(data)
    if (settings.keep_created or settings.keep_modified or settings.keep_accessed
            or settings.keep_dates):
        # 覆盖模式下从临时备份读取原始时间；直接写回被覆盖文件会把时间刷成当前时间。
        _copy_file_times(
            source, out, stat,
            keep_created=settings.keep_created or settings.keep_dates,
            keep_modified=settings.keep_modified or settings.keep_dates,
            keep_accessed=settings.keep_accessed or settings.keep_dates,
        )
    result["output_path"] = str(out)
    if settings.move_original:
        # 覆盖模式下 out 就是原文件，删掉它会把刚写好的压缩结果一起删掉。
        if out.resolve() == real_source.resolve():
            note = "已直接替换原文件（不再删除原文件）"
            result["info"] = "；".join([note] + notes)
        else:
            try:
                real_source.unlink()
                note = "已移除原文件"
            except OSError as exc:
                note = f"原文件移除失败：{exc}"
            result["info"] = "；".join([note] + notes)
    elif out.resolve() == real_source.resolve():
        result["info"] = "；".join(["已直接替换原文件"] + notes)
    return result
