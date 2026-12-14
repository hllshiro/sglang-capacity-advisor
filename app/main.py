from __future__ import annotations
from fastapi import FastAPI, HTTPException
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from pathlib import Path
from collections import deque
import asyncio, yaml, logging

from app.metrics import PrometheusClient, PrometheusError
from app.analyzer import analyze, in_working_window, weekly_slots
from app.state_machine import CapacityStateMachine

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("capacity-advisor")
CONFIG_PATH = Path("config/config.yaml")
cfg = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))
prom = PrometheusClient(cfg["prometheus"]["url"], cfg["prometheus"]["timeout_seconds"])
history = deque(maxlen=int(cfg["server"]["history_retention"]))
machine = CapacityStateMachine(cfg)
last_result = None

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
            "当前是 1 个 TP=2 模型副本；优先评估增加一个完整 TP=2 副本，"
            "而不是把现有 TP 从 2 随意改成 3。"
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

def run_analysis(force: bool = False) -> dict:
    global last_result
    tz = ZoneInfo(cfg["schedule"]["timezone"])
    now = datetime.now(tz)
    if not force and not in_working_window(now.timestamp(), cfg["schedule"], tz):
        return {
            "status": "OUTSIDE_WORKING_HOURS",
            "timestamp": now.isoformat(),
            "message": "当前不在配置的工作日/工作时间内；未执行容量评估。"
        }
    current = instant_metrics()
    histories = history_metrics(now)
    result = analyze(current, histories, cfg, now)
    result["timestamp"] = now.isoformat()
    # 状态机在原有键之上叠加最终状态、冷却截止时间与冷却标志
    decision = machine.update(result, list(history), now)
    result["current_status"] = decision["current_status"]
    result["cooldown_until"] = decision["cooldown_until"]
    result["in_cooldown"] = decision["in_cooldown"]
    result["deployment"] = cfg["deployment"]
    result["recommendation"] = make_recommendation(result, current)
    last_result = result
    history.append(result)
    return result

async def periodic_worker():
    interval = int(cfg["server"]["analysis_interval_seconds"])
    while True:
        try:
            run_analysis()
        except Exception:
            log.exception("capacity analysis failed")
        await asyncio.sleep(interval)

@asynccontextmanager
async def lifespan(app: FastAPI):
    task = asyncio.create_task(periodic_worker())
    yield
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass

app = FastAPI(title="SGLang Capacity Advisor", version="0.1.1", lifespan=lifespan)

@app.get("/health")
def health():
    return {"status": "ok", "service": "sglang-capacity-advisor"}

@app.get("/api/v1/capacity/advice")
def advice(force: bool = False):
    try:
        if force or last_result is None:
            return run_analysis(force=force)
        return last_result
    except PrometheusError as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    except Exception as exc:
        log.exception("analysis error")
        raise HTTPException(status_code=500, detail=str(exc))

@app.get("/api/v1/capacity/history")
def get_history(limit: int = 100):
    return list(history)[-max(1, min(limit, 500)):]

@app.get("/api/v1/capacity/decisions")
def get_decisions():
    # 状态变化记录与冷却期快照
    tz = ZoneInfo(cfg["schedule"]["timezone"])
    return machine.snapshot(datetime.now(tz))

@app.get("/api/v1/config")
def get_config():
    # Do not expose secrets; config currently contains no credentials.
    return {
        "deployment": cfg["deployment"],
        "schedule": cfg["schedule"],
        "baseline": cfg["baseline"],
        "thresholds": cfg["thresholds"],
    }
