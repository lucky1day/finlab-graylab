# 部署、发布与恢复

**文档状态**：`CURRENT`

本文维护部署期望配置、不可变 release、环境加载、数据库迁移及恢复流程。固定地址、SSH/转发、
生产路径和只读现场命令只在[双机部署与访问入口](../docs/operations/DEPLOYMENT_ACCESS.md)维护；
已核验版本及备份位置见[当前状态](../docs/CURRENT_STATUS.md)。

生产权限遵守[根规范](../AGENTS.md#开发与操作权限)；仓库模板不证明 installed/loaded。
自然 Writer、手工补缺和现场证据标准见[调度治理](../docs/architecture/PRODUCTION_SCHEDULING_GOVERNANCE.md)。

## 部署目标与一次性模板

| 部署目标 | 唯一自然控制面 | 期望模板 |
|---|---|---|
| `mac3-production` | `launchd_one_shot` | [`launchd/`](launchd/) |
| `aliyun-gray` | `systemd_one_shot` | [`systemd/`](systemd/) |

生产 one-shot 必须使用对应的 `BFL_DEPLOYMENT_TARGET` 与控制面组合；缺失或交叉配对在
DataBridge 配置、数据库连接和算法子进程之前失败。
[`scheme_deployment_matrix_v1.json`](scheme_deployment_matrix_v1.json) 是主机资格唯一清单：
未设目标的开发/Harness 发现全量，生产 discovery 校验矩阵完整覆盖 config 后过滤。
矩阵增删不自动建立、暂停或删除 Registry，仍须受控生命周期事务与读回。

两平台期望日历均使用 Asia/Shanghai：

| 职责 | Mac3 label 后缀 / ECS unit 后缀 | 期望日历 | 一次性入口 |
|---|---|---|---|
| DataBridge | `data-bridge-refresh` / `data-bridge` | 每日 06:30 | `scripts/refresh_data_bridge_current.py --publish` |
| 日频预测 | `daily-predictions` / `prediction-daily` | 工作日 07:03 | 对应宿主 prediction runner，`--cadence daily` |
| 周收预测 | `weekly-predictions` / `prediction-weekly` | 周日 23:15（与生产对齐） | `scripts/run_aligned_period_predictions.py --control-plane <launchd或systemd> --cadence weekly --refresh-start 23:15 --refresh-deadline 23:55` |
| 月中收预测 | `mid-month-predictions` / `prediction-mid-month` | 每月 16 日 23:15（与生产对齐，predict_date 记 15 日） | `scripts/run_aligned_period_predictions.py --control-plane <launchd或systemd> --cadence monthly --refresh-start 23:15 --refresh-deadline 23:55` |
| 周期均值（及 2026-12 前的月中收） | `monthly-predictions` / `prediction-monthly` | 每日 18:00 到期判断 | `scripts/run_close_predictions.py --control-plane <launchd或systemd> --refresh-start 18:00 --refresh-deadline 18:55` |
| Actuals | `actuals` / `actuals` | 每日 08:30、19:00、23:45 | `scheduler.actuals_runner` |
| 超级因子方案 | `super-factor` / `super-factor` | 每日 09:10、18:40；周日、16 日加 23:40 | `python -m scheduler.super_factor_runner run`（语义见[超级因子方案合同](../docs/architecture/SUPER_FACTOR_LAB.md#6-调度语义)） |
| 超级因子两端比对（只读，仅 Mac3） | `super-factor-parity` / — | 每日 09:45、19:15 | `scripts/compare_super_factor_ends.py`，结果写 `runtime/logs/super_factor_parity.jsonl` |

Mac3 label 前缀为 `com.bond-factor-lab.`，ECS 为 `bond-factor-lab-` 的 service/timer。
超级因子方案的 c23/curated 批次依赖本机构建的确定性 XGBoost 覆盖包：首次上线或 `super_factor/xgboost_portable/` 变化后，
在每台主机以服务环境执行一次 `python -m scheduler.super_factor_runner build-xgboost --cmake <cmake 路径>`（Mac3 需 Homebrew
`libomp`，与官方 XGBoost 包相同），产物在运行时 artifacts 的 `super_factor_xgboost/<源码摘要>/`，缺失时 runner 失败而不回退官方包。
所有 one-shot 使用 `bond_factor_lab_service`、绝对 cwd 和独立外置日志，不保存凭证。
Linux timer 的 `Persistent=false` 表示停机或禁用期间不补跑；错过的点按调度治理处理。
Backend 是独立常驻服务，只监听 loopback，不拥有自然预测写入权。

ECS 自然 DataBridge、daily、weekly、monthly service 的 `EnvironmentFile` 只允许依次读取
本机私有服务配置和 current 的 `.bfl-release.env`，不得加载共享 `manual-run.env`。
正式模板和 installed 环境不得声明 `BOND_DAILY_COORDINATOR_MODE`。
DataBridge 的 producer 标记及其权限边界见[调度治理](../docs/architecture/PRODUCTION_SCHEDULING_GOVERNANCE.md#唯一控制面与现场证明)。

## 不可变 release 与环境

### 构建、预安装和晋级

1. [`build_source_release.py`](../scripts/build_source_release.py) 只从 clean Git worktree 的当前 HEAD
   生成 deterministic archive、SHA-256 和 manifest v2。压缩前直接检查 Git archive 的实际成员，拒绝
   `.env`、私钥、高置信 token、数据库/日志/缓存/outputs/dist、安装期本机配置，以及未经批准的大文件、
   二进制或原始数据包。根目录 `.env.example` 是固定例外；`source_evidence/` 不再整体豁免，只允许
   [`source_evidence_release_allowlist_v1.json`](source_evidence_release_allowlist_v1.json) 中精确登记、
   摘要一致的三棵既有 source package 证据树，且仍执行凭据扫描。未来压缩原件须逐文件登记摘要与
   保留原因，并受 32 MiB 压缩体、64 MiB 展开量、4096 成员和两层嵌套限制；路径穿越、链接、加密包
   或内部凭据一律拒绝。
   manifest 仅包含 `schema_version`、`commit`、`root_prefix`、`archive.filename/sha256`，生产包不含 `.git`。
2. 目标机使用**候选 archive 同版本**的 [`install_source_release.py`](../scripts/install_source_release.py)，
   不能用旧 current 的安装器生成候选环境。显式提供 `--manifest`、`--archive`、
   `--expected-archive-sha256`、`--deploy-root`、`--runtime-root`；摘要须是另行核准值。
   安装器检查实际摘要同时匹配核准值与 manifest、archive pax commit 匹配 manifest，及 archive、
   解包目录和已安装目录的 source digest 一致。默认校验、隔离解包和预安装，不切换 current。
3. 从候选 release 完成各机自己的输入、schema、环境、方案及数据验收；ECS 通过后，Mac3 只能晋级
   同一份已验证 archive，不能从环境分支重建。两机 current 可在晋级期间暂时不同。
4. 切换前保存 current/previous、archive、安装记录、控制面和数据库/运行期基线，核对在途 Writer、
   下一触发窗口和恢复兼容性。在已获授权范围内以同版本安装器重新校验已预安装目录，再传
   `--activate --expected-current <精确旧提交>`。安装器不操作数据库、Registry、服务或入口网络。
5. 激活拒绝同 SHA 重试，避免覆盖 previous；revision intent 和 previous 先写，current 原子替换最后执行。
   返回后以 current 读回判定切换结果。需要服务刷新时单独执行已授权动作，核对进程实际 cwd、
   release 身份和健康，再完成数据、Dashboard/页面及调度验收；不能只看链接或刷新成功。

完整 pytest 应在隔离工作树或单独解包的测试副本中运行，测试依赖也独立放置；不得把可能生成
`outputs/` 的完整测试直接放在现用或待晋级的 immutable release 中。即使使用 `-B`，也只禁止
Python 字节码，并不禁止测试写入其他文件。被测试输出污染的未激活目录须整体隔离，再从原已核准
archive 重新预安装，不通过删除额外文件或补写安装记录放行。

Backend 交接时，短暂 HTTP 200 可能仍来自旧进程；先有界等待监听 PID 的实际 cwd 指向目标精确
release，再结合健康与资源读回判定。切换瞬间暂时没有 listener 应在此等待内处理，不以单次 PID
读取失败代替整个新进程的就绪结果。

**发布前实盘重放（Mac3 本机，可替代等待自然窗口）：** 候选 release 预安装后，用
[`scripts/replay_live_prediction.py`](../scripts/replay_live_prediction.py) 在一次性 MySQL 中载入生产数据副本，
以候选 release 的 `launchd_prediction_runner` 真实重跑某个已发生的日频预测日（如
`--predict-date <DataBridge current 的 refresh_date> --scheme-id t5_daily --scheme-id v8_daily_3y_t5`，预测日不等于当前数据日时直接拒绝；重放 W4 Native 方案加 `--with-source-tables`），并与生产当日结果逐条比对
（预测方向、特征日、预测日、exact、结果分区）；全部一致才通过，约 1 分钟。脚本只读生产库与 DataBridge current，
所有写入都在临时目录与一次性库内，结束自动清理。它不替代 ECS 的自然运行证据。

候选提交须先通过仓库四个独立必选任务：排除 MySQL marker 的 Python 公共合同、直接 Node 状态机、
MySQL 8.4 disposable 集成合同，以及 release 内容/clean commit 确定性构建。任务缺依赖、被 skip 或没有
实际执行均不构成绿色候选。公网正向验收使用 [`check_public_access.sh`](../scripts/check_public_access.sh)，
重复传入 `--scheme-id`，并只通过 owner-only `--session-file` 或继承的 `--session-fd` 提供会话；脚本会自动
发现首页全部同源静态引用，匿名 Dashboard 必须为 401，认证 Summary/Detail 委托公共 Dashboard Gate，
Cookie/token 不进入命令行值、日志或 Evidence。

任何导入 immutable release 项目模块的运维或审查命令必须显式 `python -B`；隔离模式为
`python -I -B`，因为 `-I` 忽略 `PYTHON*`，环境变量不能替代 `-B`。
仅导入标准库的 `scripts/run_launchd_release.py` 当前可用 `/usr/bin/python3 -I`；若以后引入项目模块，
须同步改为 `-I -B` 并重验。环境合同不完整或 source digest 不符的未激活目录整体隔离，不现场补写。

### 外置状态与启动环境

deploy/runtime root 必须是 operator 拥有的真实目录，不能 group/world writable；工具不自动修正权限。
`runtime_root` 必须是非根、仅含字母、数字及 `/._-` 的绝对 ASCII-safe 路径，非法形式在文件修改前拒绝。

安装器生成 release 内 `.bfl-release.env`，唯一维护：

- `BFL_RELEASE_COMMIT`、`BFL_RUNTIME_ROOT`；
- `NUMBA_CACHE_DIR=<runtime-root>/cache/native/<commit>/numba`；
- `MPLCONFIGDIR=<runtime-root>/cache/native/<commit>/matplotlib`。

不得在私有配置或 plist 重复覆盖这些变量。同一主机、runtime root、commit 的第三方 cache 可复用，
不同 commit 路径隔离；路径存在不证明内容可跨版本复用。DataBridge、输入 artifact 和 Blackbox
派生状态须按[输入合同](../docs/blackbox_v2/data_bridge_v1/README.md)及[状态操作](../docs/sop/BLACKBOX_V2_PLATFORM_ONBOARDING_V1.md#51-增量方案的显式预热重建)与[身份兼容和检查点恢复](../docs/sop/BLACKBOX_V2_PLATFORM_ONBOARDING_V1.md#52-状态身份兼容检查点与缺口恢复)核验，不能以第三方 cache 代替。
Blackbox frozen manifest 的 selector 对 Linux x86_64 使用 linux-64、Mac arm64 使用 osx-arm64，其他平台拒绝。

Mac3 launcher 从已经解析的精确 release 读取 `.bfl-release.env`，再唯一派生 runtime 下
`config/service.env`，最后 exec 服务环境入口。它拒绝 Git 工作区、非 `releases/<commit>` 目录、
commit/runtime/cache 漂移、外层同名覆盖及外置 `PYTHON*` 变量；配置目录须为用户拥有的真实 `0700`
目录，文件为同用户真实 `0400/0600` 普通文件。读取拒绝链接、替换竞态和超长配置；只接受唯一
`KEY=VALUE`，不执行 shell 展开，具体检查见 [Mac3 launcher](../scripts/run_launchd_release.py)。
生产目标缺少所需 release 环境时 fail-closed。

安装器创建 runtime 下 logs，模板日志不写开发目录。SSH tunnel 不执行项目代码，以用户主目录为 cwd；
其 key/user、cwd 和日志由本页漂移审计核对，不参与应用代码切换。

Stateful Blackbox 默认内存为 4 GiB，默认回测和冷重建期限为 7200 秒。经授权的单次执行可显式设置
`BFL_BLACKBOX_STATEFUL_MEMORY_LIMIT_BYTES`（不超过 16 GiB 的正整数字节数）及
`BFL_BLACKBOX_STATEFUL_TIMEOUT_SEC`（正整数秒）。实际内存受 Profile 内存限制，实际回测和冷重建期限受
Profile backtest 上限及更短调用期限限制；日常增量 predict 的期限不因离线时间覆盖扩大。
两变量只在父执行进程读取，不进入子进程，不改变算法输入、状态身份或业务键。
验收记录本次调用参数、Profile 上限和运行回执；实际内存值可从 prediction extra 的 `memory_limit_bytes` 回读。

Signal gap fill 按计划范围分锁（`signal-gap-fill-<scope>.lock`）：不同 predict_date 可以并行执行，
同一日期仍串行。并行前须确认各批 business key 与目标日期互不重叠。

补缺需要复用同一方案的增量 state 时，可把 `BFL_BACKFILL_STATE_ROOT` 指向独立 runtime 目录：
首个日期冷重建并把新 state 发布到该根，后续日期读取上一日 state、只计算增量并推进该根。
该根必须与生产 `blackbox-state` 分离；生产 state 仍只由正式调度推进。

### 生产方案名单维护

文件格式、匹配与失败语义以[Dashboard 合同](../docs/operations/PUBLIC_FACTOR_LAB_PERFORMANCE.md#生产方案标记)为准。
名单位于本机 runtime 的 `config/production_schemes.json`，不进入 release；首次启用为 `{}`。
后续非空名单由运维从当前 Dashboard 的 `schemes[].scheme_id` 确认，不由发布工具选择。

1. 准备完整候选 JSON；在已核验 current cwd、使用本机服务 Python，以纯结构校验预检候选文件：

   ```bash
   python -B - /absolute/path/to/candidate.json <<'PY_CHECK'
   import json
   import sys
   from pathlib import Path
   from backend.factor_lab_dashboard import validate_production_scheme_ids
   ids = validate_production_scheme_ids(json.loads(Path(sys.argv[1]).read_text(encoding="utf-8")))
   print(f"结构通过：{len(ids)} 个 ID；仍需本机 Registry 与页面验收")
   PY_CHECK
   ```

2. 结构失败保留当前文件。通过后将同一候选分发两机，各在本机配置目录准备临时普通文件；目录由服务用户拥有且为 `0700`，
   文件同用户拥有、`0600`，确认服务可读后同目录原子替换。先保留当前文件及摘要，以便恢复误选。
3. 读回两机完整文件 SHA-256 一致，使用正常登录刷新，核对 Summary 布尔值与候选名称旁的新增、移除、保留标记，
   并检查名单错误日志。本机未知 ID 会被忽略，不能只以结构预检通过认定名单生效。
4. 名单更新无需发布或重启；误选时完整替换正确名单，清空用 `{}` 或 `{"scheme_ids": []}`，不涉及数据库恢复。
   两端替换期间可能短暂不同，完成标准是两端文件一致且页面与名单相符。

### 手工 Harness 的目标环境绑定

SOP 中的 `python -B -m harness ...` 只展示操作参数，**不会自动加载目标机服务配置**。进入候选目录或激活 conda 也不等于已经绑定目标环境。执行手工回测、激活、补缺或项目数据库查询前，按操作所需能力准备并核验本次子进程；只读 identity 查询无需启动算法或准备算法输入。该环境核验也适用于手工 migration 和认证 CLI：

| 项目 | 来源与核验 |
|---|---|
| 源码与解释器 | cwd 为本次选定并核验的 `releases/<commit>` 实际目录（候选或 current 的真实指向），使用访问入口列出的本机服务 Python，显式 `-B`；不能从开发工作区导入项目 |
| release/runtime/cache | 使用该候选 `.bfl-release.env` 中的四个键，逐项核对提交、runtime root 和 cache 路径；不得混入旧 current 或另一机值 |
| 部署目标 | 显式使用访问入口中的本机 `BFL_DEPLOYMENT_TARGET`，否则开发/Harness discovery 可能发现全量方案 |
| 数据库 | `BFL_DATABASE_ENV_FILE` 显式指向访问入口列出的本机私有服务配置；若同时存在 `BOND_DB_*`，只能与文件同名值完全一致，否则配置构造直接失败；再通过本机只读 identity 核对实际数据库，只记录核验结论，不输出密码/DSN |
| 算法环境与输入 | 涉及算法执行或生命周期证据校验时，按选定 release 的 Runtime Profile/frozen manifest 核验解释器、依赖、输入 ready 身份；增量方案还核对[SOP 的 locale/环境身份](../docs/sop/BLACKBOX_V2_PLATFORM_ONBOARDING_V1.md#51-增量方案的显式预热重建) |

数据库读取行为以 [`shared.db_config`](../shared/db_config.py)为准：导入模块不读取仓库 `.env`、不修改
`os.environ`；`BFL_DATABASE_ENV_FILE` 只加载数据库键，且在本次调用中是权威来源，不能代替完整 release
或算法环境。文件与 ambient `BOND_DB_*` 的不同值默认拒绝；显式配置文件缺少的必填键也不从 ambient
补齐。未指定文件时才读取当前环境；用户、密码、主机和数据库名缺失或为空直接失败，空密码只允许调用方
显式选择。开发入口若使用 `.env`，必须在调用配置模块前显式加载。上述核验未通过时，不执行持久化命令。

自然调度的 EnvironmentFile 和 Mac3 launcher 按上文加载环境，但不因此自动覆盖手工 Harness；手工调用也不能靠设置自然控制面标记冒充真实触发。不使用 shell `source` 执行私有配置，不打印整个环境。手工入口是 release 内的 [`scripts/release_ops.py`](../scripts/release_ops.py)：在目标机的 `releases/<commit>` 目录里用本机服务 Python 以 `-B` 运行（不加 `-I`），按平台绑定 `BFL_DEPLOYMENT_TARGET`、解释器与 conda、数据库配置文件路径，并读取该 release 经核验的 `.bfl-release.env`；外部 `PYTHONPATH/PYTHONHOME` 直接拒绝，不设置自然控制面标记，不读取或打印凭据。

```bash
cd <deploy_root>/releases/<commit>
python -B scripts/release_ops.py harness -- gate backtest --scheme-id X --predict-date D --persist   # 任意 Harness 子命令
python -B scripts/release_ops.py probe refresh-date                                                      # DataBridge current 的数据日
python -B scripts/release_ops.py probe facts --scheme-id X --since YYYY-MM-DD                           # 只读读回预测事实与 run
python -B scripts/release_ops.py probe dashboard-digest --out /tmp/dash.json                            # Dashboard 摘要哈希，新旧 release 同时刻比较
```

`dashboard-digest` 用于证明展示结果不变：在同一时刻、同一生产库上对新旧 release 各运行一次，哈希必须一致；不同时刻的输出因新事实写入而不同，不能比较。

## 标准迭代流程（开发机）

日常发布用 [`scripts/promote.py`](../scripts/promote.py) 串起已验证的步骤；它不新增机制，只把窗口保护、围栏参数和读回检查固定下来。
所有会改变主机状态的子命令都先检查调度窗口（任一触发点前 10 分钟到后 60 分钟内拒绝，`--force` 须有明确授权）。

| 步骤 | 命令 | 说明 |
|---|---|---|
| 提交并跑测试 | `pytest -m "not mysql_integration"`、`node --test tests/frontend_*.test.js` | 发布来自干净的 `HEAD` |
| 窗口与现状 | `promote.py window` / `promote.py status` | 两端 current/previous、健康码、Backend cwd、最近一次自然运行结果 |
| 构建 | `promote.py build` | 确定性 archive 缓存在 `~/.cache/bfl-releases/<commit>/` |
| 预装 | `promote.py preinstall --host all` | 不切换 current |
| 验证 | `promote.py validate` | Mac3 上用候选 release 真实重放当日预测，并与当前 release 同时刻比较 Dashboard 摘要，全部一致才通过 |
| 切换 | `promote.py activate --host ecs`，再 `--host mac3` | `--expected-current` 围栏，重启 Backend，读回 cwd 与四个健康码；候选带待执行迁移时必须加 `--migrate`（先备份全部平台表，再带库名与 server_uuid 围栏应用） |
| 清理 | `promote.py cleanup --host all --apply` | 只保留 current 与 previous |
| 观察 | `promote.py status` | 下一个自然窗口之后读回两端最近一次运行结果；自然运行证据以真实宿主时钟产生的 run 为准 |

回滚是 `promote.py activate --host <h> --commit <旧提交>`（旧 release 须已构建）；库 schema 领先于旧 release 时直接拒绝，
须先按迁移前备份还原平台表。含迁移的发布不能直接回滚，所以迁移与代码须在同一窗口内连续完成，并按 [数据库迁移](#数据库迁移) 做备份。

## 数据库迁移

[`migrations.runner`](../migrations/runner.py) 是唯一迁移实现，只接收 caller-supplied Engine，负责
manifest、基线建库、增量 apply、inspect 和可重跑 recovery；不承担环境变量、CLI 或授权解析。
[`scripts/apply_migrations.py`](../scripts/apply_migrations.py) 是生产/候选 schema 的唯一运维包装器，
不得直跑 migration SQL 或在其他层复制 runner 行为。

**基线加增量。** 历史 001..025 已压缩为 [`migrations/baseline/schema_025.sql`](../migrations/baseline/schema_025.sql)，
[release manifest](../migrations/release_manifest.json) 保留这 25 个旧文件的文件名与 sha256：

- 已有库的 `t_schema_migrations` 必须逐行等于这些身份且全部 APPLIED，才视为处于基线；之后只执行 026 起的增量迁移。
- 空库（不含任何基线表、无迁移历史）先执行基线，再以 `baseline_bootstrap=1` 登记 001..025。基线执行中断时，
  该库只含部分基线表且无历史，runner 会拒绝继续；删除这个新库后重建即可。
- 历史停在 025 之前、身份漂移或已有平台表却无历史的库一律拒绝。这类库须先用仍包含逐版本迁移的
  archived release 升级到 025，本 release 不再提供 001..025 的逐版本执行与恢复。

**命令。**

- `--apply` 必须同时显式提供 `--expected-database-name` 和 `--expected-server-uuid`。
- `--inspect-applying` 只读报告唯一 APPLYING 迁移、是否声明可重跑及状态摘要，可使用 named advisory lock；
  不执行 DDL/DML，不需要写入身份参数，也不接受 `--apply` 或 `--state-digest`。
- `--recover-applying` 只重跑首行带 `-- bfl-migration: rerunnable` 标记、且身份与 manifest 一致的 APPLYING 迁移；
  须同时提供 `--apply`、上述两个身份参数和先前只读 inspect 返回的 `--state-digest`。未声明可重跑的迁移中断后从备份恢复。
- CLI 在创建 Engine 前校验参数，并在首个写动作前精确比较 `DATABASE()` 与 `@@server_uuid`。
  UUID 只能取自只读 inspect/identity 查询；文档、提交和示例不保存生产 UUID、DSN 或凭据。

执行前取得目标环境的明确授权，核对 manifest、当前 schema、在途任务、可恢复备份和 current/previous
兼容性；隔离 MySQL 测试通过不等于生产已迁移。失败或状态漂移时保留原始证据，先 inspect 再选择
recovery，不手工改迁移历史。新增迁移应尽量写成可重跑（每条 DDL 先查 information_schema），使中断后可经
`--recover-applying` 完成。

Migration [026](../migrations/026_retire_schedule_ledger_and_audit_tables.sql) 删除已无代码读写的 017 日调度账本
5 张表、`t_harness_runs`/`t_harness_gate_results`/`t_backtest_reproduction_checks` 与视图 `v_latest_backtest_run`，
并删除 `t_scheme_runs` 上对应的 9 个未用列及其外键、CHECK 和索引。生产执行前须导出这些表与列的备份；
执行后不得回滚到仍读写这些对象的 release。

025 已删除两张预测表的统一 confidence 列；不得回滚到仍依赖该列的 release。已执行批次的备份位置、
原始 JSON 精度保护与实际恢复限制只在[当前状态](../docs/CURRENT_STATUS.md)维护，恢复前必须读取；
备份与 immutable 原件不随文档清理删除。

## 回滚与认证部署

回滚同时评估 source、installed 控制面、数据库和外置 runtime；先隔离受影响 Writer，核对其已写事实、
exact、输入和可执行范围，再恢复兼容版本和调度。保留 previous、安装记录与回滚审计。
切 current/previous 不撤销业务写入，不能用整库恢复覆盖持续增长的事实；先在隔离库验证精确恢复集。

Backend 私有服务配置必须提供 `BFL_AUTH_TRUSTED_ORIGIN`，取值须精确匹配
[访问入口](../docs/operations/DEPLOYMENT_ACCESS.md#ecs-ssh-与临时本地转发)中的本部署目标 Origin，
不得写入 `.bfl-release.env` 或 one-shot 配置。管理员初始化/离线重置只走
[认证合同](../docs/architecture/AUTHENTICATION_AND_ACCOUNT_MANAGEMENT.md#初始管理员与离线恢复)。

认证恢复须保持[认证访问边界](../docs/architecture/AUTHENTICATION_AND_ACCOUNT_MANAGEMENT.md#api-与访问边界)。Mac3 的
[`bond-factor-lab-lockdown.conf`](nginx/bond-factor-lab-lockdown.conf) 是完整 replacement site，
与正常 site 互斥；对应用入口及子路径统一 503，未知路径 403。预安装与 `nginx -t` 不授权切换。
Nginx、tunnel、Clash 的独立故障处置与验收见[Dashboard 运行验收](../docs/operations/PUBLIC_FACTOR_LAB_PERFORMANCE.md#故障定位与恢复)。

## 只读配置漂移审计

运行方式及目标机路径见[访问入口的只读读回](../docs/operations/DEPLOYMENT_ACCESS.md#每次操作前的只读读回)。
[`audit_launchd_config_drift.py`](../scripts/audit_launchd_config_drift.py) 只比较仓库模板、installed plist 和
`launchctl print`，无启停或修改功能。报告仅含变量名、存在性、语义差异、启动/触发 hash，不输出凭据值。

除已核验的 SSH key/user 本机差异外，其余 argv、cwd、触发器、环境和日志漂移均失败；
环境审计同时检查本页的禁用变量及调度治理定义的 producer 标记。
私有 service.env 顶层校验一次；Backend/tunnel 须 running，七个任务日志均与外置 runtime 模板一致。
Backend与tunnel使用已核验的`cutover-candidate`模板，链路为Mac `8101` → 中继 `18101`；
模板中的SSH key/user仍须填入本机已授权值，其余差异不自动豁免。
退出 0 仅证明配置审计通过，不证明自然运行成功或授予生产操作权。
