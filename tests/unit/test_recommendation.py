import pytest

import sglang_capacity_advisor.capacity.recommendation as recommendation
from sglang_capacity_advisor.analysis.metrics import selector_query
from sglang_capacity_advisor.capacity.recommendation import make_recommendation


@pytest.fixture
def recommendation_cfg():
    # make_recommendation 通过模块级 cfg 读取部署与容量配置（capacity/recommendation.py 里 cfg 变量）。
    # 这里把手工构造的配置字典作为被测函数的输入提供给它：取值参照 config/config.yaml
    # 的 deployment 与 capacity 段（1 个实例、TP=2、每副本 2 卡、扩缩单位与副本上限），
    # 被测函数本身不被替换、不使用 mock，用例结束后恢复原 cfg
    original = recommendation.cfg
    test_cfg = {
        "deployment": {"instances": 1, "gpus": 2, "tensor_parallel_size": 2},
        "capacity": {
            "safe_generation_tokens_per_second_per_tp2_replica": 500.0,
            "scale_out_unit": "one complete TP=2 model replica (2 GPUs)",
            "max_recommended_additional_replicas": 3,
        },
    }
    recommendation.cfg = test_cfg
    yield test_cfg
    recommendation.cfg = original


def test_selector_query_replaces_placeholder():
    # 配置里的表达式带 {job="sglang"} 占位，注入 selector 后成为完整 job 过滤条件
    expr = 'max(sglang:num_queue_reqs{job="sglang"})'
    selector = '{job="sglang", instance="10.0.0.10:30000"}'
    assert selector_query(expr, selector) == 'max(sglang:num_queue_reqs{job="sglang", instance="10.0.0.10:30000"})'


def test_selector_query_expr_without_placeholder_unchanged():
    # 表达式里没有 {job="sglang"} 占位时不做任何改写
    expr = 'max(DCGM_FI_DEV_GPU_UTIL)'
    assert selector_query(expr, '{job="sglang"}') == expr


def test_selector_query_empty_selector_removes_placeholder():
    # selector 为空字符串时实现会删除 {job="sglang"} 占位（等于取消 job 过滤）；
    # 此处记录实际行为，与需求措辞的差异见报告疑虑第 8 条
    expr = 'max(sglang:num_queue_reqs{job="sglang"})'
    assert selector_query(expr, "") == 'max(sglang:num_queue_reqs)'


def test_make_recommendation_scale_out_with_safe_tps(recommendation_cfg):
    # 已配置压测安全吞吐量 500 token/s，当前生成吞吐 1200：
    # 需要 1200/500 = 2.4 → 向上取整 3 个副本，每副本 2 卡 → 6 卡
    result = make_recommendation(
        {"status": "SCALE_OUT_RECOMMENDED", "current_status": "SCALE_OUT_RECOMMENDED"}, {"generation_throughput": 1200.0}
    )
    assert result["action"] == "CONSIDER_ADDING_COMPLETE_TP2_REPLICA"
    assert result["recommended_total_replicas"] == 3
    assert result["estimated_total_gpus"] == 6


def test_make_recommendation_replica_cap(recommendation_cfg):
    # 需求远超安全吞吐时副本数被 max_recommended_additional_replicas 约束为 1 + 3 = 4
    result = make_recommendation(
        {"status": "SCALE_OUT_RECOMMENDED", "current_status": "SCALE_OUT_RECOMMENDED"}, {"generation_throughput": 50000.0}
    )
    assert result["recommended_total_replicas"] == 4
    assert result["estimated_total_gpus"] == 8


def test_make_recommendation_no_safe_tps(recommendation_cfg):
    # 未配置压测安全吞吐量（config/config.yaml 的默认情形）：不得给出确定副本数，且必须说明原因
    recommendation_cfg["capacity"]["safe_generation_tokens_per_second_per_tp2_replica"] = None
    result = make_recommendation(
        {"status": "SCALE_OUT_RECOMMENDED", "current_status": "SCALE_OUT_RECOMMENDED"}, {"generation_throughput": 1200.0}
    )
    assert result["recommended_total_replicas"] is None
    assert result["estimated_total_gpus"] is None
    assert any("不输出确定扩容数量" in note for note in result["notes"])


def test_make_recommendation_no_throughput_metric(recommendation_cfg):
    # 有压测安全容量但当前生成吞吐指标缺失时同样不给出确定副本数
    result = make_recommendation(
        {"status": "SCALE_OUT_RECOMMENDED", "current_status": "SCALE_OUT_RECOMMENDED"}, {"generation_throughput": None}
    )
    assert result["recommended_total_replicas"] is None
    assert result["estimated_total_gpus"] is None
    assert any("不输出确定扩容数量" in note for note in result["notes"])


def test_make_recommendation_high_pressure(recommendation_cfg):
    # 高压状态只做排查与容量准备，不直接给扩容数量
    result = make_recommendation(
        {"status": "HIGH_PRESSURE", "current_status": "HIGH_PRESSURE"},
        {"generation_throughput": 1200.0},
    )
    assert result["action"] == "INVESTIGATE_AND_PREPARE_CAPACITY"
    assert result["recommended_total_replicas"] is None


def test_make_recommendation_insufficient_metrics(recommendation_cfg):
    # 指标缺失时先修遥测或补基线
    result = make_recommendation(
        {"status": "INSUFFICIENT_METRICS", "current_status": "INSUFFICIENT_METRICS"},
        {"generation_throughput": None},
    )
    assert result["action"] == "FIX_TELEMETRY_OR_COLLECT_BASELINE"


def test_make_recommendation_follows_current_status_not_raw_status(recommendation_cfg):
    # recommended_action 以状态机输出的 current_status 为准：单次分析原始判定是
    # SCALE_OUT_RECOMMENDED，但状态机最终状态还在观察，不给扩容数量
    result = make_recommendation(
        {"status": "SCALE_OUT_RECOMMENDED", "current_status": "WATCH"},
        {"generation_throughput": 1200.0},
    )
    assert result["action"] == "INVESTIGATE_AND_PREPARE_CAPACITY"
    assert result["recommended_total_replicas"] is None
    assert result["estimated_total_gpus"] is None


def test_make_recommendation_scale_out_from_current_status(recommendation_cfg):
    # 单次分析原始判定只是 WATCH，状态机最终状态已是 SCALE_OUT_RECOMMENDED，照常给出扩容建议
    result = make_recommendation(
        {"status": "WATCH", "current_status": "SCALE_OUT_RECOMMENDED"},
        {"generation_throughput": 1200.0},
    )
    assert result["action"] == "CONSIDER_ADDING_COMPLETE_TP2_REPLICA"
    assert result["recommended_total_replicas"] == 3
    assert result["estimated_total_gpus"] == 6


def test_make_recommendation_emergency_from_current_status(recommendation_cfg):
    # 状态机最终状态是 EMERGENCY 时同样进入扩容建议分支
    result = make_recommendation(
        {"status": "HIGH_PRESSURE", "current_status": "EMERGENCY"},
        {"generation_throughput": 1200.0},
    )
    assert result["action"] == "CONSIDER_ADDING_COMPLETE_TP2_REPLICA"
    assert result["recommended_total_replicas"] == 3
