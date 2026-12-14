from sglang_capacity_advisor.analysis.prom_client import PrometheusClient


def test_scalar_empty_result_returns_none():
    # 查询没有返回序列时拿不到标量
    assert PrometheusClient.scalar([]) is None


def test_scalar_single_series():
    # 单序列直接取值；value 结构是 [unix 时间戳, 字符串值]
    result = [{"value": [1767600000, "1.5"]}]
    assert PrometheusClient.scalar(result) == 1.5


def test_scalar_multiple_series_takes_max():
    # 多序列按保守策略取最大值
    result = [
        {"value": [1767600000, "2"]},
        {"value": [1767600000, "5"]},
        {"value": [1767600000, "3"]},
    ]
    assert PrometheusClient.scalar(result) == 5.0


def test_scalar_skips_nan_and_inf():
    # NaN 与 ±Inf 都不是有限值，跳过后取剩余有效值的最大值
    result = [
        {"value": [1767600000, "NaN"]},
        {"value": [1767600000, "+Inf"]},
        {"value": [1767600000, "-Inf"]},
        {"value": [1767600000, "7"]},
    ]
    assert PrometheusClient.scalar(result) == 7.0


def test_scalar_all_non_finite_returns_none():
    # 全部样本都不是有限值时返回 None
    result = [{"value": [1767600000, "NaN"]}, {"value": [1767600000, "+Inf"]}]
    assert PrometheusClient.scalar(result) is None


def test_range_points_normal_values():
    # 区间查询的每个序列带 values 列表，元素是 [时间戳, 字符串值]
    result = [{"values": [[1767600000, "1.5"], [1767600300, "2.5"]]}]
    assert PrometheusClient.range_points(result) == [(1767600000.0, 1.5), (1767600300.0, 2.5)]


def test_range_points_skips_nan_and_inf():
    # 非有限值样本跳过，只保留有效时间点
    result = [{"values": [[1767600000, "NaN"], [1767600300, "+Inf"], [1767600600, "3"]]}]
    assert PrometheusClient.range_points(result) == [(1767600600.0, 3.0)]


def test_range_points_empty_result():
    # 空返回没有任何时间点
    assert PrometheusClient.range_points([]) == []
