"""pytest 根配置：统一注入 src 到 sys.path。

此前各测试文件自行 sys.path.insert，多文件组合运行时因收集顺序产生
ModuleNotFoundError；统一在此处注入后，单文件内的 insert 仍然兼容（幂等）。
"""

import sys
from pathlib import Path

_src = str(Path(__file__).parent / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)
