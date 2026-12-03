# ALiaoSha-Image-Squeeze

一款可控的本地图片压缩工具。所有处理都在本机完成，不联网、不上传。

<p align="center">
  <img src=".Screenshot/001.png" width="1000">
</p>

## 三种处理模式+一种检查模式

- **画质模式**按当前画质输出、忽略体积大小；
- **大小模式**按输出上限自动调整画质、忽略画质滑块；
- **无损模式**优先保证无损、忽略画质与体积；
- **对比模式**：用于比较外来的两张图片，不参与压缩。压缩图分辨率与原图不一致时，会自动拉伸尺寸。
<p align="center">
  <img src=".Screenshot/005.png" width="900">
</p>
<p align="center">
  <img src=".Screenshot/004.png" width="900">
</p>
<p align="center">
  <img src=".Screenshot/003.png" width="900">
</p>



## 运行

```bash
pip install -r requirements.txt
python main.py
```

## 打包 exe

```bash
pip install -r requirements.txt
python build.py
```

生成的 exe 在 `dist` 文件夹。

## 压缩与指标算法

- **PNG**：按质量映射到调色板颜色档位 8 / 16 / 32 / 64 / 128 / 256，使用中位切分（Median Cut）量化；自动挑最优扩展到 17 档（含 512 原色档与 10%–90% 比例档）；优化级别（0-10，映射到压缩级别 0-9）只在无损模式生效；无损模式跳过量化，并使用 **oxipng**（pyoxipng）做无损再优化，通常比单纯 Pillow 再小 10-20%。
- **JPG**：质量 1-100，可设置色度二次采样与渐进式；默认使用 **MozJPEG** 静态编码器（`cjpeg-static.exe`），相同画质下比 Pillow 自带 JPEG 编码器小约 20%；编码器缺失时自动回退 Pillow。自动挑最优时每个质量档同时尝试 4:4:4 与 4:2:0 两种色度采样。
- **WebP**：质量 1-100，method 6；勾选「保留动画」且源文件是 GIF / APNG / 动画 WebP 时，逐帧编码并保留帧延迟、循环次数与背景色（超过 120 帧只处理前 120 帧，并在信息列提示）。
- **TIFF**：LZW / Deflate / PackBits / 不压缩，Deflate 级别 0-9；大小模式改为遍历这四种算法（Deflate 另试 0/4/6/9 级）取最小体积。
- **ICO**：等比缩放到指定边长（16/32/48/64/128/256），居中放入正方形透明画布，保留透明通道，不读质量参数。
- **GIF**：量化到指定调色板颜色数（2-256），支持透明背景，不读质量参数。
- **无损模式**下只有 PNG 可调整优化级别，其他格式没有可调参数（仍按该格式有损编码）。
- **自动挑最优**：画质模式选 PNG / JPG 时可勾选。PNG 试 17 档颜色（8/16/32/64/128/256/512 + 10%–90% 比例档 + 自动档），JPG 试 11 档质量 × 2 种色度采样（共 22 组合）。逐档计算 RMSE 与体积，按「RMSE 归一化 + 体积归一化」评分，超过源文件体积的档位降权，候选表用 ★ 标出推荐档位，压缩结果信息列也会写明推荐档位。
- **最大误差**（max error）：压缩图与原图逐像素、逐通道差值的绝对值最大值。
- **RMSE**（均方根误差）：`sqrt(mean((压缩像素 - 原始像素)^2))`，数值越小越接近原图。
- **独特颜色**：压缩后图像 RGB 空间中不同颜色的数量（例如 256 种）。

指标参考了 [Recompressor](https://zh.recompressor.com/) 的说明：RMSE 与最大误差都是压缩图与原图差异的统计表示，数字越小越相似。

## 文件说明

| 文件 | 说明 |
| --- | --- |
| `main.py` | 主程序（PyQt5 界面、预览、弹窗） |
| `compressor.py` | 压缩核心、参数结构、质量指标计算 |
| `build.py` | PyInstaller 打包脚本 |
| `icon.ico` | 程序图标 |
| `logo.png` / `about_logo.png` | 窗口图标与关于面板 logo |
| `requirements.txt` | 依赖列表 |
| `cjpeg-static.exe` | MozJPEG 静态编码器（JPG 有损输出，可缺失后回退） |
| `jpegtran-shared.exe` + `jpeg62.dll` | MozJPEG 动态版无损转码器（源 JPG → JPG 的系数级无损，可缺失后回退）。静态版在部分 Windows 环境会被安全软件拒绝执行，因此改用动态版，两个文件必须放在一起 |
| `licenses/` | 第三方组件许可证（MozJPEG / libjpeg-turbo、pyoxipng / oxipng） |
| `LICENSE` | 许可证（MIT） |

## 许可证

本项目为独立实现，功能设计参考了 Caesium / ALiaoSha-Image-Compressor 与 [Recompressor](https://zh.recompressor.com/) 的公开原理说明，并在此基础上用 Python 重新实现。本项目采用 **MIT（宽松开源许可证）**，使用时请保留作者声明。详细见 [LICENSE](LICENSE)。

第三方组件：
- **MozJPEG / libjpeg-turbo（cjpeg-static.exe 与 jpegtran-shared.exe / jpeg62.dll）**：BSD 风格许可证（IJG / Modified BSD / zlib），详见 `licenses/MozJPEG-LICENSE.md`。jpegtran 作为独立外部进程调用，不链接进本项目代码；调用时使用「不创建控制台窗口」标志，压缩与预览时不会闪出命令行窗口。
- **pyoxipng / oxipng**：MIT 许可证，详见 `licenses/pyoxipng-LICENSE` 与 `licenses/oxipng-LICENSE`。
- 保留这些许可证声明即可随 exe 一起分发上述组件。

## 作者

ALiaoSha

<p align="center">
  <img src=".Screenshot/002.png" width="400">
</p>
