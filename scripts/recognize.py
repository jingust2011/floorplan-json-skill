#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
recognize.py —— 户型结构识别并导出 3D Room JSON + 原图/识别对比图的一条命令入口。

支持两种用法：

1. 已有 PDF 识别工程（包含 plan.pdf，可生成 debug/cad_1F.json、data/white.json）：
   python3 recognize.py --project "/path/to/户型目录" --title "140平奶油风" \
     --out-dir "/path/to/output"

2. 已有 white.json / cad_1F.json：
   python3 recognize.py --white data/white.json --cad debug/cad_1F.json \
     --original plan.pdf --title "140平奶油风" --out-dir out

DXF/DWG 输入请使用 vendor/kj-cad/kj_tool.py；本入口负责当前矢量 PDF 确定性管线与统一导出。
"""
import argparse
import json
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
PDF_CAD = os.path.join(ROOT, 'vendor', 'pdf-pipeline', 'build_cad.py')
PDF_DATA = os.path.join(ROOT, 'vendor', 'pdf-pipeline', 'build_data.py')
WHITE_KJ = os.path.join(HERE, 'white_to_kj.py')
COMPARE = os.path.join(HERE, 'make_compare.py')
VALIDATE = os.path.join(HERE, 'validate_kj.py')


def safe_name(name):
    return re.sub(r'[\\/:*?"<>|\s]+', '_', str(name).strip()) or 'floorplan'


def run(cmd, cwd=None, env=None):
    print('+', ' '.join(cmd), flush=True)
    p = subprocess.run(cmd, cwd=cwd, env=env)
    if p.returncode != 0:
        raise SystemExit(p.returncode)


def ensure_pdf_pipeline(project, fresh=False):
    pdf = os.path.join(project, 'plan.pdf')
    cad = os.path.join(project, 'debug', 'cad_1F.json')
    white = os.path.join(project, 'data', 'white.json')
    if not os.path.exists(pdf):
        raise FileNotFoundError(f'项目目录缺少 plan.pdf：{pdf}')

    os.makedirs(os.path.dirname(cad), exist_ok=True)
    os.makedirs(os.path.dirname(white), exist_ok=True)
    env = os.environ.copy()
    env['FLOORPLAN_STRUCTURE_SKILL'] = ROOT

    if fresh or not os.path.exists(cad):
        run([sys.executable, PDF_CAD], cwd=project, env=env)
    if fresh or not os.path.exists(white):
        run([sys.executable, PDF_DATA], cwd=project, env=env)
    return white, cad, pdf


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--project', help='PDF 识别工程目录（含 plan.pdf、data/、debug/）')
    ap.add_argument('--white', help='已生成的 white.json')
    ap.add_argument('--cad', help='已生成的 cad_1F.json')
    ap.add_argument('--original', help='对比图左侧原图；默认 project/plan.pdf')
    ap.add_argument('--labels', help='房间标签覆盖 JSON')
    ap.add_argument('--title', default='户型结构数据')
    ap.add_argument('--out-dir', required=True)
    ap.add_argument('--area-mode', choices=('computed', 'label'), default='computed')
    ap.add_argument('--no-furniture', action='store_true')
    ap.add_argument('--fresh-pdf', action='store_true', help='强制重跑 PDF→CAD→white 管线')
    ap.add_argument('--no-compare', action='store_true')
    args = ap.parse_args()

    white, cad, original = args.white, args.cad, args.original
    if args.project:
        w, c, p = ensure_pdf_pipeline(os.path.abspath(args.project), args.fresh_pdf)
        white = white or w
        cad = cad or c
        original = original or p

    if not white or not os.path.exists(white):
        raise SystemExit('请通过 --project 或 --white 提供识别结果。')
    if original and not os.path.exists(original):
        print(f'[warn] 原图不存在，将跳过对比图：{original}')
        original = None

    os.makedirs(args.out_dir, exist_ok=True)
    stem = safe_name(args.title)
    kj_path = os.path.join(args.out_dir, stem + '.3droom.json')
    compare_path = os.path.join(args.out_dir, stem + '.原图-识别对比.png')

    cmd = [
        sys.executable, WHITE_KJ,
        '--white', os.path.abspath(white),
        '--out', os.path.abspath(kj_path),
        '--title', args.title,
        '--area-mode', args.area_mode,
    ]
    if cad:
        cmd += ['--cad', os.path.abspath(cad)]
    if args.labels:
        cmd += ['--labels', os.path.abspath(args.labels)]
    if args.no_furniture:
        cmd.append('--no-furniture')
    run(cmd)

    validate_code = subprocess.run([sys.executable, VALIDATE, kj_path]).returncode
    if validate_code == 1:
        raise SystemExit('KJ 校验存在 BLOCKER，已停止。')

    if original and not args.no_compare:
        cmp_cmd = [
            sys.executable, COMPARE,
            '--original', os.path.abspath(original),
            '--kj', os.path.abspath(kj_path),
            '--out', os.path.abspath(compare_path),
            '--title', args.title + ' · 户型结构识别前后对比',
        ]
        if cad:
            cmp_cmd += ['--cad', os.path.abspath(cad)]
        run(cmp_cmd)

    result = {
        'title': args.title,
        'kjJson': kj_path,
        'comparePng': compare_path if original and not args.no_compare else None,
        'validateExitCode': validate_code,
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
