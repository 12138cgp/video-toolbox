# 视频工具箱 · video-toolbox

面向短剧整理和批量视频交付的 Windows 桌面工具。用一个中文界面完成规格统一、批量改名、EP 分卷打包、片头封面和多集拼接。

**版本：1.3.3（Beta） · 作者：Freegive · Windows x64 · Python 3.12 / Tkinter / FFmpeg**

**源码公开 · 仅限非商业用途（PolyForm Noncommercial 1.0.0）**。商业使用不在授权范围，具体以 [LICENSE](LICENSE) 为准。

素材处理在本机完成，不需要账号或云服务。首次准备依赖需要联网，准备完成后可离线使用。当前提供源码，可按下文运行或自行打包。

## 功能

点左侧「使用指南」可播放 11 分 37 秒的中文视频教程，也可以在各个功能页点「操作引导」，对照高亮控件逐步操作。视频随程序提供，支持离线播放。

Windows 版从 1.3.0 开始提供「检查更新」。第一次请安装支持更新的版本，后续可在工具箱内查看发行说明并下载、重启安装。[项目发布页](https://github.com/12138cgp/video-toolbox/releases)

| 功能 | 适合解决的问题 | 主要能力 |
| --- | --- | --- |
| 批量制作封面 | 一套剧需要成组封面图或可编辑源文件 | 单底图连出多集、多底图编集号、标题排版、图片和分层 PSD 导出 |
| 规格统一 | 一批视频分辨率、画幅或帧率不同 | 扫描分类；补黑边、裁切或拉伸；H.264/H.265；可用时使用 NVIDIA NVENC |
| 批量改名 | 文件名杂乱，想统一剧名并保留集号 | 前后缀、查找替换、换名保号、重新编号、带上文件夹名；预览与撤回上一次 |
| EP 分卷打包 | 分集素材需要按大小分批交付 | 按 EP 数字顺序生成 ZIP 分卷；预览每卷内容；可跳过指定集数 |
| 封面 | 按集号为片头添加或移除封面 | 视频与图片配对；设置封面帧数；条件允许时无损处理，否则自动重编码 |
| 多集拼接 | 将分集视频合成一个完整 MP4 | 按集号预览排序；兼容时直接复制流；不同规格自动统一后拼接 |

**规格统一使用常规缩放与编码，不是 AI 超分。** 将 720p 放大到 2K 会改变像素尺寸，不会凭空恢复原片细节。

视频处理会另存输出，**批量改名会直接修改所选文件或文件夹的名称**。改名前请核对预览；第一次使用建议先用素材副本。多集拼接不覆盖已有输出，失败或中止不会把半成品发布为正式文件。

## 界面预览

以下为程序真实界面，使用演示素材展示。

**规格统一**：设置目标画幅，扫描并分类处理分集视频。

![规格统一界面](docs/screenshots/normalize.jpg)

**多集拼接**：预览数字集序和预计总时长，再合成一个 MP4。

![多集拼接界面](docs/screenshots/concat.jpg)

<details>
<summary>批量改名：先核对新旧名称，再执行改名</summary>

![批量改名预览界面](docs/screenshots/rename.jpg)

</details>

<details>
<summary>EP 分卷打包：查看每卷集数范围和预计大小</summary>

![EP 分卷打包预览界面](docs/screenshots/package.jpg)

</details>

<details>
<summary>封面：按集号核对视频与封面配对</summary>

![视频与封面配对预览界面](docs/screenshots/cover.jpg)

</details>

## 从源码运行

准备 Windows x64 和带 Tkinter 的 Python 3.12。下载或克隆本仓库后，在项目目录打开 PowerShell：

```powershell
# 创建独立环境，无需激活即可使用
py -3.12 -m venv .venv

# 下载并校验项目所需的 FFmpeg / ffprobe
.\scripts\setup-ffmpeg.ps1

# 检查环境并启动
.\scripts\doctor.ps1 -Python .\.venv\Scripts\python.exe
.\scripts\run-app.ps1 -Python .\.venv\Scripts\python.exe
```

应用运行只使用 Python 标准库、Tkinter 和 FFmpeg，不需要安装 `requirements-dev.txt` 中的构建工具。FFmpeg 下载到本地 `vendor/ffmpeg/`，源码仓库不包含它的 EXE。

详细操作见 [使用指南](docs/usage.md)。如果 PowerShell 阻止脚本运行，可仅在当前窗口执行 `Set-ExecutionPolicy -Scope Process Bypass` 后重试。

## 多集拼接示例

选择存放分集视频的文件夹，点击「预览顺序」：

```text
剧名EP1.mp4
剧名EP2.mp4
剧名EP10.mp4
     ↓
按第 1、2、10 集拼接，而非文件名字典序
```

优先识别 `EP`、`Episode` 或中文 `第…集` 标记；没有标记时取文件名最后一组数字。无集号或重复集号会阻止开始。只读取所选文件夹当前层，不包含子文件夹。

确认集序、预计总时长和处理方式后开始。默认输出到文件夹旁边的 `<文件夹名>_拼接.mp4`，也可另存到其他位置。

- 音视频参数兼容：直接复制流，避免重新编码。
- 参数不同：使用 CPU 按首集画幅和帧率统一为 H.264/AAC，等比缩放并补黑边，缺音片段补静音；此过程需要重新编码。
- 全部无声且兼容：直接拼接，输出仍无音轨。

## 开发与打包

运行回归测试：

```powershell
.\scripts\run-tests.ps1 -Python .\.venv\Scripts\python.exe
```

自行构建 Windows 程序时，再安装构建依赖：

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe build.py all
```

构建产物位于 `dist/dir/视频工具箱/` 和 `dist/onefile/`。文件夹版需要整个目录一起分发；单文件版包含 FFmpeg，体积较大且启动时需要解包。

参见 [贡献指南](CONTRIBUTING.md)、[测试说明](tests/README.md) 和 [更新记录](CHANGELOG.md)。

## 使用边界

- NVENC 是否可用取决于显卡、驱动及编码格式；不可用时自动使用 CPU。多集拼接的规格统一路径使用 CPU。
- 无损处理需要满足媒体兼容条件。遇到不同编码、额外轨道或不兼容参数时，可能需要重新编码；请查看预览和日志。
- 多集拼接输出选定的视频与首条音频，不承诺保留所有字幕、音轨和数据流。
- 批量改名的撤回只保留本次会话的最近一次记录；「重新编号」会重新分配集号。

## 许可

本项目采用 [PolyForm Noncommercial 1.0.0](LICENSE)，仅限非商业用途；商业使用不在授权范围，具体以许可证全文为准。版权说明见 [NOTICE](NOTICE)。

FFmpeg 是独立第三方组件，下载的构建按其 GPL 许可证分发，其许可不因本项目的非商业用途限制而改变。自行分发包含 FFmpeg 的安装包或 EXE 时，应同时遵守各自的许可证要求；来源和说明见 [第三方组件说明](THIRD_PARTY_NOTICES.md)。
