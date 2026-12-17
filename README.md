# FFmpeg GUI Toolkit for Windows — 视频转封装 / 视频拼接 / 批量压缩 / 视音频合并 / 软字幕 / 检测修复

A Windows desktop GUI for FFmpeg built with Python tkinter. Batch video remux, video concatenation (join clips), audio merge, soft subtitle muxing, media detection & repair, and H.264/H.265/AV1/VP9 compression (CRF / 2-pass, NVENC/QSV). Drag & drop with full Unicode filename support.

基于 Python `tkinter` 的 Windows 图形界面工具，调用系统已安装的 FFmpeg / ffprobe 完成常见视频处理。零第三方依赖，源码方式只需两个文件：`ffmpeg_toolkit.py` 和 `run_toolkit.bat`；也可直接下载打包好的 exe。

![界面预览](screenshot.png)

## 功能

| 页签 | 功能 |
| --- | --- |
| 视频转封装 | 流复制换容器；目标容器不兼容时自动降级为「仅重编码音频」或「全量重编码」 |
| 视音频合并 | 用外部音轨替换或保留原音轨；支持视频/音频批量配对 |
| 视频拼接 | 多段视频按列表顺序头尾合并；支持上移/下移调整顺序；智能模式自动选择无损直拼或重编码，重编码时等比缩放补黑边、无音轨片段补静音 |
| 封装软字幕 | MP4/MOV 自动转 `mov_text`，MKV 直接封装 SRT/ASS/WebVTT；自动识别并追加已有字幕轨 |
| 检测与修复 | 全量解码检测、快速修复 / 深度修复，附修复前后复检报告 |
| 视频压缩 | H.264 / H.265 / AV1 / VP9；CRF 或目标码率（2-pass）；分辨率、帧率、音频参数；可选 NVENC / QSV 硬件加速 |

通用特性：

- 一次拖入多个文件批量处理，串行执行、整体进度、汇总日志
- 原生 Unicode 拖放，兼容中文 / 日文 / 韩文 / 俄文 / emoji / `&( )%!` 等文件名
- 实时进度、百分比与「帧/秒」处理速度；原文件信息（分辨率、码率、帧率、编码格式）
- 配置持久化、环境自检弹窗、硬件编码失败时询问是否回退软件编码

## 运行

1. 系统需安装 **Python 3.8+**（带 tkinter，推荐 3.12）与 **FFmpeg / ffprobe**。
2. 双击 `run_toolkit.bat` 启动；或在命令行运行 `python ffmpeg_toolkit.py`。
3. 若程序找不到 ffmpeg，可点右上角「⚙ 设置」手动指定 `ffmpeg.exe` 和 `ffprobe.exe` 的路径。

启动脚本依次查找：`%LOCALAPPDATA%\Programs\Python\Python312\pythonw.exe` → PATH 中的 `pythonw` → PATH 中的 `python`。

### 不想装 Python？用 exe 版

到 [Releases](https://github.com/arder-e/ffmpeg-gui-toolkit/releases) 下载 `FFmpeg-GUI-Toolkit.exe`，双击即可运行，无需安装 Python（下载后可随意改成自己喜欢的名字）。

**exe 内不含 FFmpeg 本体**：它和源码版一样，仍是调用系统里已安装的 `ffmpeg.exe` / `ffprobe.exe`。所以使用前请自行安装 FFmpeg 并加入 PATH，或点右上角「⚙ 设置」指定两个 exe 的完整路径。配置文件 `ffmpeg_toolkit_config.json` 会生成在 exe 同目录。

## 说明

> 我本人不会编程，这个工具是用AI搓出来的，用着还挺好，本来是自己用的，但看到此类小白工具还很少，就放上来，有用自取。

- 仓库不包含 FFmpeg 本体，程序调用系统安装的版本，也支持在设置里指定路径。
- 配置文件 `ffmpeg_toolkit_config.json` 会在程序同目录生成，已加入 `.gitignore`。
- 硬件加速依赖 NVIDIA / Intel 显卡驱动；失败时会弹窗询问是否回退软件编码。
- CRF 是恒定质量模式：数值越小画质越好、文件越大。要严格控制文件体积请改用「目标比特率」。
- 转封装遇到源文件损坏或时间戳异常时，日志会给出中文归类提示；成品播放异常请改用「检测与修复」或「视频压缩」重新编码。
- 视频拼接默认输出 MP4，可选 MKV；每个片段只保留第一路视频与第一条音轨，内嵌字幕不带入成片。智能模式：片段参数一致时无损直拼（秒级完成），不一致时自动重编码统一。

## 许可证

本仓库代码采用 [MIT License](LICENSE)。MIT 仅覆盖本仓库的 Python 代码与文档，不覆盖系统安装的 FFmpeg / ffprobe。

## 免责声明

本工具按「原样」提供，作者不对使用本工具造成的任何数据丢失、文件损坏或其他损失承担责任，也不对软件的适用性或特定用途的合规性作任何明示或默示担保。

本工具仅调用系统已安装的 FFmpeg / ffprobe，不分发 FFmpeg 本体；FFmpeg 遵循其自身许可证，请使用者自行遵守。使用者应确保对所处理的文件拥有合法权利，不得将本工具用于任何违法用途。

本仓库代码采用 [MIT 许可证](LICENSE) 开源。注意：MIT 仅覆盖本仓库的 Python 代码，不覆盖系统安装的 FFmpeg / ffprobe，也不代表 FFmpeg 官方授权。
