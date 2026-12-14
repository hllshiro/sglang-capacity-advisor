from datetime import datetime, timedelta

# 单次分析状态与严重度的对应关系；INSUFFICIENT_* 属于数据状态，不进入严重度阶梯
STATUS_SEVERITY = {
    "NORMAL": 0,
    "WATCH": 1,
    "HIGH_PRESSURE": 2,
    "SCALE_OUT_RECOMMENDED": 3,
    "EMERGENCY": 4,
}
DATA_STATUSES = ("INSUFFICIENT_METRICS", "INSUFFICIENT_DATA")
KNOWN_STATUSES = tuple(STATUS_SEVERITY) + DATA_STATUSES

# 普通告警状态：压力事件确认恢复前保持、只升不降；冷却期内最高只到 WATCH
ALERT_STATUSES = ("WATCH", "HIGH_PRESSURE", "SCALE_OUT_RECOMMENDED", "EMERGENCY")
# 从这两个状态恢复时进入冷却期
COOLDOWN_TRIGGER_STATUSES = ("SCALE_OUT_RECOMMENDED", "EMERGENCY")


def _reaches(status: str, level: str) -> bool:
    # 判断单次分析状态是否达到某个严重度门槛
    return STATUS_SEVERITY.get(status, -1) >= STATUS_SEVERITY[level]


class CapacityStateMachine:
    def __init__(self, cfg: dict) -> None:
        decision = cfg["decision"]
        self.sustained_seconds = int(decision["sustained_minutes"]) * 60
        self.high_pressure_confirmations = int(decision["high_pressure_confirmations"])
        self.scale_out_confirmations = int(decision["scale_out_confirmations"])
        self.recovery_confirmations = int(decision["recovery_confirmations"])
        self.cooldown_minutes = int(decision["cooldown_minutes"])
        self.emergency_bypass = bool(decision["emergency_bypass"])
        self.state_history_limit = int(decision["state_history_limit"])
        # 进程内状态：当前状态、未确认恢复的压力事件峰值、冷却截止时间、状态变化记录
        self._current_status = "NORMAL"
        self._open_episode_status = None
        self._cooldown_until = None
        self._state_history = []

    @property
    def state_history(self) -> list:
        return list(self._state_history)

    def update(self, analysis: dict, history: list, now: datetime) -> dict:
        # 本次分析结果 + 历史分析结果（带时间戳）+ 当前时间 → 最终对外状态
        entries = [self._parse_entry(item) for item in history]
        status = analysis["status"]
        self._validate_status(status)
        entries.append((now, status))

        normal_streak = self._trailing_count(entries, lambda s: s == "NORMAL")
        high_streak = self._trailing_count(entries, lambda s: _reaches(s, "HIGH_PRESSURE"))
        scale_streak = self._trailing_count(entries, lambda s: _reaches(s, "SCALE_OUT_RECOMMENDED"))
        in_cooldown = self._cooldown_until is not None and now < self._cooldown_until

        candidate, reasons, opens_cooldown = self._resolve(
            status, normal_streak, high_streak, scale_streak, in_cooldown, now)

        if candidate == "RECOVERY":
            self._open_episode_status = None
            if opens_cooldown:
                self._cooldown_until = now + timedelta(minutes=self.cooldown_minutes)
        elif candidate in ALERT_STATUSES:
            self._open_episode_status = candidate
        elif candidate == "NORMAL":
            self._open_episode_status = None

        if candidate != self._current_status:
            self._state_history.append({
                "timestamp": now.isoformat(),
                "previous_status": self._current_status,
                "current_status": candidate,
                "reasons": reasons,
                "pressure_score": analysis["pressure_score"],
            })
            overflow = len(self._state_history) - self.state_history_limit
            if overflow > 0:
                del self._state_history[:overflow]
            self._current_status = candidate

        until = (self._cooldown_until
                 if self._cooldown_until is not None and now < self._cooldown_until
                 else None)
        return {
            "current_status": candidate,
            "cooldown_until": until.isoformat() if until is not None else None,
            "in_cooldown": until is not None,
        }

    def snapshot(self, now: datetime) -> dict:
        # /api/v1/capacity/decisions 的返回内容
        until = (self._cooldown_until
                 if self._cooldown_until is not None and now < self._cooldown_until
                 else None)
        return {
            "state_history": list(self._state_history),
            "in_cooldown": until is not None,
            "cooldown_until": until.isoformat() if until is not None else None,
        }

    def _resolve(self, status, normal_streak, high_streak, scale_streak,
                 in_cooldown, now):
        # 数据状态：立即报告，未确认恢复的压力事件保留在 _open_episode_status 中
        if status in DATA_STATUSES:
            reason = ("本次分析缺少核心指标"
                      if status == "INSUFFICIENT_METRICS"
                      else "本次分析无法计算压力分数")
            return status, [reason], False

        # 紧急条件满足即立即触发，不受确认次数限制；
        # emergency_bypass 控制 EMERGENCY 对冷却期的绕过：
        # 开启或不在冷却期时立即触发，关闭且在冷却期时被抑制，
        # 落到下方普通阶梯并按冷却期规则截断到 WATCH
        if status == "EMERGENCY" and (self.emergency_bypass or not in_cooldown):
            return "EMERGENCY", ["紧急条件立即触发"], False

        if status == "NORMAL":
            if self._open_episode_status is not None:
                if normal_streak >= self.recovery_confirmations:
                    opens = self._open_episode_status in COOLDOWN_TRIGGER_STATUSES
                    reasons = [f"连续 {normal_streak} 次分析正常，确认恢复"]
                    if opens:
                        reasons.append(
                            f"自扩容建议或紧急状态恢复，进入 {self.cooldown_minutes} 分钟冷却期")
                    return "RECOVERY", reasons, opens
                return self._open_episode_status, ["指标恢复，压力事件尚未确认恢复"], False
            return "NORMAL", ["本次分析正常"], False

        # 普通告警阶梯：WATCH 单次即记录；HIGH_PRESSURE 与 SCALE_OUT_RECOMMENDED
        # 需要连续确认，冷却期内两者被抑制
        ladder = "WATCH"
        if not in_cooldown and scale_streak >= self.scale_out_confirmations:
            ladder = "SCALE_OUT_RECOMMENDED"
        elif not in_cooldown and high_streak >= self.high_pressure_confirmations:
            ladder = "HIGH_PRESSURE"
        episode = self._open_episode_status
        if episode is not None and STATUS_SEVERITY[episode] >= STATUS_SEVERITY[ladder]:
            if in_cooldown and _reaches(status, "HIGH_PRESSURE"):
                return episode, ["冷却期内不升级告警状态"], False
            if _reaches(status, "HIGH_PRESSURE"):
                return episode, ["压力仍在高位，压力事件尚未确认恢复"], False
            return episode, ["指标恢复，压力事件尚未确认恢复"], False
        if ladder == "WATCH":
            return "WATCH", ["单次分析达到观察条件"], False
        if ladder == "HIGH_PRESSURE":
            return "HIGH_PRESSURE", [f"连续 {high_streak} 次分析达到高压条件"], False
        return "SCALE_OUT_RECOMMENDED", [f"连续 {scale_streak} 次分析达到扩容条件"], False

    def _trailing_count(self, entries: list, qualifies) -> int:
        # 从最新一条往前数连续满足条件的分析；相邻两条间隔超过 sustained_minutes 视为不连续
        idx = len(entries) - 1
        if idx < 0 or not qualifies(entries[idx][1]):
            return 0
        count = 1
        while idx > 0:
            prev_ts, prev_status = entries[idx - 1]
            if not qualifies(prev_status):
                break
            if entries[idx][0] - prev_ts > timedelta(seconds=self.sustained_seconds):
                break
            count += 1
            idx -= 1
        return count

    def _parse_entry(self, item: dict):
        status = item["status"]
        self._validate_status(status)
        return datetime.fromisoformat(item["timestamp"]), status

    @staticmethod
    def _validate_status(status: str) -> None:
        if status not in KNOWN_STATUSES:
            raise ValueError(f"未知的分析状态：{status}")
