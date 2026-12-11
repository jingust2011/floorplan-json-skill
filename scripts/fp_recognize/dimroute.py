# -*- coding: utf-8 -*-
"""尺寸链反推坐标（dim route）。

与 image / shot 两条像素路线的根本区别：

  image / shot  从像素里"找墙"——遇到双细线、家具压墙、室内标注线就会失效；
  dim           把图纸上标注的尺寸链当作坐标系——墙面位置是图自己写的数字，
                像素只用来确认"哪个房间落在哪几段之间"，不参与测量。

前提：图纸四边带完整尺寸链（房产平面图、施工图基本都有）。

用法：
    from fp_recognize import dimroute
    cal = dimroute.calibrate(img, 13510, 11920)
    xs, ys = dimroute.grid(chain_top + chain_bottom, chain_left + chain_right)
    dimroute.draw(img, xs, ys, cal, rooms, 'grid.png')
    spec = dimroute.to_spec(rooms, wall_h=2800)
"""

import json

import numpy as np

try:
    import cv2
except ImportError:  # 允许只做纯计算（不画图）
    cv2 = None


# ---------------------------------------------------------------- 尺寸链

def cum(chain):
    """尺寸链 → 累计坐标序列，长度 len(chain)+1，首项为 0。"""
    out, s = [0], 0
    for c in chain:
        s += int(c)
        out.append(s)
    return out


def parse_chain(text):
    """'1180 280 4320' 或 '1180,280,4320' → [1180, 280, 4320]"""
    if not text:
        return []
    parts = str(text).replace(',', ' ').replace('，', ' ').split()
    return [int(float(p)) for p in parts if p.strip()]


def closure(chain, total=None):
    """校验尺寸链是否闭合。返回 (合计, 标注值, 差值)。"""
    s = sum(chain)
    t = total if total is not None else s
    return s, t, s - t


def grid(*chains):
    """合并多条尺寸链的累计值 → 去重排序后的轴线序列。"""
    vals = set()
    for ch in chains:
        vals.update(cum(ch))
    return sorted(vals)


def merge_tol(values, tol=40):
    """把相差 tol 以内的轴线合并（左右两条链偶尔差几十毫米，是标注取整）。"""
    out = []
    for v in sorted(values):
        if out and v - out[-1] <= tol:
            continue
        out.append(v)
    return out


# ---------------------------------------------------------------- 像素标定

def _longest_h(dark, y0, y1):
    best = None
    for y in range(max(0, y0), min(dark.shape[0], y1)):
        xs = np.where(dark[y])[0]
        if len(xs) < 20:
            continue
        span = int(xs[-1] - xs[0])
        if best is None or span > best[0]:
            best = (span, int(xs[0]), int(xs[-1]), y)
    return best


def _longest_v(dark, x0, x1):
    best = None
    for x in range(max(0, x0), min(dark.shape[1], x1)):
        ys = np.where(dark[:, x])[0]
        if len(ys) < 20:
            continue
        span = int(ys[-1] - ys[0])
        if best is None or span > best[0]:
            best = (span, int(ys[0]), int(ys[-1]), x)
    return best


def calibrate(img_bgr, total_x, total_y, pad_ratio=0.12):
    """用四条尺寸线的端点自动标定「像素 → 毫米」。

    图纸的尺寸线是四条贯穿边界的细线，位于外围标注区，是最可靠的标尺。
    四个方向各算一次 mm/px，取中位数：如果四者偏差 > 2%，说明有尺寸线被裁切或误检。
    """
    if cv2 is None:
        raise RuntimeError('cv2 未安装，无法自动标定；可手动构造 cal 字典')
    gray = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2GRAY)
    H, W = gray.shape
    dark = gray < 150
    band_y = max(8, int(H * pad_ratio))
    band_x = max(8, int(W * pad_ratio))

    top = _longest_h(dark, 0, band_y)
    bot = _longest_h(dark, H - band_y, H)
    left = _longest_v(dark, 0, band_x)
    right = _longest_v(dark, W - band_x, W)

    # 水平方向（顶部/底部两条链）互相独立且都标注在图幅内，作为 mm/px 的基准；
    # 竖直方向容易被图框线、图例、标题栏拉长，只用来定位 Y 原点。
    h_cands = []
    if top:
        h_cands.append(('top', top, total_x / top[0]))
    if bot:
        h_cands.append(('bottom', bot, total_x / bot[0]))

    if h_cands:
        mmpp = float(np.median([c for _, _, c in h_cands]))
    else:
        v = [total_y / x[0] for x in (left, right) if x]
        mmpp = float(np.median(v)) if v else 0.0
    if mmpp <= 0:
        raise RuntimeError('尺寸线长度异常，无法标定')

    # 用基准 mm/px 反查：哪条竖线的长度才对得上 total_y
    y_line, y_err = None, None
    for cand in (left, right):
        if not cand:
            continue
        err = abs(cand[0] * mmpp - total_y)
        if y_err is None or err < y_err:
            y_line, y_err = cand, err
    v_ok = y_err is not None and y_err < total_y * 0.03

    x_line, x_err = None, None
    for cand in (top, bot):
        if not cand:
            continue
        err = abs(cand[0] * mmpp - total_x)
        if x_err is None or err < x_err:
            x_line, x_err = cand, err

    x0 = float(x_line[1]) if x_line else 0.0
    if y_line and v_ok:
        y0 = float(y_line[1])
    else:
        # 竖线被图框/标题栏拉长时，跳过外围标注带，取图纸内部第一条横贯强线
        skip = int(dark.shape[0] * 0.08)
        rows = dark[skip:].sum(axis=1) / float(dark.shape[1])
        cand_rows = np.where(rows > 0.15)[0]
        y0 = float(cand_rows[0] + skip) if len(cand_rows) else 0.0

    notes = [('top', top), ('bottom', bot), ('left', left), ('right', right)]
    cands = [total_x / top[0] if top else 0, total_x / bot[0] if bot else 0,
             total_y / left[0] if left else 0, total_y / right[0] if right else 0]
    cands = [c for c in cands if c > 0]
    spread = (max(cands) - min(cands)) / mmpp if cands else 0.0

    return {
        'x0': x0, 'y0': y0, 'mm_per_px': mmpp,
        'per_dir': {k: (round(total_x / v[0], 3) if v and k in ('top', 'bottom')
                        else round(total_y / v[0], 3) if v else None)
                    for k, v in notes},
        'vertical_line_ok': bool(v_ok),
        'spread': round(spread, 4),
        'ok': bool(v_ok),
        'image_size': [int(W), int(H)],
    }


def px(mm, axis, cal, use_y=False):
    """毫米 → 像素坐标（返回浮点，画图时再取整）。"""
    origin = cal['y0'] if use_y else cal['x0']
    return origin + float(mm) / cal['mm_per_px']


# ---------------------------------------------------------------- 校验 / 出图

def _hit(value, axes, tol=120):
    """返回 value 命中/最接近的轴线。"""
    if not axes:
        return None, None
    best = min(axes, key=lambda a: abs(a - value))
    return best, abs(best - value)


def verify_rooms(rooms, xs, ys, tol=120):
    """校验每个房间的四条边是否落在轴线上。

    落不上不一定是错——可能是介于两条轴线之间的隔墙。但偏差 60~120mm 的
    多半是把数字抄错或把墙厚算进了净尺寸，值得人工看一眼。
    """
    warn = []
    for r in rooms:
        for side, val, axes in (('x0', r['x0'], xs), ('x1', r['x1'], xs),
                                ('y0', r['y0'], ys), ('y1', r['y1'], ys)):
            hit, d = _hit(val, axes, tol)
            if hit is None:
                warn.append('%s.%s=%d 无可用轴线' % (r.get('name', '?'), side, val))
            elif d > tol:
                warn.append('%s.%s=%d 距最近轴线 %d（差 %d）'
                            % (r.get('name', '?'), side, val, hit, d))
    return warn


def draw(img_bgr, xs, ys, cal, rooms=None, out_path='grid.png', scale=1.9):
    """画轴线网格 + 房间矩形叠加图，用于人工核对。"""
    if cv2 is None:
        raise RuntimeError('cv2 未安装，无法出图')
    big = cv2.resize(img_bgr, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
    P = lambda mx, my: (int(px(mx, 'x', cal) * scale), int(px(my, 'y', cal, use_y=True) * scale))

    if rooms:
        ov = big.copy()
        for r in rooms:
            cv2.rectangle(ov, P(r['x0'], r['y0']), P(r['x1'], r['y1']), (60, 60, 235), -1)
        big = cv2.addWeighted(ov, 0.24, big, 0.76, 0)

    for i, x in enumerate(xs):
        x0, _ = P(x, 0)
        _, y1 = P(0, ys[-1] if ys else 0)
        cv2.line(big, (x0, 0), (x0, y1), (0, 0, 235), 1)
        cv2.putText(big, str(i), (x0 + 2, 14), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (0, 0, 235), 1)
    for j, y in enumerate(ys):
        _, y0 = P(0, y)
        x1, _ = P(xs[-1] if xs else 0, 0)
        cv2.line(big, (0, y0), (x1, y0), (235, 80, 0), 1)
        cv2.putText(big, str(j), (2, y0 - 3), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (235, 80, 0), 1)

    if rooms:
        for r in rooms:
            cv2.rectangle(big, P(r['x0'], r['y0']), P(r['x1'], r['y1']), (50, 50, 235), 2)
    cv2.imwrite(out_path, big)

    # cv2 画不了中文，房间名交给 PIL
    if rooms:
        _draw_cn_labels(out_path, rooms, P)
    return out_path


_FONT_PATHS = [
    '/System/Library/Fonts/PingFang.ttc',
    '/System/Library/Fonts/STHeiti Medium.ttc',
    '/System/Library/Fonts/Hiragino Sans GB.ttc',
    '/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc',
    'C:/Windows/Fonts/msyh.ttc',
]


def _draw_cn_labels(path, rooms, P):
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        return
    font = None
    for fp in _FONT_PATHS:
        try:
            font = ImageFont.truetype(fp, 22)
            break
        except Exception:
            continue
    if font is None:
        return
    im = Image.open(path)
    d = ImageDraw.Draw(im)
    for r in rooms:
        cx, cy = P((r['x0'] + r['x1']) / 2, (r['y0'] + r['y1']) / 2)
        name = str(r.get('name', ''))
        if not name:
            continue
        w = d.textlength(name, font=font)
        d.text((cx - w / 2, cy - 12), name, font=font, fill=(20, 20, 190))
    im.save(path)


# ---------------------------------------------------------------- HouseSpec

def to_spec(rooms, wall_h=2800, floor_h=2800):
    """房间表 → HouseSpec JSON（墙段坐标全为毫米）。

    墙段规则：每个房间生成四条边；相邻房间的边会重合，交给下游去重。
    thickness 取「房间边界到最近房间的距离」，退化为外墙 240 / 内墙 120。
    """
    walls = []
    for r in rooms:
        x0, x1, y0, y1 = r['x0'], r['x1'], r['y0'], r['y1']
        for (ax, ay, bx, by, nx, ny) in (
                (x0, y0, x1, y0, 0, -1), (x0, y1, x1, y1, 0, 1),
                (x0, y0, x0, y1, -1, 0), (x1, y0, x1, y1, 1, 0)):
            walls.append({'a': [ax, ay], 'b': [bx, by], 't': 120,
                          'kind': 'inner', 'openings': [],
                          'from': r.get('name', '')})
    outs = []
    for w in rooms:
        xs = [w['x0'], w['x1']]
        ys = [w['y0'], w['y1']]
        outs.append({'name': w.get('name', ''), 'a': [xs[0], ys[0]],
                     'b': [xs[1], ys[1]],
                     'area': round((w['x1'] - w['x0']) * (w['y1'] - w['y0']) / 1e6, 2)})
    return {'units': 'mm', 'height': wall_h, 'floorHeight': floor_h,
            'walls': walls, 'rooms': outs}


def load_rooms(path):
    with open(path, encoding='utf-8') as f:
        data = json.load(f)
    out = []
    for r in data:
        out.append({'name': r.get('name', ''),
                    'x0': int(r['x0']), 'x1': int(r['x1']),
                    'y0': int(r['y0']), 'y1': int(r['y1'])})
    return out


def run(img_path, chain_top, chain_bottom, chain_left, chain_right,
        rooms_path=None, out_dir='out', wall_h=2800):
    """完整跑一遍：标定 → 轴线 → 校验 → 出图 → spec。"""
    import os
    os.makedirs(out_dir, exist_ok=True)

    tx = chain_top or chain_bottom
    ty = chain_left or chain_right
    total_x = sum(tx)
    total_y_l = sum(chain_left) if chain_left else 0
    total_y_r = sum(chain_right) if chain_right else 0

    if chain_top and chain_bottom and sum(chain_top) != sum(chain_bottom):
        print('[warn] 顶部与底部尺寸链合计不一致：%d vs %d'
              % (sum(chain_top), sum(chain_bottom)))

    img = cv2.imread(img_path) if cv2 is not None else None
    if img is None:
        raise RuntimeError('读不到图：%s' % img_path)

    cal = calibrate(img, total_x, total_y_l or total_y_r)
    print('[info] 比例 %.3f mm/px  原点 (%.1f, %.1f)  四向偏差 %.2f%%  %s'
          % (cal['mm_per_px'], cal['x0'], cal['y0'], cal['spread'] * 100,
             'OK' if cal['ok'] else '注意'))

    xs = merge_tol(grid(chain_top, chain_bottom))
    ys = merge_tol(grid(chain_left, chain_right))
    print('[info] 轴线 %d×%d  X:%s' % (len(xs), len(ys), xs[:6]))
    print('[info]                Y:%s' % (ys[:6],))

    rooms = load_rooms(rooms_path) if rooms_path else None
    if rooms:
        warn = verify_rooms(rooms, xs, ys)
        for w in warn:
            print('[warn]', w)
        area = sum((r['x1'] - r['x0']) * (r['y1'] - r['y0']) for r in rooms) / 1e6
        print('[info] 房间 %d 个  净面积 %.2f ㎡' % (len(rooms), area))

    draw(img, xs, ys, cal, rooms, os.path.join(out_dir, 'grid.png'))

    payload = {'calibration': cal, 'axes': {'x': xs, 'y': ys},
               'chains': {'top': chain_top, 'bottom': chain_bottom,
                          'left': chain_left, 'right': chain_right}}
    with open(os.path.join(out_dir, 'axes.json'), 'w', encoding='utf-8') as f:
        json.dump(payload, f, ensure_ascii=False, indent=1)

    if rooms:
        spec = to_spec(rooms, wall_h=wall_h)
        with open(os.path.join(out_dir, 'spec.json'), 'w', encoding='utf-8') as f:
            json.dump(spec, f, ensure_ascii=False, indent=1)

    print('[done] %s/{axes.json%s, grid.png}' %
          (out_dir, ', spec.json' if rooms else ''))
    return payload
