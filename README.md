# FFmpeg GUI Toolkit for Windows — 视频转封装 / 批量压缩 / 视音频合并 / 软字幕 / 检测修复

A Windows desktop GUI for FFmpeg built with Python tkinter. Batch video remux, audio merge, soft subtitle muxing, media detection & repair, and H.264/H.265/AV1/VP9 compression (CRF / 2-pass, NVENC/QSV). Drag & drop with full Unicode filename support.

基于 Python `tkinter` 的 Windows 图形界面工具，调用系统已安装的 FFmpeg / ffprobe 完成常见视频处理。零第三方依赖，只需两个文件：`ffmpeg_toolkit.py` 和 `run_toolkit.bat`。

## 功能

| 页签 | 功能 |
| --- | --- |
| 视频转封装 | 流复制换容器；目标容器不兼容时自动降级为「仅重编码音频」或「全量重编码」 |
| 视音频合并 | 用外部音轨替换或保留原音轨；支持视频/音频批量配对 |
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

## 说明

- 仓库不包含 FFmpeg 本体，程序调用系统安装的版本，也支持在设置里指定路径。
- 配置文件 `ffmpeg_toolkit_config.json` 会在程序同目录生成，已加入 `.gitignore`。
- 硬件加速依赖 NVIDIA / Intel 显卡驱动；失败时会弹窗询问是否回退软件编码。
- CRF 是恒定质量模式：数值越小画质越好、文件越大。要严格控制文件体积请改用「目标比特率」。
- 转封装遇到源文件损坏或时间戳异常时，日志会给出中文归类提示；成品播放异常请改用「检测与修复」或「视频压缩」重新编码。

本仓库未指定开源许可证。
