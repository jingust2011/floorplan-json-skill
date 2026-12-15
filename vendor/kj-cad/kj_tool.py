#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
kj_tool —— CAD 图纸到 3droom 户型数据的一条命令入口。

把四件事串起来（全部为确定性几何/规则运算，不调用任何大模型）：

    图纸(DWG/DXF/ZIP)  →  方言自动分派 → 房间/墙/门窗洞(.kj.json)
                        →  家具提取合并
                        →  合同校验(validate_kj)
                        →  平面核对图 + 报告

用法：
    # 单个文件
    python3 scripts/kj_tool.py 户型.dwg -o 输出目录 --title 170平现代四房

    # 一张图一跑，批量目录（只扫一层）
    python3 scripts/kj_tool.py 图纸目录 -o 输出目录

    # 已有 DXF 想从零重算，加 --fresh（默认不复用中间 DXF）
    python3 scripts/kj_tool.py 户型.dxf -o out --no-preview

每个户型在输出目录里得到一个文件夹：

    户型.kj.json      ← 直接拖进 3droom 后台导入
    户型.preview.png  ← 平面核对图（墙/门窗/家具/未贴合处标红）
    户型.report.md    ← 人看的结论与复核项
    户型.report.json  ← 机器看的结构化结果（可直接接流水线/CI）

退出码：0=全部通过；2=有 WARN（可导入，但需在第 1 步确认）；1=有 BLOCKER（禁止导入）。
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
import traceback
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = {
    'cad': os.path.join(HERE, 'cad_to_kj.py'),
    'furn': os.path.join(HERE, 'merge_furniture.py'),
    'valid': os.path.join(HERE, 'validate_kj.py'),
    'preview': os.path.join(HERE, 'preview_kj.py'),
}
TOOL_VERSION = '1.0.0'

sys.path.insert(0, HERE)
try:
    import preview_kj  # 同目录，用于出平面核对图
except Exception:  # pragma: no cover - 缺 Pillow 时降级为只出报告
    preview_kj = None


def log(msg, quiet=False):
    if not quiet:
        print(msg, flush=True)


def run(cmd, quiet=False):
    """跑子脚本，返回 (code, stdout+stderr)。cad_to_kj 内部会 sys.exit 转交方言，所以统一走子进程。"""
    p = subprocess.run(cmd, capture_output=True, text=True)
    out = (p.stdout or '') + (p.stderr or '')
    if not quiet and out.strip():
        for line in out.strip().splitlines():
            print('    ' + line, flush=True)
    return p.returncode, out


# ---------------------------------------------------------------- 输入归一化

def unpack_zip(path, workdir):
    """CAD 图纸常被打成 zip 发过来，解出内部的 dxf/dwg。"""
    os.makedirs(workdir, exist_ok=True)
    found = []
    with zipfile.ZipFile(path) as z:
        for info in z.infolist():
            name = info.filename
            if name.endswith('/'):
                continue
            low = name.lower()
            if not low.endswith(('.dxf', '.dwg')):
                continue
            # 压平目录，只保留文件名，避免中文路径/深层目录带来的麻烦
            base = os.path.basename(name)
            if not base:
                continue
            dst = os.path.join(workdir, base)
            with z.open(info) as src, open(dst, 'wb') as f:
                f.write(src.read())
            found.append(dst)
    return found


def dwg_to_dxf(dwg, workdir):
    tool = shutil.which('dwg2dxf') or ('/opt/homebrew/bin/dwg2dxf' if os.path.exists('/opt/homebrew/bin/dwg2dxf') else None)
    if not tool:
        raise RuntimeError('未找到 dwg2dxf（LibreDWG），无法读取 DWG。请先 brew install libredwg，或直接提供 DXF。')
    os.makedirs(workdir, exist_ok=True)
    out = os.path.join(workdir, os.path.splitext(os.path.basename(dwg))[0] + '.dxf')
    p = subprocess.run([tool, '-y', '-o', out, dwg], capture_output=True, text=True)
    if not os.path.exists(out) or os.path.getsize(out) < 10000:
        raise RuntimeError('DWG 转换失败：%s\n%s' % (dwg, ((p.stdout or '') + (p.stderr or ''))[-800:]))
    return out


def gather_inputs(paths, recursive=False):
    out = []
    for p in paths:
        p = os.path.abspath(os.path.expanduser(p))
        if os.path.isdir(p):
            if recursive:
                for root, _dirs, files in os.walk(p):
                    for f in files:
                        if f.lower().endswith(('.dxf', '.dwg', '.zip')):
                            out.append(os.path.join(root, f))
            else:
                for f in sorted(os.listdir(p)):
                    if f.lower().endswith(('.dxf', '.dwg', '.zip')):
                        out.append(os.path.join(p, f))
        elif os.path.exists(p):
            out.append(p)
        else:
            raise SystemExit('找不到输入：%s' % p)
    return out


# ---------------------------------------------------------------- 报告

def parse_validate(out):
    errors, warns = [], []
    for line in out.splitlines():
        s = line.strip()
        if s.startswith('✗'):
            errors.append(s.lstrip('✗').strip())
        elif s.startswith('⚠'):
            warns.append(s.lstrip('⚠').strip())
    m = re.search(r'房间 (\d+) / 墙 (\d+) / 门窗洞 (\d+) / 家具 (\d+)', out)
    stats = None
    if m:
        stats = {'rooms': int(m.group(1)), 'walls': int(m.group(2)),
                 'holes': int(m.group(3)), 'furniture': int(m.group(4))}
    return errors, warns, stats


def write_report_md(path, info, quiet=False):
    pv = info.get('preview') or {}
    st = info.get('stats') or {}
    L = []
    L.append('# CAD 识别报告 · %s' % info['title'])
    L.append('')
    L.append('| 项目 | 值 |')
    L.append('| --- | --- |')
    L.append('| 源文件 | `%s` |' % info['source'])
    L.append('| 转换后的 DXF | `%s` |' % info['dxf'])
    L.append('| 产物 | `%s` |' % info['kj'])
    L.append('| 工具版本 | kj-cad-recognizer %s |' % TOOL_VERSION)
    L.append('| 用时 | %.1f 秒 |' % info['seconds'])
    L.append('| 结论 | **%s** |' % info['verdict'])
    L.append('')
    L.append('## 数量')
    L.append('')
    L.append('- 房间 %s / 墙 %s / 门窗洞 %s / 家具 %s' % (
        st.get('rooms', '?'), st.get('walls', '?'), st.get('holes', '?'), st.get('furniture', '?')))
    if pv:
        L.append('- 房间边墙体覆盖 **%.1f%%**' % (pv.get('edgeCoverage', 0) * 100))
        L.append('- 门窗洞未贴墙 **%d** 个' % len(pv.get('floatingHoles') or []))
        L.append('- 家具越界（中心在房间外或伸出房间 >250mm）**%d** 件' % (
            len(pv.get('furnitureOutside') or []) + len(pv.get('furnitureOverflow') or [])))
    L.append('')

    L.append('## 校验')
    L.append('')
    if not info['errors'] and not info['warns']:
        L.append('全部通过，无错误无警告。')
    else:
        for e in info['errors']:
            L.append('- ✗ %s' % e)
        for w in info['warns']:
            L.append('- ⚠ %s' % w)
        if any('面积核对不符' in w for w in info['warns']):
            L.append('')
            L.append('> 面积是拿 CAD 标注值比对多边形复算值。偏差常在 10% 以上时，多半是'
                     '阳台/过道被并进了相邻房间（cad_to_kj 用虚拟分隔线切分，未指定就会并进去）。'
                     '需要分开时加 `--balcony-sep x1,y1,x2,y2` 重跑，或在系统第 1 步手工改面积。')
    L.append('')

    fh = pv.get('floatingHoles') or []
    if fh:
        L.append('## 需要人工确认的门窗洞')
        L.append('')
        for f in fh[:20]:
            L.append('- 洞 #%d（%s）没有贴在任何墙带上，导入后会悬空或丢失' % (
                f['hole'], '门' if f['kind'] == 'door' else '窗'))
            L.append('')

    fo = pv.get('furnitureOutside') or []
    fv = pv.get('furnitureOverflow') or []
    if fo or fv:
        L.append('## 需要人工确认的家具')
        L.append('')
        for f in fo[:12]:
            L.append('- 家具 #%d（%s）中心不在任何房间内（标注房间「%s」）' % (
                f['i'], f['kind'], f['room']))
        for f in fv[:12]:
            L.append('- 家具 #%d（%s，%dx%dmm）在「%s」里伸出 %dmm，逐件导入后会穿墙' % (
                f['i'], f['kind'], f['w'], f['h'], f['room'], f['out']))
        L.append('')

    uc = pv.get('uncoveredEdges') or []
    if uc:
        by_room = {}
        for u in uc:
            by_room[u['room']] = by_room.get(u['room'], 0) + u['len'] / 1000.0
        L.append('## 无墙的房间边（%d 段）' % len(uc))
        L.append('')
        L.append('按房间累计长度（米）：' + '，'.join('%s %.1f' % (k, v) for k, v in sorted(by_room.items())))
        L.append('')
        L.append('这些缺口通常是**门洞、阳台开口、开敞过道**——正常；若出现在本该是实墙的一侧，'
                 '说明那段墙的图层不在 `BS-*墙` 里，导入后会被系统按 200mm 外墙自动补，需要核对。')
        L.append('')

    if info.get('cadlog'):
        L.append('## 提取日志')
        L.append('')
        L.append('```')
        L.append(info['cadlog'].strip()[:4000])
        L.append('```')
        L.append('')

    L.append('## 下一步')
    L.append('')
    if info['errors']:
        L.append('1. 按上面的 ✗ 逐条修：常见是图层方言没匹配上、房间名/面积缺失、家具 kind 越界。')
        L.append('2. 修完重跑本命令，直到结论变为 WARN 或「通过」。')
    else:
        png_name = os.path.basename(pv.get('out') or 'preview.png')
        L.append('1. 打开 `%s`，跟原图纸按墙线比对一遍，重点看红色标记处。' % png_name)
        L.append('2. 无误后把 `%s` 拖进 3droom 后台；第 1 步确认空间时再核对房间名与面积。' % os.path.basename(info['kj']))
        L.append('3. 有偏差就回图纸改图元位置，或调整参数（`--balcony-sep`、`--margin`、`--grid`）重跑。')
    L.append('')
    with open(path, 'w', encoding='utf-8') as f:
        f.write('\n'.join(L))


def write_report_json(path, info):
    payload = {k: v for k, v in info.items() if k not in ('cadlog',)}
    payload['tool'] = 'kj-cad-recognizer/%s' % TOOL_VERSION
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(payload, f, ensure_ascii=False, indent=1)


# ---------------------------------------------------------------- 单户型流水线

def process_one(src, outdir, title=None, do_furniture=True, do_preview=True, quiet=False):
    t0 = time.time()
    name = os.path.splitext(os.path.basename(src))[0]
    name = re.sub(r'[\\/:*?"<>|]', '_', name)
    jobdir = os.path.join(outdir, name)
    srcdir = os.path.join(jobdir, '_src')
    os.makedirs(srcdir, exist_ok=True)

    info = {'source': src, 'title': title or name, 'dxf': None, 'kj': None,
            'errors': [], 'warns': [], 'stats': None, 'preview': None,
            'verdict': '未完成', 'seconds': 0.0, 'cadlog': '', 'steps': []}

    try:
        # 1. 输入 → DXF
        if src.lower().endswith('.zip'):
            inner = unpack_zip(src, srcdir)
            if not inner:
                raise RuntimeError('zip 里没有 dxf/dwg')
            # 优先用 dxf；没有就转第一个 dwg
            dxfs = [f for f in inner if f.lower().endswith('.dxf')]
            src = dxfs[0] if dxfs else inner[0]
            log('[%s] 解压得到 %d 个 CAD 文件，使用 %s' % (name, len(inner), os.path.basename(src)), quiet)
        if src.lower().endswith('.dwg'):
            log('[%s] DWG → DXF' % name, quiet)
            dxf = dwg_to_dxf(src, srcdir)
        else:
            dxf = src
        info['dxf'] = dxf
        info['steps'].append({'step': 'dxf', 'ok': True})

        # 2. 房间 / 墙 / 门窗洞
        kj = os.path.join(jobdir, name + '.kj.json')
        log('[%s] 提取房间·墙·门窗洞（方言自动分派）' % name, quiet)
        code, out = run([sys.executable, SCRIPTS['cad'], dxf, kj, '--title', info['title']], quiet)
        info['cadlog'] = out
        if code != 0 or not os.path.exists(kj):
            info['errors'].append('几何提取失败（退出码 %d）' % code)
            info['steps'].append({'step': 'cad_to_kj', 'ok': False})
            raise RuntimeError('cad_to_kj 失败')
        info['kj'] = kj
        info['steps'].append({'step': 'cad_to_kj', 'ok': True})

        # 3. 家具（失败不算致命：没有家具也能导入，只是空场）
        if do_furniture:
            log('[%s] 提取家具并映射通用模型' % name, quiet)
            code, out = run([sys.executable, SCRIPTS['furn'], kj, dxf], quiet)
            ok = code == 0
            info['steps'].append({'step': 'merge_furniture', 'ok': ok})
            if not ok:
                info['warns'].append('家具提取失败（退出码 %d），本次无家具，可在系统内手动摆放' % code)

        # 4. 合同校验
        log('[%s] 校验 .kj.json 合同' % name, quiet)
        code, out = run([sys.executable, SCRIPTS['valid'], kj], quiet)
        errs, warns, stats = parse_validate(out)
        info['errors'] += errs
        info['warns'] += warns
        info['stats'] = stats
        info['steps'].append({'step': 'validate_kj', 'ok': code == 0, 'exit': code})

        # 5. 平面核对图 + 复核指标
        if do_preview and preview_kj is not None:
            log('[%s] 出平面核对图' % name, quiet)
            try:
                png = os.path.join(jobdir, name + '.preview.png')
                pv = preview_kj.render(json.load(open(kj, encoding='utf-8')), png, title=info['title'])
                info['preview'] = {k: pv[k] for k in pv if k != 'size'}
                info['preview']['out'] = png
                info['steps'].append({'step': 'preview', 'ok': True})
            except Exception as e:
                info['warns'].append('平面核对图生成失败：%s' % e)
                info['steps'].append({'step': 'preview', 'ok': False})
        elif do_preview and preview_kj is None:
            info['warns'].append('未安装 Pillow，跳过平面核对图（pip install pillow）')

        info['verdict'] = 'BLOCKER' if info['errors'] else ('WARN' if info['warns'] else '通过')

    except Exception as e:
        info['verdict'] = 'BLOCKER'
        if not info['errors']:
            info['errors'].append(str(e))
        if os.environ.get('KJ_DEBUG'):
            traceback.print_exc()

    info['seconds'] = time.time() - t0
    rp = os.path.join(jobdir, name + '.report.md')
    write_report_md(rp, info)
    write_report_json(os.path.join(jobdir, name + '.report.json'), info)
    info['report'] = rp
    return info


def main():
    ap = argparse.ArgumentParser(description='CAD 图纸 → 3droom 户型数据（一条命令）')
    ap.add_argument('inputs', nargs='+', help='dwg / dxf / zip 文件，或图纸目录')
    ap.add_argument('-o', '--out', required=True, help='输出目录')
    ap.add_argument('--title', default=None, help='交付名称（单文件时生效；批量时用文件名）')
    ap.add_argument('--no-furniture', action='store_true', help='跳过家具提取')
    ap.add_argument('--no-preview', action='store_true', help='跳过平面核对图')
    ap.add_argument('--recursive', action='store_true', help='目录输入时递归查找')
    ap.add_argument('--quiet', action='store_true')
    args = ap.parse_args()

    outdir = os.path.abspath(os.path.expanduser(args.out))
    os.makedirs(outdir, exist_ok=True)
    inputs = gather_inputs(args.inputs, args.recursive)
    if not inputs:
        raise SystemExit('输入里没有 dwg/dxf/zip')

    print('kj_tool %s · %d 个输入 · 输出到 %s' % (TOOL_VERSION, len(inputs), outdir), flush=True)
    results = []
    for i, src in enumerate(inputs, 1):
        print('\n[%d/%d] %s' % (i, len(inputs), os.path.basename(src)), flush=True)
        results.append(process_one(src, outdir, args.title if len(inputs) == 1 else None,
                                   not args.no_furniture, not args.no_preview, args.quiet))

    print('\n' + '=' * 64)
    print('%-28s %-8s %s' % ('户型', '结论', '房间/墙/洞/家具'))
    for r in results:
        st = r.get('stats') or {}
        print('%-28s %-8s %s/%s/%s/%s' % (
            os.path.basename(r['source'])[:28], r['verdict'],
            st.get('rooms', '?'), st.get('walls', '?'), st.get('holes', '?'), st.get('furniture', '?')))
    print('=' * 64)

    worst = 0
    for r in results:
        if r['verdict'] == 'BLOCKER':
            worst = max(worst, 1)
        elif r['verdict'] == 'WARN':
            worst = max(worst, 2)
    names = ' / '.join(r['verdict'] for r in results)
    print('总结果: %s' % ('全部通过' if worst == 0 else ('有 %d 个需确认' % sum(1 for r in results if r['verdict'] == 'WARN')
                                                     if worst == 2 else '有 BLOCKER，禁止导入')))
    print('明细结论: %s' % names)
    sys.exit(worst)


if __name__ == '__main__':
    main()
