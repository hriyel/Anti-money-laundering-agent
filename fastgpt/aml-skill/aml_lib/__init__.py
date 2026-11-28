"""零售客户反洗钱异常行为甄别 Skill —— 核心库（纯标准库，可离线运行）。"""

# 版本号放在导入之前：screen/ledger 在生成报告与审计清单时会读取它
__version__ = "1.3.0"

from .baseline import NormalProfile, profile_accounts  # noqa: E402
from .params import Params, PATTERN_NAMES  # noqa: E402
from .screen import ScreenResult, aml_screen, screen  # noqa: E402

__all__ = [
    "Params",
    "PATTERN_NAMES",
    "aml_screen",
    "screen",
    "ScreenResult",
    "NormalProfile",
    "profile_accounts",
]
