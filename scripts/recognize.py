#!/usr/bin/env python3
"""
fp_recognize 统一入口 —— 自动判断图纸类型并路由到对应识别路线。

用法:
  python recognize.py 户型图.jpg                      # 自动判断类型
  python recognize.py 图纸.pdf --route cad            # 强制指定路线
  python recognize.py 截图.jpg --route shot --x-dims 3000 7200 3600 --y-dims 3600 3000 2400

路线:
  image  户型图图片 / 扫描件 / 只有位图的 PDF
  cad    CAD 矢量 PDF / DXF（精度最高）
  shot   黑底 CAD 截图（模型空间截屏，彩色线）

输出（都在 --out 目录里）:
  draft.json     HouseSpec 初稿，可直接喂给 3D 渲染器
  *.png          核对图，用来人工确认识别结果
  analysis.json / cad.json / shot.json   识别过程的细节数据
"""
import argparse
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PKG = os.path.join(HERE, 'fp_recognize')
IMAGE_EXT = {'.jpg', '.jpeg', '.png', '.bmp', '.tif', '.tiff', '.webp'}
CAD_EXT = {'.pdf', '.dxf', '.svg'}


def detect_route(path):
    """按扩展名和图像特征猜路线。拿不准时返回 None 让用户指定。"""
    ext = os.path.splitext(path)[1].lower()
    if ext in CAD_EXT:
        return 'cad'
    if ext not in IMAGE_EXT:
        return None
    # 图片再细分：黑底彩色线 = CAD 截图，否则是普通户型图
    try:
        import cv2
        import numpy as np
        img = cv2.imread(path, cv2.IMREAD_COLOR)
        if img is None:
            return None
        h, w = img.shape[:2]
        small = cv2.resize(img, (min(w, 400), min(h, 400)))
        gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
        hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
        dark_ratio = float((gray < 60).mean())
        colorful = float(((hsv[..., 1] > 60) & (hsv[..., 2] > 60)).mean())
        if dark_ratio > 0.5 and colorful > 0.002:
            return 'shot'
        return 'image'
    except Exception:
        return 'image'


def run(script, args):
    """跑 fp_recognize 里的脚本，透传 stdout/stderr。"""
    cmd = [sys.executable, os.path.join(PKG, script)] + [str(a) for a in args]
    print(f'\n$ {" ".join(cmd)}', file=sys.stderr)
    r = subprocess.run(cmd)
    if r.returncode != 0:
        sys.exit(f'[error] {script} 退出码 {r.returncode}')


def route_image(a):
    """户型图图片：可选拉正 → 识别墙体。"""
    out = os.path.join(a.out, 'analysis')
    if a.rectify:
        rect = os.path.join(a.out, 'rect')
        args = [a.input, '--out', rect]
        if a.chains:
            args += ['--chains', a.chains]
        else:
            args += ['--deskew']
        run('rectify.py', args)
        meta = os.path.join(rect, 'rectify.json')
        if not os.path.exists(meta):
            sys.exit('[error] rectify.py 没有产出 rectify.json')
        m = json.load(open(meta, encoding='utf-8'))
        mpp = m.get('mmPerPx')
        origin = m.get('origin')
        print(f'[info] 拉正完成：{mpp} mm/px', file=sys.stderr)
        args = [os.path.join(rect, 'rectified.png'), '--out', out, '--scale', mpp]
        if origin:
            args += ['--origin', origin[0], origin[1]]
    else:
        args = [a.input, '--out', out]
        if a.scale:
            args += ['--scale', a.scale]
        elif a.total_width:
            args += ['--total-width', a.total_width]
        if a.total_height:
            args += ['--total-height', a.total_height]
    if a.gray_max is not None:
        args += ['--gray-max', a.gray_max]
    if a.outlined:
        args += ['--outlined']
    run('analyze.py', args)
    return os.path.join(out, 'draft.json')


def route_cad(a):
    """CAD 矢量 PDF / DXF：直接读图元坐标，精度到毫米。"""
    out = os.path.join(a.out, 'cad')
    args = [a.input, '--out', out]
    if a.scale:
        args += ['--scale', a.scale]
    elif a.ratio:
        args += ['--ratio', a.ratio]
    elif a.total_width:
        args += ['--total-width', a.total_width]
    if a.page is not None:
        args += ['--page', a.page]
    run('cadvec.py', args)
    return os.path.join(out, 'draft.json')


def route_shot(a):
    """黑底 CAD 截图：分色找轴网定比例 → 按墙线颜色识别。"""
    shot = os.path.join(a.out, 'shot')
    args = [a.input, '--out', shot]
    if a.x_dims:
        args += ['--x-dims'] + list(a.x_dims)
    if a.y_dims:
        args += ['--y-dims'] + list(a.y_dims)
    run('cadshot.py', args)
    sj = os.path.join(shot, 'shot.json')
    if not os.path.exists(sj):
        sys.exit('[error] cadshot.py 没有产出 shot.json')
    s = json.load(open(sj, encoding='utf-8'))
    mpp = s.get('mmPerPx')
    if not mpp:
        print('[warn] 没能自动定出比例（缺少轴网尺寸）。'
              '请看 shot/axes.png 后用 --x-dims / --y-dims 补上轴线间尺寸，或直接用 --scale 指定 mm/像素。',
              file=sys.stderr)
        print(f'[info] 分色结果见 {shot}/layers.png，确认哪个颜色是墙线后重跑并加 --wall-color',
              file=sys.stderr)
        return None
    out = os.path.join(a.out, 'analysis')
    args = [a.input, '--out', out, '--scale', mpp]
    if a.wall_color:
        args += ['--wall-color', a.wall_color]
    run('analyze.py', args)
    return os.path.join(out, 'draft.json')


def route_dim(a):
    """尺寸链反推：把图上的尺寸标注当作坐标系，墙面位置用数字而不是像素。

    这条路线的价值在于「精确」和「可复现」——不依赖墙线识别，
    对双细线隔墙、家具压墙、室内标注线干扰完全免疫。
    """
    from fp_recognize import dimroute

    chains = {
        'top': dimroute.parse_chain(' '.join(a.chain_top) if a.chain_top else ''),
        'bottom': dimroute.parse_chain(' '.join(a.chain_bottom) if a.chain_bottom else ''),
        'left': dimroute.parse_chain(' '.join(a.chain_left) if a.chain_left else ''),
        'right': dimroute.parse_chain(' '.join(a.chain_right) if a.chain_right else ''),
    }
    if not any(chains.values()):
        sys.exit('[error] dim 路线至少要给一条尺寸链，例如 '
                 '--chain-top "1180 280 4320 150 1820 150 4070 240 1300"')
    out = os.path.join(a.out, 'dim')
    payload = dimroute.run(a.input, chains['top'], chains['bottom'],
                           chains['left'], chains['right'],
                           rooms_path=a.rooms, out_dir=out,
                           wall_h=int(a.wall_height or 2800))
    return os.path.join(out, 'spec.json') if a.rooms else None


def ensure_python_deps():
    """缺核心依赖时自动 pip 安装（用户无感）。"""
    missing = []
    for mod in ('numpy', 'cv2'):
        try:
            __import__(mod)
        except ImportError:
            missing.append(mod)
    if not missing:
        return
    pkg = {'numpy': 'numpy>=1.24', 'cv2': 'opencv-python>=4.8'}
    print('[setup] 自动安装缺失依赖：%s …' % ', '.join(missing), file=sys.stderr)
    subprocess.run([sys.executable, '-m', 'pip', 'install', '--quiet',
                    pkg['numpy'], pkg['cv2'], 'pillow>=10.0'], check=False)
    for mod in missing:
        try:
            __import__(mod)
        except ImportError:
            sys.exit('[error] 依赖 %s 自动安装失败，请手动执行：'
                     'pip install -r requirements.txt' % mod)


def ensure_dwg(input_path, out_dir):
    """输入是 DWG 时自动转成 DXF（cad 路线），返回 DXF 路径。"""
    if os.path.splitext(input_path)[1].lower() != '.dwg':
        return input_path
    import importlib.util as _u
    spec = _u.spec_from_file_location(
        'dwg2dxf', os.path.join(HERE, 'dwg2dxf.py'))
    m = _u.module_from_spec(spec)
    spec.loader.exec_module(m)
    out = os.path.join(out_dir, 'dwg')
    dxf = m.convert(input_path, out)
    print(f'[info] DWG 已自动转换为 DXF：{dxf}', file=sys.stderr)
    return dxf


def main():
    ap = argparse.ArgumentParser(
        description='户型图 / CAD 图纸识别 → HouseSpec JSON',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__)
    ap.add_argument('input', help='户型图 / CAD 图纸 / 截图')
    ap.add_argument('-o', '--out', default='./fp_out', help='输出目录（默认 ./fp_out）')
    ap.add_argument('--route',
                    choices=['auto', 'pipeline', 'image', 'cad', 'shot', 'dim'], default='auto',
                    help='识别路线。pipeline=一条命令全自动（推荐，含家具）；'
                         'image/shot/dim=老路线，需手填尺寸链')
    ap.add_argument('--no-furniture', action='store_true',
                    help='pipeline 路线：不识别家具（默认会识别）')

    g = ap.add_argument_group('比例（image / shot 路线至少给一个）')
    g.add_argument('--scale', type=float, help='mm / 像素（image、shot）；mm / 图纸单位（cad）')
    g.add_argument('--total-width', type=float, help='外墙外皮总宽 mm')
    g.add_argument('--total-height', type=float, help='外墙外皮总深 mm')
    g.add_argument('--ratio', type=float, help='cad 路线：出图比例 1:N 的 N')
    g.add_argument('--page', type=int, help='cad 路线：PDF 页号（从 0 起）')

    g = ap.add_argument_group('image 路线')
    g.add_argument('--rectify', action='store_true',
                   help='先按尺寸链拉正（去透视 / 歪斜），需要 --chains')
    g.add_argument('--chains', help='rectify.py 用的尺寸链 JSON')
    g.add_argument('--gray-max', type=int, help='墙体像素最大亮度，墙偏浅时调高（默认 175）')
    g.add_argument('--outlined', action='store_true',
                   help='隔墙画成两条细线、中间留白时打开')

    g = ap.add_argument_group('shot 路线（黑底 CAD 截图）')
    g.add_argument('--x-dims', type=float, nargs='+', help='竖向轴线之间的尺寸 mm（从左到右）')
    g.add_argument('--y-dims', type=float, nargs='+', help='横向轴线之间的尺寸 mm（从上到下）')
    g.add_argument('--wall-color', choices=['cyan', 'white', 'yellow', 'green', 'magenta', 'red', 'blue'],
                   help='墙线颜色（建筑 CAD 插件默认青色）')

    g = ap.add_argument_group('dim 路线（按尺寸链反推坐标）')
    g.add_argument('--chain-top', nargs='+', help='顶部尺寸链，从左到右，例如 1180 280 4320 ...')
    g.add_argument('--chain-bottom', nargs='+', help='底部尺寸链，从左到右')
    g.add_argument('--chain-left', nargs='+', help='左侧尺寸链，从上到下')
    g.add_argument('--chain-right', nargs='+', help='右侧尺寸链，从上到下')
    g.add_argument('--rooms', help='房间表 JSON：[{name,x0,x1,y0,y1}]，单位 mm')
    g.add_argument('--wall-height', type=float, help='层高 mm（默认 2800）')

    a = ap.parse_args()

    if not os.path.exists(a.input):
        sys.exit(f'[error] 找不到输入文件：{a.input}')

    ensure_python_deps()
    a.input = ensure_dwg(a.input, a.out)   # DWG 自动转 DXF

    route = a.route
    if route == 'auto':
        route = detect_route(a.input)
        if route is None:
            sys.exit(f'[error] 判断不出 {a.input} 的类型，请用 --route 指定 pipeline / cad')
        # 位图默认走全自动管线（自动定标、量墙、分房、门窗、家具）
        if route != 'cad':
            route = 'pipeline'
        print(f'[info] 自动判断路线：{route}', file=sys.stderr)

    if route == 'pipeline':
        import pipeline
        size = None
        if a.total_width and a.total_height:
            size = (a.total_width, a.total_height)
        spec, png, t = pipeline.run(a.input, size=size, out_dir=a.out,
                                    furniture=not a.no_furniture)
        if spec.get('status') == 'unrecognized':
            print('\n' + '=' * 60)
            print('结论：这张图识别不了（未生成户型 JSON）')
            print('  原因：%s' % '；'.join(spec['quality']['issues']))
            print('  产物：%s' % os.path.join(a.out, '无法识别.json'))
            print('=' * 60)
            raise SystemExit(3)
        print('\n' + '=' * 60)
        print('识别完成 → %s' % os.path.join(a.out, '户型结构.json'))
        print('  %d 房间 / %d 墙段 / %d 门窗 / %d 家具 / %.1f ㎡'
              % (len(spec['rooms']), len(spec['walls']),
                 sum(len(w.get('openings', [])) for w in spec['walls']),
                 len(spec['furniture']), spec['area']))
        print('  耗时 %.2fs，平面图 → %s' % (sum(t.values()), png))
        print('=' * 60)
        return

    os.makedirs(a.out, exist_ok=True)
    fn = {'image': route_image, 'cad': route_cad, 'shot': route_shot,
          'dim': route_dim}[route]
    draft = fn(a)

    if draft and os.path.exists(draft):
        spec = json.load(open(draft, encoding='utf-8'))
        walls = spec.get('walls', [])
        print('\n' + '=' * 60)
        print(f'识别完成 → {draft}')
        print(f'  墙 {len(walls)} 面'
              + (f'，承重 {sum(1 for w in walls if w.get("bearing"))} 面' if walls else '')
              + f'，房间标签 {len(spec.get("rooms", []))} 个'
              + f'，门窗 {sum(len(w.get("openings", [])) for w in walls)} 个')
        if 'underlay' in spec:
            print(f'  底图比例 {spec["underlay"].get("mmPerPx")} mm/px')
        print('=' * 60)
        print('\n下一步：看核对图确认结果，或把 draft.json 交给 3D 渲染器。')
        print('注意：识别会漏墙（常见于被窗打断的墙、很细的隔墙），门窗类型也只是猜测，'
              '建议配合 coverage.py / doorcheck.py 对账。')
    else:
        print('\n[warn] 没有产出 draft.json，请按上面的提示补参数后重跑。', file=sys.stderr)


if __name__ == '__main__':
    main()
