from __future__ import annotations
import requests
from typing import Any

class PrometheusError(RuntimeError):
    pass

class PrometheusClient:
    def __init__(self, base_url: str, timeout: int = 15):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.session = requests.Session()

    def _get(self, path: str, params: dict[str, Any]) -> dict:
        try:
            response = self.session.get(
                f"{self.base_url}{path}", params=params, timeout=self.timeout
            )
            response.raise_for_status()
            payload = response.json()
        except Exception as exc:
            raise PrometheusError(f"Prometheus request failed: {exc}") from exc
        if payload.get("status") != "success":
            raise PrometheusError(f"Prometheus returned: {payload}")
        return payload["data"]

    def query(self, promql: str) -> list[dict]:
        return self._get("/api/v1/query", {"query": promql}).get("result", [])

    def query_range(self, promql: str, start: float, end: float,
                    step: str = "5m") -> list[dict]:
        return self._get(
            "/api/v1/query_range",
            {"query": promql, "start": start, "end": end, "step": step},
        ).get("result", [])

    @staticmethod
    def scalar(result: list[dict]) -> float | None:
        if not result:
            return None
        # Queries in config are scalar aggregations. If multiple series exist,
        # use the maximum conservatively and expose selector scope in config.
        vals = []
        for item in result:
            raw = item.get("value", [None, None])[1]
            try:
                value = float(raw)
                if value == value and abs(value) != float("inf"):
                    vals.append(value)
            except (TypeError, ValueError):
                pass
        return max(vals) if vals else None

    @staticmethod
    def range_points(result: list[dict]) -> list[tuple[float, float]]:
        points = []
        for series in result:
            for ts, raw in series.get("values", []):
                try:
                    value = float(raw)
                    if value == value and abs(value) != float("inf"):
                        points.append((float(ts), value))
                except (TypeError, ValueError):
                    continue
        return points
