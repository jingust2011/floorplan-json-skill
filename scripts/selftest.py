#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""技能自检：一条命令确认识别能力在当前机器上可用。

    python selftest.py

检查依赖 → 跑 DXF / 图片两条真实样例（自带素材，不联网）→ 验证异常契约。
全绿说明环境就绪，可以直接接活。
"""
import contextlib
import json
import os
import sys
import tempfile
import traceback
import warnings

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.dirname(HERE)                      # 技能根目录
EXAMPLES = os.path.join(SKILL, 'assets', 'examples')
sys.path.insert(0, HERE)

PASS, FAIL, SKIP = 'PASS', 'FAIL', 'SKIP'
results = []


def check(name, fn, optional=False):
    try:
        msg = fn()
        results.append((PASS, name, msg or ''))
        print('  [PASS] %-34s %s' % (name, msg or ''))
        return True
    except Exception as e:
        kind = SKIP if optional else FAIL
        results.append((kind, name, str(e)[:90]))
        tag = '可选' if optional else '关键'
        print('  [%s] %-34s (%s) %s' % (kind, name, tag, str(e)[:120]))
        if not optional:
            print('         %s' % traceback.format_exc(limit=2).replace('\n', '\n         '))
        return False


def section(t):
    print('\n' + t)
    print('-' * 62)


def deps():
    import contextlib
    section('1. 依赖')
    found = {}
    for mod, use in (('cv2', 'image / shot / dim 路线'),
                     ('numpy', '全部路线'),
                     ('PIL', '核对图中文房间名（可选）'),
                     ('scipy', '图片拉正 rectify（可选）'),
                     ('fitz', 'CAD 矢量 PDF（可选）'),
                     ('ezdxf', 'DXF（可选）')):
        try:
            with contextlib.redirect_stderr(open(os.devnull, 'w')), \
                    warnings.catch_warnings():
                warnings.simplefilter('ignore')
                m = __import__(mod)
            v = getattr(m, '__version__', '?')
            found[mod] = True
            print('  [OK]   %-8s %-10s  %s' % (mod, v, use))
        except ImportError:
            found[mod] = False
            print('  [缺]   %-8s %-10s  %s' % (mod, '-', use))
    if not found['cv2'] or not found['numpy']:
        print('\n核心依赖缺失。执行：pip3 install numpy opencv-python pillow')
        sys.exit(1)
    return found


def t_cad():
    from fp_recognize import api
    s = api.recognize(os.path.join(EXAMPLES, 'test-plan.dxf'),
                      route='cad', out_dir=tempfile.mkdtemp(prefix='fpsel_'))
    assert s['walls'], '没有墙'
    assert 9000 < s['bbox']['x1'] < 11000, '总宽异常：%d' % s['bbox']['x1']
    assert any(w['openings'] for w in s['walls']), '门窗没识别到'
    return '%d 墙 / %d×%d mm / 门窗 %d' % (
        len(s['walls']), s['bbox']['x1'], s['bbox']['y1'],
        sum(len(w['openings']) for w in s['walls']))


def t_image():
    from fp_recognize import api
    s = api.recognize(os.path.join(EXAMPLES, 'example-input.jpg'),
                      route='image', total_width=12340,
                      out_dir=tempfile.mkdtemp(prefix='fpsel_'))
    assert s['walls'], '没有墙'
    w = s['bbox']['x1']
    assert 11000 < w < 13500, '总宽异常：%d（应为 12340 附近）' % w
    v = api.validate(s)
    assert v['ok'], v['errors']
    return '%d 墙 / 总宽 %d mm（给定 12340）' % (len(s['walls']), w)


def t_errors():
    from fp_recognize import api
    from fp_recognize.errors import HousePlanError, InputError, ScaleMissing
    seen = []
    try:
        api.recognize('/no/such/file.jpg')
        raise AssertionError('应该抛 InputError')
    except InputError as e:
        assert e.code == 'INPUT_ERROR' and e.retryable is True
        seen.append(e.code)
    try:
        api.recognize(os.path.join(EXAMPLES, 'example-input.jpg'), route='image')
        raise AssertionError('应该抛 ScaleMissing')
    except ScaleMissing as e:
        assert e.code == 'SCALE_MISSING'
        seen.append(e.code)
    d = HousePlanError('x').to_dict()
    assert set(d) == {'code', 'message', 'hint', 'retryable', 'detail'}
    return ' + '.join(seen)


def t_schema():
    from fp_recognize import api
    bad = {'schema': 'wrong', 'units': 'mm', 'bbox': {'x0': 0, 'y0': 0, 'x1': 0, 'y1': 0}}
    v = api.validate(bad)
    assert not v['ok'] and v['errors'], '坏 spec 应该报错'
    good = {'schema': 'housespec/1', 'units': 'mm',
            'bbox': {'x0': 0, 'y0': 0, 'x1': 1000, 'y1': 1000},
            'walls': [{'a': [0, 0], 'b': [1000, 0], 't': 240}], 'rooms': []}
    v2 = api.validate(good)
    assert v2['ok'], '缺房间不该阻塞：%s' % v2['errors']
    assert v2['warnings'], '缺房间应该给提示'
    return '分级判定正确'


def t_pipeline():
    """全自动管线：定框 → 量墙 → 分房 → 门窗 → 家具，并检查耗时。"""
    import time
    import pipeline
    img = os.path.join(EXAMPLES, 'example-input.jpg')
    if not os.path.exists(img):
        raise RuntimeError('缺少样例图 example-input.jpg')
    out = tempfile.mkdtemp(prefix='fp_pipe_')
    t0 = time.time()
    spec, png, t = pipeline.run(img, size=(12340, 8200), out_dir=out, quiet=True)
    dt = time.time() - t0
    assert spec['rooms'], '没分出房间'
    assert spec['walls'], '没测出墙'
    assert len(spec['furniture']) > 0, '没识别到家具'
    assert os.path.exists(png), '没出平面图'
    assert dt < 20, '单图耗时 %.1fs，超过 20s 上限' % dt
    cats = {f['type'] for f in spec['furniture']}
    assert all('model3d' in f for f in spec['furniture']), '家具缺 model3d 字段'
    return '%d 房间 / %d 墙 / %d 家具 / %.1fs' % (
        len(spec['rooms']), len(spec['walls']), len(spec['furniture']), dt)


def t_quality_gate():
    """品质自检要能区分「正常线稿」与「色块渲染稿切碎」两种结果。"""
    import pipeline
    good = {'bbox': [0, 0, 12000, 10000], 'rooms': [], 'walls': [], 'furniture': []}
    for i, a in enumerate([18, 15, 12, 9, 6, 5]):
        good['rooms'].append({'name': '卧室%d' % i, 'area': a})
    for i in range(6):
        good['walls'].append({'openings': [{'type': 'window'}]})
    gw, gfatal = pipeline.quality_gate(good)
    assert not gfatal, '正常户型被误判为不合格：%s' % gw

    bad = {'bbox': [0, 0, 14000, 12000], 'rooms': [], 'walls': [], 'furniture': []}
    for i in range(12):
        bad['rooms'].append({'name': '过道%d' % i if i else '过道', 'area': 2.0})
    bad['rooms'].append({'name': '楼梯间', 'area': 34.0})
    bw, bfatal = pipeline.quality_gate(bad, tinted=True)
    assert bfatal, '切碎的错结果没被拦下'
    assert any('过道' in w for w in bw), '没报「房间被判成过道」'
    assert any('风格稿' in w for w in bw), '没提示输入是彩色风格稿'
    return '正常户型放行 / 切碎结果 %d 条告警并拦下' % len(bw)


def t_reject():
    """识别不了时必须给结论、不给户型 JSON（默认行为，不让客户选）。"""
    import numpy as np, cv2, pipeline
    d = tempfile.mkdtemp(prefix='fp_rej_')
    tiny = os.path.join(d, 'tiny.png')
    cv2.imwrite(tiny, np.full((200, 200, 3), 240, np.uint8))
    spec, png, _t = pipeline.run(tiny, out_dir=d, quiet=True)
    assert spec['status'] == 'unrecognized', '小图没被拒绝'
    assert png is None, '拒绝时不应产平面图'
    assert not os.path.exists(os.path.join(d, '户型结构.json')), '拒绝时不应产户型 JSON'
    assert os.path.exists(os.path.join(d, '无法识别.json')), '没写拒绝结论文件'
    rej = json.load(open(os.path.join(d, '无法识别.json'), encoding='utf-8'))
    assert rej['guidance'] and rej['reasons'], '拒绝结论缺最低标准/原因'
    txt = pipeline.reject_report(rej['reasons'])
    assert '最低标准' not in txt and '可以用的图' in txt, '话术缺「可以用的图」'
    return '%d 条原因 / %d 条最低标准 / 未产户型 JSON' % (
        len(rej['reasons']), len(rej['guidance']))


def main():
    print('=' * 62)
    print('floorplan-recognizer 自检')
    print('=' * 62)
    deps()

    try:
        import cv2
        cv2.utils.logging.setLogLevel(cv2.utils.logging.LOG_LEVEL_SILENT)
    except Exception:
        pass

    section('2. 真实样例（自带素材）')
    check('cad 路线（DXF 矢量）', t_cad)
    check('image 路线（位图找墙）', t_image)

    check('全自动管线（图→JSON+家具）', t_pipeline)

    section('3. 契约行为')
    check('异常码与 to_dict()', t_errors)
    check('validate() 分级判定', t_schema)
    check('品质自检（不误报/漏报）', t_quality_gate)
    check('识别不了时给结论（默认行为）', t_reject)

    section('4. 结论')
    npass = sum(1 for r in results if r[0] == PASS)
    nfail = sum(1 for r in results if r[0] == FAIL)
    print('  通过 %d · 失败 %d' % (npass, nfail))
    if nfail:
        print('\n  有必过项失败，先解决再接活。')
        return 1
    print('\n  环境就绪。选路线口诀（详见 references/integration.md）：')
    print('    位图 / 截图   → pipeline（一条命令，自动出墙+房+门窗+家具，秒级）')
    print('    DXF / 矢量 PDF → cad（毫米级，最省事）')
    print('    有尺寸标注的图 → dim（读尺寸链反推，毫米级）')
    print('    只有位图       → image（需要总宽或比例尺）')
    print('    黑底 CAD 截图  → shot（按轴线尺寸定标）')
    return 0


if __name__ == '__main__':
    sys.exit(main())
