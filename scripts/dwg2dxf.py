#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""DWG → DXF 转换助手（自动装配，用户无感）。

DWG 是 AutoCAD 私有二进制格式，识别引擎（ezdxf/pymupdf）读不了。
本脚本把 .dwg 转成 .dxf，工具查找顺序：

  1. 系统 PATH 里的 dwg2dxf（LibreDWG）
  2. 技能内置二进制  scripts/bin/dwg2dxf（macOS arm64，随技能分发，开箱即用）
  3. brew 缓存里已下载的 bottle（自动解压到技能 bin）
  4. 自动 brew install libredwg（macOS）/ apt install libredwg-tools（Linux）
  5. ODA File Converter
  6. 都不行 → 打印人工指引

用法:
  python dwg2dxf.py 图纸.dwg -o out_dir    # 转换（工具缺失时自动装）
  python dwg2dxf.py --setup                # 只做环境准备，不转换
  python dwg2dxf.py --check                # 只检查工具状态

转出来的 DXF 交给 recognize.py 走 cad 路线（毫米级精度）。
"""
import glob
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
BUNDLED_DIR = os.path.join(HERE, 'bin')
BUNDLED_DWG2DXF = os.path.join(BUNDLED_DIR, 'dwg2dxf')

ODA_APP = '/Applications/ODAFileConverter.app/Contents/MacOS/ODAFileConverter'
ODA_APP_ALT = '/Applications/ODA File Converter.app/Contents/MacOS/ODAFileConverter'
ODA_LINUX = '/usr/bin/ODAFileConverter'


# ------------------------------------------------------------ 工具查找

def _run(cmd, timeout=600):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def find_bundled():
    if os.path.isfile(BUNDLED_DWG2DXF) and os.access(BUNDLED_DWG2DXF, os.X_OK):
        return BUNDLED_DWG2DXF
    return None


def find_path():
    return shutil.which('dwg2dxf')


def which_oda():
    for p in (ODA_APP, ODA_APP_ALT, ODA_LINUX):
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return None


def available_tools():
    tools = []
    if find_path():
        tools.append('path:dwg2dxf')
    if find_bundled():
        tools.append('bundled:dwg2dxf')
    if which_oda():
        tools.append('oda')
    return tools


# ------------------------------------------------------------ 自动装配

def _fix_mac_links(bundle_dir, exe_names):
    """Homebrew bottle 里的二进制带 @@HOMEBREW_CELLAR@@ 占位符，
    解压后把动态库一起带上并改链接到 @executable_path/lib/。"""
    import re
    dylib = os.path.join(bundle_dir, 'lib', 'libredwg.0.dylib')
    src_lib = glob.glob(os.path.join(bundle_dir, 'libredwg', '*', 'lib', 'libredwg*.dylib'))
    if not src_lib:
        return False
    os.makedirs(os.path.join(bundle_dir, 'lib'), exist_ok=True)
    shutil.copy2(src_lib[0], dylib)
    src_bins = glob.glob(os.path.join(bundle_dir, 'libredwg', '*', 'bin', '*'))
    for src in src_bins:
        dst = os.path.join(bundle_dir, os.path.basename(src))
        shutil.copy2(src, dst)
        os.chmod(dst, 0o755)
        try:
            out = _run(['otool', '-L', dst]).stdout
            for line in out.splitlines():
                m = re.search(r'@@HOMEBREW_CELLAR@@/libredwg/[^ ]*lib/(libredwg\S+\.dylib)', line)
                if m:
                    _run(['install_name_tool', '-change', m.group(0),
                          '@executable_path/lib/' + m.group(1), dst])
                    _run(['codesign', '-s', '-', '-f', dst])
        except Exception:
            pass
    _run(['install_name_tool', '-id', '@executable_path/lib/libredwg.0.dylib', dylib])
    _run(['codesign', '-s', '-', '-f', dylib])
    return True


def _install_from_brew_cache():
    """brew 缓存里已有 bottle 就直接解压用，绕过 brew 的安装沙箱。"""
    caches = [os.path.expanduser('~/Library/Caches/Homebrew/downloads'),
              os.path.expanduser('~/.cache/Homebrew/downloads')]
    for cache in caches:
        for gz in glob.glob(os.path.join(cache, '*libredwg*.bottle.tar.gz')):
            tmp = os.path.join(BUNDLED_DIR, '.tmp_extract')
            shutil.rmtree(tmp, ignore_errors=True)
            os.makedirs(tmp, exist_ok=True)
            r = _run(['tar', 'xzf', gz, '-C', tmp])
            if r.returncode == 0 and _fix_mac_links(tmp, None):
                shutil.rmtree(tmp, ignore_errors=True)
                return True
    return False


def _brew_fetch_and_extract():
    brew = shutil.which('brew')
    if not brew:
        return False
    print('[setup] 正在下载 LibreDWG（一次性，约几 MB）…', file=sys.stderr)
    env_brew = dict(os.environ, HOMEBREW_NO_SANDBOX='1')
    subprocess.run([brew, 'fetch', 'libredwg'], capture_output=True,
                   env=env_brew, timeout=600)
    if _install_from_brew_cache():
        return True
    # fetch 路线失败，退回正式安装（需要 brew 安装沙箱可用）
    r = subprocess.run([brew, 'install', 'libredwg'], capture_output=True,
                       env=env_brew, timeout=900)
    return r.returncode == 0 and find_path() is not None


def ensure_tool():
    """确保本机有可用的 DWG 转换工具，有就返回命令，没有返回 None。"""
    cmd = find_path() or find_bundled()
    if cmd:
        return cmd
    if _install_from_brew_cache():
        return BUNDLED_DWG2DXF
    if sys.platform == 'darwin' and shutil.which('brew'):
        if _brew_fetch_and_extract():
            return find_path() or find_bundled()
    if sys.platform.startswith('linux') and shutil.which('apt-get'):
        r = _run(['sudo', '-n', 'apt-get', 'install', '-y', 'libredwg-tools'], timeout=600)
        if r.returncode == 0 and find_path():
            return find_path()
    return None


def setup():
    """环境准备：没有工具就装，装好返回 True。"""
    cmd = ensure_tool()
    if cmd:
        where = '技能内置' if cmd == BUNDLED_DWG2DXF else '系统'
        print('[setup] DWG 转换工具就绪：%s（%s）' % (cmd, where))
        return True
    print(
        '未能自动安装 DWG 转换工具。人工方案任选其一：\n'
        '  1) brew install libredwg（macOS）\n'
        '  2) 安装 ODA File Converter：\n'
        '     https://www.opendesign.com/guestfiles/oda_file_converter\n'
        '  3) 有 AutoCAD 的话直接「另存为 DXF」，跳过转换\n')
    return False


# ------------------------------------------------------------ 转换

def convert_with_libredwg(dwg2dxf_cmd, dwg, out_dir):
    base = os.path.splitext(os.path.basename(dwg))[0]
    out_dxf = os.path.join(out_dir, base + '.dxf')
    r = _run([dwg2dxf_cmd, '-y', '-o', out_dxf, dwg])
    if r.returncode == 0 and os.path.exists(out_dxf) and os.path.getsize(out_dxf) > 0:
        return out_dxf
    alt = os.path.join(os.getcwd(), base + '.dxf')
    if os.path.exists(alt) and os.path.getsize(alt) > 0:
        shutil.move(alt, out_dxf)
        return out_dxf
    raise RuntimeError('dwg2dxf 失败：%s' % (r.stderr or r.stdout)[-300:])


def convert_with_oda(dwg, out_dir):
    oda = which_oda()
    r = _run([oda, os.path.dirname(os.path.abspath(dwg)), out_dir,
              'ACAD2018', 'DXF', '0', '1'])
    base = os.path.splitext(os.path.basename(dwg))[0]
    out_dxf = os.path.join(out_dir, base + '.dxf')
    if os.path.exists(out_dxf) and os.path.getsize(out_dxf) > 0:
        return out_dxf
    raise RuntimeError('ODA 转换失败：%s' % (r.stderr or r.stdout)[-300:])


def convert(dwg, out_dir):
    os.makedirs(out_dir, exist_ok=True)
    cmd = ensure_tool()
    if not cmd and setup():
        cmd = ensure_tool()
    errors = []
    if cmd:
        try:
            print('[info] DWG → DXF 转换中…', file=sys.stderr)
            return convert_with_libredwg(cmd, dwg, out_dir)
        except Exception as e:
            errors.append('libredwg: %s' % e)
    if which_oda():
        try:
            return convert_with_oda(dwg, out_dir)
        except Exception as e:
            errors.append('oda: %s' % e)
    if errors:
        print('\n'.join('[error] ' + e for e in errors), file=sys.stderr)
    setup()                               # 打印人工指引
    sys.exit(2)


# ------------------------------------------------------------ CLI

def main():
    import argparse
    ap = argparse.ArgumentParser(description='DWG → DXF 转换助手（自动装配）')
    ap.add_argument('input', nargs='?', help='.dwg 文件')
    ap.add_argument('-o', '--out', default='./dwg_out', help='输出目录')
    ap.add_argument('--setup', action='store_true', help='环境准备（缺工具自动装）')
    ap.add_argument('--check', action='store_true', help='只检查工具状态')
    a = ap.parse_args()

    if a.check:
        tools = available_tools()
        print('可用转换工具：%s' % (', '.join(tools) or '无'))
        return 0 if tools else 2
    if a.setup:
        return 0 if setup() else 2

    if not a.input:
        sys.exit('[error] 请给 .dwg 文件，或用 --setup / --check')
    if not os.path.exists(a.input):
        sys.exit('[error] 找不到文件：%s' % a.input)
    if os.path.splitext(a.input)[1].lower() != '.dwg':
        sys.exit('[error] 输入不是 .dwg：%s' % a.input)

    out = convert(a.input, a.out)
    print('[done] %s' % out)
    print('下一步：python recognize.py %s -o <识别输出目录>' % out)
    return 0


if __name__ == '__main__':
    sys.exit(main())
