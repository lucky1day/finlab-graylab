"""超级因子方案脚本启动器（平台代码，不修改交付字节）。

用法：python -B -E -s overlay_boot.py OVERLAY_DIR SCRIPT [ARGS...]
把确定性 XGBoost 覆盖目录（见 super_factor/xgboost_portable/）放在模块搜索路径最前，再以 ``__main__``
运行方案脚本；与 ``-I`` 相同，不把脚本所在目录加入搜索路径。
"""

import runpy
import sys

if __name__ == "__main__":
    if len(sys.argv) < 3:
        raise SystemExit("usage: overlay_boot.py OVERLAY_DIR SCRIPT [ARGS...]")
    overlay, script = sys.argv[1], sys.argv[2]
    sys.path[0] = overlay  # 替换本启动器所在目录，避免平台代码目录进入方案的导入路径
    sys.argv = sys.argv[2:]
    runpy.run_path(script, run_name="__main__")
