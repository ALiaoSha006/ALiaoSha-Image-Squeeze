"""PyInstaller 打包脚本：生成 dist/ALiaoSha-Image-Squeeze.exe。"""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ICON = ROOT / "icon.ico"

command = [
    sys.executable, "-m", "PyInstaller",
    "--noconfirm",
    "--clean",
    "--onefile",
    "--windowed",
    "--name", "ALiaoSha-Image-Squeeze",
]
if ICON.exists():
    command += ["--icon", str(ICON)]
for asset in ("logo.png", "about_logo.png"):
    asset_path = ROOT / asset
    if asset_path.exists():
        command += ["--add-data", f"{asset_path};."]
# MozJPEG 编码器随 exe 一起打包：cjpeg 有损增强；
# jpegtran 用动态版（静态版在部分 Windows 环境被安全软件拒绝执行），附带 jpeg62.dll。
for encoder in ("cjpeg-static.exe", "jpegtran-shared.exe", "jpeg62.dll"):
    path = ROOT / encoder
    if path.exists():
        command += ["--add-binary", f"{path};."]
for module in ("oxipng", "win32file", "pywintypes"):
    command += ["--hidden-import", module]
command.append(str(ROOT / "main.py"))

print("开始打包：", " ".join(command))
subprocess.run(command, cwd=str(ROOT), check=True)
print("完成，exe 位于 dist 文件夹。")
