from __future__ import annotations

from sglang_capacity_advisor.utils.config_loader import cfg

def make_recommendation(result: dict, metrics: dict) -> dict:
    deployment = cfg["deployment"]
    capacity_cfg = cfg["capacity"]
    # recommended_action 取状态机输出的最终状态 current_status
    status = result["current_status"]
    action = "OBSERVE"
    recommended_replicas = None
    required_gpus = None
    notes = []
    if status in ("SCALE_OUT_RECOMMENDED", "EMERGENCY"):
        action = "CONSIDER_ADDING_COMPLETE_TP2_REPLICA"
        notes.append(
            "当前是 1 个 TP=2 模型副本；优先评估增加一个完整 TP=2 副本。"
            "把现有 TP 从 2 随意改成 3 的做法不属于水平扩容。"
        )
        notes.append(
            "增加一个完整副本通常需要额外 2 张同规格 GPU，并需要请求路由/负载均衡支持。"
        )
        safe_tps = capacity_cfg.get("safe_generation_tokens_per_second_per_tp2_replica")
        if safe_tps and metrics.get("generation_throughput") is not None:
            demand = metrics["generation_throughput"]
            recommended_replicas = max(1, int((demand / safe_tps) + 0.999999))
            recommended_replicas = min(
                recommended_replicas,
                1 + int(capacity_cfg["max_recommended_additional_replicas"])
            )
            required_gpus = recommended_replicas * deployment["tensor_parallel_size"]
        else:
            notes.append(
                "尚未配置压测得到的单个 TP=2 副本安全吞吐量，因此不输出确定扩容数量。"
            )
    elif status in ("HIGH_PRESSURE", "WATCH"):
        action = "INVESTIGATE_AND_PREPARE_CAPACITY"
        notes.append("先确认队列、延迟、KV Cache 与 GPU 指标是否同时恶化，再决定扩容。")
    elif status in ("INSUFFICIENT_METRICS", "INSUFFICIENT_DATA"):
        action = "FIX_TELEMETRY_OR_COLLECT_BASELINE"
        notes.append("指标缺失或历史样本不足，不应据此执行扩容。")

    return {
        "action": action,
        "current_model_replicas": deployment["instances"],
        "current_gpus": deployment["gpus"],
        "scale_out_unit": capacity_cfg["scale_out_unit"],
        "recommended_total_replicas": recommended_replicas,
        "estimated_total_gpus": required_gpus,
        "notes": notes,
    }
