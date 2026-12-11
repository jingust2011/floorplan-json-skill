#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""沿墙扫描底图，自动找出门窗缺口并按常识规则标注，合并进 spec。

用法:
  python scan_openings.py spec.json 底图.png \
      --outline-px 115 155 585 520 --rooms-mm 0 0 14000 12000 \
      -o spec_out.json           # 扫描 + 规则标注 + 合并，写出新 spec
  python scan_openings.py spec.json 底图.png --outline-px ... -o cand.json --candidates
                              # 只出候选列表（人工核对后用 add_openings.py 合并）
  python scan_openings.py spec.json 底图.png --scale 29.79 --origin 115 155
                              # 已知比例尺时直接给 mm/px 与原点

--outline-px: 外墙外皮的像素框（左 上 右 下），rooms-mm 是与之对应的 mm 框
（默认取 spec 房间的包围盒）。支持宽高比例尺不同（示意图很常见）。
"""
import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from openings_lib import (OUTSIDE_ROOMS, classify, dedupe_candidates,
                          load_gray, merge_openings, outer_skin_bbox,
                          refine_mapping, room_subspans, scan_wall_gaps,
                          wall_axis, wall_dark_base, wall_solid_rows,
                          wall_span)


def rooms_bbox_of(spec):
    xs0 = [r['x0'] for r in spec['rooms']]
    ys0 = [r['y0'] for r in spec['rooms']]
    xs1 = [r['x1'] for r in spec['rooms']]
    ys1 = [r['y1'] for r in spec['rooms']]
    return [min(xs0), min(ys0), max(xs1), max(ys1)]


def main():
    ap = argparse.ArgumentParser(description='门窗缺口扫描 → 规则标注 → 合并')
    ap.add_argument('spec', help='housespec JSON（dim 路线的 spec.json 或归一化后的）')
    ap.add_argument('image', help='底图（原图）')
    ap.add_argument('-o', '--out', required=True, help='输出 JSON')
    ap.add_argument('--outline-px', nargs=4, type=float, metavar=('X0', 'Y0', 'X1', 'Y1'),
                    help='外墙外皮像素框（左 上 右 下）')
    ap.add_argument('--rooms-mm', nargs=4, type=float, metavar=('X0', 'Y0', 'X1', 'Y1'),
                    help='与 outline-px 对应的 mm 框（默认 spec 房间包围盒）')
    ap.add_argument('--scale', type=float, help='mm/px（宽高一致时用）')
    ap.add_argument('--origin', nargs=2, type=float, metavar=('X', 'Y'),
                    help='mm 原点像素位置')
    ap.add_argument('--candidates', action='store_true', help='只输出候选，不合并')
    ap.add_argument('--overwrite', action='store_true', help='清空已有 openings 再合并')
    a = ap.parse_args()

    spec = json.load(open(a.spec, encoding='utf-8'))
    gray = load_gray(a.image)
    # 映射基准框：优先外墙皮（自动），手动 rooms-mm 作为覆盖
    skin = outer_skin_bbox(spec)
    bbox = a.rooms_mm if a.rooms_mm else skin
    print('[info] 映射基准框（mm）: %s' % ['%d' % v for v in bbox])

    # 建立 mm ↔ px 映射：皮对皮初值 → 用外墙段最小二乘精化
    if a.outline_px:
        px0, py0, px1, py1 = a.outline_px
        sx0 = (bbox[2] - bbox[0]) / (px1 - px0)
        sy0 = (bbox[3] - bbox[1]) / (py1 - py0)
        mm2px_x0 = lambda mm: px0 + (mm - bbox[0]) / sx0
        mm2px_y0 = lambda mm: py0 + (mm - bbox[1]) / sy0
        ref = refine_mapping(gray, spec, mm2px_x0, mm2px_y0, sx0, sy0)
        if ref:
            mm2px_x, mm2px_y, sx, sy = ref['mm2px_x'], ref['mm2px_y'], ref['sx'], ref['sy']
            print('[info] 映射精化完成（%d 条外墙参与拟合）：x=%.2f y=%.2f mm/px'
                  % (ref['n'], sx, sy))
        else:
            mm2px_x, mm2px_y, sx, sy = mm2px_x0, mm2px_y0, sx0, sy0
            print('[warn] 映射精化失败，用皮对皮初值：x=%.2f y=%.2f mm/px' % (sx, sy))
    elif a.scale and a.origin:
        sx = sy = a.scale
        mm2px_x = lambda mm: a.origin[0] + mm / sx
        mm2px_y = lambda mm: a.origin[1] + mm / sy
    else:
        sys.exit('[error] 需要 --outline-px 或 --scale + --origin 建立图像映射')

    wall_h = spec.get('height', 2800)

    # 第一遍：沿墙缺口扫描（门窗候选）
    cands, walls_scanned = [], 0
    for w in spec['walls']:
        gaps = scan_wall_gaps(gray, w, mm2px_x, mm2px_y, sx, sy)
        if gaps:
            walls_scanned += 1
        for g in gaps:
            cands.append(classify(g, w, spec['rooms'], bbox, wall_h) | g)

    # 第二遍：按房间子段分析外墙——栏杆段、玻璃幕墙带、虚线软隔断
    n_rail, n_glass = 0, 0
    for w in spec['walls']:
        if w.get('kind') != 'outer':
            continue
        wline = wall_span(w)[2]
        for a0, a1, names in room_subspans(w, spec['rooms']):
            if a1 - a0 < 1200:
                continue
            overlapped = any(c['_axis'] == wall_axis(w)
                             and abs(c['_line'] - wline) < 300
                             and c['to'] > a0 and c['from'] < a1 for c in cands)
            outside = any(any(k in n for k in OUTSIDE_ROOMS) for n in names)
            thin = wall_solid_rows(gray, w, mm2px_x, mm2px_y, sx, sy, s0=a0, s1=a1)
            base = wall_dark_base(gray, w, mm2px_x, mm2px_y, sx, sy, s0=a0, s1=a1)
            if outside and thin < 0.6 and not overlapped:
                # 露台/阳台边界：细线画出 → 栏杆，不是墙也不是落地窗
                g = dict(_from=int(a0), _to=int(a1), _line=wline,
                         _axis=wall_axis(w), _base=base, _mid_ratio=0.0,
                         _t=w.get('t', 200))
                c = classify(g, w, spec['rooms'], bbox, wall_h) | g
                c['type'] = 'railing'
                c['sill'], c['height'] = 0, 1100
                cands.append(c)
                n_rail += 1
            elif thin < 0.85 and base > 0.15 and not overlapped:
                # 幕墙/整段玻璃带：细线画出但不是栏杆 → 整段按窗
                g = dict(_from=int(a0 + 400), _to=int(a1 - 400), _line=wline,
                         _axis=wall_axis(w), _base=base, _mid_ratio=0.0,
                         _t=w.get('t', 200), _guess_glass=True)
                if g['_to'] - g['_from'] >= 600:
                    cands.append(classify(g, w, spec['rooms'], bbox, wall_h) | g)
                    n_glass += 1
    if n_rail or n_glass:
        print('[info] 外墙子段分析：栏杆段 %d，玻璃幕墙带 %d' % (n_rail, n_glass))

    # 内墙可疑洞口过滤：>3000mm 且跨 ≥3 个房间的「洞口」大概率是双墙副本没对准图
    before = len(cands)
    cands = [c for c in cands
             if not (c['type'] == 'opening' and c['to'] - c['from'] > 3000
                     and len(c.get('adjacent', [])) >= 3)]
    if len(cands) < before:
        print('[info] 剔除可疑大洞口 %d 个（跨多房间的超宽内墙缺口）' % (before - len(cands)))

    cands = dedupe_candidates(cands)
    print('[info] 扫描 %d 面墙 → 候选门窗 %d 个（涉及 %d 面墙，去重后）'
          % (len(spec['walls']), len(cands), walls_scanned))

    if a.candidates:
        for c in cands:
            print('  %-11s %s轴 线%5d  %5d→%-5d 宽 %4d  邻:%s%s'
                  % (c['type'], c['_axis'], c['_line'], c['from'], c['to'],
                     c['to'] - c['from'],
                     ','.join(c.get('adjacent', [])) or '-',
                     '  [玻璃墙推定]' if c.get('_guess_glass') else ''))
        json.dump(cands, open(a.out, 'w', encoding='utf-8'),
                  ensure_ascii=False, indent=2)
        print('[done] 候选列表 → %s' % a.out)
        return 0

    merged, stats = merge_openings(spec, cands, overwrite=a.overwrite)
    # 去掉内部下划线字段后写出
    json.dump(merged, open(a.out, 'w', encoding='utf-8'),
              ensure_ascii=False, indent=2)
    n = sum(len(w.get('openings', [])) for w in merged['walls'])
    print('[done] 合并：%s' % stats)
    print('  spec 门窗总数 %d → %s' % (n, a.out))
    return 0


if __name__ == '__main__':
    sys.exit(main())
