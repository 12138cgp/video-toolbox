# -*- coding: utf-8 -*-
"""生成软件图标。纯标准库，不依赖 Pillow。

为什么自己画而不是拿 AI 出图：图标要在 16px 的任务栏、32px 的标题栏、256px 的
资源管理器大图标下都清楚。位图缩到 16px 会糊成一团、边角还带白底；这里用有向
距离场(SDF)按每个尺寸单独渲染，每一档都是重新算的，边缘永远是锐的。

产物：
    icon.ico   —— 打包用（16/24/32/48 存 BMP，64/128/256 存 PNG）
    icon.png   —— 预览用 256
    icon_b64.txt —— 32/48/64 三档的 base64，贴进主程序做窗口图标
"""
import base64
import math
import struct
import zlib
from pathlib import Path

OUT = Path(__file__).resolve().parent
SIZES = [16, 24, 32, 48, 64, 128, 256]

# 底色渐变：左上偏亮，右下压深，和界面主色 #0A66C2 同一个色系
TOP = (0x35, 0x92, 0xF5)
BOT = (0x07, 0x42, 0x93)
FG = (0xFF, 0xFF, 0xFF)


# ---------------------------------------------------------------- 距离场
def sdf_round_rect(px, py, cx, cy, hx, hy, r):
    dx = abs(px - cx) - (hx - r)
    dy = abs(py - cy) - (hy - r)
    ox, oy = max(dx, 0.0), max(dy, 0.0)
    return math.hypot(ox, oy) + min(max(dx, dy), 0.0) - r


def _seg_dist(px, py, ax, ay, bx, by):
    vx, vy = bx - ax, by - ay
    wx, wy = px - ax, py - ay
    L = vx * vx + vy * vy
    t = 0.0 if L == 0 else max(0.0, min(1.0, (wx * vx + wy * vy) / L))
    return math.hypot(wx - vx * t, wy - vy * t)


def sdf_poly(px, py, pts, r=0.0):
    """凸多边形的有向距离，减去 r 就是圆角版本。"""
    d = min(_seg_dist(px, py, pts[i][0], pts[i][1],
                      pts[(i + 1) % len(pts)][0], pts[(i + 1) % len(pts)][1])
            for i in range(len(pts)))
    # 内外判定要看「所有叉积是否同号」，不能写死为正：多边形是顺时针还是逆时针
    # 给的，符号整体就是反的，写死为正会把整个内部判成外部，图形直接变成空心。
    pos = neg = False
    for i in range(len(pts)):
        ax, ay = pts[i]
        bx, by = pts[(i + 1) % len(pts)]
        c = (bx - ax) * (py - ay) - (by - ay) * (px - ax)
        if c > 0:
            pos = True
        elif c < 0:
            neg = True
    return (-d if not (pos and neg) else d) - r


def sdf_capsule(px, py, ax, ay, bx, by, r):
    return _seg_dist(px, py, ax, ay, bx, by) - r


def cov(d, n):
    """把距离换成覆盖率。乘 n 是因为距离算在 0~1 的单位坐标里。"""
    return max(0.0, min(1.0, 0.5 - d * n))


def over(dst, src, a):
    return tuple(int(round(s * a + d * (1 - a))) for d, s in zip(dst, src))


# ---------------------------------------------------------------- 画一张
def render(n):
    """画 n×n，返回 RGBA 字节（从上到下、逐行）。"""
    # 播放三角，稍微偏右一点，视觉重心才在中间
    tri = [(0.400, 0.305), (0.400, 0.695), (0.700, 0.500)]
    tri_r = 0.045
    # 四角的取景框标记：说明这软件是管画幅/规格的。太小的档位画了只会脏，直接不画
    marks = n >= 32
    m0, m1 = 0.160, 0.840          # 标记框的边界
    mlen = 0.135                   # 每根短边的长度
    mw = max(0.052 - 0.00012 * n, 0.032)   # 线宽：小尺寸相对粗一点才看得见
    rows = []
    for y in range(n):
        row = bytearray()
        for x in range(n):
            u = (x + 0.5) / n
            v = (y + 0.5) / n
            a_bg = cov(sdf_round_rect(u, v, 0.5, 0.5, 0.5, 0.5, 0.225), n)
            if a_bg <= 0.0:
                row += b"\x00\x00\x00\x00"
                continue
            # 沿对角线的渐变，比纯竖直渐变更有体积感
            t = max(0.0, min(1.0, (u + v) * 0.5))
            col = tuple(int(round(TOP[i] + (BOT[i] - TOP[i]) * t)) for i in range(3))
            if marks:
                caps = []
                for cx, sx in ((m0, 1), (m1, -1)):
                    for cy, sy in ((m0, 1), (m1, -1)):
                        caps.append((cx, cy, cx + sx * mlen, cy))
                        caps.append((cx, cy, cx, cy + sy * mlen))
                dm = min(sdf_capsule(u, v, a, b, c, d, mw / 2) for a, b, c, d in caps)
                am = cov(dm, n)
                if am > 0:
                    col = over(col, FG, am * 0.92)
            at = cov(sdf_poly(u, v, tri, tri_r), n)
            if at > 0:
                col = over(col, FG, at)
            row += bytes(col) + bytes((int(round(a_bg * 255)),))
        rows.append(bytes(row))
    return rows


# ---------------------------------------------------------------- 编码
def to_png(rows, n):
    raw = b"".join(b"\x00" + r for r in rows)

    def chunk(tag, data):
        c = tag + data
        return struct.pack(">I", len(data)) + c + struct.pack(">I", zlib.crc32(c))

    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", n, n, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9))
            + chunk(b"IEND", b""))


def to_bmp(rows, n):
    """ICO 里的 BMP：BGRA、自下而上，末尾还要跟一张 1bpp 的 AND 掩码。"""
    px = bytearray()
    for r in reversed(rows):
        for i in range(0, len(r), 4):
            px += bytes((r[i + 2], r[i + 1], r[i], r[i + 3]))
    stride = ((n + 31) // 32) * 4          # 掩码每行按 4 字节对齐
    mask = bytearray()
    for r in reversed(rows):
        bits = bytearray(stride)
        for x in range(n):
            if r[x * 4 + 3] < 128:         # 透明的地方掩码置 1
                bits[x // 8] |= 0x80 >> (x % 8)
        mask += bits
    hdr = struct.pack("<IiiHHIIiiII", 40, n, n * 2, 1, 32, 0, len(px) + len(mask),
                      0, 0, 0, 0)
    return hdr + bytes(px) + bytes(mask)


def build_ico(items):
    head = struct.pack("<HHH", 0, 1, len(items))
    off = len(head) + 16 * len(items)
    dirs, blobs = b"", b""
    for n, blob in items:
        dirs += struct.pack("<BBBBHHII", n & 0xFF, n & 0xFF, 0, 0, 1, 32, len(blob), off)
        blobs += blob
        off += len(blob)
    return head + dirs + blobs


def main():
    items, b64 = [], {}
    for n in SIZES:
        rows = render(n)
        png = to_png(rows, n)
        # 小尺寸用 BMP：个别老一点的 shell 路径读不了 PNG 格式的 ICO 条目
        items.append((n, png if n >= 64 else to_bmp(rows, n)))
        if n in (32, 48, 64):
            b64[n] = base64.b64encode(png).decode("ascii")
        if n == 256:
            (OUT / "icon.png").write_bytes(png)
        print("  %3d x %-3d  ok" % (n, n))
    (OUT / "icon.ico").write_bytes(build_ico(items))
    (OUT / "icon_b64.txt").write_text(
        "\n\n".join("### %d\n%s" % (k, v) for k, v in sorted(b64.items())),
        encoding="utf-8")
    print("icon.ico  %.1f KB" % ((OUT / "icon.ico").stat().st_size / 1024))
    print("窗口图标 base64：" + "，".join("%d 档 %d 字符" % (k, len(v))
                                              for k, v in sorted(b64.items())))


if __name__ == "__main__":
    main()
