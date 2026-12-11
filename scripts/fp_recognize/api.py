# -*- coding: utf-8 -*-
"""统一 API 门面 —— 集成方只需要 import 这一个模块。

设计目标（为什么要有这一层）：

  下面的 dimroute / analyze / cadvec 各自是给命令行用的脚本，输出结构互不相同：
    - dim 的 rooms 是 {name, a:[x0,y0], b:[x1,y1]}，image 的 rooms 是 []
    - dim 的坐标从 0 起，image 的坐标原点在负值区（underlay.x/y）
    - image 的 wall.a/b 是**像素**，但 wall.t 是**毫米**（混合单位）
    - dim 每个房间吐四条边，共 44 条重复墙，且厚度全是 120

  直接把上面那层的输出交给 3D 渲染器，尺寸会错到不可用。这一层做四件事：
    1. 单位归一化：所有坐标一律毫米
    2. 坐标系归一化：bbox 左下角移到 (0,0)
    3. 结构归一化：四条路线输出同一个 HouseSpec
    4. 墙去重：重复的房边合并成一条中心线，并按房间间隙反推真实厚度

对外只有四个函数：

    recognize(...)      一步到位，返回 HouseSpec
    detect_axes(...)    只要轴线（dim 路线，不出 spec）
    rooms_to_spec(...)  已有房间表，只要墙（不需要图）
    validate(spec)      校验 HouseSpec 是否可用

返回的全是纯 Python dict/list/int/float，可以直接 json.dumps。
"""

import json
import math
import os
import tempfile

from . import dimroute
from .errors import (
    CalibrationError, ChainNotClosed, ChainRequired, HousePlanError,
    InputError, NoAxisError, RoomsRequired, RouteUnavailable, ScaleMissing,
)

SCHEMA = 'housespec/1'
DEFAULT_WALL_H = 2800

# 墙厚判定区间（毫米）。来自实测：这套图的双细线隔墙净间隙 100 左右，
# 承重墙 160~240，外墙 240。
_THIN_MAX = 110
_WALL_MAX = 320      # 超过这个间隙就不是普通隔墙了
_PROBE_MAX = 4000    # 法向探测上限：够远才能越过走道撞到对面房间
_OUTER_T = 240
_THIN_T = 100
_GAP_THIN_T = 120    # 空隙过大时按内墙处理，而不是厚厚的外墙


# ============================================================ 墙：房间表 → 墙段

def _inside(x, y, r):
    return r['x0'] < x < r['x1'] and r['y0'] < y < r['y1']


def _gap(mx, my, nx, ny, rooms, skip, maxd=_PROBE_MAX, step=5):
    """从 (mx,my) 沿法向 (nx,ny) 步进，返回撞进其他房间的距离。

    撞不到任何房间 = 这条边朝室外 = 外墙。

    探测距离必须给得足够远（4 米）。早期用 320mm，结果储藏间这种被走道
    包住的小房间，四周都撞不到邻居，被误判成外墙，套了一圈 240 的假墙。
    近处用 5mm 步进取精确墙厚，超过 400mm 后改 50mm 大步进 —— 那时已经
    只关心「撞到没撞到」，不需要精确距离。
    """
    near = min(maxd, 400)
    t = step
    while t <= near:
        for r in rooms:
            if r is skip:
                continue
            if _inside(mx + nx * t, my + ny * t, r):
                return t
        t += step
    t = near
    while t <= maxd:
        for r in rooms:
            if r is skip:
                continue
            if _inside(mx + nx * t, my + ny * t, r):
                return t
        t += 50
    return None


def _edges(rooms):
    """每个房间的四条边，带外法向。坐标统一成「起点小、终点大」。"""
    for r in rooms:
        x0, x1, y0, y1 = r['x0'], r['x1'], r['y0'], r['y1']
        yield r, (x0, y0, x1, y0, 0, -1)   # 上边，法向朝上
        yield r, (x0, y1, x1, y1, 0, 1)    # 下边，法向朝下
        yield r, (x0, y0, x0, y1, -1, 0)   # 左边，法向朝左
        yield r, (x1, y0, x1, y1, 1, 0)    # 右边，法向朝右


def walls_from_rooms(rooms, outer_t=_OUTER_T, thin_t=_THIN_T):
    """房间表 → 墙段（中心线 + 厚度），已去重。

    返回 (walls, warnings)。walls 每项：
        a, b    墙中心线端点（毫米）
        t       厚度（毫米）
        kind    'outer' | 'inner'
        openings 门窗（dim 路线拿不到，为空）
        from    这条墙来源房间，便于追溯

    为什么用中心线而不是房间边：相邻两间房的净边界差 160mm，墙应在正中间。
    把每条边各自外推 d/2，两间房算出的中心线本该重合 —— 但实测会差 4~56mm
    （房间表里的数字本身就取整过），所以不能拿精确坐标做去重 key。
    改成「按轴线聚类 + 合并重叠区间」：

        x=5858 主卧右边(280~3900)   ┐
        x=5852 主卫左边(280~2780)   ┘ 差 6mm → 同一堵墙，区间取并集

    区间取并集而不是取交集，因为一堵墙上不同段的厚度可能不同（一侧是隔墙、
    另一侧是外墙），合并时厚度取最大值，宁可厚一点也不能漏。
    """
    raw = []
    wide = []
    for r, (ax, ay, bx, by, nx, ny) in _edges(rooms):
        mx, my = (ax + bx) / 2.0, (ay + by) / 2.0
        d = _gap(mx, my, nx, ny, rooms, skip=r)

        if d is None:                     # 法向一路撞不到房间 → 这条边朝室外
            t, kind, off = outer_t, 'outer', outer_t / 2.0
        elif d <= _THIN_MAX:              # 双细线隔墙
            t, kind, off = thin_t, 'inner', d / 2.0
        elif d <= _WALL_MAX:              # 墙厚 = 实测间隙
            t, kind, off = d, 'inner', d / 2.0
        else:                             # 间隙太宽：走道 / 开放空间，不是墙厚
            t, kind, off = _GAP_THIN_T, 'inner', _GAP_THIN_T / 2.0
            wide.append((r.get('name', ''), int(d)))

        h = (ay == by)
        c = (ay + ny * off) if h else (ax + nx * off)
        s0 = ax if h else ay
        s1 = bx if h else by
        if s0 > s1:
            s0, s1 = s1, s0
        raw.append({'h': h, 'c': c, 's0': s0, 's1': s1, 't': t,
                    'kind': kind, 'name': r.get('name', '')})

    walls = _merge_collinear(raw)
    warns = []
    n_outer = sum(1 for w in walls if w['kind'] == 'outer')
    if n_outer:
        warns.append({
            'code': 'OUTER_WALL_ASSUMED',
            'level': 'info',
            'count': n_outer,
            'msg': '%d 段墙按外墙 %dmm 假定（房间表只给净尺寸，不含墙厚）'
                   % (n_outer, outer_t),
        })
    if wide:
        names = sorted({n for n, _ in wide if n})
        warns.append({
            'code': 'WALL_GAP_LARGE',
            'level': 'warn',
            'count': len(wide),
            'rooms': names[:8],
            'msg': '%d 条房边与邻居间距超过 %dmm（多见于独立小房间四周是走道），'
                   '已按 %dmm 内墙处理；这几处墙厚建议人工确认：%s'
                   % (len(wide), _WALL_MAX, _GAP_THIN_T, '、'.join(names[:5])),
        })
    return walls, warns


def _merge_collinear(raw, tol=60, gap_tol=60, outer_gap_tol=320):
    """同方向、同轴线（差 <= tol）、区间相接或重叠的墙，合并成一段。

    外墙用更宽的合并容差：外墙在图上是一条连续的线，中间那些 150~300 的
    断口不是真的洞，是相邻房间净边界之间的墙厚被算成了空档。不合并的话，
    外墙上会出现一条条裂缝。内墙仍用 60，避免把两堵不相干的墙连起来。
    """
    groups = []
    for it in sorted(raw, key=lambda x: (x['h'], x['c'])):
        for g in groups:
            if g['h'] == it['h'] and abs(g['c'] - it['c']) <= tol:
                n = g['n']
                g['c'] = (g['c'] * n + it['c']) / (n + 1)   # 增量均值，抗单点偏移
                g['n'] = n + 1
                g['items'].append(it)
                break
        else:
            groups.append({'h': it['h'], 'c': it['c'], 'n': 1, 'items': [it]})

    walls = []
    for g in groups:
        items = sorted(g['items'], key=lambda x: x['s0'])
        spans = []
        for it in items:
            if spans:
                s = spans[-1]
                both_outer = s['kind'] == 'outer' and it['kind'] == 'outer'
                tol_here = outer_gap_tol if both_outer else gap_tol
                if it['s0'] <= s['s1'] + tol_here:
                    s['s1'] = max(s['s1'], it['s1'])
                    s['t'] = max(s['t'], it['t'])
                    if it['kind'] == 'outer':
                        s['kind'] = 'outer'
                    if it['name'] not in s['names']:
                        s['names'].append(it['name'])
                    continue
            spans.append({'s0': it['s0'], 's1': it['s1'], 't': it['t'],
                          'kind': it['kind'], 'names': [it['name']]})
        for s in spans:
            c = round(g['c'])
            if g['h']:
                a, b = [int(round(s['s0'])), c], [int(round(s['s1'])), c]
            else:
                a, b = [c, int(round(s['s0']))], [c, int(round(s['s1']))]
            walls.append({'a': a, 'b': b, 't': int(round(s['t'] * 2) / 2),
                          'kind': s['kind'], 'openings': [],
                          'from': '/'.join(s['names'])})

    walls.sort(key=lambda w: (w['a'][1] == w['b'][1], w['a'][1], w['a'][0]))
    return walls


# ============================================================ 归一化

def _bbox(walls, rooms):
    """外轮廓：墙按厚度向两侧外扩半厚，取全部角点。

    不能只用中心线算 —— 中心线比外皮内缩 t/2，归零后外皮会落在负坐标上，
    下游按 bbox 铺底板就会小一圈、还带负偏移。
    """
    xs, ys = [], []
    for w in walls:
        ax, ay = w['a']
        bx, by = w['b']
        h = max(1.0, w.get('t', 120) / 2.0)
        dx, dy = bx - ax, by - ay
        L = math.hypot(dx, dy) or 1.0
        nx, ny = -dy / L * h, dx / L * h
        for px, py in ((ax, ay), (bx, by)):
            xs += [px + nx, px - nx]
            ys += [py + ny, py - ny]
    for r in rooms:
        xs += [r['x0'], r['x1']]
        ys += [r['y0'], r['y1']]
    if not xs:
        return {'x0': 0, 'y0': 0, 'x1': 0, 'y1': 0}
    return {'x0': int(round(min(xs))), 'y0': int(round(min(ys))),
            'x1': int(round(max(xs))), 'y1': int(round(max(ys)))}


def _shift(spec):
    """把 bbox 左上角平移到 (0,0)。集成方拿到的坐标永远从 0 起。"""
    b = spec['bbox']
    dx, dy = int(b['x0']), int(b['y0'])
    if dx == 0 and dy == 0:
        return spec
    for w in spec['walls']:
        w['a'][0] -= dx
        w['a'][1] -= dy
        w['b'][0] -= dx
        w['b'][1] -= dy
    for r in spec['rooms']:
        r['x0'] -= dx
        r['x1'] -= dx
        r['y0'] -= dy
        r['y1'] -= dy
    spec['bbox'] = {'x0': 0, 'y0': 0,
                    'x1': b['x1'] - dx, 'y1': b['y1'] - dy}
    return spec


def _finish(route, walls, rooms, wall_h, warnings, diagnostics, artifacts):
    """四条路线共同的收尾：装配 → 归零 → 返回。"""
    spec = {
        'schema': SCHEMA,
        'route': route,
        'units': 'mm',
        'height': int(wall_h),
        'walls': walls,
        'rooms': rooms,
        'warnings': warnings,
        'diagnostics': diagnostics,
        'artifacts': artifacts,
    }
    spec['bbox'] = _bbox(walls, rooms)
    spec = _shift(spec)
    spec['area'] = round(sum((r['x1'] - r['x0']) * (r['y1'] - r['y0'])
                             for r in rooms) / 1e6, 2) if rooms else 0.0
    return spec


# ============================================================ 房间表载入

def load_rooms(rooms):
    """接受路径 / list，统一成 [{name,x0,x1,y0,y1}]（毫米整数）。"""
    if rooms is None:
        return None
    if isinstance(rooms, str):
        try:
            with open(rooms, encoding='utf-8') as f:
                rooms = json.load(f)
        except OSError as e:
            raise InputError('读不到房间表：%s' % rooms, detail={'err': str(e)})
    out = []
    for i, r in enumerate(rooms):
        try:
            x0, x1 = int(r['x0']), int(r['x1'])
            y0, y1 = int(r['y0']), int(r['y1'])
        except (KeyError, TypeError, ValueError):
            raise InputError(
                'rooms[%d] 缺少 x0/x1/y0/y1：%s' % (i, r),
                hint='房间表每项必须是 {"name":"主卧","x0":1460,"x1":5780,"y0":280,"y1":3900}，'
                     '单位毫米，且 x0<x1、y0<y1。')
        if x0 >= x1 or y0 >= y1:
            raise InputError(
                'rooms[%d] 的 x0 必须小于 x1、y0 必须小于 y1：%s' % (i, r),
                hint='把坐标写反了，或把墙厚算进了净尺寸。')
        out.append({'name': str(r.get('name', '房间%d' % (i + 1))),
                    'x0': x0, 'x1': x1, 'y0': y0, 'y1': y1})
    return out


def _chain(v):
    """接受 '1180 280 4320' / [1180,280,4320] / 空。"""
    if v is None:
        return []
    if isinstance(v, (list, tuple)):
        return [int(float(x)) for x in v]
    return dimroute.parse_chain(v)


# ============================================================ dim 路线

def detect_axes(image, chains, out_dir=None, strict=False):
    """只做标定 + 轴线 + 核对图，不出 spec。

    参数
        image   平面图路径
        chains  {'top':[...], 'bottom':[...], 'left':[...], 'right':[...]}
                至少给一条；左右成对、上下成对时交叉校验更可靠
        out_dir 产物目录，None 则用临时目录
        strict  尺寸链不闭合时是否抛异常（默认 False，只告警）

    返回
        {'x':[...], 'y':[...], 'calibration':{...}, 'chains':{...},
         'closure':[...], 'warnings':[...], 'artifacts':{...}}
    """
    if not _has_cv():
        raise RouteUnavailable('dim 路线需要 opencv-python', hint='pip install opencv-python')
    if not os.path.exists(image):
        raise InputError('找不到图纸：%s' % image)

    c = {k: _chain((chains or {}).get(k)) for k in ('top', 'bottom', 'left', 'right')}
    if not any(c.values()):
        raise ChainRequired('dim 路线至少要给一条尺寸链',
                            hint='形如 chains={"top":"1180 280 4320 150 1820 150 4070 240 1300"}')

    warns = []
    closure = []
    # 上下两条链都横跨整个图幅，必须相等 —— 不等就是抄错了数字或漏了一段。
    if c['top'] and c['bottom']:
        sa, sb = sum(c['top']), sum(c['bottom'])
        closure.append({'pair': 'top/bottom', 'a': sa, 'b': sb, 'diff': sa - sb,
                        'ok': sa == sb})
        if sa != sb:
            msg = '顶部链合计 %d，底部链合计 %d，差 %d' % (sa, sb, sa - sb)
            if strict:
                raise ChainNotClosed(msg, detail={'pair': ['top', 'bottom'], 'diff': sa - sb})
            warns.append({'code': 'CHAIN_NOT_CLOSED', 'level': 'warn',
                          'msg': msg, 'diff': sa - sb})
    # 左右两条链覆盖的竖向区段可以不同（某侧有凹口、造型阳台），
    # 合计不等是正常的，只要两条链在共同的轴线上能收敛。所以这里只记录差异。
    if c['left'] and c['right']:
        sl, sr = sum(c['left']), sum(c['right'])
        closure.append({'pair': 'left/right', 'a': sl, 'b': sr, 'diff': sl - sr,
                        'ok': sl == sr, 'note': '覆盖区段不同属正常'})
        if sl != sr:
            warns.append({'code': 'CHAIN_RANGE_DIFFERS', 'level': 'info',
                          'msg': '左侧链合计 %d、右侧链合计 %d，差 %d。'
                                 '两条链覆盖的竖向范围不同（正常），总深按较长一侧 %d 算。'
                                 % (sl, sr, sl - sr, max(sl, sr)), 'diff': sl - sr})

    total_x = sum(c['top'] or c['bottom'])
    total_y = max(sum(c['left']), sum(c['right']))
    if total_x <= 0 or total_y <= 0:
        raise NoAxisError('尺寸链合计为 0')

    out_dir = out_dir or tempfile.mkdtemp(prefix='fpdim_')
    os.makedirs(out_dir, exist_ok=True)

    import cv2
    img = cv2.imread(image)
    if img is None:
        raise InputError('图像读不出来（可能已损坏）：%s' % image)

    try:
        cal = dimroute.calibrate(img, total_x, total_y)
    except RuntimeError as e:
        raise CalibrationError(str(e),
                              hint='图的标注区可能被裁掉了；可用 scale 参数手动给 mm/像素。')

    xs = dimroute.merge_tol(dimroute.grid(c['top'], c['bottom']))
    ys = dimroute.merge_tol(dimroute.grid(c['left'], c['right']))
    if not xs or not ys:
        raise NoAxisError('解析不出轴线，检查尺寸链数值')

    if not cal.get('ok'):
        warns.append({'code': 'VERTICAL_CALIBRATION_WEAK', 'level': 'info',
                      'msg': '竖直方向找不到可信的尺寸线（多半被图框/标题栏拉长），'
                             'Y 原点用图内第一条强横线代替；水平方向标定正常，'
                             '不影响毫米坐标。spread=%.2f%%' % (cal.get('spread', 0) * 100)})

    grid_png = os.path.join(out_dir, 'grid.png')
    try:
        dimroute.draw(img, xs, ys, cal, None, grid_png)
    except Exception as e:                  # 出图失败不该挡住计算
        grid_png = None
        warns.append({'code': 'GRID_RENDER_FAILED', 'level': 'info',
                      'msg': '核对图没画出来：%s' % e})

    # 轴线的落点文件，供人工核对用
    with open(os.path.join(out_dir, 'axes.json'), 'w', encoding='utf-8') as f:
        json.dump({'calibration': cal, 'axes': {'x': xs, 'y': ys}, 'chains': c},
                  f, ensure_ascii=False, indent=1)

    return {
        'x': xs, 'y': ys,
        'calibration': cal,
        'chains': c,
        'closure': closure,
        'totals': {'x': total_x, 'y': total_y},
        'warnings': warns,
        'artifacts': {'grid_png': grid_png, 'axes_json': os.path.join(out_dir, 'axes.json')},
    }


def _verify_rooms(rooms, xs, ys, tol=120):
    """房间边是否落在轴线上。落不上 = 这个坐标是估的，不是图给的。"""
    out = []
    for r in rooms:
        for side, val, axes in (('x0', r['x0'], xs), ('x1', r['x1'], xs),
                                ('y0', r['y0'], ys), ('y1', r['y1'], ys)):
            if not axes:
                continue
            near = min(axes, key=lambda a: abs(a - val))
            d = abs(near - val)
            out.append({'code': 'ROOM_EDGE_OFF_AXIS' if d > tol else 'ROOM_EDGE_ON_AXIS',
                        'level': 'warn' if d > tol else 'ok',
                        'room': r.get('name', ''), 'side': side, 'value': int(val),
                        'nearest_axis': int(near), 'delta': int(d),
                        'msg': ('%s.%s=%d 落在轴线 %d 上' % (r['name'], side, val, near))
                               if d <= tol else
                               ('%s.%s=%d 距最近轴线 %d 差 %d，是估的，需复核'
                                % (r['name'], side, val, near, d))})
    return out


def rooms_to_spec(rooms, wall_height=DEFAULT_WALL_H, outer_t=_OUTER_T):
    """已有房间表，只要墙。不需要图，不需要 opencv。

    这是最常用的一条：你从别处（视觉模型 / 人工 / 已有数据库）拿到了房间净尺寸，
    这一步把它变成带正确厚度的墙段。
    """
    rooms = load_rooms(rooms)
    if not rooms:
        raise RoomsRequired('rooms 为空')
    walls, warns = walls_from_rooms(rooms, outer_t=outer_t)
    warns.append({'code': 'OPENINGS_EMPTY', 'level': 'info',
                  'msg': '房间表给不出门窗位置，walls[].openings 全为空；'
                         '需要门窗请从图上另取，或直接用 image 路线。'})
    out_rooms = [{'name': r['name'], 'x0': r['x0'], 'x1': r['x1'],
                  'y0': r['y0'], 'y1': r['y1'],
                  'area': round((r['x1'] - r['x0']) * (r['y1'] - r['y0']) / 1e6, 2)}
                 for r in rooms]
    return _finish('rooms', walls, out_rooms, wall_height, warns,
                   {'wall_source': 'rooms'}, {})


# ============================================================ 像素路线归一化

def _has_cv():
    try:
        import cv2  # noqa: F401
        return True
    except ImportError:
        return False


def _draft_walls(spec_draft):
    """draft.json → 统一墙结构。

    这里有个反直觉的点，值得写清楚，免得以后有人再踩：

      draft.json 的 wall.a/b **已经是毫米**（analyze.py 里 mmx/mmy 已经把
      像素换算过了），wall.t 也是毫米。两者单位一致，不需要任何换算。

      underlay.x / underlay.y 是「像素坐标 (0,0) 对应的毫米值」，通常为负数，
      只用来把**其他**像素量（比如你在同一张图上自己找的门窗像素位置）
      换算到同一坐标系：mm = px * mmPerPx + underlay.x。

      早先按「a/b 是像素」处理，结果整体放大 17 倍，bbox 变成 215 米。
      所以这里不再做乘法，只整理字段。
    """
    u = spec_draft.get('underlay') or {}
    walls = []
    for w in spec_draft.get('walls', []):
        a, b = w['a'], w['b']
        walls.append({
            'a': [round(a[0]), round(a[1])],
            'b': [round(b[0]), round(b[1])],
            't': int(w.get('t', 120)),
            'kind': 'outer' if w.get('bearing') else 'inner',
            'bearing': bool(w.get('bearing', False)),
            'openings': w.get('openings', []),
            'id': w.get('id', ''),
        })
    return walls, u


def _run_script(script, args, cwd):
    """跑 fp_recognize 下的脚本，读它产出的 JSON。"""
    import subprocess
    import sys
    cmd = [sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), script)]
    cmd += [str(a) for a in args]
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    if r.returncode != 0:
        tail = (r.stderr or r.stdout or '').strip().splitlines()[-6:]
        raise HousePlanError('%s 失败：%s' % (script, ' | '.join(tail)),
                             hint='看 stderr 详情；多半是缺比例尺，补 total_width 试试。',
                             retryable=True)
    return r


# ============================================================ 主入口

def recognize(path, route='auto', chains=None, rooms=None,
              wall_height=DEFAULT_WALL_H, out_dir=None, strict=False,
              scale=None, total_width=None, total_height=None,
              outer_t=_OUTER_T, **kw):
    """一条命令的等价物，但返回结构化数据而不是打印到终端。

    参数
        path         图纸路径。rooms_to_spec 不需要它（可传 None）
        route        'dim' | 'image' | 'cad' | 'shot' | 'auto'
        chains       dim 路线：{'top':[...], 'bottom':[...], 'left':[...], 'right':[...]}
        rooms        房间表：路径 或 [{'name','x0','x1','y0','y1'}]。dim 路线必填
        wall_height  层高毫米，默认 2800
        out_dir      产物目录（核对图）。None 用临时目录
        strict       尺寸链不闭合时是否抛异常
        scale        image/shot：mm 每像素；cad：mm 每图纸单位
        total_width  外墙外皮总宽毫米（image/shot 用来定比例）
        total_height 外墙外皮总深毫米
        outer_t      房间表模式下外墙假定厚度，默认 240

    返回
        HouseSpec dict（schema=housespec/1），纯 Python 类型，可 json.dumps

    异常
        HousePlanError 的子类，都带 .code / .hint / .retryable，见 errors.py
    """
    route = (route or 'auto').lower()

    if route == 'auto':
        if path is None:
            route = 'rooms' if rooms else None
        else:
            route = _guess_route(path)
            if route is None:
                raise InputError(
                    '判断不出图纸类型：%s' % path,
                    hint='用 route="image"/"cad"/"shot"/"dim" 明确指定。')
    if route == 'rooms':
        if not rooms:
            raise RoomsRequired('route="rooms" 需要 rooms 参数')
        return rooms_to_spec(rooms, wall_height=wall_height, outer_t=outer_t)

    if path is None:
        raise InputError('route=%s 需要图纸路径' % route)
    if not os.path.exists(path):
        raise InputError('找不到图纸：%s' % path)
    path = os.path.abspath(path)   # 子脚本的 cwd 不在当前目录，必须给绝对路径

    out_dir = out_dir or tempfile.mkdtemp(prefix='fp_%s_' % route)
    os.makedirs(out_dir, exist_ok=True)

    if route == 'dim':
        return _recognize_dim(path, chains, rooms, wall_height, out_dir, strict, outer_t)
    if route in ('image', 'shot', 'cad'):
        return _recognize_px(route, path, out_dir, wall_height,
                             scale=scale, total_width=total_width,
                             total_height=total_height, **kw)

    raise InputError('未知路线：%s' % route,
                     hint='可用：dim / image / cad / shot / rooms')


def _guess_route(path):
    ext = os.path.splitext(path)[1].lower()
    if ext in ('.pdf', '.dxf', '.svg'):
        return 'cad'
    if ext not in ('.jpg', '.jpeg', '.png', '.bmp', '.tif', '.tiff', '.webp'):
        return None
    try:
        import cv2
        img = cv2.imread(path, cv2.IMREAD_COLOR)
        if img is None:
            return None
        h, w = img.shape[:2]
        small = cv2.resize(img, (min(w, 400), min(h, 400)))
        gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
        hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
        if float((gray < 60).mean()) > 0.5 and \
           float(((hsv[..., 1] > 60) & (hsv[..., 2] > 60)).mean()) > 0.002:
            return 'shot'
        return 'image'
    except Exception:
        return 'image'


def _recognize_dim(path, chains, rooms, wall_h, out_dir, strict, outer_t):
    """dim 路线完整流程。"""
    ax = detect_axes(path, chains, out_dir=out_dir, strict=strict)
    warns = list(ax['warnings'])

    rooms_data = load_rooms(rooms)
    checks = []
    if rooms_data:
        checks = _verify_rooms(rooms_data, ax['x'], ax['y'])
        off = [c for c in checks if c['level'] == 'warn']
        warns += off
        if off:
            warns.append({'code': 'ROOMS_PARTIALLY_ESTIMATED', 'level': 'warn',
                          'count': len(off),
                          'msg': '%d 条房间边没有落在轴线上，这些坐标是估的不是图给的'
                                 % len(off)})
        walls, ww = walls_from_rooms(rooms_data, outer_t=outer_t)
        warns += ww
        out_rooms = [{'name': r['name'], 'x0': r['x0'], 'x1': r['x1'],
                      'y0': r['y0'], 'y1': r['y1'],
                      'area': round((r['x1'] - r['x0']) * (r['y1'] - r['y0']) / 1e6, 2)}
                     for r in rooms_data]
        warns.append({'code': 'OPENINGS_EMPTY', 'level': 'info',
                      'msg': '尺寸链不给门窗，walls[].openings 全空；门窗需另取。'})
    else:
        walls, out_rooms = [], []
        warns.append({'code': 'NO_ROOMS', 'level': 'info',
                      'msg': '只给了尺寸链没给房间表，只能出轴线，walls/rooms 为空。'})

    diag = {
        'calibration': ax['calibration'],
        'axes': {'x': ax['x'], 'y': ax['y']},
        'chains': ax['chains'],
        'closure': ax['closure'],
        'totals': ax['totals'],
        'checks': checks,
    }
    return _finish('dim', walls, out_rooms, wall_h, warns, diag, ax['artifacts'])


def _recognize_px(route, path, out_dir, wall_h, scale=None, total_width=None,
                  total_height=None, **kw):
    """image / shot / cad：走原来的脚本，但把输出翻译成统一 HouseSpec。"""
    work = os.path.join(out_dir, route)
    os.makedirs(work, exist_ok=True)
    script, args = None, [path, '--out', work]

    if route == 'cad':
        script = 'cadvec.py'
        if scale:
            args += ['--scale', scale]
        elif total_width:
            args += ['--total-width', total_width]
        if kw.get('page') is not None:
            args += ['--page', kw['page']]
    elif route == 'shot':
        script = 'cadshot.py'
        shot_dir = os.path.join(out_dir, 'shot')
        _run_script(script, [path, '--out', shot_dir], work)
        sj = os.path.join(shot_dir, 'shot.json')
        if not os.path.exists(sj):
            raise CalibrationError('shot.json 没产出，多半是没识别到轴网',
                                   hint='补 x_dims/y_dims（逐段轴网尺寸）或直接给 scale。')
        with open(sj, encoding='utf-8') as f:
            mpp = json.load(f).get('mmPerPx')
        if not mpp:
            raise ScaleMissing('截图路线没定出比例',
                               hint='给 x_dims / y_dims（每段轴线间距），或 scale（mm/像素）。')
        script, args = 'analyze.py', [path, '--out', work, '--scale', mpp]
        if kw.get('wall_color'):
            args += ['--wall-color', kw['wall_color']]
    else:  # image
        script = 'analyze.py'
        if scale:
            args += ['--scale', scale]
        elif total_width:
            args += ['--total-width', total_width]
        if total_height:
            args += ['--total-height', total_height]
        if kw.get('gray_max') is not None:
            args += ['--gray-max', kw['gray_max']]
        if kw.get('outlined'):
            args += ['--outlined']

    # image 必须有比例尺。cad 不需要（DXF/矢量 PDF 自带图纸单位，mmPerUnit 默认 1），
    # shot 在分流时已单独校验过。
    if route == 'image' and not (scale or total_width):
        raise ScaleMissing(
            'image 路线必须有比例',
            hint='给 total_width（图上最外圈总尺寸，最准），或 scale（mm/像素）。'
                 '没有比例尺的话，墙会整体缩放错而不会报错。')

    _run_script(script, args, work)
    draft_path = os.path.join(work, 'draft.json')
    if not os.path.exists(draft_path):
        raise HousePlanError('识别没产出 draft.json', hint='看 stderr 里的具体原因。',
                             retryable=True)

    with open(draft_path, encoding='utf-8') as f:
        draft = json.load(f)

    warns = []
    walls, u = _draft_walls(draft)

    rooms = []
    for r in draft.get('rooms', []):
        if all(k in r for k in ('x0', 'x1', 'y0', 'y1')):
            rooms.append({'name': r.get('name', ''),
                          'x0': r['x0'], 'x1': r['x1'], 'y0': r['y0'], 'y1': r['y1'],
                          'area': round((r['x1'] - r['x0']) * (r['y1'] - r['y0']) / 1e6, 2)})
    if not rooms:
        warns.append({'code': 'ROOMS_EMPTY', 'level': 'warn',
                      'msg': '这条路不给房间标签，rooms 为空；房间名需要另补。'})
    if any(not w['openings'] for w in walls):
        warns.append({'code': 'OPENINGS_PARTIAL', 'level': 'info',
                      'msg': '部分墙没有识别到门窗，门窗类型是猜的，建议人工核对。'})

    diag = {'underlay': u,
            'draft': {'name': draft.get('name', ''), 'phase': draft.get('phase')},
            'script': script}
    arts = {'draft_json': draft_path}
    png = os.path.join(work, 'analysis.png')
    if os.path.exists(png):
        arts['overlay_png'] = png
    return _finish(route, walls, rooms, draft.get('height', wall_h), warns, diag, arts)


# ============================================================ 校验

def validate(spec):
    """检查 HouseSpec 能不能直接用于渲染。

    返回 {'ok': bool, 'errors': [...], 'warnings': [...]}

      errors    阻塞项 —— 有这些就别渲染，先修数据
      warnings  提示项 —— 能渲染，但结果会缺东西（比如没有房间标签）

    为什么要分两级：image 路线天生不出房间标签，那不是错误，
    墙体照样能建。如果把「没有房间」当错误，集成方会把整条路线判死。
    """
    errors, warnings = [], []

    def add(bucket, msg):
        bucket.append(msg)

    if not isinstance(spec, dict):
        return {'ok': False, 'errors': ['spec 不是 dict'], 'warnings': []}
    if spec.get('schema') != SCHEMA:
        add(errors, 'schema 应为 %s，实际 %r' % (SCHEMA, spec.get('schema')))
    if spec.get('units') != 'mm':
        add(errors, 'units 必须是 mm')

    b = spec.get('bbox') or {}
    if isinstance(b, (list, tuple)):            # 允许 [x0, y0, x1, y1] 简写
        b = dict(zip(('x0', 'y0', 'x1', 'y1'), list(b) + [0] * (4 - len(b))))
    if b.get('x1', 0) <= b.get('x0', 0) or b.get('y1', 0) <= b.get('y0', 0):
        add(errors, 'bbox 退化，无法确定外轮廓')
    elif b.get('x0') != 0 or b.get('y0') != 0:
        add(errors, 'bbox 未归零到 (0,0)，下游定位会偏')

    if not spec.get('walls'):
        add(errors, '没有墙段')
    for i, w in enumerate(spec.get('walls', [])):
        if w.get('t', 0) <= 0:
            add(errors, 'walls[%d].t <= 0' % i)
        for k in ('a', 'b'):
            if len(w.get(k, [])) != 2:
                add(errors, 'walls[%d].%s 不是 [x,y]' % (i, k))
        if w.get('t', 0) > 600:
            add(warnings, 'walls[%d] 厚度 %dmm 偏大，可能把过道当成了墙' % (i, w['t']))

    if not spec.get('rooms'):
        add(warnings, '没有房间标签：墙体可用，但无法生成地面分区与房间名')
    for i, r in enumerate(spec.get('rooms', [])):
        if r['x0'] >= r['x1'] or r['y0'] >= r['y1']:
            add(errors, 'rooms[%d] 坐标反了' % i)

    # JSON 可序列化：numpy 标量会在这一步暴露
    try:
        json.dumps(spec)
    except (TypeError, ValueError) as e:
        add(errors, '不能 json.dumps：%s' % e)

    return {'ok': not errors, 'errors': errors, 'warnings': warnings}
