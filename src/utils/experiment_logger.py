"""
实验数据记录 - JSONL 结构化指标采集
对应开题方案 3.2.3「动态交互评估与基准验证」：
每轮迭代记录：构建结果 / 交互用例通过情况 / 可用率 / 故障类型分布 / 迭代轮次 / 耗时，
用于后续统计交互功能可用率、平均迭代轮次、故障类型分布等指标。
"""

import os
import json
import time
from typing import Optional


class ExperimentLogger:
    """JSONL 实验日志：一行一条事件，方便 pandas 解析分析"""

    def __init__(self, log_dir: str, session_id: str, meta: Optional[dict] = None):
        os.makedirs(log_dir, exist_ok=True)
        self.path = os.path.join(log_dir, "experiments.jsonl")
        self.session_id = session_id
        self.t0 = time.time()
        if meta:
            self.log("session_start", **meta)

    def log(self, event: str, **fields) -> None:
        record = {
            "session_id": self.session_id,
            "event": event,
            "t": round(time.time() - self.t0, 1),
        }
        record.update(fields)
        try:
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(json.dumps(record, ensure_ascii=False) + "\n")
        except Exception:
            pass

    def log_build(self, iteration: int, success: bool, error: str = "") -> None:
        self.log("build", iteration=iteration, success=success,
                 error=error[:300])

    def log_interaction(self, iteration: int, result_dict: dict,
                        duration: float = 0.0, full: bool = True,
                        phase: str = "verify") -> None:
        """记录一轮交互检测结果（InteractionVerifyResult.to_dict()）

        Args:
            duration: 本轮检测耗时（秒），用于统计闭环时间成本
            full: True=全量验证，False=增量重验（只跑上轮失败用例）
            phase: verify=常规轮次，regression=增量收敛后的全量回归
        """
        reports = result_dict.get("reports", [])
        fault_types, attributions = {}, {}
        for r in reports:
            ft = r.get("fault_type", "unknown")
            fault_types[ft] = fault_types.get(ft, 0) + 1
            a = r.get("attribution") or "unattributed"
            attributions[a] = attributions.get(a, 0) + 1
        self.log(
            "interaction_verify",
            iteration=iteration,
            total=result_dict.get("total", 0),
            passed=result_dict.get("passed", 0),
            failed=result_dict.get("failed", 0),
            availability_rate=result_dict.get("availability_rate", 0.0),
            skipped=result_dict.get("skipped", False),
            soft_passed=result_dict.get("soft_passed", 0),
            fault_type_distribution=fault_types,
            attribution_distribution=attributions,
            # 假阳性故障占比指标的数据源（置信度门控过滤的 flaky 数）
            false_positives_dropped=result_dict.get("false_positive_count",
                len(result_dict.get("flaky_cases", []))),
            # —— 成本指标：每轮耗时 / 全量 or 增量 / 复测触发次数 ——
            duration=round(duration, 1),
            full=full,
            phase=phase,
            executed=len(result_dict.get("executed_ids", []) or []),
            retest_triggered=result_dict.get("retest_triggered", 0),
        )

    def log_iteration(self, iteration: int, fixed_files: list,
                      token_hint: str = "") -> None:
        self.log("iteration", iteration=iteration,
                 fixed_files=[f[0] if isinstance(f, (tuple, list)) else str(f)
                              for f in (fixed_files or [])])

    def log_finish(self, final: dict) -> None:
        total_time = round(time.time() - self.t0, 1)
        self.log("session_finish", total_time=total_time, **final)
