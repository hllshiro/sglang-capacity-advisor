from __future__ import annotations
from datetime import datetime, timedelta, time
from zoneinfo import ZoneInfo
from statistics import median
from typing import Any
import math

def percentile(values: list[float], p: float) -> float | None:
    vals = sorted(v for v in values if v is not None and math.isfinite(v))
    if not vals:
        return None
    if len(vals) == 1:
        return vals[0]
    pos = (len(vals) - 1) * p
    lo, hi = math.floor(pos), math.ceil(pos)
    if lo == hi:
        return vals[lo]
    return vals[lo] * (hi - pos) + vals[hi] * (pos - lo)

def in_working_window(ts: float, schedule: dict, tz: ZoneInfo) -> bool:
    dt = datetime.fromtimestamp(ts, tz)
    if dt.weekday() not in schedule["working_days"]:
        return False
    if dt.date().isoformat() in set(schedule.get("holidays", [])):
        return False
    start = time.fromisoformat(schedule["start"])
    end = time.fromisoformat(schedule["end"])
    return start <= dt.timetz().replace(tzinfo=None) < end

def collect_same_slot(points: list[tuple[float, float]], now: datetime,
                      schedule: dict, baseline_cfg: dict) -> tuple[list[float], set[str]]:
    tz = now.tzinfo
    window = int(baseline_cfg["match_window_minutes"])
    vals, days = [], set()
    for ts, value in points:
        dt = datetime.fromtimestamp(ts, tz)
        if dt.weekday() != now.weekday():
            continue
        if dt.date().isoformat() in set(schedule.get("holidays", [])):
            continue
        if abs((dt.hour * 60 + dt.minute) -
               (now.hour * 60 + now.minute)) > window:
            continue
        if not in_working_window(ts, schedule, ZoneInfo(schedule["timezone"])):
            continue
        vals.append(value)
        days.add(dt.date().isoformat())
    return vals, days

def metric_score(value: float | None, watch: float, high: float,
                 critical: float) -> float | None:
    if value is None:
        return None
    if value <= watch:
        return 0.0
    if value <= high:
        return 35.0 * (value - watch) / max(high - watch, 1e-9)
    if value <= critical:
        return 35.0 + 40.0 * (value - high) / max(critical - high, 1e-9)
    return min(100.0, 75.0 + 25.0 * (value - critical) / max(critical, 1e-9))

def ratio_score(value: float | None, target: float | None) -> float | None:
    if value is None or target is None or target <= 0:
        return None
    ratio = value / target
    return metric_score(ratio, 1.0, 1.3, 2.0)

def analyze(current: dict[str, float | None], histories: dict[str, list[tuple[float, float]]],
            cfg: dict, now: datetime) -> dict[str, Any]:
    schedule = cfg["schedule"]
    tz = ZoneInfo(schedule["timezone"])
    base_cfg = cfg["baseline"]
    baseline = {}
    baseline_days = {}
    for key, points in histories.items():
        values, days = collect_same_slot(points, now, schedule, base_cfg)
        baseline[key] = {
            "count": len(values),
            "distinct_days": len(days),
            "p50": percentile(values, 0.50),
            "p90": percentile(values, 0.90),
        }
        baseline_days[key] = sorted(days)

    enough = (
        baseline.get("ttft_p95", {}).get("count", 0) >= base_cfg["min_samples"]
        and baseline.get("ttft_p95", {}).get("distinct_days", 0) >= base_cfg["min_distinct_days"]
        and baseline.get("tpot_p95", {}).get("count", 0) >= base_cfg["min_samples"]
        and baseline.get("tpot_p95", {}).get("distinct_days", 0) >= base_cfg["min_distinct_days"]
    )

    multiplier = float(base_cfg["learned_slo_multiplier"])
    learned_ttft = (baseline["ttft_p95"]["p90"] * multiplier
                    if enough and baseline["ttft_p95"]["p90"] else None)
    learned_tpot = (baseline["tpot_p95"]["p90"] * multiplier
                    if enough and baseline["tpot_p95"]["p90"] else None)

    th = cfg["thresholds"]
    component_scores = {
        "queue": metric_score(current.get("queue"), th["queue"]["watch"],
                              th["queue"]["high"], th["queue"]["critical"]),
        "ttft": ratio_score(current.get("ttft_p95"), learned_ttft),
        "tpot": ratio_score(current.get("tpot_p95"), learned_tpot),
        "gpu": metric_score(current.get("gpu_util_max"),
                            th["gpu_util_percent"]["watch"],
                            th["gpu_util_percent"]["high"],
                            th["gpu_util_percent"]["critical"]),
        "kv": metric_score(current.get("kv_usage"),
                           th["kv_cache_fraction"]["watch"],
                           th["kv_cache_fraction"]["high"],
                           th["kv_cache_fraction"]["critical"]),
        "throughput": None,
        "running": None,
    }

    queue = current.get("queue")

    # Running concurrency is contextual, not intrinsically bad. It receives
    # points only when the queue is non-zero.
    if queue is not None and queue > 0 and current.get("running") is not None:
        component_scores["running"] = min(100.0, current["running"] * 5.0)

    # Throughput saturation signal: queue exists, but current throughput is
    # below 80% of same-slot historical median.
    btp = baseline.get("generation_throughput", {}).get("p50")
    gt = current.get("generation_throughput")
    if queue is not None and queue > 0 and btp and btp > 0 and gt is not None:
        component_scores["throughput"] = metric_score(
            max(0.0, 1.0 - gt / btp), 0.0, 0.2, 0.5
        )

    weights = cfg["weights"]
    available = [(weights[k], v) for k, v in component_scores.items()
                 if v is not None and weights.get(k, 0) > 0]
    score = (sum(w * v for w, v in available) / sum(w for w, _ in available)
             if available else None)

    reasons = []
    if queue is not None and queue >= th["queue"]["high"]:
        reasons.append(f"等待队列为 {queue:.0f}，达到高压阈值")
    if queue is not None and queue >= th["emergency_queue"]:
        reasons.append("等待队列达到紧急阈值")
    if learned_ttft and current.get("ttft_p95") is not None and current["ttft_p95"] > learned_ttft:
        reasons.append("TTFT P95 超过历史同期学习阈值")
    if learned_tpot and current.get("tpot_p95") is not None and current["tpot_p95"] > learned_tpot:
        reasons.append("TPOT P95 超过历史同期学习阈值")
    if current.get("gpu_util_max") is not None and current["gpu_util_max"] >= th["gpu_util_percent"]["high"]:
        reasons.append("至少一张 GPU 的 SM 利用率达到高压阈值")
    if current.get("kv_usage") is not None and current["kv_usage"] >= th["kv_cache_fraction"]["high"]:
        reasons.append("KV/token 使用率达到高压阈值")
    if current.get("gpu_mem_used_bytes_max") and current.get("gpu_mem_total_bytes_max"):
        mem_ratio = current["gpu_mem_used_bytes_max"] / current["gpu_mem_total_bytes_max"]
        if mem_ratio >= 0.90:
            reasons.append(f"单卡显存使用率约 {mem_ratio:.0%}")

    # Fail closed on missing telemetry.
    core_missing = [k for k in ("queue", "ttft_p95", "tpot_p95", "gpu_util_max", "kv_usage")
                    if current.get(k) is None]
    if core_missing:
        status = "INSUFFICIENT_METRICS"
    elif score is None:
        status = "INSUFFICIENT_DATA"
    elif queue is not None and queue >= th["emergency_queue"] and (
        (learned_ttft and current.get("ttft_p95") is not None
         and current["ttft_p95"] > 2 * learned_ttft)
        or (current.get("gpu_util_max") is not None
            and current["gpu_util_max"] >= th["gpu_util_percent"]["critical"])
    ):
        status = "EMERGENCY"
    elif score >= 75:
        status = "SCALE_OUT_RECOMMENDED"
    elif score >= 50:
        status = "HIGH_PRESSURE"
    elif score >= 30:
        status = "WATCH"
    else:
        status = "NORMAL"

    if not enough:
        reasons.append("历史同期样本不足：暂不启用学习型 TTFT/TPOT 阈值")
    if not reasons:
        reasons.append("当前未发现明确的容量瓶颈信号")

    return {
        "status": status,
        "pressure_score": round(score, 1) if score is not None else None,
        "current_metrics": current,
        "baseline": baseline,
        "learned_provisional_targets": {
            "ttft_p95_seconds": learned_ttft,
            "tpot_p95_seconds": learned_tpot,
            "is_business_slo": False
        },
        "baseline_ready": enough,
        "component_scores": component_scores,
        "reasons": reasons,
        "baseline_sample_days": baseline_days,
    }
