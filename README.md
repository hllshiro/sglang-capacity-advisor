# SGLang Capacity Advisor

针对单个 SGLang TP=2 模型实例（2 x NVIDIA RTX 5000 Ada）的容量分析服务。
读取 Prometheus，不修改 SGLang，不自动扩容。

## 1. 前置条件

- SGLang 启动参数包含 `--enable-metrics`
- Prometheus 已抓取 SGLang `/metrics`
- GPU 指标由 NVIDIA DCGM Exporter 暴露（推荐）
- Python 3.11+

SGLang 示例：
```bash
python -m sglang.launch_server \
  --model-path /path/to/model \
  --tp-size 2 \
  --port 30000 \
  --enable-metrics
```

如需 MFU 估算指标，再加 `--enable-mfu-metrics`。

## 2. 配置

编辑 `config/config.yaml`：

1. `prometheus.url` 改为 Advisor 能访问的 Prometheus 地址。
2. `prometheus.sglang_selector` / metrics 中的 `job="sglang"` 改为实际 scrape label。
3. `prometheus.dcgm_selector` 限定到这台主机的 DCGM target；如果有多台 GPU 主机，不能留空。
4. 确认 Prometheus 中存在 `DCGM_FI_DEV_GPU_UTIL`、`DCGM_FI_DEV_FB_USED`、`DCGM_FI_DEV_FB_TOTAL`。
5. 将公司节假日填入 `schedule.holidays`。
6. 在完成压测前，保持 `safe_generation_tokens_per_second_per_tp2_replica: null`。

历史基线与持续时间相关配置的位置：

- `thresholds.sustained_minutes` 已迁移到 `decision.sustained_minutes`（默认 10 分钟），供历史高压时段判定与状态机的持续过载判断共用；
- `baseline` 段新增四个排除开关 `exclude_current_day`、`exclude_holidays`、`exclude_overloaded_periods`、`exclude_anomalous_periods`（默认全部开启），以及 `outlier_factor`（默认 3.0，判定历史持续离群样本的倍数）。

## 3. 启动

本地：
```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --port 8088
```

`requirements.txt` 包含 `tzdata`：Windows 没有系统时区数据库，`zoneinfo.ZoneInfo` 依赖它提供时区数据。

Docker：
```bash
docker compose up -d --build
```

## 4. API

```bash
curl http://localhost:8088/health
curl http://localhost:8088/api/v1/capacity/advice
curl 'http://localhost:8088/api/v1/capacity/advice?force=true'
curl 'http://localhost:8088/api/v1/capacity/history?limit=100'
```

`force=true` 会绕过工作时间过滤，适合手工验证；正常后台周期仍只在配置的工作时间执行。

## 5. 历史学习方式

每次分析查询过去 6 周中与当前同一星期的 6 个窗口，取样从上周开始，当前日期的样本不进历史基线。每个窗口取当前时间前后 30 分钟、步长 5 分钟。每个窗口单独查询，避免一次查询超过 Prometheus 的单条时间序列点数上限。

样本先分类再进基线，被排除的类别（均由 `baseline` 段开关控制）：

- 当前日期的样本（`exclude_current_day`）；
- `schedule.holidays` 中节假日的样本（`exclude_holidays`）；
- 异常时间点（`exclude_anomalous_periods`）：核心指标缺失或值非有限、服务重启迹象（running 与 queue 同时从非零掉到 0）；
- 持续高压时段（`exclude_overloaded_periods`）：queue、GPU 利用率、KV 占用超过配置阈值，或 TTFT/TPOT 超过 `baseline.outlier_factor` 倍的同类样本中位数，且在同一日期内连续持续不少于 `decision.sustained_minutes` 分钟。持续判定按样本游程计算：游程内相邻样本时间间隔大于 2 倍 `baseline.query_step` 视为无样本缺口，断开游程重新计数。判定使用两遍计算：第一遍中位数只取未判异常的样本，日期类排除样本（当前日期、节假日）同样不参与第一遍中位数——第一遍中位数属于基线计算过程，与"当前日期的任何样本都不进基线"一致，避免离群点抬高判样阈值、把过载时段留在基线里。

基线按指标给出 count、distinct_days、p50、p90、p95、过滤数量（filtered_anomalous / filtered_high_pressure）、最早与最晚样本时间和 valid（样本数不少于 `baseline.min_samples` 且日期数不少于 `baseline.min_distinct_days`）。响应中的 `baseline_filter_summary` 给出样本总数、正常样本数、各过滤类别的数量与排除的时间范围。

TTFT/TPOT 的暂定阈值 = 过滤后基线同期 P90 x 1.30。至少 10 个样本且覆盖至少 3 个不同日期才启用。
这是历史表现基线，不是业务 SLO。若历史服务长期处于过载状态，学习阈值也会偏高。

## 6. 扩容语义

当前 2 张 GPU 共同组成一个 TP=2 模型副本。推荐的水平扩容单元是一个完整 TP=2 副本（通常额外 2 张 GPU）；把 TP 从 2 改成 3 不属于水平扩容。
工具默认不计算确定副本数，因为尚无压测得到的安全吞吐量。压测后，将
`safe_generation_tokens_per_second_per_tp2_replica` 配置为在满足延迟目标时的持续安全生成吞吐量，才会启用估算。

## 7. 重要限制

- 需要验证 Prometheus 的 `job` 标签和 DCGM 标签选择器。
- SGLang 的 TP rank 指标聚合语义可能随版本/指标类型不同；首次上线请对照 `/metrics` 和 Grafana 验证。
- `token_usage` 不是 GPU 显存百分比。
- TPOT 指标只统计成功完成且符合采样条件的请求，短输出/中断请求不一定进入统计。
- 第一次运行时历史基线通常不足，状态会显示基线未就绪。
- 建议先观察 2-4 周，再校准阈值、加入正式业务 SLO 和压测容量模型。
