# -*- coding: utf-8 -*-
"""家具识别：从平面图里把家具符号聚成实例，判类型、量尺寸、定位。

思路（纯算法，不用大模型）
--------------------------
1. 去掉墙体、尺寸线、图框，只留房间内部的“墨迹”；
2. 形态学闭运算按 ~300mm 尺度把一件家具的多个笔画合成一个连通块；
3. 每块量出 mm 尺寸、填充率、圆度、内部线条数、贴墙边——这些是家具符号的“指纹”；
4. 用「房间类型 + 几何指纹」的规则表判类型（床/衣柜/马桶/浴缸/餐桌/遮阳伞……）；
5. 挂上 models/furniture-catalog.json 里的标准模型（尺寸、3D 模型键）。

局限：这是“符号级”识别——能可靠区分类型与位置，尺寸取自符号外框；
细部（床头板朝向、柜门数量）由模型库的标准件补齐。
"""
import json
import math
import os

import cv2
import numpy as np

CATALOG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            '..', 'models', 'furniture-catalog.json')

_CAT = None


def catalog():
    global _CAT
    if _CAT is None:
        with open(CATALOG_PATH, encoding='utf-8') as f:
            raw = json.load(f)
        _CAT = {it['type']: it for it in raw['items']}
    return _CAT


def cat_of(t):
    return catalog().get(t) or catalog()['unknown']


def _lines_in(ink, x0, y0, x1, y1):
    """块内部「贯通分格线」条数（楼梯踏步/柜门分格这种长线）。"""
    sub = ink[y0:y1 + 1, x0:x1 + 1]
    if sub.size == 0:
        return 0
    n = 0
    for prof, span in ((sub.mean(axis=1), sub.shape[1]), (sub.mean(axis=0), sub.shape[0])):
        on = prof > 0.5
        n += len([1 for a, b in _bool_runs(on) if (b - a + 1) >= 1 and span >= 0])
        # 只数「覆盖整块」的行/列带：投影值接近 1 的行才是贯通线
        n -= 0
    full_v = int(np.count_nonzero(sub.mean(axis=1) > 0.85))
    full_h = int(np.count_nonzero(sub.mean(axis=0) > 0.85))
    return full_v + full_h


def _bool_runs(on):
    out, s = [], None
    for i, v in enumerate(on):
        if v:
            s = i if s is None else s
        else:
            if s is not None:
                out.append((s, i - 1))
                s = None
    if s is not None:
        out.append((s, len(on) - 1))
    return out


def _nearest_edge(cx, cy, room):
    """离房间四边最近的距离与方位（mm）。"""
    d = {'W': cx - room['x0'], 'E': room['x1'] - cx,
         'N': cy - room['y0'], 'S': room['y1'] - cy}
    side = min(d, key=d.get)
    return side, max(0.0, d[side])


def classify(L, S, fill, circ, nlines, room, gap, side):
    """按几何指纹 + 房间类型判家具类型。L=长边 S=短边（mm）。"""
    r = room.get('name', '')
    indoor_bath = any(k in r for k in ('卫', '浴', '厕'))
    bed_room = any(k in r for k in ('卧', '主卧', '次卧', '儿童房', '客卧'))
    study = any(k in r for k in ('书房', '办公', '工作'))
    kitchen = any(k in r for k in ('厨',))
    living = any(k in r for k in ('客厅', '起居', '客餐厅'))
    dining = any(k in r for k in ('餐',))
    outdoor = any(k in r for k in ('露台', '阳台', '花园', '庭院', '平台'))
    storage = any(k in r for k in ('衣帽', '储藏', '杂物', '玄关', '门厅'))
    stair = any(k in r for k in ('楼梯', '梯间'))

    # 1) 楼梯：房间本身是楼梯间，或一大片密集平行线（踏步）
    room_span = max(room['x1'] - room['x0'], room['y1'] - room['y0'])
    if stair and L >= 0.5 * room_span:      # 楼梯间里只有主梯段算楼梯，其它照常判
        return 'stairs', 0.9
    if nlines >= 6 and L >= 0.55 * room_span and 1.1 <= L / max(S, 1) <= 3.2:
        return 'stairs', 0.7

    # 2) 圆形符号
    if circ >= 0.70:
        if L >= 1600:
            return ('umbrella', 0.72) if outdoor else ('round_table', 0.55)
        if indoor_bath and L <= 900:
            return 'toilet', 0.7
        if L <= 700:
            if indoor_bath:
                return 'toilet', 0.55
            if bed_room:
                return 'nightstand', 0.5
            if living or study:
                return 'chair', 0.45
            if outdoor:
                return 'outdoor_chair', 0.5
            return 'plant', 0.35
        return ('dining_chair', 0.5) if dining else ('chair', 0.5)

    # 3) 床：尺寸区间 + 填充率（避免把整间家具群/大餐桌误判成床）
    if 1500 <= S <= 2300 and 1700 <= L <= 2500 and fill >= 0.45:
        if outdoor:
            return 'lounger', 0.6
        if bed_room or not dining:
            return 'bed', 0.85
        return 'dining_table', 0.6
    # 3b) 更大的块：餐桌 / 户外桌
    if L >= 1850 and S >= 900:
        if outdoor:
            return 'outdoor_table', 0.55
        if dining:
            return 'dining_table', 0.65
        return 'unknown', 0.3

    # 4) 贴墙长条（柜类/台面/浴缸）
    if (gap <= 400 or (S <= 800 and L >= 1800)) and S <= 820 and L >= 900:
        if indoor_bath:
            if L >= 1500 and S >= 650:
                return 'bathtub', 0.75
            return 'vanity', 0.7
        if kitchen:
            return 'kitchen_counter', 0.75
        if bed_room:
            return ('wardrobe', 0.8) if L >= 1400 else ('dresser', 0.6)
        if storage:
            return 'closet', 0.75
        if study:
            return ('bookshelf', 0.72) if S <= 420 else ('desk', 0.65)
        if living:
            return ('tv', 0.7) if S <= 480 else ('sideboard', 0.65)
        if outdoor:
            return ('outdoor_table', 0.55) if S >= 600 else ('dryer_rack', 0.5)
        if any(k in r for k in ('过道', '走道', '走廊')):
            return 'sideboard', 0.45
        return 'cabinet', 0.55

    # 5) 中等块
    if 500 <= L <= 1800 and 350 <= S <= 950:
        if study:
            return ('desk', 0.78) if S >= 520 else ('chair', 0.6)
        if indoor_bath:
            return ('vanity', 0.7) if S >= 420 else ('toilet', 0.65)
        if bed_room:
            return ('nightstand', 0.65) if L <= 750 else ('dresser', 0.55)
        if living:
            return ('coffee_table', 0.7) if L >= 1300 else ('armchair', 0.55)
        if dining or outdoor:
            return ('outdoor_table', 0.55) if outdoor else ('dining_table', 0.6)
        if kitchen:
            return 'kitchen_counter', 0.6
        return 'chair', 0.4

    # 6) 小方块
    if L <= 950:
        if indoor_bath:
            return ('toilet', 0.6) if S <= 500 else ('vanity', 0.5)
        if bed_room:
            return 'nightstand', 0.6
        if living:
            return 'plant', 0.45
        if outdoor:
            return 'outdoor_chair', 0.5
        return 'chair', 0.45

    return 'unknown', 0.3


def _text_like(cx, cy, L, S, fill, room):
    """房间名文字块：居中、尺寸不大、填充率中等、笔画把框填得比较满。

    文字与家具符号的关键差别：文字是“实心笔画的二维分布”，
    填充率 0.25~0.55 且外框接近正方形；家具符号多为空心轮廓（fill<0.2）。
    """
    ccx = (room['x0'] + room['x1']) / 2.0
    ccy = (room['y0'] + room['y1']) / 2.0
    near_center = math.hypot(cx - ccx, cy - ccy) <= 0.30 * max(room['x1'] - room['x0'],
                                                              room['y1'] - room['y0'])
    squarish = 0.55 <= S / max(L, 1e-6) <= 1.0
    return near_center and squarish and 0.22 <= fill <= 0.62 and L <= 1700


def _room_stairs(ink, room, mm2px_x, mm2px_y, px2mm, min_lines=6):
    """整间是否像楼梯间：一整组等距贯通平行线（踏步）。"""
    sx, sy = px2mm
    x0 = int(round(mm2px_x(room['x0']))) + 2
    x1 = int(round(mm2px_x(room['x1']))) - 2
    y0 = int(round(mm2px_y(room['y0']))) + 2
    y1 = int(round(mm2px_y(room['y1']))) - 2
    if x1 - x0 < 8 or y1 - y0 < 8:
        return False
    sub = ink[y0:y1 + 1, x0:x1 + 1]
    best = 0
    for prof, step in ((sub.mean(axis=1), sy), (sub.mean(axis=0), sx)):
        idx = np.where(prof > 0.62)[0]
        if len(idx) < min_lines:
            continue
        runs = []
        s0 = idx[0]
        for i in range(1, len(idx)):
            if idx[i] != idx[i - 1] + 1:
                runs.append((s0, idx[i - 1]))
                s0 = idx[i]
        runs.append((s0, idx[-1]))
        if len(runs) >= min_lines:
            gaps = [(runs[k + 1][0] - runs[k][1]) * step for k in range(len(runs) - 1)]
            if gaps and 200 <= float(np.median(gaps)) <= 380:
                best = max(best, len(runs))
    w = room['x1'] - room['x0']
    h = room['y1'] - room['y0']
    if max(w, h) / max(1.0, min(w, h)) > 3.2:
        return False
    return best >= min_lines


def detect(ink, rooms, wallmask, mm2px_x, mm2px_y, px2mm, min_area_mm2=0.10e6):
    """识别家具。

    参数
    ----
    ink        : 墨迹掩膜（0/1）。建议用「浅灰阈值」(gray<216)，因为家具符号多是浅灰细线
    rooms      : spec 的 rooms（含 name/x0/y0/x1/y1，mm）
    wallmask   : 与图同尺寸的墙体掩膜（0/255），用于剔除墙体
    mm2px_x/y  : 毫米→像素函数
    px2mm      : (sx, sy) 每像素多少毫米

    返回 (items, cues)；items 为家具列表，cues 为 {房间名: [类型...]}（供房间命名用）。
    """
    sx, sy = px2mm
    ink = np.asarray(ink).astype(np.uint8)
    if ink.max() > 1:
        ink = (ink > 0).astype(np.uint8)
    body = cv2.dilate(wallmask, np.ones((9, 9), np.uint8)) > 0
    resid = ink.copy()
    resid[body] = 0

    k = max(3, int(round(120.0 / max(sx, 1e-6))))
    k = k if k % 2 == 1 else k + 1
    merged = cv2.morphologyEx(resid, cv2.MORPH_CLOSE, np.ones((k, k), np.uint8))

    items, cues = [], {}
    for room in rooms:
        names = []
        if _room_stairs(ink, room, mm2px_x, mm2px_y, (sx, sy)):
            names.append('stairs')
        inset = max(4, int(round(220.0 / max(sx, 1e-6))))
        x0 = int(round(mm2px_x(room['x0']))) + inset
        x1 = int(round(mm2px_x(room['x1']))) - inset
        y0 = int(round(mm2px_y(room['y0']))) + inset
        y1 = int(round(mm2px_y(room['y1']))) - inset
        if x1 - x0 < 6 or y1 - y0 < 6:
            cues[room.get('_key') or room['name']] = []
            continue
        crop = merged[y0:y1 + 1, x0:x1 + 1]
        cnts, _ = cv2.findContours(crop, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
        cand = []
        for c in cnts:
            bx, by, bw, bh = cv2.boundingRect(c)
            area_px = float(cv2.contourArea(c))
            if area_px <= 0:
                continue
            box_area = float(bw * bh)
            fill = area_px / box_area if box_area else 0
            gx, gy = x0 + bx, y0 + by
            w_mm, h_mm = bw * sx, bh * sy
            L, S = max(w_mm, h_mm), min(w_mm, h_mm)
            if L * S < max(min_area_mm2, 0.18e6) or S < 240:
                continue
            if L / max(S, 1) > 7:
                continue                         # 细长条：尺寸线/门框线

            if fill < 0.12:                      # 零星细线 / 虚线框
                continue
            big_ok = any(k in room.get('name', '') for k in ('楼梯', '梯间', '露台', '阳台'))
            if w_mm * h_mm > 6.0e6 and not big_ok:   # 一件家具不可能 6㎡ 以上
                continue
            if not big_ok and w_mm * h_mm > 0.45 * (room['x1'] - room['x0']) * \
                    (room['y1'] - room['y0']):
                continue                         # 占了大半个房间 → 地面图案不是家具
            if L > 0.92 * max(room['x1'] - room['x0'], room['y1'] - room['y0']):
                continue                         # 近乎铺满房间 → 不是家具
            circ = 4 * math.pi * area_px / (cv2.arcLength(c, True) ** 2 + 1e-9)
            nlines = _lines_in(resid, gx, gy, gx + bw - 1, gy + bh - 1)
            cx = (room['x0'] + room['x1']) / 2.0
            cy = (room['y0'] + room['y1']) / 2.0
            mmcx = room['x0'] + (bx + bw / 2.0) * sx
            mmcy = room['y0'] + (by + bh / 2.0) * sy
            side, gap = _nearest_edge(mmcx, mmcy, room)
            cand.append(dict(gx=gx, gy=gy, bw=bw, bh=bh, w=w_mm, h=h_mm, L=L, S=S,
                             fill=fill, circ=circ, nlines=nlines, cx=mmcx, cy=mmcy,
                             side=side, gap=gap))
        # 大块优先、重叠去重
        cand.sort(key=lambda c: -c['L'] * c['S'])
        kept = []
        for c in cand:
            dup = False
            for kk in kept:
                ix = max(0, min(c['gx'] + c['bw'], kk['gx'] + kk['bw']) - max(c['gx'], kk['gx']))
                iy = max(0, min(c['gy'] + c['bh'], kk['gy'] + kk['bh']) - max(c['gy'], kk['gy']))
                inter = ix * iy
                # 重叠 65% 以上，或被已保留块包含 → 是同一件家具的内轮廓
                if inter > 0.65 * min(c['bw'] * c['bh'], kk['bw'] * kk['bh']) or \
                        inter > 0.9 * c['bw'] * c['bh']:
                    dup = True
                    break
            if not dup:
                kept.append(c)

        for c in kept:
            if _text_like(c['cx'], c['cy'], c['L'], c['S'], c['fill'], room):
                continue
            t, conf = classify(c['L'], c['S'], c['fill'], c['circ'], c['nlines'],
                               room, c['gap'], c['side'])
            names.append(t)
            items.append(dict(type=t, room=room['name'], x=int(round(c['cx'])),
                              y=int(round(c['cy'])),
                              w=int(round(c['L'])), h=int(round(c['S'])),
                              rot=0 if c['w'] >= c['h'] else 90,
                              against_wall=c['side'] if c['gap'] <= 220 else None,
                              confidence=round(conf, 2), source='detected',
                              _bbox=[int(round(room['x0'] + c['gx'] * 0 - 0)),
                                     0, 0, 0]))
        cues[room.get('_key') or room['name']] = names

    # 补 bbox（相对图，mm）——便于人工复核
    for it in items:
        it.pop('_bbox', None)
    return items, cues


def attach_models(items, keep_detected_size=True):
    """填标准模型信息：中文名、3D 模型键、标准尺寸、高度。"""
    out = []
    for i, it in enumerate(items):
        ce = cat_of(it['type'])
        r = dict(it)
        r['id'] = it.get('id') or 'f%d' % (i + 1)
        r['name'] = ce['name']
        r['catalog'] = it['type']
        r['model3d'] = ce.get('model3d')
        r['model_fallback'] = ce.get('fallback')
        r['height'] = ce['h']
        r['std_w'], r['std_d'] = ce['w'], ce['d']
        if not keep_detected_size:
            r['w'], r['h'] = ce['w'], ce['d']
        out.append(r)
    return out
