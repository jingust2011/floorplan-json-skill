#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""gridscan — 从平面图里抽「轴线栅格」（像素坐标），给看图填房间表用。

为什么要它：位图看不清时，靠眼睛估坐标会整体偏、房间边对不齐；
先把所有横向/纵向的长线位置量出来，房间表只填「第几根对第几根」，边就天生对齐。

用法
    python3 gridscan.py 平面图.png                 # 打印轴线 + 出标注图
    python3 gridscan.py 平面图.png --thr 170 --min-run 0.18
    python3 gridscan.py 平面图.png --json grid.json

输出
    stdout: 纵向轴线 X1..Xn / 横向轴线 Y1..Ym（像素，含线宽与覆盖度）
    out:    <name>_grid.png  标了编号的图，照着编号填 plan.json
"""
import argparse
import json
import os
import sys

import cv2
import numpy as np


def axis_lines(mask, axis, min_run, min_cov):
    """沿 axis 方向找长线。axis=0 找横线（逐行），axis=1 找竖线（逐列）。

    返回 [(pos, thick, cov, longest)]，pos 是线带的中心像素，thick 是线带厚度。
    """
    H, W = mask.shape
    if axis == 0:
        prof = mask.sum(axis=1) / 255.0          # 每行暗像素数
        span = W
        longest = np.zeros(H, dtype=np.int32)
        for y in range(H):
            row = mask[y] > 0
            if not row.any():
                continue
            # 最长连续段（容许 2px 的门洞缺口）
            idx = np.where(row)[0]
            gaps = np.diff(idx)
            breaks = np.where(gaps > 3)[0]
            seg_start = 0
            best = 0
            for b in list(breaks) + [len(idx) - 1]:
                best = max(best, idx[b] - idx[seg_start] + 1)
                seg_start = b + 1
            longest[y] = best
    else:
        prof = mask.sum(axis=0) / 255.0
        span = H
        longest = np.zeros(W, dtype=np.int32)
        for x in range(W):
            col = mask[:, x] > 0
            if not col.any():
                continue
            idx = np.where(col)[0]
            gaps = np.diff(idx)
            breaks = np.where(gaps > 3)[0]
            seg_start = 0
            best = 0
            for b in list(breaks) + [len(idx) - 1]:
                best = max(best, idx[b] - idx[seg_start] + 1)
                seg_start = b + 1
            longest[x] = best

    hit = []
    n = len(prof)
    for i in range(n):
        cov = prof[i] / span
        if longest[i] >= min_run * span or cov >= min_cov:
            hit.append(i)
    # 合并相邻命中行为一条线带
    bands = []
    for i in hit:
        if bands and i - bands[-1][-1] <= 1:
            bands[-1].append(i)
        else:
            bands.append([i])
    out = []
    for b in bands:
        c = int(round(sum(b) / len(b)))
        out.append((c, len(b), round(float(prof[b].max() / span), 3), int(longest[b].max())))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('image')
    ap.add_argument('--thr', type=int, default=170, help='灰度阈值，墙线比它暗才算')
    ap.add_argument('--min-run', type=float, default=0.22, help='最短连续线长 / 图幅')
    ap.add_argument('--min-cov', type=float, default=0.30, help='整行/整列覆盖度')
    ap.add_argument('--crop', default='', help='只看户型区域 x0,y0,x1,y1（去掉右侧图例/标题）')
    ap.add_argument('-o', '--out', default='')
    ap.add_argument('--json', default='')
    a = ap.parse_args()

    img = cv2.imread(a.image)
    if img is None:
        sys.exit('读不到图：%s' % a.image)
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    mask = (gray < a.thr).astype(np.uint8) * 255
    ox = oy = 0
    if a.crop:
        x0, y0, x1, y1 = [int(v) for v in a.crop.split(',')]
        ox, oy = x0, y0
        mask = mask[y0:y1, x0:x1]
        img = img[y0:y1, x0:x1]

    xs = [(p + ox, t, c, l) for (p, t, c, l) in axis_lines(mask, 1, a.min_run, a.min_cov)]
    ys = [(p + oy, t, c, l) for (p, t, c, l) in axis_lines(mask, 0, a.min_run, a.min_cov)]

    print('图幅 %dx%d   阈值 %d' % (img.shape[1], img.shape[0], a.thr))
    print('\n纵向轴线（X，像素）—— 竖墙所在的 x')
    for i, (p, t, c, l) in enumerate(xs):
        print('  X%-2d  x=%4d  线宽%2dpx  覆盖%.0f%%  最长连续%4dpx' % (i + 1, p, t, c * 100, l))
    print('\n横向轴线（Y，像素）—— 横墙所在的 y')
    for i, (p, t, c, l) in enumerate(ys):
        print('  Y%-2d  y=%4d  线宽%2dpx  覆盖%.0f%%  最长连续%4dpx' % (i + 1, p, t, c * 100, l))

    vis = img.copy()
    for i, (p, t, c, l) in enumerate(xs):
        cv2.line(vis, (p, 0), (p, vis.shape[0] - 1), (80, 140, 255), 1)
        cv2.putText(vis, 'X%d' % (i + 1), (p + 2, 14), cv2.FONT_HERSHEY_SIMPLEX, 0.38, (0, 90, 220), 1, cv2.LINE_AA)
    for i, (p, t, c, l) in enumerate(ys):
        cv2.line(vis, (0, p), (vis.shape[1] - 1, p), (140, 200, 120), 1)
        cv2.putText(vis, 'Y%d' % (i + 1), (2, max(12, p - 3)), cv2.FONT_HERSHEY_SIMPLEX, 0.38, (0, 120, 30), 1, cv2.LINE_AA)

    out = a.out or (os.path.splitext(a.image)[0] + '_grid.png')
    cv2.imwrite(out, vis)
    print('\n标注图已存：%s' % out)
    if a.json:
        json.dump({'x': [p for p, _, _, _ in xs], 'y': [p for p, _, _, _ in ys]},
                  open(a.json, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
        print('轴线数组已存：%s' % a.json)


if __name__ == '__main__':
    main()
