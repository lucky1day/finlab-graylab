"""超级因子方案脚本启动器（平台代码，不修改交付字节）。

用法：python -B -E -s overlay_boot.py [--portable] OVERLAY_DIR SCRIPT [ARGS...]
``--portable`` 时先安装确定性数值运行时（portable_numerics，与本文件同目录）；再把确定性 XGBoost 覆盖目录
（见 super_factor/xgboost_portable/）放在模块搜索路径最前，以 ``__main__`` 运行方案脚本；与 ``-I`` 相同，
不把脚本所在目录加入搜索路径。
"""

import runpy
import sys

if __name__ == "__main__":
    args = sys.argv[1:]
    portable = bool(args) and args[0] == "--portable"
    if portable:
        args = args[1:]
    if len(args) < 2:
        raise SystemExit("usage: overlay_boot.py [--portable] OVERLAY_DIR SCRIPT [ARGS...]")
    if portable:
        import portable_numerics  # sys.path[0] 仍是本文件所在目录

        portable_numerics.install()
    overlay, script = args[0], args[1]
    sys.path[0] = overlay  # 替换本启动器所在目录，避免平台代码目录进入方案的导入路径
    sys.argv = args[1:]
    runpy.run_path(script, run_name="__main__")
