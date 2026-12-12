"""超级因子两端每日一致性比对（只读，Mac3 运行；合同见 docs/architecture/SUPER_FACTOR_LAB.md 第 7 节）。

分别在 Mac3 与 ECS 的 current release 中导出 t_super_factor_predictions，按业务键逐行比较
（predict_date、feature_date、predicted_direction），并比较两端最近一次运行写入的各批次 input_digest、
读取两端 super-factor 定时任务的最近结果。结果追加到 Mac3 运行时 logs/super_factor_parity.jsonl，
并打印一行摘要；不一致或任一端读取失败时以 1 退出（只记日志，不另行通知）。
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from promote import HOSTS, TZ, Host  # noqa: E402

EXPORT = "scripts/release_ops.py script export_super_factor_rows.py"
STATUS = {
    "ecs": "systemctl show bond-factor-lab-super-factor.service -p Result -p ExecMainStatus -p ExecMainStartTimestamp",
    "mac3": "launchctl print gui/501/com.bond-factor-lab.super-factor | grep -E 'last exit code|runs ='",
}
MAX_LISTED = 20


def export(host: Host) -> dict:
    output = host.sh(f"cd {host.cfg['root']}/current && {host.cfg['python']} -B {EXPORT}")
    return json.loads(output.splitlines()[-1])


def latest_digests(rows: list[list]) -> dict[str, dict[str, str]]:
    """每个批次（scheme_id 前缀）最近 run_date 写入的 input_digest。"""
    best: dict[str, tuple[str, str]] = {}
    for row in rows:
        digest, run_date = row[7], row[8]
        if not digest or not run_date:
            continue
        cohort = row[0].split("_", 1)[0]
        if run_date >= best.get(cohort, ("", ""))[0]:
            best[cohort] = (run_date, digest)
    return {cohort: {"run_date": run_date, "input_digest": digest} for cohort, (run_date, digest) in best.items()}


def compare(mac: dict, ecs: dict) -> dict:
    key = lambda row: tuple(row[:4])  # noqa: E731
    value = lambda row: tuple(row[4:7])  # noqa: E731
    a, b = {key(r): value(r) for r in mac["rows"]}, {key(r): value(r) for r in ecs["rows"]}
    only_mac, only_ecs = sorted(a.keys() - b.keys()), sorted(b.keys() - a.keys())
    differ = sorted(k for k in a.keys() & b.keys() if a[k] != b[k])
    digests = {"mac3": latest_digests(mac["rows"]), "ecs": latest_digests(ecs["rows"])}
    digest_mismatch = sorted(c for c in digests["mac3"].keys() | digests["ecs"].keys()
                             if digests["mac3"].get(c, {}).get("input_digest") != digests["ecs"].get(c, {}).get("input_digest"))
    return {
        "rows": {"mac3": len(a), "ecs": len(b)},
        "rows_by_cohort": {"mac3": dict(Counter(k[0].split("_", 1)[0] for k in a)),
                           "ecs": dict(Counter(k[0].split("_", 1)[0] for k in b))},
        "only_mac3": [list(k) for k in only_mac[:MAX_LISTED]], "only_mac3_count": len(only_mac),
        "only_ecs": [list(k) for k in only_ecs[:MAX_LISTED]], "only_ecs_count": len(only_ecs),
        "differ": [[*k, a[k], b[k]] for k in differ[:MAX_LISTED]], "differ_count": len(differ),
        "latest_input_digests": digests, "digest_mismatch_cohorts": digest_mismatch,
    }


def main() -> int:
    record: dict = {"checked_at": datetime.now(TZ).isoformat(timespec="seconds")}
    hosts = {name: Host(name) for name in ("mac3", "ecs")}
    try:
        exports = {name: export(host) for name, host in hosts.items()}
        record.update(compare(exports["mac3"], exports["ecs"]))
    except (SystemExit, ValueError, IndexError) as exc:  # Host.sh 失败以 SystemExit 报告
        record["error"] = str(exc)[-800:]
    record["job_status"] = {name: hosts[name].sh(STATUS[name], check=False) for name in hosts}
    ok = "error" not in record and not (record["only_mac3_count"] or record["only_ecs_count"]
                                        or record["differ_count"] or record["digest_mismatch_cohorts"])
    record["consistent"] = ok
    log = Path(HOSTS["mac3"]["runtime"]) / "logs" / "super_factor_parity.jsonl"
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    summary = {k: record.get(k) for k in ("checked_at", "consistent", "rows", "differ_count", "only_mac3_count",
                                           "only_ecs_count", "digest_mismatch_cohorts", "error")}
    print(json.dumps(summary, ensure_ascii=False))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
