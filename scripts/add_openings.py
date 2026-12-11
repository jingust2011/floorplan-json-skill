#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把人工核对后的门窗表合并进 spec（housespec/1）。

用法:
  python add_openings.py spec.json openings.json -o spec_out.json [--overwrite]

openings.json 条目字段:
  必填: type, from, to            （from/to：沿墙主轴的绝对 mm 坐标）
  可选: wall: "W3"（指定挂到哪面墙，缺省自动匹配）
        _axis: "h"/"v"（帮助匹配，扫描输出的候选自带）
        _line: 墙线 mm 坐标（同上）
        sill, height, exterior, adjacent（缺省由常识规则表补齐）

缺省规则与 scan_openings.py 一致，见 references/domain-rules.md。
"""
import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from openings_lib import RULE_DEFAULTS, merge_openings, wall_axis, wall_span


def fill_defaults(o, wall_h=2800):
    if 'type' not in o:
        o['type'] = 'door'
    d = RULE_DEFAULTS.get(o['type'], {'sill': 0, 'height': 2100})
    o.setdefault('sill', d['sill'])
    o.setdefault('height', d['height'])
    o.setdefault('exterior', False)
    o.setdefault('adjacent', [])
    if o['sill'] + o['height'] > wall_h - 300:
        o['height'] = max(600, wall_h - 300 - o['sill'])
    return o


def main():
    ap = argparse.ArgumentParser(description='人工门窗表 → 合并进 spec')
    ap.add_argument('spec', help='housespec JSON')
    ap.add_argument('openings', help='门窗表 JSON')
    ap.add_argument('-o', '--out', required=True)
    ap.add_argument('--overwrite', action='store_true', help='清空已有 openings')
    a = ap.parse_args()

    spec = json.load(open(a.spec, encoding='utf-8'))
    wall_h = spec.get('height', 2800)
    ops = [fill_defaults(o, wall_h) for o in json.load(open(a.openings, encoding='utf-8'))]
    merged, stats = merge_openings(spec, ops, overwrite=a.overwrite)
    json.dump(merged, open(a.out, 'w', encoding='utf-8'), ensure_ascii=False, indent=2)
    n = sum(len(w.get('openings', [])) for w in merged['walls'])
    print('[done] 合并 %s → 门窗总数 %d → %s' % (stats, n, a.out))
    return 0


if __name__ == '__main__':
    sys.exit(main())
