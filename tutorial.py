"""Offline video chapters and walkthroughs attached to the production controls."""
import hashlib
import os
import shutil
import tempfile
import webbrowser
from pathlib import Path


LESSONS = {
    "norm": ("01:55", "选择画幅和编码，扫描素材并核对输出"),
    "rename": ("01:35", "保留集号、重新编号和撤回改名"),
    "pack": ("01:40", "设置单卷上限，核对跳过的集数和 ZIP"),
    "maker": ("01:53", "批量排版、保存样式和导出分层 PSD"),
    "cover": ("01:56", "按集号配对图片，添加或移除片头"),
    "concat": ("01:42", "核对分集顺序，拼接并检查最终成片"),
}


def _copy_resource(source, target):
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as tmp:
        pending = Path(tmp.name)
    try:
        shutil.copyfile(source, pending)
        os.replace(pending, target)
    finally:
        pending.unlink(missing_ok=True)


def open_tutorial(chapter="all"):
    if chapter not in (*LESSONS, "intro", "guide", "all"):
        raise ValueError("未知的教程章节")
    assets = Path(__file__).resolve().parent / "assets" / "guide"
    player, movie = assets / "player.html", assets / "tutorial.mp4"
    if not player.is_file() or not movie.is_file():
        raise FileNotFoundError("缺少本地视频教程，请重新解压完整的工具箱。")
    # The browser may stay open beyond a onefile application's temporary lifetime.
    # A changed movie gets a separate cache even if an old lesson is still playing.
    with movie.open("rb") as handle:
        key = hashlib.file_digest(handle, "sha256").hexdigest()[:16]
    cache = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "Freegive" / "VideoToolbox" / "guide" / key
    cache.mkdir(parents=True, exist_ok=True)
    local_video = cache / movie.name
    if not local_video.exists() or local_video.stat().st_size != movie.stat().st_size:
        _copy_resource(movie, local_video)
    local_page = cache / player.name
    if not local_page.exists() or local_page.read_bytes() != player.read_bytes():
        _copy_resource(player, local_page)
    if not webbrowser.open(local_page.as_uri() + "#" + chapter):
        raise OSError("无法打开视频教程，请检查 Windows 的默认浏览器设置。")


def tour_steps(app, page):
    """Read the current widget references each time, including the active cover mode."""
    if page == "norm":
        return [
            (app.cb_preset.master, "设置交付尺寸", "选择竖屏、横屏或方形。自定义宽高请填正偶数。"),
            (app.norm_encoding, "核对编码和帧率", "按交付要求选择 H.264 或 H.265。需要统一到每秒 30 帧就填 30，保留原帧率则留空。"),
            (app.norm_input, "选择输入目录", "点「浏览」查看目录里的视频名。确认文件夹后，扫描会包含它的子目录。"),
            (app.norm_output, "选择输出位置", "留空时按下方选项自动建目录。手动指定时建议选空文件夹，更换位置后请重新扫描。"),
            (app.btn_scan, "扫描输入文件夹", "点击扫描，等进度完成。核对视频数量和总时长，再看下面三类结果。"),
            (app.norm_fit, "处理画幅差异", "补黑边能保留整个画面。选裁切会舍去边缘，选拉伸会改变画面比例。"),
            (app.btn_all.master, "处理并检查成品", "确认后点「全部处理」。只需修正一类时点对应分类按钮。结束后在下方日志核对成功、失败和跳过数。"),
        ]
    if page == "rename":
        return [
            (app.rename_scope, "确认改名范围", "选择素材目录，核对是否包含子文件夹。改名会直接修改原名称，第一次可以用素材副本练习。"),
            (app.rename_rules, "选择改名方式", "只换剧名时选「换名保号」，用 # 表示集号。文件名含清晰度数字时，选择标记后面的数字并填 EP。"),
            (app.btn_rn_prev, "预览新旧名称", "点「预览」。更换文件夹、规则或文件内容后，再次预览确认。"),
            (app.tree_rn, "核对改名清单", "逐行对照新旧名称。点击第一列可取消勾选，遇到重名请先调整规则。"),
            (app.btn_rn_go, "确认后执行", "点「执行改名」，再核对弹窗中的目录和数量。只会修改勾选的项目。"),
            (app.btn_rn_undo, "需要还原时", "本次会话可以撤回最近一次改名。若文件被占用，先关闭占用程序，再点「继续恢复」。"),
        ]
    if page == "pack":
        return [
            (app.pack_input, "选择分集目录", "单部剧选存放视频的文件夹。要分别打包多部剧，选它们共同的上一级目录。"),
            (app.pack_scope, "确认打包范围", "选择只打包当前文件夹，或将每个子文件夹分别打包。请确保各集都有可识别的集号。"),
            (app.pack_options, "设置大小和跳过规则", "每卷上限以 GB 为单位。默认跳过 EP99，如果第 99 集也是正片，请清空跳过栏。"),
            (app.btn_pk_prev, "预览分卷", "点「预览分卷」。素材有增删或替换时，请重新预览。"),
            (app.tree_pk, "查看提示与大小", "检查遗漏的集号、重复和超限提示。视频按完整文件打包，单集太大时需要单独处理。"),
            (app.btn_pk_go, "写出压缩包", "确认后点「开始打包」。完成后在各自的素材目录检查 ZIP 数量，逐卷打开核对。"),
        ]
    if page == "cover":
        return [
            (app.cover_mode, "选择操作和帧数", "选择加封面或去封面，填入帧数。每秒 24 帧的视频，6 帧约为 0.25 秒。去封面前请核对原片开头。"),
            (app.cover_quality, "选择处理方式", "「无损」会先尝试直接复制视频流。遇到不兼容的编码或切点时，软件会自动重编码。"),
            (app.row_vid, "选择视频和图片", "选择分集目录。加封面时再选图片目录，让同一集的视频和图片都带相同集号，例如 EP01。"),
            (app.row_out, "核对输出目录", "留空会在原目录旁边生成成品目录。已有文件默认跳过，需要替换时再勾选覆盖。"),
            (app.btn_cv_prev, "预览配对", "点「配对预览」，检查每集对应的图片或要去掉的帧数。调整设置后请重新预览。"),
            (app.tree_cv, "排查未配对项目", "查看重复集号和缺图提示。若采用「第01集」命名，可在上方标记栏填写 EP,第。"),
            (app.btn_cv_go, "生成并检查片头", "核对后点「开始处理」。在下方看完成记录，再播放一份成品检查片头画面和声音。"),
        ]
    if page == "concat":
        return [
            (app.cg_inputs[0].master, "选择同一部剧", "选择至少有两段视频的文件夹。拼接只读取这一层，请先把分集放在一起。"),
            (app.cg_inputs[2].master, "设置成片位置", "留空会在素材目录旁生成拼接文件。另存时请使用新的 MP4 文件名。"),
            (app.btn_cg_prev, "预览顺序", "点击「预览顺序」。检查文件名中的 EP 集号，解决缺号或重复提示后重新预览。"),
            (app.tree_cg, "核对集序和总时长", "检查第 1、2、10 集的顺序。参数一致时可直接拼接，规格不同时按首集的画幅和帧率转换。"),
            (app.btn_cg_go, "开始拼接", "核对无误后点击「开始拼接」。等待进度和完整性校验完成。"),
            (app.btn_cg_open, "检查成片", "完成后点击「打开输出位置」。播放成片，检查各集交接处的画面和声音是否衔接。"),
        ]
    raise ValueError("此页面未设置窗口引导")
