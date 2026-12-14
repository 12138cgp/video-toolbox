# 贡献指南

欢迎提交可复现的问题、文档改进和代码修改。请先说明实际场景和预期结果，让变更能够用小范围素材验证。

本项目源码公开，仅限非商业用途；商业使用不在授权范围，具体以 [LICENSE](LICENSE) 中的 PolyForm Noncommercial 1.0.0 为准。

## 准备开发环境

使用 Windows x64、Python 3.12 和 Tkinter。在项目根目录运行：

```powershell
py -3.12 -m venv .venv
.\scripts\setup-ffmpeg.ps1
.\scripts\doctor.ps1 -Python .\.venv\Scripts\python.exe
.\scripts\run-app.ps1 -Python .\.venv\Scripts\python.exe
```

运行和测试不需要额外的 Python 包。只有构建 EXE 时需要安装 `requirements-dev.txt`。

## 代码分工

| 文件 | 职责 |
| --- | --- |
| `video_normalizer.py` | Tkinter 界面、规格统一、改名、分卷打包、封面及任务协调 |
| `video_concat.py` | 集号解析、拼接计划、媒体兼容性、取消及安全产出 |
| `nvenc_support.py` | FFmpeg 后端发现、NVENC 实际试编码及诊断 |
| `duration_stats.py` | 独立的文件时长统计 |
| `build.py` | 检查依赖并生成文件夹版与单文件版 |
| `scripts/` | FFmpeg 准备、环境检查、启动与测试入口 |
| `tests/` | 生成测试素材并验证处理结果的回归脚本 |

## 修改时的约定

- 视频处理保护输入文件；只有明确的改名功能原地修改名称。新增处理流程先写临时产物，校验成功后再发布。
- 不把“FFmpeg 退出码为 0”当作唯一成功条件。涉及媒体内容的变更应核对时长、音视频流、可解码性和输入文件是否保持不变。
- 文件排序、重复集号、输出冲突和预览失效必须有明确行为，不静默丢弃有问题的素材。
- 后台线程通过消息队列更新界面。长时间工作支持取消，并回收创建的子进程和临时文件。
- 时长统计与转码清单分开维护；不要用转码清单数量替代统计成功文件数。
- 不提交个人配置、业务素材、日志、EXE、下载缓存、FFmpeg 二进制或构建产物。测试样本应由脚本生成，使用不含私人信息的文件名。

## 验证变更

```powershell
# 环境与源码检查
.\scripts\doctor.ps1 -Python .\.venv\Scripts\python.exe

# 先运行与变更相关的一套，例如多集拼接
.\scripts\run-tests.ps1 -Python .\.venv\Scripts\python.exe -Suite t_concat.py

# 提交前运行完整回归
.\scripts\run-tests.ps1 -Python .\.venv\Scripts\python.exe
```

界面变更还应在可见窗口中核对真实 DPI 缩放、按钮可达性、预览、忙碌、取消和完成状态。修改打包入口或依赖发现时，应分别检查文件夹版和单文件版。测试运行方式与限制见 [测试说明](tests/README.md)。

## 发布和客户端更新

1. 将应用版本、Windows 版本资源和更新记录改为同一个版本，例如 `1.3.1`。运行回归后，执行 `py -3.12 build.py release`。
2. 打开项目的 [GitHub Releases](https://github.com/12138cgp/video-toolbox/releases)，新建与程序版本一致的标签，例如 `v1.3.1`。在草稿中填写更新说明，上传 `dist/releases/v1.3.1/` 里的两个文件，保留原文件名。
3. 将这次发行设为 Latest，作为正式 Release 发布。客户端读取 GitHub 提供的文件大小和 SHA-256；本地下载内容和这两项一致后才会安装。Windows 客户端内显示的 Beta 是产品版本文字，GitHub 的 Pre-release 标记用于单独的试用包。

| 发布附件 | 使用者 |
| --- | --- |
| `video-toolbox-windows-x64.exe` | 单文件版 |
| `video-toolbox-windows-x64-portable.zip` | 已解压的文件夹版 |

源码标签与 GitHub 自动生成的 Source code 压缩包用于开发。客户端更新从这两个 Windows 附件中选取与当前安装方式相同的一项。

## 问题报告与 Pull Request

报告问题时请提供版本、Windows 版本、复现步骤、预期结果、实际结果和必要的错误日志。媒体问题可附上不含私人信息的最小样本或 ffprobe 参数，先移除个人路径和业务文件名。

Pull Request 说明应包含：解决了什么问题、最终行为、验证命令与结果。保持修改聚焦；涉及界面、排序规则或输出行为时，同步更新使用指南和更新记录。请确认您有权提供贡献，并按本项目的 PolyForm Noncommercial 1.0.0 许可证提交；版权说明见 [NOTICE](NOTICE)。
