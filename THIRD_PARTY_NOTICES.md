# 第三方组件

封面编辑器的内置字体、JSZip、ag-psd 及附带依赖保留各自许可。字体与 JSZip 的许可文本位于 `assets/cover-batch/licenses/`，PSD 写入库及其依赖的署名与许可位于 `assets/cover-batch/vendor/js/ag-psd.LICENSE.txt`。

视频工具箱自有代码使用根目录 `LICENSE` 所载 PolyForm Noncommercial 1.0.0，署名要求见 `NOTICE`。这一许可仅适用于有权按该许可提供的项目代码；第三方组件继续适用各自的许可证，其授权范围不因本项目的非商业使用限制而改变。

本源码仓库不包含 FFmpeg 可执行文件或带 FFmpeg 的安装包。用户可主动运行 `scripts/setup-ffmpeg.ps1`，从 Gyan Doshi 的官方发布下载以下固定版本用于本地运行。应用启动时不会自动下载软件。

| 用途 | 版本 | 上游二进制发布 | 许可证及来源元数据 |
| --- | --- | --- | --- |
| 通用处理引擎与 ffprobe | 9.0.1 | [Gyan 9.0.1 release](https://github.com/GyanD/codexffmpeg/releases/tag/9.0.1) | `vendor/ffmpeg/LICENSE.txt`、`vendor/ffmpeg/BUILD_INFO.txt` |
| NVENC 兼容编码引擎 | 7.1.1 | [Gyan 7.1.1 release](https://github.com/GyanD/codexffmpeg/releases/tag/7.1.1) | `vendor/ffmpeg/compat/LICENSE.txt`、`vendor/ffmpeg/compat/GYAN-README.txt`、`vendor/ffmpeg/compat/BUILD_INFO.txt` |

[FFmpeg 官方下载页](https://ffmpeg.org/download.html)列出了 Gyan 提供的 Windows 构建。这些 essentials 构建采用 GPLv3，并包含 libx264、libx265 等第三方库。ZIP 和所使用 EXE 的 SHA-256 固定在对应 `BUILD_INFO.txt` 中；下载脚本先校验 ZIP，再校验提取的 EXE，全部验证成功后才安装。

FFmpeg 上游版本源码可见 [9.0.1 源码归档](https://ffmpeg.org/releases/ffmpeg-9.0.1.tar.xz)和 [7.1.1 源码归档](https://ffmpeg.org/releases/ffmpeg-7.1.1.tar.xz)。这些链接仅标明 FFmpeg 项目源码版本，**不表示已提供 Gyan 二进制及其静态链接依赖的完整 Corresponding Source**。本仓库当前不通过提供这两个源码链接或本说明来主张已履行重新分发这些二进制所需的全部 GPL 义务。

`build.py` 生成的是本地使用的应用包，保留项目 `LICENSE`、`NOTICE` 与第三方许可证。若另行公开分发包含 FFmpeg 的二进制，分发者需先提供与所分发构建精确对应的源码、依赖源码、必要构建材料及其他适用许可证要求的内容。第三方 GPL 软件本身的使用与再分发权利以其 GPL 许可证为准。

Python、Tcl/Tk 和 PyInstaller 也保留各自的许可证；PyInstaller 的许可证及打包例外见其[官方许可说明](https://pyinstaller.org/en/stable/license.html)。本仓库不提交这些运行时或构建工具的二进制。
