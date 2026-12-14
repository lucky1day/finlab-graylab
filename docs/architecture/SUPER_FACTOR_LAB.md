# 超级因子方案合同

**文档状态**：`CURRENT`
**适用运行时**：`super_factor_frozen`（sf）、`super_factor_c23`（c23）、`super_factor_curated`（curated）
**目标读者**：平台开发、发布与运维人员

本文定义平台第二类方案——超级因子方案——的定位、身份、运行链路、输入、环境、调度语义、两端一致和接入流程。
全局约束见[根规范](../../AGENTS.md#算法与数据不变量)，Dashboard 表示见[Dashboard 合同](../operations/PUBLIC_FACTOR_LAB_PERFORMANCE.md)，
统计口径见[预测语义](PREDICTION_SEMANTICS.md)。

## 1. 定位

超级因子方案来自超级因子研究，依赖一次独立的**超级因子构建**：先从同一份 ready snapshot 构建因子面板，再由同批多个方案消费
（sf 的 265 因子、c23 的 1,725 因子；curated 的 1,057 个精选因子由同一研究冻结，在方案内计算）。
Blackbox V2 的假设是"一个方案一次独立执行、私有状态不跨方案共享"，把超级因子方案拆成逐方案执行，
会让每个方案重复构建同一面板，也违背交付形态。因此两类方案分开登记、运行和存储：

| | Blackbox V2 方案 | 超级因子方案 |
|---|---|---|
| 登记 | `t_scheme_registry` | `t_super_factor_registry` |
| 预测 | `t_scheme_predictions`（带 run_id） | `t_super_factor_predictions`（无 run_id） |
| 执行 | `scheduler.executor` 逐方案，Harness 入库 | `scheduler.super_factor_runner` 按批构建一次 |
| 部署范围 | 部署矩阵 | 接入清单 `super_factor/manifest.json`，两端相同 |

判断标准：方案是否来自超级因子研究、依赖其因子构建或冻结因子集。其他新算法仍只走 Blackbox V2。

## 2. 身份与存储

- **接入清单** [`super_factor/manifest.json`](../../super_factor/manifest.json)：每个批次（cohort）的 `runtime_type`、交付目录、
  交付校验清单 `SHA256SUMS` 的摘要，以及每个方案的登记字段（scheme_id、base_scheme_id、owner、任务、期限、`extra.frozen_scheme_id` 等）。
  runner 每次启动都校验交付目录每个文件的字节与清单一致，多文件或少文件同样失败。
- **登记表**是身份权威：`register` 只插入新方案；已登记方案的身份字段（base_scheme_id、horizon、task_type、runtime_type、frequency、
  target_tenor）与清单不一致时失败，展示字段（name/owner/description）首次登记后只在 Registry 上直接修正。
- composite `scheme_id` 遵循 `{base_scheme_id}__h{horizon}__{target_tenor}`；与因子实验室方案的 scheme_id 和预测范围必须全局唯一，
  Dashboard 遇到重复直接失败。
- **预测**业务键 `(scheme_id=base_scheme_id, target_tenor, horizon, target_date)` 永久 insert-only：与已存行（predict_date、feature_date、
  predicted_direction）完全相同则跳过；同键不同内容整批失败、不写入。`extra.source` 记 `live`（本次最新特征日）或 `catchup`（补漏），
  并记录 `run_date`、`data_snapshot_id` 与 `input_digest`。`result_segment` 与因子实验室同用 2026-06-01 边界。
- 写入只经 `scheduler.repository`（`sync_super_factor_registry`、`insert_super_factor_predictions`），DDL 为 migration 029。

## 3. 运行链路

```text
宿主 launchd/systemd one-shot（09:10、18:40 Asia/Shanghai）
  → python -m scheduler.super_factor_runner run
       ├─ shared.input_artifacts.get_ready_blackbox_snapshot(require_fresh=True)   未就绪 → 退出码 75，不写库
       ├─ load_manifest()：交付字节校验；active Registry 必须全部在清单内
       ├─ 每个有登记方案的批次：
       │    ├─ sf：训练标签 → 一次 265 因子构建 → 冻结方案输出全历史 → 只保留已发布最新 feature_date 之后的行
       │    └─ c23 / curated：从已发布最新 predict_date 次日到当天，按平台实盘日期语义排触发日并生成 Request
       │         → （c23）一次 1,725 因子构建与 C23 DataBridge → 各方案批量 backtest（计算环境子进程，并行 4）
       ├─ 对方案实际输入取 input_digest（第 7 节）
       └─ scheduler.repository.insert_super_factor_predictions（单事务）
```

- `replay --out DIR`：用当前 ready snapshot 重放清单内方案的全历史（c23/curated 从清单 `history_start` 起），只写 CSV 和
  `summary.json`（含 snapshot、business_digest、清单摘要、解释器、input_digest、skipped），不读写超级因子表，供历史验证使用。
- `register --cohort C`：上线时把该批次登记为 active。
- `build-xgboost --cmake PATH`：每台主机执行一次，构建确定性 XGBoost 覆盖包（第 5 节）。
- 同一时刻只允许一个 runner（`<artifacts>/super_factor/runner.lock`），工作目录位于 `<artifacts>/super_factor/` 并在结束后删除。

### 3.1 sf 批次（`super_factor_frozen`）

- 交付：`super_factor/deliveries/sf_20261115/`。来自超级因子研究交付 `super_factor_20261115` 与 15 个冻结方案，只保留运行时实际打开的文件
  （由运行期文件追踪确定），字节未改；原包中的安装包、样例数据和研究脚本不进入仓库。
- 构建：`prepare_inputs.py`（snapshot 四文件 + 指标字典）→ `compute_factors.py`（265 因子）→ 各 `frozen/<id>/run_frozen.py`。
- 日期：target_date 取方案输出，并与平台同任务日历推导比对（不一致只计数）；predict_date：T+5 为 feature_date；周收为特征周的信号日
  （特征周起点早于 2026-12-14 为周六，此后为周日，节假日短周同样记该周信号日）；月中收 2026-11 及以前沿用交付历史口径 feature_date，
  2026-12 起为当月 15 日。周收、月中收与生产对齐的截止时刻见第 6 节。

### 3.2 c23 批次（`super_factor_c23`）

- 交付：`source_evidence/super_factor/c23_20261123/`（含二进制掩码，按发布规则放在 source_evidence/ 并逐文件批准）。来自国债精选因子策略完整交付 20261123（算法版本 2026.11.23.1），2026-11-25 由 166 个
  去重为 23 个（每频率×期限保留 equal/ridge/xgb 的 all 档，月中收 5Y/10Y 只留 equal）；只保留运行期追踪到的 1,812 个文件，字节未改。
- 构建：平台代码 [`super_factor/c23_platform_factors.py`](../../super_factor/c23_platform_factors.py) 复用交付 `recompute.py` 的公式
  运行时，全部改用 ready snapshot 的数据重算 1,725 因子与标签（交易日标志 = 当日任一目标收益率有报价；交付的冻结观测范围掩码按日期沿用，
  冻结末日之后全部放开），再由交付 `prepare_bridge.py` 以快照为底表生成含 C23 列的 DataBridge。
- 日期：周/月频交付以名义决策日（周五 / 15 日）为信号日，节假日时 feature_date 取名义日、daily_cutoff_key 取 C23 DataBridge 中不晚于
  名义日的最后一个收盘日；目标日仍按平台语义。
- 方案给不出方向（`no valid direction` 等）的 Request 不入库，计入 `skipped`。

### 3.3 curated 批次（`super_factor_curated`）

- 交付：`super_factor/deliveries/curated_20261116/`。四模型可复现代码 SOP 20261116（Blackbox V2 Contract 1.0），固定 1,057 个精选因子，
  XGBoost/Ridge/OLS/Logistic × 日频 T+5、周收、月中收 × 3Y/5Y/10Y 共 36 个方案，每个方案自包含（因子在方案内计算），字节未改。
- 输入为 ready snapshot 本身；方案只读日频表的日期与 11 个字段（`TB1YWI0C`、`TB3YWI0C`、`TB5YWI0C`、`TB7YWI0C`、`TB0YWI0C`、`TB5YWI0V`、
  `90000007`、`DR007IB0`、`DR007IBC`、`DR007IBH`、`DR007IBL`）及交易日历，清单 `input_projection` 记录这一投影。
- 方案在脚本内计算因子，因此方案脚本经确定性数值运行时运行（清单 `portable_scheme_numerics`）：原生实现下两端特征末位不同
  （中位差 1e-14，个别列经不连续运算放大到 0.04），xgb 方案按月重选的超参数两端不同，全历史 8 条方向不同；安装后两端喂给
  XGBoost 的矩阵、参数与输出逐位相同（2026-12-12 核验）。c23 方案阶段原生即两端一致，不启用。
- 方案算不出有限分数（`model score is nonfinite`，如 2026-09-30 源数据缺 DR007 开高低价时 daily_3y 四个方案）的 Request 不入库，
  计入 `skipped`；该报错不带 request_id，runner 以二分隔离。

## 4. 输入

- 行情输入只来自 ready snapshot 的数据目录；runner 不自拼源表。
- sf 训练标签由 `shared.input_artifacts.build_super_factor_label_artifact` 从 `t_scheme_actuals`、`t_scheme_weekly_actuals`、
  `t_scheme_monthly_actuals` 只读导出，与交付工具 `export_labels.py` 输出逐字节一致（2026-12-11 Mac3 核验）。

## 5. 环境

- 计算子进程只用 Blackbox Runtime Profile 指定的 conda 环境（`deploy/blackbox_v2/runtime_profile_v1.json` 的 `conda_env`，
  两端版本见 `environment_manifest*.json`），以 `-B -E -s` 和最小环境变量启动。
- **确定性数值运行时**：超级因子构建（`prepare_inputs.py`、`compute_factors.py`）经
  [`super_factor/portable_numerics.py`](../../super_factor/portable_numerics.py) 启动，交付字节不变。同版本代码与环境在 Mac（arm64）
  与 ECS（x86_64）上原生结果不同，根因是三类由库自行实现的运算：pandas 窗口聚合在 arm64 构建中把 `a+b*c` 融合为 FMA；苹果 libm
  与 glibc 的 `log/exp` 等实现不同；BLAS 分块求和顺序随架构变化。末位差异经因子公式的分位切分、排序、近零方差等不连续步骤放大，
  2026-12-11 实测使 sf 全历史 14,735 条中 5 条在"不出手"阈值附近方向不同。运行时把 `roll_var`、`roll_quantile`、`ewm`、`ewmcov`
  逐行移植为纯 Python（逐步舍入、不融合），数学函数改用标准库 `decimal` 计算后舍入，一维点积/范数/相关改用逐元素乘法加成对求和；
  未覆盖的调用形态直接报错，不回退原生实现；numpy/pandas 版本与移植基准不符时拒绝运行。
- 核验（2026-12-11）：两端同一输入下 265 个因子全部 1,098 列逐位相同；sf 全历史预测与 ECS 原生实现方向 0 差异，与 Mac 原生实现
  仅差上述 5 个临界点；`tests/test_super_factor_portable_numerics.py` 的固定答案摘要在两端相同。建模阶段（冻结方案、sklearn）未替换：
  两端分数差约 1e-13，全历史方向 0 差异。
- runner 自身与 DataBridge 等 one-shot 相同，运行在 `bond_factor_lab_service`。
- 2026-12-11 实测：sf 改用该环境（未加确定性运行时）后全历史 14,735 条预测方向与研究环境 0 差异，概率最大差 1.3e-13。
- c23 因子构建同样经确定性数值运行时（`c23_platform_factors.py` 在主进程与每个工作进程安装）。原生实现下两端 9 组因子矩阵
  有约 100 万个单元格不同（与输入无关：Mac 用 ECS 快照重算结果与用本机快照相同）；安装后两端逐位相同（2026-12-12 核验）。
- **确定性 XGBoost**：同输入下官方 XGBoost 在两端训练出不同的树，原因有二：sigmoid/截距用系统 `expf`/`logf`（苹果 libm 与 glibc
  不同，glibc 还按 CPU 选 FMA 变体）；行/列抽样用 `std::bernoulli_distribution`/`std::shuffle`，其算法由标准库自行实现
  （libc++ 与 libstdc++ 不同；随机引擎本身由标准规定，两端相同）。[`super_factor/xgboost_portable/`](../../super_factor/xgboost_portable/)
  在官方 3.1.3 源码上把这几处换成只用双精度四则运算与引擎原始输出的实现，以 `-ffp-contract=off` 在每台主机构建一次
  （`build-xgboost`），产物放在 `<artifacts>/super_factor_xgboost/<源码摘要>/`，只供 c23/curated 方案子进程经
  `super_factor/overlay_boot.py` 优先加载，不改动计算环境本身。构建与每次运行前都做固定数据自检（`golden_check.py`），摘要须等于
  runner 中的 `XGBOOST_GOLDEN`；缺失、被改动或自检不符直接失败，不回退官方包。
- 2026-12-12 核验：c23 全部 23 个方案全历史 5,251 条两端逐字节相同；改用确定性 XGBoost 前两端 xgb 方案有 118 条方向不同。
  curated 的 Logistic/Ridge/OLS 两端原生即一致，xgb 方案原生有 77 条方向不同。

## 6. 调度语义

| 项 | 规则 |
|---|---|
| 触发 | Mac3 `com.bond-factor-lab.super-factor`、ECS `bond-factor-lab-super-factor.timer`，每日 09:10、18:40 Asia/Shanghai；周日与每月 16 日另加 23:40 |
| 周收、月中收截止时刻 | 与生产对齐：周收该周周日 23:15、月中收 16 日 23:15（见[预测语义](PREDICTION_SEMANTICS.md)）。sf 行与 c23/curated 触发日只在快照 generation 发布于截止时刻之后才写入，此前的运行暂缓这些行且不记 sf 构建键；正常由 23:40 那次在 23:15 刷新后的快照上发布 |
| 时区 | 宿主时钟按 Asia/Shanghai；`run` 默认快照日期为上海时区当天 |
| 输入门禁 | 当天 ready snapshot 未发布即退出 75，不写库、不代建快照 |
| 漏触发 | `Persistent=false` / launchd 不补触发；下一次触发按"已发布最新 feature_date 之后"自动补齐，18:40 兼作当日补跑 |
| 失败恢复 | 任一步失败整批不写库并以非零退出；修复后手工执行一次 `run` 或等待下次触发。补漏与自然运行同一入口，不需要另行补缺工具 |
| 并发 | runner 锁拒绝第二个实例（退出 73） |
| 空跑 | sf 记录上次成功构建时的快照最新日期、登记方案集合与清单摘要（`<artifacts>/super_factor/sf_last_build.json`），三者都未变时跳过 265 因子构建（报告 `skipped_no_new_data`）；c23/curated 没有新触发日时本就不构建 |

## 7. 两端一致

ECS 与 Mac3 各自运行、各自写本机库，不复制结果。判据是**方案实际用到的输入相同**，而不是整份 DataBridge 快照相同：

- 各批次实际输入：sf 为因子面板（`factors/`）与训练标签（`labels/`）；c23 为 1,725 因子与标签矩阵（`factors/*.npz`，标签在矩阵内）；
  curated 为快照的 `input_projection` 列。runner 逐文件取内容摘要（`.gz` 按解压后内容、`.npz` 按数组内容计，与压缩库版本和
  打包时间无关），合成批次级 `input_digest`，写入本次每条预测的 `extra.input_digest`，并在运行报告与 `replay` 的 `summary.json`
  中给出逐文件摘要。
- 同一 release、同一计算环境、确定性数值运行时与确定性 XGBoost 下，两端 `input_digest` 相同时预测方向应一致：因子层逐位相同，
  XGBoost 逐位相同，sklearn 模型两端分数差约 1e-13，2026-12-11/12 全历史 0 差异。`input_digest` 不同时用逐文件摘要定位差异，再回溯到快照中方案依赖的字段。
- 整份快照的 `business_digest` 可能因方案不用的字段而不同（例如 2026-12-11 ECS 缺 11-17 的 10 个中债曲线值、RSI/MACD 衍生指标末位舍入差异），
  这类差异不影响判据。sf 的 265 个因子只依赖 21 个字段：1Y/3Y/5Y/10Y 活跃券收益率与 5Y 成交量、DR007 开高低收、
  衍生利差 `90000007`（AAA 企业债 1Y − 国债 1Y）及由收益率在引擎内派生的曲线特征。
- 核验时按业务键逐行比较 `predicted_direction`；`input_digest` 相同而方向不同属于缺陷，须排查确定性运行时的覆盖范围；
  `input_digest` 不同须先定位输入差异，不得以"架构差异"结论放行。
- **每日自动比对**：Mac3 `com.bond-factor-lab.super-factor-parity`（09:45、19:15）运行 `scripts/compare_super_factor_ends.py`，经各端 current release 的 `scripts/export_super_factor_rows.py` 只读导出全表，按业务键逐行比较并比较各批次最近一次 `input_digest`、读取两端定时任务结果，追加到 Mac3 `runtime/logs/super_factor_parity.jsonl`；不一致以退出码 1 记录。按用户要求只记日志，不另行通知。

## 8. 接入、修订与下线

接入新的超级因子方案（首批 74 个：sf 15、c23 23、curated 36）：

1. 交付代码按运行期追踪结果放入 `super_factor/deliveries/<name>/`，生成 `SHA256SUMS`，并在清单登记批次与方案；
2. 检查 scheme_id 与预测范围不与两端现有方案冲突；
3. **历史验证**：同一 release 预安装到两端，各执行一次 `replay`，两端 `input_digest` 相同且方向逐行一致；
   与既有来源（如 demo 库）的差异必须逐条可解释；
4. 用户批准后：两端执行 migration（首次）、晋级 release、`register`、按授权导入既有历史、安装并加载定时模板；
5. **每日观察**：上线后连续 3 个交易日两端新产出逐行一致。

修订（交付字节或方案逻辑变化）使用新的 base_scheme_id/冻结 ID 作为新方案接入，不改写已发布预测；下线把 Registry 改为 paused/archived，
runner 只运行 active 方案。所有接入、修订和下线都须用户批准。
