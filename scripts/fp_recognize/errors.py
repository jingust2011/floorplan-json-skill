# -*- coding: utf-8 -*-
"""异常码体系。

集成方不该靠解析 stderr 文本判断失败原因——文本随时会改。
所有可预期的失败都抛 HousePlanError 的子类，带一个稳定的 .code 字符串，
下游可以按 code 决定是「报错让用户重传」「降级到别的路线」还是「直接忽略」。
"""


class HousePlanError(Exception):
    """所有识别失败的基类。

    code        稳定标识，按它做分支，不要解析 message
    hint        给用户看的一句话修复建议（可直接弹到 UI 上）
    retryable   True 表示换个参数或换路线还有救；False 表示这张图就是不行
    """

    code = 'HOUSE_PLAN_ERROR'
    hint = ''
    retryable = False

    def __init__(self, message='', hint=None, retryable=None, **detail):
        super().__init__(message or self.__class__.__doc__ or self.code)
        self.message = message or self.code
        if hint is not None:
            self.hint = hint
        if retryable is not None:
            self.retryable = retryable
        self.detail = detail

    def to_dict(self):
        return {
            'code': self.code,
            'message': self.message,
            'hint': self.hint,
            'retryable': self.retryable,
            'detail': self.detail,
        }

    def __str__(self):
        return '%s: %s' % (self.code, self.message)


class InputError(HousePlanError):
    """输入文件读不了（不存在 / 格式不支持 / 图像损坏）。"""
    code = 'INPUT_ERROR'
    hint = '换一张图，或用 --route 明确指定路线。'
    retryable = True


class RouteUnavailable(HousePlanError):
    """路线存在但当前环境跑不了（缺 opencv / ezdxf / pymupdf 等依赖）。"""
    code = 'ROUTE_UNAVAILABLE'
    hint = '安装缺失的依赖，或换一条路线。'
    retryable = True


class ScaleMissing(HousePlanError):
    """缺少比例尺。image / shot 路线必须有 mmPerPx 或总宽/总深。"""
    code = 'SCALE_MISSING'
    hint = '给出 --total-width（图上最外圈那个总尺寸），或改用 dim / cad 路线。'
    retryable = True


class ChainRequired(HousePlanError):
    """dim 路线没有给尺寸链。"""
    code = 'CHAIN_REQUIRED'
    hint = '至少给一条尺寸链，例如 chains={"top": "1180 280 4320 ..."}。'
    retryable = True


class ChainNotClosed(HousePlanError):
    """尺寸链自相矛盾：顶部与底部合计不一致，或与给定总尺寸对不上。

    这不是致命错误——照样能出图，只是坐标不可信。默认只告警，
    传 strict=True 时才抛。
    """
    code = 'CHAIN_NOT_CLOSED'
    hint = '核对尺寸链是不是漏了一段或抄错数字；两条链合计必须相等。'
    retryable = True


class CalibrationError(HousePlanError):
    """标定失败：图上找不到足够长的尺寸线，无法建立像素↔毫米关系。"""
    code = 'CALIBRATION_FAILED'
    hint = '检查图是否被裁掉了标注区；或直接给 --scale 手动指定 mm/像素。'
    retryable = True


class NoAxisError(HousePlanError):
    """尺寸链解析出来没有可用轴线。"""
    code = 'NO_AXIS'
    hint = '尺寸链数值需为毫米整数，例如 "1180 280 4320"。'
    retryable = True


class RoomsRequired(HousePlanError):
    """dim 路线要输出 spec 必须提供房间表。"""
    code = 'ROOMS_REQUIRED'
    hint = 'dim 路线只能给出轴线，房间归属需要 rooms 表（看图上的房间名与轴线编号填写）。'
    retryable = True
