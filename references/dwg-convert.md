# DWG → DXF 转换方案

识别引擎只认 DXF / 矢量 PDF / 位图。DWG 是 AutoCAD 私有二进制格式，开源库（ezdxf、pymupdf）无法解析，必须先转 DXF。

**技能已经全自动处理这一步**：`recognize.py` 直接接受 .dwg 文件，内部自动转换后识别；python 依赖缺失时也会自动 pip 安装。用户无感知。

## 工具自动装配顺序（dwg2dxf.py 内置）

1. 系统 PATH 里的 `dwg2dxf`（LibreDWG）
2. **技能内置二进制** `scripts/bin/dwg2dxf`——macOS arm64 版随技能分发（含 libredwg.0.dylib，已修正 @executable_path 链接），开箱即用
3. brew 缓存里已下载的 bottle → 自动解压到技能 bin（绕过 brew 安装沙箱）
4. macOS：自动 `brew fetch libredwg` 下载并解压；不行再 `brew install libredwg`
5. Linux：自动 `apt-get install libredwg-tools`
6. ODA File Converter
7. 都不行 → 打印人工指引，退出码 2

## 方案对比

| 方案 | 适用场景 | 安装方式 |
|------|---------|---------|
| LibreDWG `dwg2dxf` | macOS/Linux 命令行，首选 | `brew install libredwg` |
| ODA File Converter | LibreDWG 转不了的新版 DWG | 官网免费下载 https://www.opendesign.com/guestfiles/oda_file_converter |
| AutoCAD 另存为 | 用户自己有 AutoCAD | 文件 → 另存为 → DXF 格式 |
| CAD 看图软件 | 用户有 CAD 迷你看图/浩辰等 | 都带「导出 DXF」功能 |
| 实在转不了 | 兜底 | 对 DWG 截图 → 走 shot 路线；或导出 PDF → cad 路线 |

## 脚本用法

```bash
# 环境准备（缺工具自动装，装好即就绪）
python3 dwg2dxf.py --setup

# 查看工具状态
python3 dwg2dxf.py --check

# 转换（其实 recognize.py 已内置，直接给 .dwg 也行）
python3 dwg2dxf.py 图纸.dwg -o ./fp_out
# 产出 ./fp_out/图纸.dxf

# 然后走 cad 路线识别（毫米级）
python3 recognize.py ./fp_out/图纸.dxf -o ./fp_out
```

退出码：`0` 成功；`2` 本机无工具（会打印安装指引）。

## 注意事项

- LibreDWG 对 DWG 2018 及以后的版本支持不完整；转失败时换 ODA File Converter（官方支持到最新版）
- ODA 转换按目录操作：脚本把 DWG 所在目录作为输入目录，输出到 `-o` 目录
- 转出来的 DXF 如果出现单位异常（总尺寸差 10 倍/1000 倍），是原图导出单位问题，用 `recognize.py --route cad --scale <mm/单位>` 手动指定
- 转换是格式搬运，不损失精度；DXF 里图元坐标仍是真实尺寸
