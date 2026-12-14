from __future__ import annotations
from fastapi import FastAPI, HTTPException
from contextlib import asynccontextmanager
from datetime import datetime
from zoneinfo import ZoneInfo
from collections import deque
import asyncio

from sglang_capacity_advisor.analysis.analyzer import analyze, in_working_window
from sglang_capacity_advisor.analysis.metrics import history_metrics, instant_metrics
from sglang_capacity_advisor.analysis.prom_client import PrometheusError
from sglang_capacity_advisor.capacity.recommendation import make_recommendation
from sglang_capacity_advisor.state_machine.state_machine import CapacityStateMachine
from sglang_capacity_advisor.utils.config_loader import cfg
from sglang_capacity_advisor.utils.logging import get_logger

log = get_logger("capacity-advisor")
history = deque(maxlen=int(cfg["server"]["history_retention"]))
machine = CapacityStateMachine(cfg)
last_result = None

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
