# 测试说明

测试使用 Python 3.12、Tkinter 和项目准备的 FFmpeg/ffprobe，以临时生成的视频核对实际输出。使用 Windows 图形会话运行；部分用例会创建 Tk 窗口或真实调用编码器。

## 运行

先按照仓库 README 创建 `.venv` 并运行 FFmpeg 准备脚本，然后从项目根目录执行：

```powershell
# 全部测试入口
.\scripts\run-tests.ps1 -Python .\.venv\Scripts\python.exe

# 只运行一套
.\scripts\run-tests.ps1 -Python .\.venv\Scripts\python.exe -Suite t_concat.py
```

测试运行不需要 PyInstaller。工作文件写入 `tests/.work/`，该目录不应提交。不要将测试路径改为业务素材目录，测试可能创建、改名和删除自己的临时文件。

## 覆盖范围

| 入口 | 重点 |
| --- | --- |
| `t_guided_tour.py`、`t_guide_integration.py` | 实际窗口逐步定位、进入和退出引导、保留用户输入、视频章节链接、封面编辑器入口 |
| `t_guide_player.py` | 用本机 Edge 和 Playwright 在离线状态核对八个章节、倍速、暂停、重播和窄屏布局 |
| `t_normalize_safety.py` | 输出与原片冲突、扫描后替换素材、编码与帧率一致性、补静音的视频包哈希、批量日志 |
| `t_batch_integrity.py` | 改名与撤回冲突、打包清单变化和分卷边界 |
| `t_update_release.py`、`t_update_ui.py` | 正式版和包型识别、下载校验、取消、网络失败，以及更新按钮的状态 |
| `t_update_install.py` | 临时 Windows 安装中的替换、重启、配置保留和失败回滚 |
| `t_cover_editor.cjs` | 可选浏览器回归。使用 Node 22+ 和本机 Chrome／Edge，直接打开离线编辑器并检查导出的 ZIP 和 PSD 图层 |
| `t_cover_browser.py` | 可选像素校验。使用 Playwright、Pillow 和 psd-tools，比较 PNG 与分层 PSD 合成图，核对样式模板和文件命名 |
| `t_concat.py` | 数字集序、真实拼接画面与音频、混合规格、无号/同号、输入变化、取消、失败和不覆盖 |
| `t_concat_ui.py` | Tk 拼接预览、计划失效、任务状态、输出完成、DPI 与控件可见性 |
| `t_duration.py` | 文件时长字段、统计范围、浮点累加、错误、取消和界面统计 |
| `t_nvenc.py` | 后端发现、错误分类、HQ/safe 参数和真实编码探测 |
| `qa.py` | 页面布局、日志、规格统一、损坏检测、分卷和取消 |
| `t_rn.py` | 改名模式、自然排序、冲突、两阶段执行和撤回 |
| `t_cv.py`、`t_cvq.py`、`t_cvx.py`、`t_mark.py` | 封面配对、无损与重编码、去封面、标记取号和取消 |
| `t_fix.py` | 改名失败回滚、旧计划失效、覆盖和输出边界 |
| `t_ext.py`、`t_ext2.py` | 画幅、编码、音轨、帧率、打包和配置等扩展场景 |
| `t_out.py` | 输出路径规则、跨会话重置和长路径显示 |
| `t_folder_picker.py` | 选择目录时显示当前层文件、进入子目录、确认与取消，以及新建输出目录 |

## 如何判断结果

查看每套入口的通过、失败和跳过记录，不将跳过计作实际测试通过。NVENC 场景受当前显卡与驱动影响；缺少可用硬件时应同时检查 CPU 路径。

涉及媒体内容的测试应验证成品时长、画面顺序、音轨、解码结果和源文件是否保持不变，而不只检查文件存在。界面变更还需打开可见窗口，核对当前 DPI 下的实际控件位置。

新增用例优先生成小尺寸、短时长、无版权或私人信息的素材。固定输出格式与错误原因，避免依赖个人目录、网络服务、已安装的播放器或测试执行顺序。
