# -*- coding: utf-8 -*-
"""输出路径不持久化：换了输入文件夹之后不能还指着上一批的输出目录。"""
import json, os, shutil, sys
from pathlib import Path
PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))
WORK_ROOT = Path(os.environ.get("VIDEO_TOOLBOX_TEST_ROOT", Path(__file__).parent / ".work"))
B = WORK_ROOT / "outd"; shutil.rmtree(B, ignore_errors=True); B.mkdir(parents=True)
FAIL = []

import video_normalizer as vn
vn.DPI_SCALE = vn.enable_dpi_awareness(); vn.scale_spacing()
vn.CONFIG_PATH = B / "cfg.json"
vn.LEGACY_CONFIG_PATH = B / "config.json"
import tkinter.messagebox as mb
for k in ("showinfo", "showwarning", "showerror"):
    setattr(mb, k, lambda *a, **kw: None)
from video_normalizer import App


def check(n, c, d=""):
    print("  %s  %s%s" % ("PASS" if c else "FAIL", n, ("   " + str(d)) if d else ""))
    if not c:
        FAIL.append(n)


A = B / "测试视频"; C = B / "第60集"
for d in (A, C):
    d.mkdir(parents=True, exist_ok=True)

# 1) 用户手动指定过输出目录，并跑过一次（跑任务会 save_config(silent=True)）
app = App(); app.withdraw()
app.var_indir.set(str(A)); app.var_outdir.set(str(B / "测试视频_输出"))
app.save_config(silent=True)
check("本次运行仍用界面上填的那个", app.cfg["out_dir"] == str(B / "测试视频_输出"),
      app.cfg["out_dir"])
app.destroy()

saved = json.loads(vn.CONFIG_PATH.read_text(encoding="utf-8"))
check("落盘时输出路径是空的", saved.get("out_dir") == "", saved.get("out_dir"))
check("输入路径照旧记住", saved.get("in_dir") == str(A), saved.get("in_dir"))

# 2) 重开：输出框应该是空的，提示要跟着新的输入文件夹走
app = App(); app.withdraw()
check("重开后输出框是空的", app.var_outdir.get() == "", repr(app.var_outdir.get()))
app.var_indir.set(str(C)); app._update_outdir_hint()
hint = app.lbl_outhint.cget("text")
check("提示跟着新输入走", str(C.name) in hint and "第60集_输出" in hint, hint)
check("不再是「已指定输出路径」", "已指定" not in hint, hint)
app.destroy()

# 3) 老配置里残留的绝对路径要被清掉
vn.CONFIG_PATH.write_text(json.dumps(
    {"in_dir": str(C), "out_dir": str(B / "测试视频_输出"), "out_mode": "sibling"},
    ensure_ascii=False), encoding="utf-8")
app = App(); app.withdraw()
check("老配置里的残留路径被清掉", app.var_outdir.get() == "", repr(app.var_outdir.get()))
app._update_outdir_hint()
check("直接就跟着输入算", "第60集_输出" in app.lbl_outhint.cget("text"),
      app.lbl_outhint.cget("text"))
app.destroy()

# 4) 长路径不能把页面撑宽。输出框一空，提示里就会出现完整输出路径，
#    而 Label 会按整行文字去要宽度 —— 实测能把这一页要到 2744px。
from unittest.mock import patch
with patch.object(App, "_welcome", lambda self: None):
    app = App(); app.withdraw()
app.attributes("-alpha", 0.0); app.deiconify(); app.update()
if len(sys.argv) > 1:  # Manual reproduction: t_out.py 1004
    requested_width = int(sys.argv[1])
    app.minsize(1, 1)
    app.geometry("%dx%d" % (requested_width, app.winfo_height())); app.update()
    check("指定窗口宽度已生效", app.winfo_width() == requested_width, app.winfo_width())
app.var_indir.set("C:" + os.sep + "a"); app.var_outdir.set("")
app._update_outdir_hint(); app._show_page("norm"); app.update()
baseline = app.page_body["norm"].winfo_reqwidth()
check("短路径页面宽度基准有效", baseline > 1, baseline)
LONG = "C:" + os.sep + os.sep.join(
    ["Users", "demo-user", "Videos", "示例素材_多集视频", "05_Sample Series", "第60集"])
DEEP = LONG + os.sep + "再深一层" + os.sep + "还要更深一层的目录名字也很长"
NUTS = "C:" + os.sep + os.sep.join("很长的目录名%d" % i for i in range(12))
# A small desktop may already require horizontal scrolling for the short
# path. Only additional width caused by a long output hint is a regression.
for tag, pth in (("多层示例路径", LONG), ("超长", DEEP), ("极长", NUTS)):
    app.var_indir.set(pth); app.var_outdir.set("")
    app._update_outdir_hint(); app._show_page("norm"); app.update()
    rw = app.page_body["norm"].winfo_reqwidth()
    check("%s 不增加页面宽度" % tag, rw <= baseline,
          "%d vs short-path %d  提示=%s" % (rw, baseline, app.lbl_outhint.cget("text")))
short = App._short_path(LONG + "_输出")
check("缩短后还看得出是哪一集", "第60集_输出" in short, short)
check("短路径原样不动", App._short_path("D:" + os.sep + "素材_输出")
      == "D:" + os.sep + "素材_输出")
app.destroy()

print()
print(">>> 通过" if not FAIL else ">>> 失败: %s" % FAIL)
os._exit(1 if FAIL else 0)
