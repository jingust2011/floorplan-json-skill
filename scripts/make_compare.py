#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
make_compare.py —— 生成明确标注「原图 / 识别输出图」的前后对比 PNG。

左侧：原始 PDF/图片（PDF 可按 cad_1F.json 标定裁剪到同一户型范围）。
右侧：从导出的 3D Room 结构 JSON 回绘房间、墙、门窗洞和家具。

用法：
  python3 make_compare.py --original plan.pdf --kj out.kj.json \
    --cad debug/cad_1F.json --out compare.png --title "140平奶油风"
"""
import argparse
import json
import os
import tempfile

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.patches import Rectangle, Polygon as MplPolygon
from matplotlib import font_manager

for candidate in ('PingFang SC', 'Heiti SC', 'Songti SC', 'Microsoft YaHei', 'Noto Sans CJK SC'):
    if any(candidate in f.name for f in font_manager.fontManager.ttflist):
        plt.rcParams['font.sans-serif'] = [candidate]
        break
plt.rcParams['axes.unicode_minus'] = False

ROOM_COLORS = [
    '#E9D8A6', '#B7E4C7', '#A2D2FF', '#FFC8DD', '#CDB4DB',
    '#F4A261', '#90BE6D', '#4CC9F0', '#F9C74F', '#B8F2E6'
]


def load_json(path):
    with open(path, encoding='utf-8') as f:
        return json.load(f)


def room_points(room):
    curves = (((room or {}).get('profile') or {}).get('contour') or {}).get('curves') or []
    pts = []
    for c in curves:
        for p in c.get('pts') or []:
            if p.get('x') is not None and p.get('y') is not None:
                pts.append((float(p['x']), float(p['y'])))
    return pts


def hole_bbox(h):
    cs = ((h or {}).get('curve3d') or {}).get('curves') or []
    xs, ys, zs = [], [], []
    for c in cs:
        for key in ('p0', 'p1'):
            p = c.get(key) or {}
            if p.get('x') is not None:
                xs.append(float(p['x'])); ys.append(float(p['y'])); zs.append(float(p.get('z') or 0))
    if len(xs) < 2:
        return None
    return min(xs), min(ys), max(xs), max(ys), (min(zs) if zs else 0)


def draw_kj(ax, kj):
    d = kj.get('d') or {}
    rooms = d.get('roomInfoList') or []
    walls = []
    for e in d.get('elementMeshInfoList') or []:
        for m in e.get('meshes') or []:
            bb = m.get('boundingBox') or {}
            mn, mx = bb.get('min') or {}, bb.get('max') or {}
            if mn.get('x') is None:
                continue
            walls.append((float(mn['x']), float(mn['y']), float(mx['x']), float(mx['y'])))

    allx, ally = [], []
    for i, r in enumerate(rooms):
        pts = room_points(r)
        if len(pts) < 3:
            continue
        allx += [p[0] for p in pts]; ally += [p[1] for p in pts]
        color = ROOM_COLORS[i % len(ROOM_COLORS)]
        ax.add_patch(MplPolygon(pts, closed=True, facecolor=color, edgecolor='#5F5B52',
                                linewidth=1.4, alpha=0.42, zorder=1))
        meta = r.get('meta') if isinstance(r.get('meta'), dict) else {}
        dp = meta.get('displayPoint')
        lp = meta.get('labelPoint')
        if dp and len(dp) >= 2:
            cx, cy = float(dp[0]), float(dp[1])
        elif lp and len(lp) >= 2:
            cx, cy = float(lp[0]) * 1000, float(lp[1])
        else:
            cx = sum(p[0] for p in pts) / len(pts)
            cy = sum(p[1] for p in pts) / len(pts)
        name = r.get('customName') or r.get('roomTypeName') or ''
        area = r.get('area')
        label = name + (f'\n{area:.1f} m²' if isinstance(area, (int, float)) and area else '')
        ax.text(cx, cy, label, ha='center', va='center', fontsize=8.5,
                color='#2B2925', zorder=5, linespacing=1.25)

    for x0, y0, x1, y1 in walls:
        allx += [x0, x1]; ally += [y0, y1]
        ax.add_patch(Rectangle((x0, y0), x1 - x0, y1 - y0, facecolor='#6E7480',
                               edgecolor='#444955', linewidth=0.4, alpha=0.72, zorder=2))

    for h in d.get('holeInfoList') or []:
        bb = hole_bbox(h)
        if not bb:
            continue
        x0, y0, x1, y1, z0 = bb
        allx += [x0, x1]; ally += [y0, y1]
        kind = h.get('kind') or ('door' if z0 <= 300 else 'window')
        if kind == 'door':
            fc, ec, lw = '#F4A261', '#C85D1E', 1.0
        elif kind == 'glass':
            fc, ec, lw = '#7BDFF2', '#168AAD', 1.0
        else:
            fc, ec, lw = '#B8F2E6', '#0F8B8D', 1.0
        ax.add_patch(Rectangle((x0, y0), max(20, x1 - x0), max(20, y1 - y0),
                               facecolor=fc, edgecolor=ec, linewidth=lw, alpha=0.9, zorder=3))

    for f in kj.get('furniture') or []:
        try:
            x, y = float(f['x']), float(f['y'])
            w, h = float(f.get('w') or 300), float(f.get('h') or 300)
        except Exception:
            continue
        allx += [x - w / 2, x + w / 2]; ally += [y - h / 2, y + h / 2]
        rect = Rectangle((x - w / 2, y - h / 2), w, h, angle=float(f.get('rot') or 0),
                         rotation_point='center', facecolor='#8E7CC3', edgecolor='#5E548E',
                         linewidth=0.5, alpha=0.30, zorder=1.5)
        ax.add_patch(rect)

    ax.set_aspect('equal', adjustable='box')
    ax.invert_yaxis()  # KJ y 向下
    ax.grid(True, color='#E7E2D7', linewidth=0.5, alpha=0.8)
    ax.set_xticks([]); ax.set_yticks([])
    for s in ax.spines.values():
        s.set_color('#D8D1C3')
    if allx and ally:
        pad = 450
        ax.set_xlim(min(allx) - pad, max(allx) + pad)
        ax.set_ylim(max(ally) + pad, min(ally) - pad)


def render_original(path, ax, cad=None, kj=None):
    ext = os.path.splitext(path)[1].lower()
    if ext == '.pdf':
        import fitz
        doc = fitz.open(path)
        page = doc[0]
        zoom = 2.2
        pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
        with tempfile.NamedTemporaryFile(suffix='.png', delete=False) as tmp:
            pix.save(tmp.name)
            img_path = tmp.name
        try:
            img = plt.imread(img_path)
        finally:
            os.unlink(img_path)

        if cad and cad.get('sx') and cad.get('sy') and cad.get('origin_pt'):
            sx, sy = float(cad['sx']) * 1000, float(cad['sy']) * 1000
            x0, y0 = cad['origin_pt']
            left = (0 - float(x0)) * sx
            right = (page.rect.width - float(x0)) * sx
            top = (0 - float(y0)) * sy
            bottom = (page.rect.height - float(y0)) * sy
            ax.imshow(img, extent=[left, right, bottom, top], cmap='gray', zorder=0)
            ax.invert_yaxis()
            if kj:
                xs, ys = [], []
                for r in (kj.get('d') or {}).get('roomInfoList') or []:
                    pts = room_points(r)
                    xs += [p[0] for p in pts]; ys += [p[1] for p in pts]
                if xs:
                    pad = 450
                    ax.set_xlim(min(xs) - pad, max(xs) + pad)
                    ax.set_ylim(max(ys) + pad, min(ys) - pad)
        else:
            ax.imshow(img, zorder=0)
        ax.set_aspect('equal', adjustable='box')
        ax.set_xticks([]); ax.set_yticks([])
        for s in ax.spines.values():
            s.set_color('#D8D1C3')
    else:
        img = plt.imread(path)
        ax.imshow(img, zorder=0)
        ax.set_xticks([]); ax.set_yticks([])
        for s in ax.spines.values():
            s.set_color('#D8D1C3')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--original', required=True, help='原始 PDF/PNG/JPG')
    ap.add_argument('--kj', required=True, help='识别输出 KJ/3D Room JSON')
    ap.add_argument('--cad', help='可选 cad_1F.json，用于 PDF 坐标裁剪')
    ap.add_argument('--out', required=True, help='对比图 PNG 输出路径')
    ap.add_argument('--title', default='户型识别前后对比')
    args = ap.parse_args()

    kj = load_json(args.kj)
    cad = load_json(args.cad) if args.cad else None

    # 按右侧户型范围决定画幅，避免长条户型被压成方形。
    xs, ys = [], []
    for r in (kj.get('d') or {}).get('roomInfoList') or []:
        pts = room_points(r)
        xs += [p[0] for p in pts]; ys += [p[1] for p in pts]
    ratio = 16 / 9
    if xs and ys:
        ratio = max(0.75, min(2.2, (max(xs) - min(xs) + 900) / max(1, max(ys) - min(ys) + 900)))
    fig_w = 16
    fig_h = max(7.2, fig_w / ratio)
    fig, axes = plt.subplots(1, 2, figsize=(fig_w, fig_h), dpi=170,
                             gridspec_kw={'width_ratios': [1, 1]})
    fig.patch.set_facecolor('white')
    fig.suptitle(args.title.replace('㎡', 'm²'), fontsize=18, fontweight='bold',
                 color='#1B1A18', y=0.985)

    render_original(args.original, axes[0], cad=cad, kj=kj)
    axes[0].set_title('原图（CAD / PDF 施工图）', fontsize=14, fontweight='bold',
                      color='#3A342B', pad=10)
    draw_kj(axes[1], kj)
    m = kj.get('meta') or {}
    axes[1].set_title(
        f"识别输出图（结构 JSON）  {m.get('rooms', '?')} 空间 / "
        f"{m.get('walls', '?')} 墙 / {m.get('holes', '?')} 门窗洞",
        fontsize=14, fontweight='bold', color='#3A342B', pad=10)

    fig.text(0.5, 0.012,
             '左：用户提供的原始图纸　|　右：识别后导出的户型结构数据回绘；可直接上传 3D Room。',
             ha='center', va='bottom', fontsize=9.5, color='#7A7368')
    plt.tight_layout(rect=[0, 0.035, 1, 0.955])
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    fig.savefig(args.out, bbox_inches='tight', facecolor='white')
    plt.close(fig)
    print(args.out)


if __name__ == '__main__':
    main()
