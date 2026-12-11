# -*- coding: utf-8 -*-
"""像素实测：把一张平面图的墙体轴线与洞口测成毫米坐标。

用途
----
户型识别的 dim / image 路线靠「房间表 + 尺寸链」推墙体，中间墙位置容易凭感觉估，
最后和原图差几十厘米。本脚本做的是**反向校准**：直接在图上投影找黑色墙带，
把墙轴线和每个洞口量成毫米，再拿去填 rooms.json / 手写 HouseSpec。

用法
----
    python3 survey_walls.py 平面图.png --size 14000 12000
    python3 survey_walls.py 图.png --size 14000 12000 --outer 115 162 556 541

--size   外轮廓真实尺寸（mm，横向 竖向）
--outer  外皮像素框 x0 y0 x1 y1（不给就自动找黑色外墙带）

输出：标定比例尺 + 全部竖直/水平墙带（毫米轴线、厚度）+ 每面墙的洞口清单（毫米、宽度）。
"""
import argparse
import json
import sys

import cv2
import numpy as np


def load_gray(path):
    g = cv2.imread(path, cv2.IMREAD_GRAYSCALE)
    if g is None:
        raise SystemExit('[error] 读不了图：%s' % path)
    return g


def auto_outer(dark, thr=0.55):
    """自动找外皮：取贯穿最长的行/列黑带。"""
    rows = dark.sum(axis=1) / dark.shape[1]
    cols = dark.sum(axis=0) / dark.shape[0]
    cand_r = [i for i, v in enumerate(rows) if v > thr]
    cand_c = [i for i, v in enumerate(cols) if v > thr]
    if not cand_r or not cand_c:
        return None
    # 最外圈：取候选里的首尾，但要把文字/图框行排除——限制在候选最密集的连续段
    y0, y1 = cand_r[0], cand_r[-1]
    x0, x1 = cand_c[0], cand_c[-1]
    return x0, y0, x1, y1


def snap_band(dark, approx, axis, span, search=22, min_v=0.12, pw=2, min_thick=3):
    """在近似位置 ±search 内找最实的黑带，返回 (带首, 带尾, 强度)。

    pw: 探测半宽（行/列数），小一点才能卡准 7px 厚的墙带。
    """
    def ratio(p):
        s0, s1 = max(0, p - pw), p + pw + 1
        seg = dark[span[0]:span[1], s0:s1] if axis == 'col' else dark[s0:s1, span[0]:span[1]]
        return seg.mean() if seg.size else 0.0

    best = max(range(approx - search, approx + search + 1),
               key=lambda p: ratio(p) if p >= pw else 0.0)
    if ratio(best) < min_v:
        return None
    lo = best
    while lo - 1 >= pw and ratio(lo - 1) >= ratio(best) * 0.85:
        lo -= 1
    hi = best
    lim = (dark.shape[1] if axis == 'col' else dark.shape[0]) - pw - 1
    while hi + 1 <= lim and ratio(hi + 1) >= ratio(best) * 0.85:
        hi += 1
    if hi - lo + 1 < min_thick:      # 1~2px 的细线（尺寸线/家具边）不算墙带
        return None
    return (lo, hi, ratio(best))


def band_runs(prof, thr, base):
    out, s = [], None
    for i, v in enumerate(prof):
        if v >= thr:
            s = i if s is None else s
        else:
            if s is not None:
                out.append((s + base, i - 1 + base))
                s = None
    if s is not None:
        out.append((s + base, len(prof) - 1 + base))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('image')
    ap.add_argument('--size', nargs=2, type=float, required=True,
                    metavar=('W_MM', 'H_MM'), help='外轮廓真实尺寸 mm')
    ap.add_argument('--outer', nargs=4, type=int, metavar=('X0', 'Y0', 'X1', 'Y1'),
                    help='外皮像素框（近似即可）')
    ap.add_argument('--dark', type=int, default=110, help='黑色阈值，默认 110')
    ap.add_argument('--json', action='store_true', help='额外输出机器可读 JSON')
    a = ap.parse_args()

    g = load_gray(a.image)
    dark = (g < a.dark).astype(np.uint8)
    H, W = g.shape

    if a.outer:
        x0, y0, x1, y1 = a.outer
    else:
        o = auto_outer(dark)
        if not o:
            raise SystemExit('[error] 自动找外框失败，请用 --outer 指定外皮像素框')
        x0, y0, x1, y1 = o

    # 校正：外皮框四条边各自吸附到最强黑带中心
    ys, ye = int(y0 + (y1 - y0) * 0.1), int(y1 - (y1 - y0) * 0.1)
    xs, xe = int(x0 + (x1 - x0) * 0.1), int(x1 - (x1 - x0) * 0.1)
    L = snap_band(dark, x0, 'col', (ys, ye))
    R = snap_band(dark, x1, 'col', (ys, ye))
    T = snap_band(dark, y0, 'row', (xs, xe))
    B = snap_band(dark, y1, 'row', (xs, xe))
    if not all([L, R, T, B]):
        raise SystemExit('[error] 外框吸附失败，请检查 --outer 是否离墙太远')

    Ls, Rs = L[0] - 0.5, R[1] + 0.5          # 外皮 = 带的外边缘
    Ts, Bs = T[0] - 0.5, B[1] + 0.5
    sx = a.size[0] / float(Rs - Ls)
    sy = a.size[1] / float(Bs - Ts)
    print('== 标定 ==')
    print('  图像 %d×%d  比例尺 x=%.2f mm/px  y=%.2f mm/px（偏差 %.1f%%）'
          % (W, H, sx, sy, abs(sx - sy) / max(sx, sy) * 100))
    print('  外皮 px: 左%.1f 右%.1f 上%.1f 下%.1f' % (Ls, Rs, Ts, Bs))

    def X(px):
        return (px - Ls) * sx

    def Y(px):
        return (px - Ts) * sy

    # 竖墙：连续 18px 以上的竖直暗段；横墙：连续 18px 以上的水平暗段
    vert = cv2.morphologyEx(dark, cv2.MORPH_OPEN, np.ones((18, 1), np.uint8))
    horz = cv2.morphologyEx(dark, cv2.MORPH_OPEN, np.ones((1, 18), np.uint8))
    vert = vert[T[0]:B[1] + 1, L[0]:R[1] + 1]
    horz = horz[T[0]:B[1] + 1, L[0]:R[1] + 1]
    cprof = vert.sum(axis=0) / float(vert.shape[0])
    rprof = horz.sum(axis=1) / float(vert.shape[1])

    src = []
    print('\n== 竖直墙带（x 轴线 mm / 厚度 mm）==')
    for s, e in band_runs(cprof, 0.06, L[0]):
        if e - s < 1:
            continue
        cx = (s + e) / 2.0
        mid = X(cx)
        tmm = (e - s + 1) * sx
        # 该墙的实际延伸范围（用竖墙掩码）
        rows = vert[:, s - L[0]:e - L[0] + 1].sum(axis=1)
        idx = np.where(rows > 0)[0]
        if len(idx) == 0:
            continue
        ra, rb = T[0] + idx[0], T[0] + idx[-1]
        # 该墙带的洞口（只在墙的延伸范围内扫）
        phys = dark[ra:rb + 1, s:e + 1].mean(axis=1)
        gaps = []
        for ga, gb in band_runs(-phys, -0.34, ra):     # 取「不是墙」的段
            if gb - ga < 2:
                continue
            gaps.append({'from': int(round(Y(ga))), 'to': int(round(Y(gb))),
                         'width': int(round((gb - ga) * sy))})
        print('  x = %6.0f mm  (px %d..%d, 厚 %.0f mm, 延伸 y %.0f..%.0f)'
              % (mid, s, e, tmm, Y(ra), Y(rb)))
        for gp in gaps:
            print('       洞口 y %5d..%-5d 宽 %4d mm' % (gp['from'], gp['to'], gp['width']))
        src.append({'x': int(round(mid)), 't': int(round(tmm)), 'gaps': gaps})

    print('\n== 水平墙带（y 轴线 mm / 厚度 mm）==')
    rows_out = []
    for s, e in band_runs(rprof, 0.06, T[0]):
        if e - s < 1:
            continue
        cy = (s + e) / 2.0
        mid = Y(cy)
        tmm = (e - s + 1) * sy
        cols = horz[s - T[0]:e - T[0] + 1, :].sum(axis=0)
        idx = np.where(cols > 0)[0]
        if len(idx) == 0:
            continue
        ca, cb = L[0] + idx[0], L[0] + idx[-1]
        phys = dark[s:e + 1, ca:cb + 1].mean(axis=0)
        gaps = []
        for ga, gb in band_runs(-phys, -0.34, ca):
            if gb - ga < 2:
                continue
            gaps.append({'from': int(round(X(ga))), 'to': int(round(X(gb))),
                         'width': int(round((gb - ga) * sx))})
        print('  y = %6.0f mm  (px %d..%d, 厚 %.0f mm, 延伸 x %.0f..%.0f)'
              % (mid, s, e, tmm, X(ca), X(cb)))
        for gp in gaps:
            print('       洞口 x %5d..%-5d 宽 %4d mm' % (gp['from'], gp['to'], gp['width']))
        rows_out.append({'y': int(round(mid)), 't': int(round(tmm)), 'gaps': gaps})

    print('\n== 提示 ==')
    print('  · 洞口宽度 700~1000 → 门；1200+ 且外侧 → 窗；1500+ 且邻露台/阳台 → 推拉门/洞口')
    print('  · 厚度 200~260 → 承重/外墙；100~150 → 轻质隔墙')
    print('  · 把上面的轴线值填进 rooms.json 的房间边界，就是毫米级还原')

    if a.json:
        out = {'scale': {'sx': round(sx, 3), 'sy': round(sy, 3)},
               'vertical': src, 'horizontal': rows_out}
        p = a.image.rsplit('.', 1)[0] + '.survey.json'
        json.dump(out, open(p, 'w', encoding='utf-8'), ensure_ascii=False, indent=2)
        print('\n[json] → %s' % p)


if __name__ == '__main__':
    main()
