from sglang_capacity_advisor.analysis.analyzer import metric_score, percentile, ratio_score


def test_percentile_empty_list_returns_none():
    # 空列表没有任何样本，返回 None 表示算不出分位数
    assert percentile([], 0.5) is None


def test_percentile_single_element():
    # 单元素列表的任何分位数就是该元素本身
    assert percentile([5.0], 0.5) == 5.0
    assert percentile([5.0], 0.0) == 5.0
    assert percentile([5.0], 1.0) == 5.0


def test_percentile_two_elements_median():
    # 双元素取 50% 分位落在两点正中间，插值结果是两者平均值
    assert percentile([1.0, 3.0], 0.5) == 2.0


def test_percentile_odd_length():
    # 奇数长度取 50% 分位恰好落在样本点上
    assert percentile([3.0, 1.0, 2.0], 0.5) == 2.0


def test_percentile_even_length():
    # 偶数长度取 50% 分位落在中间两个样本之间，插值 0.5 倍
    assert percentile([4.0, 1.0, 3.0, 2.0], 0.5) == 2.5


def test_percentile_p0_returns_min():
    # p=0 对应 0% 分位，返回最小样本
    assert percentile([3.0, 1.0, 2.0], 0.0) == 1.0


def test_percentile_p100_returns_max():
    # p=1 对应 100% 分位，返回最大样本；参数按 0~1 比例传入，analyze 调用处传的就是 0.50/0.90
    assert percentile([3.0, 1.0, 2.0], 1.0) == 3.0


def test_percentile_filters_non_finite_samples():
    # None 与 NaN/Inf 样本被过滤，只用有限值参与计算
    assert percentile([None, float("nan"), float("inf"), 2.0], 0.5) == 2.0


def test_metric_score_value_none():
    # 指标缺失时无法打分
    assert metric_score(None, 1.0, 3.0, 10.0) is None


def test_metric_score_below_watch():
    # 低于 watch 阈值得 0 分
    assert metric_score(0.5, 1.0, 3.0, 10.0) == 0.0


def test_metric_score_equals_watch():
    # 恰好等于 watch 阈值按未超阈值处理
    assert metric_score(1.0, 1.0, 3.0, 10.0) == 0.0


def test_metric_score_between_watch_and_high():
    # watch 与 high 之间线性打分，满程 35 分；2.0 位于正中间得 17.5 分
    assert metric_score(2.0, 1.0, 3.0, 10.0) == 17.5


def test_metric_score_equals_high():
    # 恰好等于 high 阈值得 35 分
    assert metric_score(3.0, 1.0, 3.0, 10.0) == 35.0


def test_metric_score_between_high_and_critical():
    # high 与 critical 之间线性打分，从 35 分到 75 分；6.5 位于正中间得 55 分
    assert metric_score(6.5, 1.0, 3.0, 10.0) == 55.0


def test_metric_score_equals_critical():
    # 恰好等于 critical 阈值得 75 分
    assert metric_score(10.0, 1.0, 3.0, 10.0) == 75.0


def test_metric_score_above_critical_uncapped():
    # 超过 critical 后从 75 分继续线性上升，12.0 得 80 分
    assert metric_score(12.0, 1.0, 3.0, 10.0) == 80.0


def test_metric_score_above_critical_capped():
    # 超过 critical 较多时分数封顶 100 分
    assert metric_score(30.0, 1.0, 3.0, 10.0) == 100.0


def test_ratio_score_value_none():
    # 当前值缺失时不打分
    assert ratio_score(None, 100.0) is None


def test_ratio_score_target_none():
    # 没有学习阈值（target 为 None）时不打分
    assert ratio_score(130.0, None) is None


def test_ratio_score_target_zero():
    # target 为 0 属于无效目标，返回 None
    assert ratio_score(130.0, 0.0) is None


def test_ratio_score_normal_multiple():
    # 倍数 1.3 恰好落在阈值高点，得 35 分
    assert ratio_score(130.0, 100.0) == 35.0


def test_ratio_score_high_multiple():
    # 倍数 2.0 恰好落在 critical 点，得 75 分
    assert ratio_score(200.0, 100.0) == 75.0
