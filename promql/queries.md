# SGLang Capacity Advisor - PromQL

先在 Prometheus UI 中逐条验证。下面以 `job="sglang"` 为例；若你的 scrape job 不同，替换 selector。
TP=2 时，SGLang scheduler gauges 带有 `tp_rank` 等标签。这里用 `max()` 聚合，避免把同一 Engine 在多个 rank 上重复求和。
实际部署必须检查两个 rank 的值是否符合该指标的导出语义。

## SGLang

### Waiting queue
```promql
max(sglang:num_queue_reqs{job="sglang"})
```

### Running requests
```promql
max(sglang:num_running_reqs{job="sglang"})
```

### KV/token usage
```promql
max(sglang:token_usage{job="sglang"})
```
`token_usage` 是 SGLang 暴露的 token usage gauge；不要把它解释成 GPU 显存百分比。

### Generation throughput
```promql
max(sglang:gen_throughput{job="sglang"})
```
该指标是 gauge，不要对它使用 `rate()`。需确认 rank 标签的重复语义。

### TTFT P95
```promql
max by (model_name) (
  histogram_quantile(
    0.95,
    sum by (model_name, is_streaming, le) (
      rate(sglang:time_to_first_token_seconds_bucket{job="sglang"}[5m])
    )
  )
)
```

### TPOT P95
```promql
max by (model_name) (
  histogram_quantile(
    0.95,
    sum by (model_name, is_streaming, le) (
      rate(sglang:request_time_per_output_token_seconds_bucket{job="sglang"}[5m])
    )
  )
)
```

## NVIDIA DCGM Exporter

不同版本/部署的标签可能不同，建议先查看：
```promql
count by (__name__) ({__name__=~"DCGM_FI_DEV_.*"})
```

### GPU utilization
```promql
avg(DCGM_FI_DEV_GPU_UTIL)
max(DCGM_FI_DEV_GPU_UTIL)
```

### Per-GPU memory used/total
```promql
DCGM_FI_DEV_FB_USED
DCGM_FI_DEV_FB_TOTAL
```

### Per-GPU memory percentage
```promql
100 * DCGM_FI_DEV_FB_USED / DCGM_FI_DEV_FB_TOTAL
```

务必用 `dcgm_selector` 把查询范围限制在运行该 SGLang 实例的主机上。

## Optional Rust frontend metrics
仅当部署的是导出这些指标的 Rust frontend 时使用：
```promql
sum by (stage) (sglang:frontend_queue_depth{job="sglang"})
sum by (stage) (increase(sglang:frontend_queue_full_total{job="sglang"}[10m]))
```

## Optional MFU-related estimated counters
需要启动 SGLang 时启用 `--enable-mfu-metrics`：
```promql
rate(sglang:estimated_flops_per_gpu_total{job="sglang"}[1m]) / 1e12
(
  rate(sglang:estimated_read_bytes_per_gpu_total{job="sglang"}[1m]) +
  rate(sglang:estimated_write_bytes_per_gpu_total{job="sglang"}[1m])
) / 1e9
```
这些是估算指标，不是硬件 profiler 的直接计数器。
