"""
缠论数据计算入口（按运行平台分发）

本模块根据运行平台加载对应的 cl_fast，并沿用原来的用法：

    from chanlun import cl
    cd = cl.CL("SH.000001", "d", cl_config).process_klines(klines)

    from chanlun.cl import CL
"""

import logging
import os
import platform

# 环境变量 CL_ENGINE=opensource 时，使用开源自研引擎（无需 pyarmor 授权）
# 不设置或设置其它值时，行为与原来完全一致（加载加密的 cl_fast）
if os.environ.get("CL_ENGINE") is None:
    # 未显式指定引擎时给出提示：无 pyarmor 授权的环境会因加载加密 cl_fast 而启动失败
    # （此前静默走加密分支，用户只能看到难以定位的底层报错）
    logging.getLogger(__name__).warning(
        "未设置 CL_ENGINE 环境变量，默认加载加密 cl_fast 引擎；"
        "开源自研引擎请设置 CL_ENGINE=opensource 后重启"
    )

if os.environ.get("CL_ENGINE", "").lower() in ("opensource", "os"):
    from chanlun import cl_opensource as cl
else:
    # platform.machine() 与 pyarmor 平台名的差异
    _MACHINE_ALIASES = {
        "x64": "x86_64",
        "amd64": "x86_64",
        "intel": "x86_64",
        "arm64": "aarch64",
    }

    def _platform_name() -> str:
        """当前平台名，如 windows_x86_64 / darwin_aarch64"""
        machine = platform.machine().lower()
        machine = _MACHINE_ALIASES.get(machine, machine)
        return f"{platform.system().lower()}_{machine}"

    _platform = _platform_name()

    if _platform == "windows_x86_64":
        from chanlun.core.windows_x86_64 import cl_fast as cl
    elif _platform == "linux_x86_64":
        from chanlun.core.linux_x86_64 import cl_fast as cl
    elif _platform == "darwin_x86_64":
        from chanlun.core.darwin_x86_64 import cl_fast as cl
    elif _platform == "darwin_aarch64":
        from chanlun.core.darwin_aarch64 import cl_fast as cl
    else:
        raise ImportError(
            f"chanlun 不支持当前平台：{_platform}，"
            f"仅支持 windows_x86_64 / linux_x86_64 / darwin_x86_64 / darwin_aarch64"
        )

CL = cl.CL
