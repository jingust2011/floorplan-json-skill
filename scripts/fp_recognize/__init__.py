# -*- coding: utf-8 -*-
"""fp_recognize —— 户型图 / CAD 图纸识别，输出 HouseSpec JSON。

从 ZWD11/house-plan-designer 提取的识别部分，不含装修设计器。MIT License。

最常用的一行：

    from fp_recognize import recognize
    spec = recognize('户型图.jpg', route='dim', chains={...}, rooms=[...])

四条识别路线：

    route='dim'    读四边尺寸链反推坐标     毫米级，可追溯   需要 chains + rooms
    route='cad'    读 DXF / 矢量 PDF 图元   毫米级，最省事   不需要比例尺
    route='image'  位图里找墙              像素级           需要 total_width
    route='shot'   黑底 CAD 截图找墙        中               需要轴网尺寸

另有 route='rooms'：已经有房间表时只要墙，不需要图。

完整契约见 INTEGRATION.md；先跑 selftest.py 确认环境。

底层脚本（命令行调试用，不保证 API 稳定）：
  analyze.py    位图找墙主流程
  cadvec.py     DXF / 矢量 PDF 读图元
  cadshot.py    黑底截图分色找轴网
  dimroute.py   尺寸链反推坐标
  wallfit.py    亚像素量墙面，定墙中线和厚度
  coverage.py   反向对账：查原图有、模型没有的漏墙
  doorcheck.py  门开向校验
  dimocr.py     尺寸数字 OCR（字形聚类，不依赖 OCR 库）
  axismap.py    按尺寸标注做像素→毫米换算
  rectify.py    按尺寸链拉正（去透视）
"""
from . import api
from .api import (
    SCHEMA,
    detect_axes,
    load_rooms,
    recognize,
    rooms_to_spec,
    validate,
    walls_from_rooms,
)
from .errors import (
    CalibrationError,
    ChainNotClosed,
    ChainRequired,
    HousePlanError,
    InputError,
    NoAxisError,
    RoomsRequired,
    RouteUnavailable,
    ScaleMissing,
)

__version__ = "1.0.0"

__all__ = [
    'SCHEMA', 'recognize', 'detect_axes', 'rooms_to_spec', 'walls_from_rooms',
    'load_rooms', 'validate', 'api',
    'HousePlanError', 'InputError', 'ScaleMissing', 'ChainRequired',
    'ChainNotClosed', 'CalibrationError', 'NoAxisError', 'RoomsRequired',
    'RouteUnavailable',
]
