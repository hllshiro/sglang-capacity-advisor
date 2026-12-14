from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from sglang_capacity_advisor.analysis.analyzer import analyze

TZ = ZoneInfo("Asia/Shanghai")
NOW = datetime(2026, 1, 5, 10, 0, tzinfo=TZ)  # 周一 10:00，落在工作日工作时间内


def build_histories(values: dict, days: int = 4, per_day: int = 3) -> dict:
    # 同槽历史样本：往前 weeks 个同一星期一的 10:00/10:05/10:10 各取一个样本，
    # 样本值固定为该指标的基线值，便于精确推算 P50/P90 与学习阈值。
    # 4 天 x 3 个样本 = 12 个样本，满足 min_samples=10 与 min_distinct_days=3
    histories = {}
    for key, value in values.items():
        points = []
        for week in range(1, days + 1):
            base = NOW - timedelta(weeks=week)
            for offset in range(per_day):
                dt = base + timedelta(minutes=5 * offset)
                points.append((dt.timestamp(), value))
        histories[key] = points
    return histories


def make_current(queue, ttft, tpot, gpu_util, kv_usage, generation_throughput, running):
    # 五个核心指标全部显式给出，避免误触 INSUFFICIENT_METRICS 分支；
    # 生成吞吐与并发数用于 throughput / running 两个分量
    return {
        "queue": queue,
        "ttft_p95": ttft,
        "tpot_p95": tpot,
        "gpu_util_max": gpu_util,
        "kv_usage": kv_usage,
        "generation_throughput": generation_throughput,
        "running": running,
    }


# 各状态用例共用的基线：TTFT P90=1.0、TPOT P90=0.1、生成吞吐 P50=1000，
# 学习阈值 = P90 × 1.30，即 TTFT 1.3、TPOT 0.13
BASE_HISTORIES = {"ttft_p95": 1.0, "tpot_p95": 0.1, "generation_throughput": 1000.0}


def test_analyze_normal(config):
    # 健康负载：队列为空、延迟不超过学习阈值、GPU 与 KV 都在 watch 以下 → 全部分量 0 分
    current = make_current(queue=0, ttft=1.3, tpot=0.13, gpu_util=45.0, kv_usage=0.40,
                           generation_throughput=1000.0, running=1)
    result = analyze(current, build_histories(BASE_HISTORIES), config, NOW)
    assert result["status"] == "NORMAL"
    assert result["pressure_score"] == 0.0


def test_analyze_watch(config):
    # 各分量都设计为 35 分：队列 =3（high）、延迟 =1.3 倍学习阈值、GPU =85（high）、
    # KV =0.85（high）、吞吐 =基线 80%（缺口 0.2）、并发 7（x5）→ 加权平均 35 分
    current = make_current(queue=3, ttft=1.69, tpot=0.169, gpu_util=85.0, kv_usage=0.85,
                           generation_throughput=800.0, running=7)
    result = analyze(current, build_histories(BASE_HISTORIES), config, NOW)
    assert result["status"] == "WATCH"
    assert result["pressure_score"] == 35.0


def test_analyze_high_pressure(config):
    # 分数设计为 55 分：队列 3、TPOT 1.3 倍、KV 0.85 各 35 分；
    # TTFT 2 倍、GPU 95、吞吐缺口 0.5、并发 15 各 75 分
    current = make_current(queue=3, ttft=2.6, tpot=0.169, gpu_util=95.0, kv_usage=0.85,
                           generation_throughput=500.0, running=15)
    result = analyze(current, build_histories(BASE_HISTORIES), config, NOW)
    assert result["status"] == "HIGH_PRESSURE"
    assert result["pressure_score"] == 55.0


def test_analyze_scale_out_recommended(config):
    # 七个分量全部 75 分：队列 10、延迟 2 倍学习阈值、GPU 95、KV 0.95、吞吐缺口 0.5、并发 15
    current = make_current(queue=10, ttft=2.6, tpot=0.26, gpu_util=95.0, kv_usage=0.95,
                           generation_throughput=500.0, running=15)
    result = analyze(current, build_histories(BASE_HISTORIES), config, NOW)
    assert result["status"] == "SCALE_OUT_RECOMMENDED"
    assert result["pressure_score"] == 75.0


def test_analyze_emergency_by_latency(config):
    # 紧急队列 25 ≥ 20，且 TTFT 达到学习阈值 3 倍（超过 2 倍）→ EMERGENCY，优先级高于分数档位
    current = make_current(queue=25, ttft=3.9, tpot=0.13, gpu_util=50.0, kv_usage=0.30,
                           generation_throughput=1000.0, running=2)
    result = analyze(current, build_histories(BASE_HISTORIES), config, NOW)
    assert result["status"] == "EMERGENCY"


def test_analyze_emergency_by_zero_learned_threshold(config):
    # 学习阈值为 0.0 时 EMERGENCY 判定必须用显式 None 判断：
    # 2 x 0.0 = 0.0，当前 TTFT 1.0 超过它且队列达到紧急阈值 → EMERGENCY
    current = make_current(queue=25, ttft=1.0, tpot=0.13, gpu_util=50.0, kv_usage=0.30,
                           generation_throughput=1000.0, running=2)
    result = analyze(current,
                     build_histories({"ttft_p95": 0.0, "tpot_p95": 0.1,
                                      "generation_throughput": 1000.0}),
                     config, NOW)
    assert result["status"] == "EMERGENCY"
    assert result["baseline_valid"] is True
    assert result["learned_provisional_targets"]["ttft_p95_seconds"] == 0.0


def test_analyze_emergency_by_gpu(config):
    # 紧急队列 20 恰好达到阈值，且 GPU 利用率 96 ≥ critical 95 → EMERGENCY
    current = make_current(queue=20, ttft=1.3, tpot=0.13, gpu_util=96.0, kv_usage=0.30,
                           generation_throughput=1000.0, running=2)
    result = analyze(current, build_histories(BASE_HISTORIES), config, NOW)
    assert result["status"] == "EMERGENCY"


@pytest.mark.parametrize("missing_key", ["queue", "ttft_p95", "tpot_p95", "gpu_util_max", "kv_usage"])
def test_analyze_insufficient_metrics(config, missing_key):
    # 五个核心指标任意一个缺失都必须判定 INSUFFICIENT_METRICS，不允许继续给出容量结论
    current = make_current(queue=3, ttft=1.3, tpot=0.13, gpu_util=80.0, kv_usage=0.80,
                           generation_throughput=1000.0, running=5)
    current[missing_key] = None
    result = analyze(current, build_histories(BASE_HISTORIES), config, NOW)
    assert result["status"] == "INSUFFICIENT_METRICS"


def test_analyze_insufficient_data(config):
    # 只给学习型延迟指标配置权重、又没有历史基线时，全部分量都算不出分数 → INSUFFICIENT_DATA
    config["weights"] = {"ttft": 1.0, "tpot": 1.0}
    current = make_current(queue=3, ttft=1.0, tpot=0.1, gpu_util=80.0, kv_usage=0.80,
                           generation_throughput=1000.0, running=5)
    result = analyze(current, {}, config, NOW)
    assert result["status"] == "INSUFFICIENT_DATA"
    assert result["pressure_score"] is None


def test_analyze_result_keys(config):
    # 返回结构键齐全，后续 API 层直接依赖这些键
    current = make_current(queue=0, ttft=1.3, tpot=0.13, gpu_util=45.0, kv_usage=0.40,
                           generation_throughput=1000.0, running=1)
    result = analyze(current, build_histories(BASE_HISTORIES), config, NOW)
    # 子集断言：十个必备键逐个确认存在，允许后续任务新增返回键
    assert {
        "status",
        "pressure_score",
        "current_metrics",
        "baseline",
        "learned_provisional_targets",
        "baseline_valid",
        "component_scores",
        "reasons",
        "baseline_sample_days",
        "baseline_filter_summary",
    } <= set(result)


def test_analyze_baseline_statistics(config):
    # 每个周一 3 个样本 0.8/1.0/1.2，共 12 个样本、4 个不同日期：
    # P50 落在两个 1.0 之间得 1.0，P90 在 1.2 上插值仍为 1.2；
    # 周二的样本与当前星期不匹配，用来验证没匹配上样本的指标基线为空
    histories = {"ttft_p95": [], "tpot_p95": [], "generation_throughput": []}
    for week in range(1, 5):
        base = NOW - timedelta(weeks=week)
        for offset, value in enumerate([0.8, 1.0, 1.2]):
            dt = base + timedelta(minutes=5 * offset)
            histories["ttft_p95"].append((dt.timestamp(), value))
            histories["tpot_p95"].append((dt.timestamp(), value / 10))
    histories["generation_throughput"].append(((NOW + timedelta(days=1)).timestamp(), 1000.0))

    current = make_current(queue=0, ttft=1.0, tpot=0.1, gpu_util=45.0, kv_usage=0.40,
                           generation_throughput=1000.0, running=1)
    result = analyze(current, histories, config, NOW)

    ttft_base = result["baseline"]["ttft_p95"]
    assert ttft_base["count"] == 12
    assert ttft_base["distinct_days"] == 4
    assert ttft_base["p50"] == pytest.approx(1.0)
    assert ttft_base["p90"] == pytest.approx(1.2)
    assert ttft_base["p95"] == pytest.approx(1.2)
    assert ttft_base["filtered_anomalous"] == 0
    assert ttft_base["filtered_high_pressure"] == 0
    assert ttft_base["earliest_sample"] == "2025-12-08T10:00:00+08:00"
    assert ttft_base["latest_sample"] == "2025-12-29T10:10:00+08:00"
    assert ttft_base["valid"] is True
    assert result["baseline_sample_days"]["ttft_p95"] == [
        "2025-12-08", "2025-12-15", "2025-12-22", "2025-12-29",
    ]
    throughput_base = result["baseline"]["generation_throughput"]
    assert throughput_base["count"] == 0
    assert throughput_base["distinct_days"] == 0
    assert throughput_base["p50"] is None
    assert throughput_base["p90"] is None
    assert throughput_base["p95"] is None
    assert throughput_base["filtered_anomalous"] == 0
    assert throughput_base["filtered_high_pressure"] == 0
    assert throughput_base["earliest_sample"] is None
    assert throughput_base["latest_sample"] is None
    assert throughput_base["valid"] is False

    summary = result["baseline_filter_summary"]
    assert summary["total_samples"] == 12
    assert summary["normal_samples"] == 12
    assert summary["filtered_counts"]["current_day"] == 0
    assert summary["filtered_counts"]["holidays"] == 0
    assert summary["filtered_counts"]["anomalous"] == 0
    assert summary["filtered_counts"]["high_pressure"] == 0
    assert summary["excluded_ranges"]["current_day"]["earliest_sample"] is None
    assert summary["excluded_ranges"]["current_day"]["latest_sample"] is None
    assert summary["excluded_ranges"]["holidays"]["earliest_sample"] is None
    assert summary["excluded_ranges"]["holidays"]["latest_sample"] is None
    assert summary["excluded_ranges"]["anomalous"]["earliest_sample"] is None
    assert summary["excluded_ranges"]["anomalous"]["latest_sample"] is None
    assert summary["excluded_ranges"]["high_pressure"]["earliest_sample"] is None
    assert summary["excluded_ranges"]["high_pressure"]["latest_sample"] is None


def test_analyze_learned_targets(config):
    # 基线充分时学习阈值 = P90 × learned_slo_multiplier（1.30），并明确标记不是业务 SLO
    current = make_current(queue=0, ttft=1.3, tpot=0.13, gpu_util=45.0, kv_usage=0.40,
                           generation_throughput=1000.0, running=1)
    result = analyze(current, build_histories(BASE_HISTORIES), config, NOW)
    assert result["baseline_valid"] is True
    assert result["learned_provisional_targets"]["ttft_p95_seconds"] == pytest.approx(1.3)
    assert result["learned_provisional_targets"]["tpot_p95_seconds"] == pytest.approx(0.13)
    assert result["learned_provisional_targets"]["is_business_slo"] is False


def test_analyze_learned_targets_zero_p90(config):
    # P90 为 0.0 时学习阈值必须等于 0.0，不允许用真值判断把它退化成 None
    current = make_current(queue=0, ttft=0.0, tpot=0.0, gpu_util=45.0, kv_usage=0.40,
                           generation_throughput=1000.0, running=1)
    result = analyze(current, build_histories(
        {"ttft_p95": 0.0, "tpot_p95": 0.0, "generation_throughput": 1000.0}), config, NOW)
    assert result["baseline_valid"] is True
    assert result["learned_provisional_targets"]["ttft_p95_seconds"] == 0.0
    assert result["learned_provisional_targets"]["tpot_p95_seconds"] == 0.0


def test_analyze_learned_threshold_reasons_at_zero_threshold(config):
    # 学习阈值为 0.0 时当前值超过阈值仍必须给出超阈值说明（真值判断缺陷的回归测试）
    current = make_current(queue=0, ttft=0.5, tpot=0.05, gpu_util=45.0, kv_usage=0.40,
                           generation_throughput=1000.0, running=1)
    result = analyze(current, build_histories(
        {"ttft_p95": 0.0, "tpot_p95": 0.0, "generation_throughput": 1000.0}), config, NOW)
    assert "TTFT P95 超过历史同期学习阈值" in result["reasons"]
    assert "TPOT P95 超过历史同期学习阈值" in result["reasons"]


def test_analyze_baseline_invalid_reasons(config):
    # 样本量与覆盖日期都不足时基线无效：不伪造学习阈值，learned_provisional_targets
    # 继续输出且标记非业务 SLO，reasons 写清历史基线不足、改用配置阈值、置信度降级
    current = make_current(queue=0, ttft=1.0, tpot=0.1, gpu_util=45.0, kv_usage=0.40,
                           generation_throughput=1000.0, running=1)
    result = analyze(current, build_histories(BASE_HISTORIES, days=2, per_day=2),
                     config, NOW)
    assert result["baseline_valid"] is False
    assert result["baseline"]["ttft_p95"]["valid"] is False
    assert result["baseline"]["tpot_p95"]["valid"] is False
    assert result["learned_provisional_targets"]["ttft_p95_seconds"] is None
    assert result["learned_provisional_targets"]["tpot_p95_seconds"] is None
    assert result["learned_provisional_targets"]["is_business_slo"] is False
    assert ("历史基线不足：暂不启用学习型 TTFT/TPOT 阈值，改用配置阈值判断，置信度降级"
            in result["reasons"])
