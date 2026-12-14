from __future__ import annotations
from datetime import datetime, timedelta

from sglang_capacity_advisor.analysis.analyzer import weekly_slots
from sglang_capacity_advisor.analysis.prom_client import PrometheusClient
from sglang_capacity_advisor.utils.config_loader import cfg

prom = PrometheusClient(cfg["prometheus"]["url"], cfg["prometheus"]["timeout_seconds"])

def selector_query(expr: str, selector: str) -> str:
    # Replace the sample selector in configured SGLang expressions.
    # Set prometheus.sglang_selector to the exact target labels in your setup.
    return expr.replace('{job="sglang"}', selector or "")

def instant_metrics() -> dict:
    out = {}
    for key, expr in cfg["metrics"].items():
        query = expr
        if not key.startswith("gpu_"):
            query = selector_query(query, cfg["prometheus"].get("sglang_selector", '{job="sglang"}'))
        if key.startswith("gpu_") and cfg["prometheus"].get("dcgm_selector"):
            # Inject selector into simple DCGM metric names.
            metric_names = ["DCGM_FI_DEV_GPU_UTIL", "DCGM_FI_DEV_FB_USED", "DCGM_FI_DEV_FB_TOTAL"]
            for name in metric_names:
                query = query.replace(name, f'{name}{cfg["prometheus"]["dcgm_selector"]}')
        result = prom.query(query)
        out[key] = prom.scalar(result)
    return out

def history_metrics(now: datetime) -> dict:
    # Only the same-weekday window around the current time is used by the
    # analyzer. Query each weekly slot separately so a single query never
    # exceeds the Prometheus limit on points per time series. Slots start
    # from last week: the current date never enters the historical baseline.
    half_window = timedelta(minutes=int(cfg["baseline"]["match_window_minutes"]))
    step = cfg["baseline"]["query_step"]
    result = {}
    for key, expr in cfg["metrics"].items():
        if key.startswith("gpu_"):
            continue
        query = selector_query(expr, cfg["prometheus"].get("sglang_selector", '{job="sglang"}'))
        points = []
        for slot in weekly_slots(now, int(cfg["baseline"]["weeks"])):
            start = (slot - half_window).timestamp()
            end = (slot + half_window).timestamp()
            points.extend(prom.range_points(prom.query_range(query, start, end, step)))
        result[key] = points
    # GPU history is deliberately excluded from learned baseline by default:
    # device label/card replacement can make long-range comparisons misleading.
    return result
