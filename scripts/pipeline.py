# -*- coding: utf-8 -*-
"""户型识别一条命令管线：平面图 → 户型结构 JSON（墙/房间/门窗/家具）+ 核对平面图。

原理（纯像素统计，零人工读数、零大模型）
----------------------------------------
1. **定外框**：找图里最长的横竖线构成的最大连通块 = 外墙外皮；已知真实尺寸即可反出比例尺。
2. **抽轴线**：长线掩膜（横 60px / 竖 60px 方向开运算）投影，得到全部横竖轴线位置。
   双细线画的窗、细线栏杆也会形成轴线——这正是我们要的边界。
3. **沿轴线剖面**：在每条轴线 ±4px 带内数暗像素宽度，得到「实线(≥4px) / 细线(1~3px) / 空白(0)」：
   - 实线 = 墙体（有厚度）
   - 细线 = 窗 / 玻璃幕墙 / 栏杆
   - 空白 = 门洞或开敞洞口
4. **房间**：轴线把平面切成网格；某条边若是通长墙/窗，两侧分属不同房间；若是门洞（空白占比高），
   两侧连通合并成同一房间。合并后剔除跑到外轮廓之外的格子。
5. **命名**：家具线索（床/马桶/书桌/灶台/餐桌/楼梯）+ 面积 + 是否临栏杆 → 房间名。
6. **家具**：房间内去墙墨迹 → 300mm 闭运算聚块 → 几何指纹（长宽/填充率/圆度/线条数/贴墙）→ 规则判类型
   → 挂 models/furniture-catalog.json 标准模型。

速度：660×700 的图全程 ~0.3~1s（第一版靠人读坐标要几十分钟）。

用法
----
    python3 pipeline.py 平面图.png --size 14000 12000 -o ./out
    python3 pipeline.py 图.png --size 14000 12000 --outer 115 162 556 541
    python3 pipeline.py 图.png --size 14000 12000 --no-furniture
    python3 pipeline.py 图.png --size 14000 12000 --names names.json

--size      外轮廓真实尺寸 mm（横向 竖向）
--outer     外墙外皮像素框 x0 y0 x1 y1（不给自动找）
--names     房间名覆盖 JSON: [{"at":[x_mm,y_mm],"name":"主卧"}]
--thr       二值化阈值，默认 130；黑底 CAD 截图加 --invert
"""
import argparse
import json
import os
import sys
import time

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import furniture_lib as fl                                    # noqa: E402

K_LINE = 60          # 长线方向核长 px（≈1.9m），滤掉家具边、楼梯踏步
WALL_MIN_PX = 3.5    # 轴线带内暗宽 ≥ 这个值算实墙
MIN_ROOM_M2 = 1.5
WALL_H = 2800


# ------------------------------------------------------------------ 基础
def _runs(flags, min_len=1, base=0):
    out, s = [], None
    for i, v in enumerate(flags):
        if v:
            s = i if s is None else s
        else:
            if s is not None:
                if i - s >= min_len:
                    out.append((s + base, i - 1 + base))
                s = None
    if s is not None and len(flags) - s >= min_len:
        out.append((s + base, len(flags) - 1 + base))
    return out


def load_gray(path, invert=False):
    raw = cv2.imread(path, cv2.IMREAD_GRAYSCALE)
    if raw is None:
        raise SystemExit('[error] 读不了图：%s，确认是图片格式' % path)
    return 255 - raw if invert else raw


def binarize(gray, thr=130):
    return (gray < thr).astype(np.uint8)


def tone_normalize(gray):
    """彩色 / 米色底的风格稿（实景渲染图、留白很浅的排版图）→ 拉回白底线稿的灰度域。

    白底线稿（背景接近 255）原样返回，行为与旧版完全一致。
    判定依据是「背景主峰」：渲染色稿的背景是个大色块（如 217 的米色），
    墙只是"比背景暗一档"的灰带，直接按 130 阈值二值化什么都拿不到。
    做法：估出背景 bg 与结构最暗分位 lo，把 [lo, bg] 线性拉伸到 [0, 255]，
    墙带就被压到 0~120，地板纹理被抬到 200 以上，原有阈值即可直接用。
    """
    bg = int(np.bincount(gray.ravel(), minlength=256).argmax())
    if bg >= 235:
        return gray, False
    m = cv2.medianBlur(gray, 3)          # 压掉木地板/石材纹理，保住 ≥2px 的墙线
    lo = float(np.percentile(m, 5))
    if bg - lo < 18:                      # 平色块（大面积玻璃/纯色块），退一步取 1% 分位
        lo = float(np.percentile(m, 1))
    if bg - lo < 8:
        return gray, False
    g2 = np.clip((m.astype(np.float32) - lo) * 255.0 / (bg - lo), 0, 255).astype(np.uint8)
    return g2, True


def outer_frame(dark, soft=None):
    """外墙外皮像素框：先去掉 1~2px 的细线（尺寸线/家具/文字笔画），
    只留 3px 以上的粗线（墙），取最大连通墙网的包围盒，再四条边吸附到最近的墙带。"""
    H, W = dark.shape
    thick = cv2.morphologyEx(dark, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    m = cv2.dilate(thick, np.ones((13, 13), np.uint8))
    n, _lab, stats, _c = cv2.connectedComponentsWithStats(m)
    if n <= 1:
        return None
    comps = [i for i in range(1, n) if stats[i, 4] >= 600]
    if not comps:
        return None
    comps.sort(key=lambda i: -stats[i, 4])
    total = sum(stats[i, 4] for i in comps)
    acc, use = 0, []
    for i in comps:                       # 面积累计到 85% 的墙块并集 = 建筑范围
        use.append(i)
        acc += stats[i, 4]
        if acc >= 0.85 * total:
            break
    x0 = min(int(stats[i, 0]) for i in use)
    y0 = min(int(stats[i, 1]) for i in use)
    x1 = max(int(stats[i, 0] + stats[i, 2]) for i in use) - 1
    y1 = max(int(stats[i, 1] + stats[i, 3]) for i in use) - 1
    w, h = x1 - x0 + 1, y1 - y0 + 1
    if w < 0.3 * W or h < 0.3 * H:
        return None

    snapmask = dark if soft is None else soft

    def snap(pos, axis, lo, hi, outward):
        """从外向内找第一道有线的位置（>=15% 覆盖），保证浅色栏杆边界也能吃到。"""
        lim = (H - 1) if axis == 'row' else (W - 1)
        rng = range(min(lim, pos + 16), max(0, pos - 16) - 1, -1) if outward > 0 else \
            range(max(0, pos - 16), min(lim, pos + 16) + 1)
        for p in rng:
            seg = snapmask[p, lo:hi] if axis == 'row' else snapmask[lo:hi, p]
            if float(seg.mean()) >= 0.15:
                return p
        return pos

    # 用粗线投影的 2%~98% 分位收紧（去掉边缘的标注文字/箭头）
    rprof = thick[int(y0):int(y1) + 1, :].sum(axis=1)
    cprof = thick[:, int(x0):int(x1) + 1].sum(axis=0)
    def trim(prof, lo):
        cum = np.cumsum(prof)
        if cum[-1] <= 0:
            return lo, lo + len(prof) - 1
        a = int(np.searchsorted(cum, 0.02 * cum[-1]))
        b = int(np.searchsorted(cum, 0.98 * cum[-1]))
        return lo + a, lo + b
    y0, y1 = trim(rprof, y0)
    x0, x1 = trim(cprof, x0)

    x0 = snap(x0, 'col', y0 + h // 6, y1 - h // 6, -1)
    x1 = snap(x1, 'col', y0 + h // 6, y1 - h // 6, +1)
    y0 = snap(y0, 'row', x0 + w // 6, x1 - w // 6, -1)
    y1 = snap(y1, 'row', x0 + w // 6, x1 - w // 6, +1)
    if x1 - x0 < 80 or y1 - y0 < 80:
        return None
    return x0, y0, x1, y1


# ------------------------------------------------------------------ 轴线
def _local_thickness(dark, axis, c, a, b, sx, sy, lx, ty):
    """轴线中心处的局部墙厚（px 中位数）：逐行/列取包含中心的连续暗段宽度。"""
    if axis == 'v':
        r0, r1 = int(round(ty + a / sy)), int(round(ty + b / sy))
        r0, r1 = max(0, r0), min(dark.shape[0] - 1, r1)
        cc = int(round(c))
        if r1 - r0 < 4 or cc <= 0 or cc >= dark.shape[1] - 1:
            return 0.0
        widths = []
        for r in range(r0, r1 + 1):
            if not dark[r, cc]:
                continue
            lo = cc
            while lo - 1 >= 0 and dark[r, lo - 1]:
                lo -= 1
            hi = cc
            while hi + 1 < dark.shape[1] and dark[r, hi + 1]:
                hi += 1
            widths.append(hi - lo + 1)
        return _med_thick(widths)
    c0, c1 = int(round(lx + a / sx)), int(round(lx + b / sx))
    c0, c1 = max(0, c0), min(dark.shape[1] - 1, c1)
    rr = int(round(c))
    if c1 - c0 < 4 or rr <= 0 or rr >= dark.shape[0] - 1:
        return 0.0
    widths = []
    for cc in range(c0, c1 + 1):
        if not dark[rr, cc]:
            continue
        lo = rr
        while lo - 1 >= 0 and dark[lo - 1, cc]:
            lo -= 1
        hi = rr
        while hi + 1 < dark.shape[0] and dark[hi + 1, cc]:
            hi += 1
        widths.append(hi - lo + 1)
    return _med_thick(widths)


def _med_thick(widths):
    """只统计「像墙厚」的宽度（1~25px），交叉处/大块实心区会把值污染成整段长度。"""
    w = [v for v in widths if 1 <= v <= 25]
    if not widths or len(w) < 0.3 * len(widths):
        return 0.0
    return float(np.median(w))


def measure_axes(dark, sx, sy, skin, bbox=None, min_len_mm=700):
    """长线掩膜 → 轴线（毫米）。

    两遍掩膜：k=60 抓长墙、k=26 补短隔墙。每条候选都用「局部墙厚」（中心处连续暗宽中位数）
    判定是墙还是细线（窗/栏杆）——这样家具长边、楼梯踏步（1~2px）不会混成墙。
    """
    lx, ty = skin
    lm60 = cv2.morphologyEx(dark, cv2.MORPH_OPEN, np.ones((1, K_LINE), np.uint8)) | \
        cv2.morphologyEx(dark, cv2.MORPH_OPEN, np.ones((K_LINE, 1), np.uint8))
    lm26 = cv2.morphologyEx(dark, cv2.MORPH_OPEN, np.ones((1, 26), np.uint8)) | \
        cv2.morphologyEx(dark, cv2.MORPH_OPEN, np.ones((26, 1), np.uint8))
    walls, thins = [], []
    for axis in ('v', 'h'):
        step = sy if axis == 'v' else sx
        off = ty if axis == 'v' else lx
        seen = []
        for lm, kmin in ((lm60, 40), (lm26, 18)):
            prof = lm.sum(axis=0) if axis == 'v' else lm.sum(axis=1)
            for c0, c1 in _runs(prof >= kmin, min_len=1):
                sub = lm[:, c0:c1 + 1] if axis == 'v' else lm[c0:c1 + 1, :]
                tot = sub.sum(axis=1) if axis == 'v' else sub.sum(axis=0)
                idx = np.where(tot > 0)[0]
                if len(idx) == 0:
                    continue
                a, b = int(idx[0]), int(idx[-1])
                if (b - a) * step < min_len_mm:
                    continue
                center = (c0 + c1) / 2.0
                if any(abs(center - p) < 2.5 and abs(a - q) < 12 and abs(b - w) < 12
                       for p, q, w in seen):
                    continue
                seen.append((center, a, b))
                t = _local_thickness(dark, axis, center, (a - off) * step, (b - off) * step,
                                     sx, sy, lx, ty)
                rec = dict(axis=axis, c=center, t_px=t, a=(a - off) * step, b=(b - off) * step)
                (walls if t >= 3.0 else thins).append(rec)

    def cluster(items, tol_mm):
        """按相邻原始候选间距聚类（不随质心爬行，避免长距离串联）。"""
        items = sorted(items, key=lambda r: r['c'])
        out = []
        cur = None
        prev_c = None
        for r in items:
            gap = abs(r['c'] - prev_c) * (sx if r['axis'] == 'v' else sy) if prev_c is not None else 1e9
            overlap = cur and min(r['b'], cur['b']) - max(r['a'], cur['a']) > 0
            if cur is not None and gap <= tol_mm and overlap:
                w = max(cur['_w'] + r['t_px'], 1e-9)
                cur['c'] = (cur['c'] * cur['_w'] + r['c'] * r['t_px']) / w
                cur['_w'] = w
                cur['t_px'] = max(cur['t_px'], r['t_px'])
                cur['a'] = min(cur['a'], r['a'])
                cur['b'] = max(cur['b'], r['b'])
            else:
                cur = dict(r)
                cur['_w'] = r['t_px']
                out.append(cur)
            prev_c = r['c']
        for c in out:
            c.pop('_w', None)
        return out

    if os.environ.get('FP_DEBUG'):
        print('[dbg] cand walls=%d thins=%d' % (len(walls), len(thins)))
        for r in walls:
            print('   W %s c=%.1f t=%.1f mm=%.0f' % (r['axis'], r['c'], r['t_px'],
                                                      (r['c'] - (lx if r['axis'] == 'v' else ty)) *
                                                      (sx if r['axis'] == 'v' else sy)))
    wall_axes = cluster([r for r in walls if r['axis'] == 'v'], 150) + \
        cluster([r for r in walls if r['axis'] == 'h'], 150)
    thin_axes = cluster([r for r in thins if r['axis'] == 'v'], 220) + \
        cluster([r for r in thins if r['axis'] == 'h'], 220)
    if os.environ.get('FP_DEBUG'):
        print('[dbg] wall_axes=%d thin_axes=%d' % (len(wall_axes), len(thin_axes)))
        for r in wall_axes:
            print('   WW %s c=%.1f t=%.1f a=%.0f b=%.0f' % (r['axis'], r['c'], r['t_px'],
                                                            r['a'], r['b']))
        for r in thin_axes:
            print('   TT %s c=%.1f t=%.1f a=%.0f b=%.0f' % (r['axis'], r['c'], r['t_px'],
                                                            r['a'], r['b']))
    # 细线紧贴墙轴线时：若是窗线（同跨）忽略，若是延伸到墙外的栏杆/幕墙则把墙轴线的跨度扩大
    keep_thin = []
    for t in thin_axes:
        if (t['b'] - t['a']) < 700:
            continue
        host = None
        for w in wall_axes:
            if w['axis'] == t['axis'] and abs(w['c'] - t['c']) * \
                    (sx if t['axis'] == 'v' else sy) <= 320:
                host = w
                break
        if host is None:
            keep_thin.append(t)
            continue
        extra = max(0.0, host['a'] - t['a']) + max(0.0, t['b'] - host['b'])
        if extra > 500:                      # 墙外还有一段细线（栏杆/幕墙）→ 并入同一轴线
            host['a'] = min(host['a'], t['a'])
            host['b'] = max(host['b'], t['b'])
    thin_axes = keep_thin
    axes = []
    for r in wall_axes + thin_axes:
        axis = r['axis']
        scale = sx if axis == 'v' else sy
        base_px = lx if axis == 'v' else ty
        pos = (r['c'] - base_px) * scale
        thin = r['t_px'] < 3.0
        if bbox:
            far = bbox[2] if axis == 'v' else bbox[3]
            if -320 < pos < 320:              # 贴着外皮（含外皮外沿）→ 归到 0
                pos = 0.0
            elif far - 320 < pos < far + 320:  # 贴外皮 → 归到边长
                pos = float(far)
            elif pos < -40 or pos > far + 40:
                continue
        axes.append(dict(axis=axis, pos=pos,
                         t=(120.0 if thin else max(r['t_px'] * scale, 110.0)),
                         a=r['a'], b=r['b'], thin=thin, prof=None))
    # 缺边补线：外轮廓四条边若没有轴线，补一条（外墙可能被窗洞切成短垛而测不到）
    if bbox:
        for axis, pos, span in (('v', 0.0, (0, bbox[3])), ('v', float(bbox[2]), (0, bbox[3])),
                                ('h', 0.0, (0, bbox[2])), ('h', float(bbox[3]), (0, bbox[2]))):
            if not any(a['axis'] == axis and abs(a['pos'] - pos) < 160 for a in axes):
                axes.append(dict(axis=axis, pos=pos, t=200.0, a=float(span[0]),
                                 b=float(span[1]), thin=False, prof=None, synth=True))
    if bbox:
        for a in axes:
            far = bbox[2] if a['axis'] == 'v' else bbox[3]
            if a['pos'] < 120 or a['pos'] > far - 120:
                a['a'] = 0.0
                a['b'] = float(bbox[3] if a['axis'] == 'v' else bbox[2])
    axes.sort(key=lambda a: (a['axis'], a['pos']))
    return axes


def axis_profile(dark, soft, ax, sx, sy, skin, half=4):
    """沿轴线取两条剖面：深色（墙）与浅色（窗/栏杆/玻璃线）。

    返回 (dark_widths, soft_widths, step_mm, base_mm)。
    """
    lx, ty = skin
    empty = (np.zeros(0), np.zeros(0))
    if ax['axis'] == 'v':
        c = int(round(lx + ax['pos'] / sx))
        c0, c1 = max(0, c - half), min(dark.shape[1] - 1, c + half)
        a = int(round(ty + ax['a'] / sy))
        b = int(round(ty + ax['b'] / sy))
        a, b = max(0, a), min(dark.shape[0] - 1, b)
        if b <= a or c1 <= c0:
            return empty[0], empty[1], sy, ax['a']
        return dark[a:b + 1, c0:c1 + 1].sum(axis=1), \
            soft[a:b + 1, c0:c1 + 1].sum(axis=1), sy, ax['a']
    r = int(round(ty + ax['pos'] / sy))
    r0, r1 = max(0, r - half), min(dark.shape[0] - 1, r + half)
    a = int(round(lx + ax['a'] / sx))
    b = int(round(lx + ax['b'] / sx))
    a, b = max(0, a), min(dark.shape[1] - 1, b)
    if b <= a or r1 <= r0:
        return empty[0], empty[1], sx, ax['a']
    return dark[r0:r1 + 1, a:b + 1].sum(axis=0), \
        soft[r0:r1 + 1, a:b + 1].sum(axis=0), sx, ax['a']


def classify_profile(widths, soft=None, step=1.0, base=0.0):
    """剖面 → [(起, 止, 'solid'|'thin'|'gap')]，单位 mm。

    widths=深色宽度（墙），soft=含浅灰的宽度（窗/栏杆细线）。
    """
    if len(widths) == 0:
        return []
    sw = widths if soft is None else soft
    n = min(len(widths), len(sw))
    cls = np.where(widths[:n] >= WALL_MIN_PX, 2,
                   np.where(sw[:n] >= 1, 1, 0))
    out, s = [], 0
    step = step or 1.0
    for i in range(1, len(cls) + 1):
        if i == len(cls) or cls[i] != cls[s]:
            out.append([base + s * step, base + i * step, ['gap', 'thin', 'solid'][int(cls[s])]])
            s = i
    clean = []
    for seg in out:
        if seg[1] - seg[0] < 220 and clean:
            clean[-1][1] = seg[1]
        else:
            clean.append(list(seg))
    return [tuple(c) for c in clean]


# ------------------------------------------------------------------ 房间
class DSU:
    def __init__(self, n):
        self.p = list(range(n))

    def find(self, x):
        while self.p[x] != x:
            self.p[x] = self.p[self.p[x]]
            x = self.p[x]
        return x

    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.p[rb] = ra


def _side_gap(ax, s0, s1):
    """side 上的最大连续缺口（mm）与是否有任何线。"""
    prof = ax.get('prof') or []
    segs = []
    for g0, g1, _k in prof:
        a, b = max(g0, s0), min(g1, s1)
        if b > a:
            segs.append((a, b))
    if not segs:
        return s1 - s0, False
    segs.sort()
    gaps = [segs[0][0] - s0]
    for (_, b), (a2, _) in zip(segs, segs[1:]):
        gaps.append(max(0.0, a2 - b))
    gaps.append(s1 - segs[-1][1])
    return max(gaps), True


def _side_cover(ax, s0, s1, bbox=None):
    """轴线在 [s0,s1] 的边界覆盖比例。

    只有「真边界」上的细线才算数：轴线本身有实墙（窗垛墙），或就在外轮廓边上（栏杆/幕墙）。
    否则房间里的家具浅灰线会被误当成隔断。
    """
    prof = ax.get('prof') or []
    tot = max(s1 - s0, 1e-6)
    solid_len = ax.get('solid_len', sum(g1 - g0 for g0, g1, k in prof if k == 'solid'))
    edge = abs(ax['pos']) < 130 or abs(ax['pos'] - (bbox[2] if ax['axis'] == 'v'
                                                  else bbox[3])) < 130 if bbox else False
    cover = 0.0
    for g0, g1, kind in prof:
        if kind == 'solid' or (kind == 'thin' and (solid_len >= 250 or edge)):
            cover += max(0.0, min(g1, s1) - max(g0, s0))
    return min(1.0, cover / tot)


def build_rooms(axes_v, axes_h, bbox):
    """轴线网格 → 房间（跨门洞合并，剔除室外格）。"""
    xs = sorted({0, bbox[2]} | {int(round(a['pos'])) for a in axes_v})
    ys = sorted({0, bbox[3]} | {int(round(a['pos'])) for a in axes_h})
    xs = [x for i, x in enumerate(xs) if i == 0 or x - xs[i - 1] > 260]
    ys = [y for i, y in enumerate(ys) if i == 0 or y - ys[i - 1] > 260]
    if len(xs) < 2 or len(ys) < 2:
        return [], xs, ys

    def near(axes_list, pos):
        if not axes_list:
            return None
        best = min(axes_list, key=lambda a: abs(a['pos'] - pos))
        return best if abs(best['pos'] - pos) <= 220 else None

    nx, ny = len(xs) - 1, len(ys) - 1
    dsu = DSU(nx * ny)

    def cell(i, j):
        return j * nx + i

    for j in range(ny):
        for i in range(nx):
            if i < nx - 1:
                ax = near(axes_v, xs[i + 1])
                gap = _side_gap(ax, ys[j], ys[j + 1])[0] if ax else 1e9
                if gap > 1000 and gap > 0.6 * (ys[j + 1] - ys[j]):
                    dsu.union(cell(i, j), cell(i + 1, j))   # 大半没有墙 → 同一空间
            if j < ny - 1:
                ax = near(axes_h, ys[j + 1])
                gap = _side_gap(ax, xs[i], xs[i + 1])[0] if ax else 1e9
                if gap > 1000 and gap > 0.6 * (xs[i + 1] - xs[i]):
                    dsu.union(cell(i, j), cell(i, j + 1))

    outside = set()
    for j in range(ny):
        for i in range(nx):
            sides = []
            if i == 0:
                sides.append((near(axes_v, 0), ys[j], ys[j + 1]))
            if i == nx - 1:
                sides.append((near(axes_v, bbox[2]), ys[j], ys[j + 1]))
            if j == 0:
                sides.append((near(axes_h, 0), xs[i], xs[i + 1]))
            if j == ny - 1:
                sides.append((near(axes_h, bbox[3]), xs[i], xs[i + 1]))
            for ax, s0, s1 in sides:
                gap, any_line = (_side_gap(ax, s0, s1) if ax else (1e9, False))
                if ax is None or (gap > 2600 and not any_line):
                    outside.add(cell(i, j))
                    break

    groups = {}
    for j in range(ny):
        for i in range(nx):
            groups.setdefault(dsu.find(cell(i, j)), []).append((i, j))

    rooms = []
    for k, idxs in groups.items():
        if any(cell(i, j) in outside for i, j in idxs):
            continue
        x0 = min(xs[i] for i, _ in idxs); x1 = max(xs[i + 1] for i, _ in idxs)
        y0 = min(ys[j] for _, j in idxs); y1 = max(ys[j + 1] for _, j in idxs)
        area = sum((xs[i + 1] - xs[i]) * (ys[j + 1] - ys[j]) for i, j in idxs) / 1e6
        if area < MIN_ROOM_M2:
            continue
        rooms.append(dict(name='', _key='R%d' % (len(rooms) + 1), x0=int(x0), y0=int(y0),
                          x1=int(x1), y1=int(y1), area=round(area, 2)))
    rooms.sort(key=lambda r: (r['y0'], r['x0']))
    return rooms, xs, ys


# ------------------------------------------------------------------ 墙 + 门窗
def axes_to_walls(axes, rooms, bbox):
    """轴线剖面 → 墙体（含洞口）+ 独立的栏杆/玻璃墙。"""
    walls = []
    for a in axes:
        prof = a.get('prof') or []
        if not prof:
            continue
        solids = [(g0, g1) for g0, g1, k in prof if k == 'solid']
        thins = [(g0, g1) for g0, g1, k in prof if k == 'thin']
        exterior = _is_exterior(a['pos'], bbox, a['axis'])
        # 1) 实线段 = 墙；缺口 < 2000 的两段并成一堵墙（中间是窗/门洞）
        groups = []
        for seg in solids:
            prev = groups[-1][1] if groups else None
            gap_thin = _thin_between(prof, prev, seg[0]) if prev is not None else 0.0
            mergeable = prev is not None and (seg[0] - prev < 2000 or
                                              gap_thin > 0.5 * (seg[0] - prev))
            if groups and mergeable:
                groups[-1][1] = seg[1]
                groups[-1][2].append(seg)
            else:
                groups.append([seg[0], seg[1], [seg]])
        used = []
        for g0, g1, segs in groups:
            t = max(a['t'], 120)
            ops = []
            for (p0, p1), (q0, q1) in zip(segs, segs[1:]):
                gap0, gap1 = p1, q0
                if gap1 - gap0 < 250:
                    continue
                thin = _thin_between(prof, gap0, gap1)
                if thin > 0.5 * (gap1 - gap0):
                    kind = 'window'
                elif gap1 - gap0 > 2200:
                    kind = 'opening'
                else:
                    kind = 'door'
                ops.append(dict(kind=kind, g0=gap0, g1=gap1))
                used.append((gap0, gap1))
            walls.append(dict(axis=a['axis'], pos=a['pos'], t=t, a=g0, b=g1,
                              kind='wall', openings=ops, exterior=exterior))
        # 2) 不在墙跨内的长细线 = 独立的玻璃幕墙 / 栏杆
        for g0, g1 in thins:
            if g1 - g0 < 600:
                continue
            if any(min(g1, w['b']) - max(g0, w['a']) > 0.5 * (g1 - g0)
                   for w in walls if w['axis'] == a['axis'] and abs(w['pos'] - a['pos']) < 150):
                continue
            kind = 'railing' if _adj_outdoor(a, rooms, bbox) else 'glass'
            walls.append(dict(axis=a['axis'], pos=a['pos'],
                              t=60 if kind == 'railing' else 150, a=g0, b=g1,
                              kind=kind, openings=[], exterior=exterior))
    return walls


def _thin_between(prof, g0, g1):
    acc = 0.0
    for p0, p1, k in prof:
        if k == 'thin':
            acc += max(0.0, min(p1, g1) - max(p0, g0))
    return acc


def _is_exterior(pos, bbox, axis):
    edge = bbox[2] if axis == 'v' else bbox[3]
    return min(abs(pos), abs(pos - edge)) < 200


def _adj_outdoor(ax, rooms, bbox):
    if not rooms:
        return True
    if ax['axis'] == 'v':
        return ax['pos'] >= bbox[2] - 250 or ax['pos'] <= 250
    return ax['pos'] >= bbox[3] - 250 or ax['pos'] <= 250


# ------------------------------------------------------------------ 命名
def name_rooms(rooms, cues, walls, bbox):
    if not rooms:
        return rooms
    for r in rooms:
        r['_cue'] = set(cues.get(r['_key'], []))
    rail_pos = [(w['pos'], w['axis'], w['a'], w['b']) for w in walls if w['kind'] == 'railing']

    def near_rail(r):
        for pos, axis, a, b in rail_pos:
            if axis == 'h' and (abs(pos - r['y0']) < 420 or abs(pos - r['y1']) < 420):
                if min(b, r['x1']) - max(a, r['x0']) > 800:      # 栏杆要真的挨着这面
                    return True
            if axis == 'v' and (abs(pos - r['x0']) < 420 or abs(pos - r['x1']) < 420):
                if min(b, r['y1']) - max(a, r['y0']) > 800:
                    return True
        return False
    for r in rooms:
        r['_outdoor'] = near_rail(r)

    for r in sorted(rooms, key=lambda r: -r['area']):
        c = r['_cue']
        if 'stairs' in c:
            r['name'] = '楼梯间'
        elif r['_outdoor']:
            r['name'] = '露台'
        elif c & {'toilet', 'bathtub', 'shower', 'vanity'} and r['area'] < 14:
            r['name'] = '卫生间'
        elif 'bed' in c and r['area'] >= 8:
            r['name'] = '主卧' if r['area'] >= 14 else '卧室'
        elif c & {'desk', 'bookshelf'} and r['area'] >= 4:
            r['name'] = '书房'
        elif c & {'kitchen_counter', 'fridge'}:
            r['name'] = '厨房'
        elif c & {'sofa', 'tv'}:
            r['name'] = '客厅'
        elif 'dining_table' in c:
            r['name'] = '餐厅'
        elif c & {'closet', 'wardrobe'} and r['area'] < 12:
            r['name'] = '衣帽间'

    terr = [r for r in rooms if r['name'] == '露台']
    for r in rooms:
        if r['name']:
            continue
        for tr in terr:
            if (min(r['y1'], tr['y1']) - max(r['y0'], tr['y0']) > 1200 and
                    abs(r['x1'] - tr['x0']) < 500) or \
               (min(r['x1'], tr['x1']) - max(r['x0'], tr['x0']) > 1200 and
                    abs(r['y1'] - tr['y0']) < 500):
                r['name'] = '阳光房'
                break

    # 大空间贴着露台 → 阳光房（比「卧室」兜底更可信）
    terr2 = [r for r in rooms if r['name'] == '露台']
    for r in rooms:
        if r['name']:
            continue
        for tr in terr2:
            if min(r['y1'], tr['y1']) - max(r['y0'], tr['y0']) > 1500 and \
                    abs(r['x1'] - tr['x0']) < 500 or \
               min(r['x1'], tr['x1']) - max(r['x0'], tr['x0']) > 1500 and \
                    abs(r['y1'] - tr['y0']) < 500:
                r['name'] = '阳光房'
                break

    for r in rooms:
        if r['name']:
            continue
        w, h = r['x1'] - r['x0'], r['y1'] - r['y0']
        if max(w, h) / max(1.0, min(w, h)) >= 2.6 and r['area'] >= 4:
            r['name'] = '过道'

    for r in rooms:
        if r['name']:
            continue
        w, h = r['x1'] - r['x0'], r['y1'] - r['y0']
        if min(w, h) <= 1500 and r['area'] >= 1.5:
            r['name'] = '过道'
            continue
        if r['area'] <= 6:
            r['name'] = '衣帽间' if r['area'] > 3 else '储藏间'
        elif r['area'] >= 12:
            r['name'] = '卧室'
        else:
            r['name'] = '房间'

    for base, big, small in (('卫生间', '主卫', '公卫'), ('卧室', '主卧', '次卧'),
                             ('露台', '露台', '阳台'), ('衣帽间', '衣帽间', '储物间')):
        same = sorted([r for r in rooms if r['name'] == base], key=lambda r: -r['area'])
        if len(same) >= 2:
            same[0]['name'] = big
            for k, r in enumerate(same[1:]):
                r['name'] = small if k == 0 else '%s%d' % (small, k + 1)

    # 主卧只能有一个：面积最大的留「主卧」，其余降为「次卧」（避免出现「主卧2」）
    masters = sorted([r for r in rooms if r['name'] == '主卧'], key=lambda r: -r['area'])
    for r in masters[1:]:
        r['name'] = '次卧'

    # 阳光房同理只保留一个（最大的采光厅），其余按面积降级为多功能间 / 阳台
    suns = sorted([r for r in rooms if r['name'] == '阳光房'], key=lambda r: -r['area'])
    for r in suns[1:]:
        r['name'] = '多功能间' if r['area'] >= 10 else '阳台'

    seen = {}
    for r in rooms:
        nm = r['name'] or '房间'
        if nm in seen:
            seen[nm] += 1
            r['name'] = '%s%d' % (nm, seen[nm])
        else:
            seen[nm] = 1
            r['name'] = nm
    for r in rooms:
        r.pop('_cue', None)
        r.pop('_outdoor', None)
        r.pop('_key', None)
    return rooms


def apply_names(rooms, names):
    for item in names or []:
        pt, nm = item.get('at'), item.get('name')
        if not pt or not nm:
            continue
        for r in rooms:
            if r['x0'] <= pt[0] <= r['x1'] and r['y0'] <= pt[1] <= r['y1']:
                r['name'] = nm
                break
    return rooms


# ------------------------------------------------------------------ 渲染
def draw(spec, path):
    from PIL import Image, ImageDraw, ImageFont
    W, H = spec['bbox'][2], spec['bbox'][3]
    S = min(0.12, max(0.03, 1320.0 / max(W, H)))
    ML, MT = 96, 78
    img = Image.new('RGB', (int(W * S) + ML + 150, int(H * S) + MT + 96), 'white')
    d = ImageDraw.Draw(img)
    fpath = None
    for cand in ('/System/Library/Fonts/Hiragino Sans GB.ttc',
                 '/System/Library/Fonts/PingFang.ttc',
                 '/System/Library/Fonts/Supplemental/Songti.ttc',
                 '/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc'):
        if os.path.exists(cand):
            fpath = cand
            break
    f_room = ImageFont.truetype(fpath, 19) if fpath else ImageFont.load_default()
    f_small = ImageFont.truetype(fpath, 12) if fpath else f_room
    f_tiny = ImageFont.truetype(fpath, 10) if fpath else f_room

    def P(x, y):
        return ML + x * S, MT + y * S

    INK, FUR = (26, 26, 26), (118, 126, 134)
    for r in spec['rooms']:
        d.rectangle([P(r['x0'], r['y0']), P(r['x1'], r['y1'])], fill=(247, 247, 245))
    for it in spec.get('furniture', []):
        if it['rot'] == 90:
            x0, x1 = it['x'] - it['h'] / 2, it['x'] + it['h'] / 2
            y0, y1 = it['y'] - it['w'] / 2, it['y'] + it['w'] / 2
        else:
            x0, x1 = it['x'] - it['w'] / 2, it['x'] + it['w'] / 2
            y0, y1 = it['y'] - it['h'] / 2, it['y'] + it['h'] / 2
        d.rectangle([P(x0, y0), P(x1, y1)], outline=FUR, width=1)
        t = it['type']
        if t in ('bed', 'single_bed', 'kids_bed', 'lounger'):
            d.rectangle([P(x0, y0), P(x1, y0 + (y1 - y0) * 0.22)], fill=(206, 209, 213))
        elif t in ('dining_table', 'coffee_table', 'outdoor_table', 'round_table'):
            for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                ccx = it['x'] + dx * (it['w'] / 2 + 280)
                ccy = it['y'] + dy * (it['h'] / 2 + 280)
                d.ellipse([P(ccx - 170, ccy - 170), P(ccx + 170, ccy + 170)], outline=FUR)
        elif t == 'toilet':
            d.ellipse([P(x0, y0), P(x1, y1)], outline=FUR)
        elif t == 'umbrella':
            import math as _m
            pts = [P(it['x'] + it['w'] / 2 * _m.cos(_m.pi * 2 * k / 8),
                     it['y'] + it['h'] / 2 * _m.sin(_m.pi * 2 * k / 8)) for k in range(8)]
            d.polygon(pts, outline=FUR)
        elif t == 'stairs':
            n = max(2, int(it['w'] / 260))
            for k in range(1, n):
                xx = x0 + (x1 - x0) * k / n
                d.line([P(xx, y0), P(xx, y1)], fill=FUR)
        if it['w'] * it['h'] > 1.3e6:
            mx, my = P(it['x'], it['y'])
            d.text((mx, my), it['name'], font=f_tiny, fill=(150, 155, 160), anchor='mm')

    for r in spec['rooms']:
        cx, cy = P((r['x0'] + r['x1']) / 2, (r['y0'] + r['y1']) / 2)
        tw = d.textlength(r['name'], font=f_room)
        d.rectangle([cx - tw / 2 - 4, cy - 20, cx + tw / 2 + 4, cy + 2], fill='white')
        d.text((cx, cy - 9), r['name'], font=f_room, fill=(28, 28, 28), anchor='mm')
        d.text((cx, cy + 13), '%.1f㎡' % r['area'], font=f_tiny, fill=(148, 148, 148), anchor='mm')

    for w in spec['walls']:
        horiz = abs(w['a'][1] - w['b'][1]) < 1
        a, b = (w['a'][0], w['b'][0]) if horiz else (w['a'][1], w['b'][1])
        pos, t = (w['a'][1] if horiz else w['a'][0]), w['t']
        if w['kind'] == 'railing':
            n = max(2, int((b - a) / 170))
            for k in range(n):
                p = a + (b - a) * k / n
                q = a + (b - a) * (k + 1) / n
                if horiz:
                    d.line([P(p, pos - 70), P(q, pos + 70)], fill=(152, 152, 152))
                else:
                    d.line([P(pos - 70, p), P(pos + 70, q)], fill=(152, 152, 152))
            continue
        col = INK if w['kind'] == 'wall' else (120, 128, 136)
        if horiz:
            d.rectangle([P(a, pos - t / 2), P(b, pos + t / 2)], fill=col)
        else:
            d.rectangle([P(pos - t / 2, a), P(pos + t / 2, b)], fill=col)

    for w in spec['walls']:
        horiz = abs(w['a'][1] - w['b'][1]) < 1
        pos = w['a'][1] if horiz else w['a'][0]
        for o in w.get('openings', []):
            g0, g1 = o['from'], o['to']
            if o['type'] == 'window':
                cc = (52, 108, 176)
                if horiz:
                    d.rectangle([P(g0, pos - w['t'] / 2), P(g1, pos + w['t'] / 2)], fill='white')
                    for k in (-1, 1):
                        d.line([P(g0, pos + k * w['t'] / 3), P(g1, pos + k * w['t'] / 3)], fill=cc)
                else:
                    d.rectangle([P(pos - w['t'] / 2, g0), P(pos + w['t'] / 2, g1)], fill='white')
                    for k in (-1, 1):
                        d.line([P(pos + k * w['t'] / 3, g0), P(pos + k * w['t'] / 3, g1)], fill=cc)
            elif o['type'] == 'door':
                cc = (30, 118, 70)
                r = g1 - g0
                if horiz:
                    d.rectangle([P(g0, pos - w['t'] / 2), P(g1, pos + w['t'] / 2)], fill='white')
                    d.line([P(g0, pos), P(g0, pos - r)], fill=cc)
                    d.arc([P(g0 - r, pos - r), P(g0 + r, pos + r)], 180, 270, fill=cc)
                else:
                    d.rectangle([P(pos - w['t'] / 2, g0), P(pos + w['t'] / 2, g1)], fill='white')
                    d.line([P(pos, g0), P(pos + r, g0)], fill=cc)
                    d.arc([P(pos, g0 - r), P(pos + 2 * r, g0 + r)], 90, 180, fill=cc)

    xs = sorted({int(round(w['a'][0])) for w in spec['walls'] if abs(w['a'][1] - w['b'][1]) < 1})
    ys = sorted({int(round(w['a'][1])) for w in spec['walls'] if abs(w['a'][0] - w['b'][0]) < 1})
    for chain, axis, off in ((xs, 'h', -52), (ys, 'v', -52)):
        for p, q in zip(chain, chain[1:]):
            if q - p < 300:
                continue
            if axis == 'h':
                d.text(P((p + q) / 2, off), '%d' % (q - p), font=f_small, fill=(96, 96, 96),
                       anchor='mm')
            else:
                d.text(P(off, (p + q) / 2), '%d' % (q - p), font=f_small, fill=(96, 96, 96),
                       anchor='mm')

    d.text((ML, MT - 50), '%d × %d mm   ·   %d 房间 / %d 墙段 / %d 门窗 / %d 家具'
           % (W, H, len(spec['rooms']), len(spec['walls']),
              sum(len(w.get('openings', [])) for w in spec['walls']),
              len(spec.get('furniture', []))), font=f_small, fill=(70, 70, 70))
    img.save(path)
    return path


# ------------------------------------------------------------------ 组装
def adjacent_rooms(w, rooms, tol=340):
    horiz = w['axis'] == 'h'
    pos, lo, hi = w['pos'], w['a'], w['b']
    out = []
    for r in rooms:
        e0, e1 = (r['y0'], r['y1']) if horiz else (r['x0'], r['x1'])
        r0, r1 = (r['x0'], r['x1']) if horiz else (r['y0'], r['y1'])
        if (abs(pos - e0) <= tol or abs(pos - e1) <= tol) and min(hi, r1) - max(lo, r0) > 100:
            out.append(r['name'])
    return out[:2]


def build_spec(walls, rooms, furniture, bbox, sx, sy, warnings=None):
    out_walls = []
    for w in walls:
        horiz = w['axis'] == 'h'
        if horiz:
            p0 = [int(round(w['a'])), int(round(w['pos']))]
            p1 = [int(round(w['b'])), int(round(w['pos']))]
        else:
            p0 = [int(round(w['pos'])), int(round(w['a']))]
            p1 = [int(round(w['pos'])), int(round(w['b']))]
        ops = []
        for o in w['openings']:
            g0, g1 = int(round(o['g0'])), int(round(o['g1']))
            if g1 - g0 < 250:
                continue
            kind = o['kind']
            sill = 0 if kind in ('door', 'opening') else 900
            hgt = 2100 if kind == 'door' else (2400 if kind == 'opening' else 1500)
            if kind == 'window' and g1 - g0 > 2600:
                hgt = 2300
            ops.append(dict(type=kind, **{'from': g0, 'to': g1}, sill=sill, height=hgt,
                            exterior=bool(w['exterior']),
                            adjacent=adjacent_rooms(w, rooms)))
        out_walls.append(dict(a=p0, b=p1, t=int(round(w['t'])), kind=w['kind'],
                              layer='exterior' if w['exterior'] else 'interior',
                              openings=sorted(ops, key=lambda o: o['from'])))
    used = sum(len(w['openings']) for w in out_walls)
    warnings = list(warnings or [])
    if not used:
        warnings.append(dict(code='NO_OPENINGS', msg='未识别到门窗洞口，请核对底图清晰度'))
    unnamed = [r['name'] for r in rooms if r['name'].startswith('房间')]
    if unnamed:
        warnings.append(dict(code='ROOM_UNNAMED', msg='房间未定名：%s（可用 --names 覆盖）'
                             % ','.join(unnamed)))
    return dict(
        schema='housespec/1', bbox=bbox, height=WALL_H,
        area=round(sum(r['area'] for r in rooms), 2), unit='mm', units='mm',
        generated_at=time.strftime('%Y-%m-%dT%H:%M:%S'),
        source=dict(route='survey', scale_mm_per_px=[round(sx, 3), round(sy, 3)],
                    engine='floorplan-recognizer/pipeline'),
        walls=out_walls,
        rooms=[dict(name=r['name'], x0=r['x0'], y0=r['y0'], x1=r['x1'], y1=r['y1'],
                    area=r['area']) for r in rooms],
        furniture=furniture, catalog_schema='furniture-catalog/1', warnings=warnings,
    )


def wall_mask(dark, walls, sx, sy, skin):
    """实墙掩膜（px），家具识别时剔除墙体用。"""
    lx, ty = skin
    m = np.zeros_like(dark)
    for w in walls:
        if w['kind'] not in ('wall', 'glass'):
            continue
        horiz = w['axis'] == 'h'
        if horiz:
            r0 = int(round(ty + (w['pos'] - w['t'] / 2) / sy))
            r1 = int(round(ty + (w['pos'] + w['t'] / 2) / sy))
            c0 = int(round(lx + w['a'] / sx))
            c1 = int(round(lx + w['b'] / sx))
            m[max(0, r0):r1 + 1, max(0, c0):c1 + 1] = 1
        else:
            c0 = int(round(lx + (w['pos'] - w['t'] / 2) / sx))
            c1 = int(round(lx + (w['pos'] + w['t'] / 2) / sx))
            r0 = int(round(ty + w['a'] / sy))
            r1 = int(round(ty + w['b'] / sy))
            m[max(0, r0):r1 + 1, max(0, c0):c1 + 1] = 1
    return (m * 255).astype(np.uint8)


def _dedupe_walls(walls):
    out = []
    for w in walls:
        horiz = abs(w['a'][1] - w['b'][1]) < 1
        dup = None
        for p in out:
            ph = abs(p['a'][1] - p['b'][1]) < 1
            if ph != horiz:
                continue
            pos = w['a'][1] if horiz else w['a'][0]
            ppos = p['a'][1] if horiz else p['a'][0]
            if abs(pos - ppos) > 130:
                continue
            a, b = (w['a'][0], w['b'][0]) if horiz else (w['a'][1], w['b'][1])
            pa, pb = (p['a'][0], p['b'][0]) if horiz else (p['a'][1], p['b'][1])
            if min(b, pb) - max(a, pa) > 0.6 * min(b - a, pb - pa):
                dup = p
                break
        if dup is None:
            out.append(w)
        elif len(w.get('openings', [])) > len(dup.get('openings', [])):
            for k in ('a', 'b', 't', 'kind', 'layer', 'openings'):
                dup[k] = w[k]
    return out


# ------------------------------------------------------------------ 主流程
MIN_INPUT_STANDARD = [
    'DXF / DWG 矢量图纸（最优先：毫米级、不用猜比例、家具齐全）',
    '或 黑白线稿 / 施工图截图：墙是深色实线（灰阶 <130、线宽 ≥2px），连续闭合，无阴影',
    '或 矢量 PDF（土建图、装修施工图那一版；不是效果图/3D 渲染图）',
    '图片长边 ≥ 1200px（推荐 1500px 以上），不要有填充色块、渐变底、木地板纹理',
    '给出总尺寸或图上能读到尺寸数字（--total-width/--total-height 或尺寸链）',
]

REJECT_TIPS = [
    '彩色效果图 / 3D 渲染图：墙是色块+投影，不是线，无法用线判据识别',
    '手绘草图、手机斜拍（有透视畸变）',
    '大面积填色或渐变底色的排版图、带强烈投影的户型展示图',
]


def reject_report(reasons, path=None):
    """无法识别时的统一话术：先说结论，再说最低标准，不甩锅给用户选。"""
    lines = ['这张图识别不了：' + '；'.join(reasons) if reasons else '这张图识别不了', '']
    lines.append('可以用的图（满足任意一条即可）：')
    for i, s in enumerate(MIN_INPUT_STANDARD, 1):
        lines.append('  %d) %s' % (i, s))
    lines.append('')
    lines.append('不行的图（这类图目前无法自动识别）：')
    for s in REJECT_TIPS:
        lines.append('  · %s' % s)
    return '\n'.join(lines)



def quality_gate(spec, tinted=False):
    """识别品质自检：把「看起来有结果、其实不可用」的情况显式报出来。
    返回 (warnings, fatal)；fatal=True 表示结构基本不可信，别直接拿去建模。"""
    warn, fatal = [], False
    rooms = spec.get('rooms') or []
    walls = spec.get('walls') or []
    furn = spec.get('furniture') or []
    nopen = sum(len(w.get('openings') or []) for w in walls)
    total = sum(r['area'] for r in rooms) or 1.0
    bbox_area = max(1.0, spec['bbox'][2] * spec['bbox'][3] / 1e6)
    corr = [r for r in rooms if r['name'] in ('过道',) or r['name'].startswith('过道')]
    corr_ratio = len(corr) / max(1, len(rooms))
    areas = sorted(r['area'] for r in rooms) or [0]
    med = areas[len(areas) // 2]

    if len(rooms) < 3:
        warn.append('只切出 %d 个房间，隔墙基本没识别到' % len(rooms))
        fatal = True
    if len(rooms) >= 5 and corr_ratio > 0.35:
        warn.append('%d/%d 个房间被判成过道（空间被切碎，多半是隔墙误判）'
                    % (len(corr), len(rooms)))
        fatal = True
    if med < 3.0:
        warn.append('房间面积中位数只有 %.1f㎡，比正常居室小一个量级' % med)
        fatal = True
    if total / bbox_area < 0.5:
        warn.append('房间面积合计只占外框的 %.0f%%，大量空间被判成室外/墙体'
                    % (100 * total / bbox_area))
        fatal = True
    if nopen == 0 and len(rooms) >= 3:
        warn.append('一樘门窗都没识别到（墙线不连续或门窗符号不是线）')
        fatal = True
    if tinted:
        warn.append('输入是彩色/米色底风格稿：墙是色块+投影而不是线，线判据不成立')
    return warn, fatal


def run(path, size=None, outer=None, names=None, furniture=True, out_dir='.',
        thr=130, invert=False, quiet=False):
    t = {}
    t0 = time.time()
    gray = load_gray(path, invert=invert)
    gray, tinted = tone_normalize(gray)
    if tinted and not quiet:
        print('[info] 检出彩色/米色底风格稿 → 已做灰度归一化（墙带拉回线稿域）')
    dark = binarize(gray, thr)
    soft = (gray < 216).astype(np.uint8)      # 浅灰细线（窗/栏杆/幕墙）也纳入
    t['load'] = time.time() - t0

    def _reject(reasons):
        """统一拒绝出口：写结论文件 + 诊断图，返回 None 让上层打话术。"""
        os.makedirs(out_dir, exist_ok=True)
        rej = dict(status='unrecognized', schema='housespec/reject/1',
                   generated_at=time.strftime('%Y-%m-%dT%H:%M:%S'),
                   reasons=list(reasons), guidance=MIN_INPUT_STANDARD,
                   not_supported=REJECT_TIPS,
                   source=dict(file=os.path.basename(str(path)),
                               size_px=[int(gray.shape[1]), int(gray.shape[0])],
                               tinted=bool(tinted)))
        rpath = os.path.join(out_dir, '无法识别.json')
        with open(rpath, 'w', encoding='utf-8') as f:
            json.dump(rej, f, ensure_ascii=False, indent=1)
        dpath = os.path.join(out_dir, '诊断.png')
        try:
            raw = cv2.imread(str(path), cv2.IMREAD_COLOR)
            if raw is not None:
                vis = raw.copy()
                vis[dark > 0] = (40, 40, 230)
                cv2.imwrite(dpath, cv2.addWeighted(vis, 0.8, raw, 0.2, 0))
        except Exception:
            pass
        if not quiet:
            print('[拒绝] ' + reject_report(reasons, path))
            print('       （结论：%s；诊断图看墙被读成了什么：%s）' % (rpath, dpath))
        return dict(status='unrecognized', quality={'ok': False, 'tinted': bool(tinted),
                                                    'issues': list(reasons)},
                    warnings=[dict(code='UNRECOGNIZABLE', msg=r) for r in reasons],
                    rooms=[], walls=[], furniture=[], bbox=[0, 0, 0, 0], area=0)

    h, w = gray.shape
    if max(h, w) < 600:
        return _reject(['图片太小（%d×%d）：长边低于 600px，墙线已经糊在一起' % (w, h)]), None, t

    t1 = time.time()
    frame = tuple(outer) if outer else outer_frame(dark, soft)
    if not frame:
        return _reject(['找不到连续的外墙（墙线不闭合，或墙不是深色实线）']), None, t
    x0, y0, x1, y1 = frame
    if size:
        sx, sy = float(size[0]) / (x1 - x0), float(size[1]) / (y1 - y0)
    else:
        sx = sy = 30.0
        if not quiet:
            print('[warn] 未给 --size，按 30mm/px 估算（结构对，绝对尺寸不准）')
    bbox = [0, 0, int(round((x1 - x0) * sx)), int(round((y1 - y0) * sy))]
    t['outer'] = time.time() - t1

    t2 = time.time()
    axes = measure_axes(dark, sx, sy, (x0, y0), bbox)
    kept = []
    for ax in axes:
        dw, sw, step, base = axis_profile(dark, soft, ax, sx, sy, (x0, y0))
        prof = classify_profile(dw, sw, step, base)
        solid = sum(g1 - g0 for g0, g1, k in prof if k == 'solid')
        thin = sum(g1 - g0 for g0, g1, k in prof if k == 'thin')
        if solid < 260 and thin < 450:
            continue                      # 家具轮廓 / 文字形成的假轴线
        cov = (solid + thin) / max(ax['b'] - ax['a'], 1e-6)
        if ax.get('thin') and cov < 0.6:
            continue                      # 断续的细线（家具边/标注线）不算边界
        far = bbox[2] if ax['axis'] == 'v' else bbox[3]
        on_edge = ax['pos'] < 130 or ax['pos'] > far - 130
        ratio = solid / max(ax['b'] - ax['a'], 1e-6)
        if not on_edge and ratio < 0.15:
            continue                      # 房间内部的浅灰长线（家具/标注）不是隔断
        lim = bbox[2] if ax['axis'] == 'v' else bbox[3]
        ax['a'] = max(0.0, ax['a'])
        ax['b'] = min(float(lim), ax['b'])
        if ax['b'] - ax['a'] < 500:
            continue
        ax['prof'] = prof
        kept.append(ax)
    axes = kept
    t['axes'] = time.time() - t2

    t3 = time.time()
    rooms, xs, ys = build_rooms([a for a in axes if a['axis'] == 'v'],
                                [a for a in axes if a['axis'] == 'h'], bbox)
    t['rooms'] = time.time() - t3

    t4 = time.time()
    walls = axes_to_walls(axes, rooms, bbox)
    t['walls'] = time.time() - t4

    t5 = time.time()
    wmask = wall_mask(dark, walls, sx, sy, (x0, y0))
    fmmx = lambda mm: x0 + mm / sx
    fmmy = lambda mm: y0 + mm / sy
    fur, cues = ([], {})
    if furniture:
        fur, cues = fl.detect(soft, rooms, wmask, fmmx, fmmy, (sx, sy))
    t['furniture'] = time.time() - t5

    t6 = time.time()
    rooms = name_rooms(rooms, cues, walls, bbox)
    if names:
        rooms = apply_names(rooms, names)
    if furniture:
        fur, _ = fl.detect(soft, rooms, wmask, fmmx, fmmy, (sx, sy))
        fur = fl.attach_models(fur)
    t['naming'] = time.time() - t6

    spec = build_spec(walls, rooms, fur, bbox, sx, sy)
    spec['walls'] = _dedupe_walls(spec['walls'])

    qw, qfatal = quality_gate(spec, tinted=tinted)
    for w in qw:
        spec['warnings'].append(dict(code='LOW_CONFIDENCE', msg=w))
    spec['quality'] = {'ok': not qfatal, 'tinted': bool(tinted), 'issues': qw}
    os.makedirs(out_dir, exist_ok=True)
    if qfatal:
        # 不产出会被误当真的户型 JSON：只给结论 + 最低标准 + 诊断图
        return _reject(qw), None, t

    spec['status'] = 'ok'
    jpath = os.path.join(out_dir, '户型结构.json')
    with open(jpath, 'w', encoding='utf-8') as f:
        json.dump(spec, f, ensure_ascii=False, indent=1)
    t7 = time.time()
    png = os.path.join(out_dir, '平面图.png')
    draw(spec, png)
    t['render'] = time.time() - t7

    if not quiet:
        print('[ok] %s → %s' % (os.path.basename(path), out_dir))
        print('     外皮 px %s → 比例尺 x=%.2f y=%.2f mm/px' % (frame, sx, sy))
        print('     轴线 x=%s' % [int(v) for v in xs])
        print('     轴线 y=%s' % [int(v) for v in ys])
        print('     %d 墙段 / %d 房间 / %d 门窗 / %d 栏杆 / %d 家具'
              % (len(spec['walls']), len(spec['rooms']),
                 sum(len(w.get('openings', [])) for w in spec['walls']),
                 len([w for w in spec['walls'] if w['kind'] == 'railing']),
                 len(spec['furniture'])))
        print('     房间: ' + '、'.join('%s %.1f㎡' % (r['name'], r['area']) for r in spec['rooms']))
        print('     耗时 %.2fs（读图%.2f 定框%.2f 轴线%.2f 分房%.2f 墙%.2f 家具%.2f 命名%.2f 渲染%.2f）'
              % (sum(t.values()), t['load'], t['outer'], t['axes'], t['rooms'],
                 t['walls'], t['furniture'], t['naming'], t['render']))
    return spec, png, t


def main():
    ap = argparse.ArgumentParser(description='户型识别一条命令管线（图 → JSON）')
    ap.add_argument('image')
    ap.add_argument('--size', nargs=2, type=float, metavar=('W', 'H'))
    ap.add_argument('--outer', nargs=4, type=int, metavar=('X0', 'Y0', 'X1', 'Y1'))
    ap.add_argument('-o', '--out', default='./fp_out')
    ap.add_argument('--names')
    ap.add_argument('--no-furniture', action='store_true')
    ap.add_argument('--thr', type=int, default=130)
    ap.add_argument('--invert', action='store_true')
    a = ap.parse_args()
    names = None
    if a.names and os.path.exists(a.names):
        with open(a.names, encoding='utf-8') as f:
            names = json.load(f)
    run(a.image, size=a.size, outer=a.outer, names=names,
        furniture=not a.no_furniture, out_dir=a.out, thr=a.thr, invert=a.invert)


if __name__ == '__main__':
    main()
