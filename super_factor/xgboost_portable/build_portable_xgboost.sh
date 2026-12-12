#!/bin/bash
# 构建超级因子用的确定性 XGBoost 覆盖包：官方 3.1.3 源码 + portable_math.h 补丁，-ffp-contract=off 编译。
# 用法: build_portable_xgboost.sh SDIST_TAR PATCH_DIR WORK_DIR ENV_PYTHON CMAKE
set -euo pipefail
SDIST=$1 PATCH=$2 WORK=$3 PY=$4 CMAKE=$5
EXPECTED_SDIST_SHA256=0aeaa59d7ba09221a6fa75f70406751cfafdf3f149d0a91b197a1360404a28f3
actual=$( (command -v sha256sum >/dev/null && sha256sum "$SDIST" || shasum -a 256 "$SDIST") | cut -d' ' -f1)
[ "$actual" = "$EXPECTED_SDIST_SHA256" ] || { echo "sdist sha256 mismatch: $actual"; exit 1; }
rm -rf "$WORK" && mkdir -p "$WORK/src"
tar -xzf "$SDIST" -C "$WORK/src"
CPP="$WORK/src/xgboost-3.1.3/cpp_src"
cp "$PATCH/portable_math.h" "$CPP/src/common/portable_math.h"

patch_count() {  # 文件 次数 原文 替换文本：原文必须恰好出现指定次数
  local file=$1 count=$2 old=$3 new=$4
  "$PY" - "$file" "$count" "$old" "$new" <<'EOF'
import sys
path, count, old, new = sys.argv[1], int(sys.argv[2]), sys.argv[3], sys.argv[4]
text = open(path).read()
if text.count(old) != count:
    raise SystemExit(f"{path}: expected {count} occurrence(s) of {old!r}, found {text.count(old)}")
open(path, "w").write(text.replace(old, new))
EOF
}
patch_once() { patch_count "$1" 1 "$2" "$3"; }
patch_once "$CPP/src/common/math.h" '#include <cmath>' '#include <cmath>
#include "portable_math.h"  // 超级因子平台补丁'
patch_once "$CPP/src/common/math.h" 'auto denom = expf(x) + 1.0f + kEps;' 'auto denom = PortableExpf(x) + 1.0f + kEps;'
patch_once "$CPP/src/common/math.h" 'auto denom = std::exp(-x) + 1.0;' 'auto denom = PortableExp(-x) + 1.0;'
patch_once "$CPP/src/objective/regression_loss.h" 'return -logf(1.0f / base_score - 1.0f);' 'return -common::PortableLogf(1.0f / base_score - 1.0f);'
# hist 行抽样与列抽样
patch_once "$CPP/src/tree/hist/sampler.h" '#include <random>   // bernoulli_distribution, linear_congruential_engine' '#include <random>   // bernoulli_distribution, linear_congruential_engine

#include "../../common/portable_math.h"  // 超级因子平台补丁'
patch_count "$CPP/src/tree/hist/sampler.h" 2 'std::bernoulli_distribution coin_flip(param.subsample);' 'common::PortableBernoulli coin_flip(param.subsample);'
patch_once "$CPP/src/common/random.cc" '#include "random.h"' '#include "random.h"
#include "portable_math.h"  // 超级因子平台补丁'
patch_once "$CPP/src/common/random.cc" 'std::shuffle(new_features.HostVector().begin(), new_features.HostVector().end(), rng_);' 'PortableShuffle(new_features.HostVector().begin(), new_features.HostVector().end(), rng_);'

extra=()
if [ "$(uname)" = Darwin ]; then extra=(-DOpenMP_ROOT=/opt/homebrew/opt/libomp); fi
"$CMAKE" -S "$CPP" -B "$WORK/build" -DCMAKE_BUILD_TYPE=Release \
  -DCMAKE_C_FLAGS="-ffp-contract=off" -DCMAKE_CXX_FLAGS="-ffp-contract=off" \
  -DKEEP_BUILD_ARTIFACTS_IN_BINARY_DIR=ON "${extra[@]}" > "$WORK/cmake.log"
"$CMAKE" --build "$WORK/build" -j 8 > "$WORK/build.log"
lib=$(ls "$WORK"/build/lib/libxgboost.*)
site=$("$PY" -s -c "import xgboost, os; print(os.path.dirname(os.path.dirname(xgboost.__file__)))")
mkdir -p "$WORK/overlay"
cp -R "$site/xgboost" "$WORK/overlay/xgboost"
rm -rf "$WORK/overlay/xgboost/__pycache__"
cp "$lib" "$WORK/overlay/xgboost/lib/$(basename "$lib")"
echo "overlay ready: $WORK/overlay ($(basename "$lib"))"
