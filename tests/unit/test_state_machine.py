from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from sglang_capacity_advisor.state_machine.state_machine import CapacityStateMachine

TZ = ZoneInfo("Asia/Shanghai")


def build_machine(**overrides):
    # 手工构造 decision 配置作为被测状态机的输入，取值与 config/config.yaml 默认值一致
    decision = {
        "sustained_minutes": 10,
        "high_pressure_confirmations": 2,
        "scale_out_confirmations": 3,
        "recovery_confirmations": 3,
        "cooldown_minutes": 30,
        "emergency_bypass": True,
        "state_history_limit": 200,
    }
    decision.update(overrides)
    return CapacityStateMachine({"decision": decision})


@pytest.fixture
def machine():
    return build_machine()


class Scenario:
    # 时间线驱动器：每次 tick 推进固定间隔，本次分析追加进历史后供下一次 tick 使用
    def __init__(self, machine):
        self.machine = machine
        self.now = datetime(2026, 12, 14, 9, 0, tzinfo=TZ)
        self.history = []

    def tick(self, status, minutes=5, pressure_score=60.0):
        self.now = self.now + timedelta(minutes=minutes)
        analysis = {"status": status, "pressure_score": pressure_score}
        result = self.machine.update(analysis, list(self.history), self.now)
        self.history.append({
            "timestamp": self.now.isoformat(),
            "status": status,
            "pressure_score": pressure_score,
        })
        return result


def test_initial_state_normal_without_records(machine):
    # 初始状态为 NORMAL，正常分析不产生状态变化记录，也不进入冷却期
    scenario = Scenario(machine)
    result = scenario.tick("NORMAL")
    assert result["current_status"] == "NORMAL"
    assert result["cooldown_until"] is None
    assert result["in_cooldown"] is False
    assert machine.state_history == []


def test_watch_recorded_after_single_analysis(machine):
    # WATCH 单次分析达到观察条件即记录，记录字段逐键断言
    scenario = Scenario(machine)
    result = scenario.tick("WATCH", pressure_score=60.0)
    assert result["current_status"] == "WATCH"
    assert len(machine.state_history) == 1
    record = machine.state_history[0]
    assert record["timestamp"] == "2026-12-14T09:05:00+08:00"
    assert record["previous_status"] == "NORMAL"
    assert record["current_status"] == "WATCH"
    assert record["reasons"] == ["单次分析达到观察条件"]
    assert record["pressure_score"] == 60.0


def test_high_pressure_after_two_confirmations(machine):
    # HIGH_PRESSURE 需要连续 2 次分析达到高压条件
    scenario = Scenario(machine)
    assert scenario.tick("HIGH_PRESSURE")["current_status"] == "WATCH"
    assert scenario.tick("HIGH_PRESSURE")["current_status"] == "HIGH_PRESSURE"
    assert len(machine.state_history) == 2
    assert machine.state_history[-1]["previous_status"] == "WATCH"
    assert machine.state_history[-1]["reasons"] == ["连续 2 次分析达到高压条件"]


def test_scale_out_after_three_confirmations(machine):
    # SCALE_OUT_RECOMMENDED 需要连续 3 次分析达到扩容条件，逐级确认
    scenario = Scenario(machine)
    assert scenario.tick("SCALE_OUT_RECOMMENDED")["current_status"] == "WATCH"
    assert scenario.tick("SCALE_OUT_RECOMMENDED")["current_status"] == "HIGH_PRESSURE"
    assert scenario.tick("SCALE_OUT_RECOMMENDED")["current_status"] == "SCALE_OUT_RECOMMENDED"
    assert machine.state_history[-1]["reasons"] == ["连续 3 次分析达到扩容条件"]


def test_brief_spike_does_not_reach_scale_out(machine):
    # 瞬时抖动后立即回落：不会出现扩容建议，也不会出现冷却期
    scenario = Scenario(machine)
    sequence = [
        scenario.tick("SCALE_OUT_RECOMMENDED")["current_status"],
        scenario.tick("NORMAL")["current_status"],
        scenario.tick("NORMAL")["current_status"],
        scenario.tick("NORMAL")["current_status"],
        scenario.tick("NORMAL")["current_status"],
    ]
    assert sequence == ["WATCH", "WATCH", "WATCH", "RECOVERY", "NORMAL"]
    assert machine.state_history[-2]["reasons"] == ["连续 3 次分析正常，确认恢复"]
    assert machine.state_history[-1]["reasons"] == ["本次分析正常"]


def test_recovery_after_three_normal_analyses(machine):
    # 压力事件未确认恢复前保持原状态，连续 3 次正常分析才进入 RECOVERY
    scenario = Scenario(machine)
    assert scenario.tick("HIGH_PRESSURE")["current_status"] == "WATCH"
    assert scenario.tick("HIGH_PRESSURE")["current_status"] == "HIGH_PRESSURE"
    assert scenario.tick("NORMAL")["current_status"] == "HIGH_PRESSURE"
    assert scenario.tick("NORMAL")["current_status"] == "HIGH_PRESSURE"
    result = scenario.tick("NORMAL")
    assert result["current_status"] == "RECOVERY"
    assert machine.state_history[-1]["reasons"] == ["连续 3 次分析正常，确认恢复"]
    # 高压状态恢复不开启冷却期
    assert result["in_cooldown"] is False
    assert result["cooldown_until"] is None


def test_emergency_triggers_immediately_with_bypass(machine):
    # emergency_bypass 开启时紧急条件立即触发，不受确认次数限制
    scenario = Scenario(machine)
    result = scenario.tick("EMERGENCY")
    assert result["current_status"] == "EMERGENCY"
    assert machine.state_history[-1]["reasons"] == ["紧急条件立即触发"]


def test_emergency_escalates_from_any_alert_state(machine):
    # 任意告警状态都能立即升级到 EMERGENCY
    scenario = Scenario(machine)
    assert scenario.tick("HIGH_PRESSURE")["current_status"] == "WATCH"
    assert scenario.tick("HIGH_PRESSURE")["current_status"] == "HIGH_PRESSURE"
    assert scenario.tick("EMERGENCY")["current_status"] == "EMERGENCY"


def test_emergency_triggers_immediately_outside_cooldown_when_bypass_disabled():
    # emergency_bypass 关闭且不在冷却期时，紧急条件仍立即触发；
    # scale_out_confirmations 提高到 5 也不影响 EMERGENCY 的触发灵敏度
    scenario = Scenario(build_machine(emergency_bypass=False, scale_out_confirmations=5))
    result = scenario.tick("EMERGENCY")
    assert result["current_status"] == "EMERGENCY"
    assert result["in_cooldown"] is False
    assert result["cooldown_until"] is None
    assert scenario.machine.state_history[-1]["previous_status"] == "NORMAL"
    assert scenario.machine.state_history[-1]["reasons"] == ["紧急条件立即触发"]


def test_cooldown_suppresses_high_pressure_and_scale_out(machine):
    # 扩容建议恢复后 30 分钟冷却期内：HIGH_PRESSURE 与 SCALE_OUT_RECOMMENDED 被抑制，最高只到 WATCH
    scenario = Scenario(machine)
    sequence = [scenario.tick("SCALE_OUT_RECOMMENDED")["current_status"] for _ in range(3)]
    assert sequence == ["WATCH", "HIGH_PRESSURE", "SCALE_OUT_RECOMMENDED"]
    sequence = [scenario.tick("NORMAL")["current_status"] for _ in range(3)]
    assert sequence == ["SCALE_OUT_RECOMMENDED", "SCALE_OUT_RECOMMENDED", "RECOVERY"]
    recovery = scenario.machine.state_history[-1]
    assert recovery["reasons"] == [
        "连续 3 次分析正常，确认恢复",
        "自扩容建议或紧急状态恢复，进入 30 分钟冷却期",
    ]
    result = scenario.tick("NORMAL")
    assert result["current_status"] == "NORMAL"
    assert result["in_cooldown"] is True
    assert result["cooldown_until"] == "2026-12-14T10:00:00+08:00"
    sequence = [scenario.tick("SCALE_OUT_RECOMMENDED")["current_status"] for _ in range(3)]
    assert sequence == ["WATCH", "WATCH", "WATCH"]
    assert scenario.machine.state_history[-1]["current_status"] == "WATCH"


def test_hold_reason_reports_cooldown_suppression(machine):
    # 冷却期内本次分析达到高压条件、状态被截断时，事件保持分支返回冷却截断原因
    scenario = Scenario(machine)
    for _ in range(3):
        scenario.tick("SCALE_OUT_RECOMMENDED")
    for _ in range(2):
        scenario.tick("NORMAL")
    assert scenario.tick("NORMAL")["current_status"] == "RECOVERY"
    assert scenario.tick("HIGH_PRESSURE")["current_status"] == "WATCH"
    scenario.tick("INSUFFICIENT_METRICS")
    result = scenario.tick("HIGH_PRESSURE")
    assert result["current_status"] == "WATCH"
    assert result["in_cooldown"] is True
    assert scenario.machine.state_history[-1]["reasons"] == ["冷却期内不升级告警状态"]


def test_hold_reason_reports_still_high_pressure(machine):
    # 确认计数断档后本次又达到扩容条件、状态保持事件峰值时，原因写压力仍在高位
    scenario = Scenario(machine)
    for _ in range(3):
        scenario.tick("SCALE_OUT_RECOMMENDED")
    scenario.tick("INSUFFICIENT_METRICS")
    result = scenario.tick("SCALE_OUT_RECOMMENDED")
    assert result["current_status"] == "SCALE_OUT_RECOMMENDED"
    assert scenario.machine.state_history[-1]["reasons"] == ["压力仍在高位，压力事件尚未确认恢复"]


def test_emergency_bypasses_cooldown(machine):
    # emergency_bypass 开启时紧急状态可绕过冷却期
    scenario = Scenario(machine)
    for _ in range(3):
        scenario.tick("SCALE_OUT_RECOMMENDED")
    for _ in range(3):
        scenario.tick("NORMAL")
    assert scenario.tick("NORMAL")["in_cooldown"] is True
    result = scenario.tick("EMERGENCY")
    assert result["current_status"] == "EMERGENCY"
    assert result["in_cooldown"] is True
    assert scenario.machine.state_history[-1]["reasons"] == ["紧急条件立即触发"]


def test_emergency_blocked_during_cooldown_when_bypass_disabled():
    # emergency_bypass 关闭时，冷却期内紧急条件同样被抑制
    scenario = Scenario(build_machine(emergency_bypass=False))
    for _ in range(3):
        scenario.tick("SCALE_OUT_RECOMMENDED")
    for _ in range(3):
        scenario.tick("NORMAL")
    for _ in range(3):
        result = scenario.tick("EMERGENCY")
        assert result["current_status"] == "WATCH"
        assert result["in_cooldown"] is True


def test_cooldown_starts_after_emergency_recovery(machine):
    # 紧急状态确认恢复后同样开启冷却期
    scenario = Scenario(machine)
    assert scenario.tick("EMERGENCY")["current_status"] == "EMERGENCY"
    assert scenario.tick("NORMAL")["current_status"] == "EMERGENCY"
    assert scenario.tick("NORMAL")["current_status"] == "EMERGENCY"
    result = scenario.tick("NORMAL")
    assert result["current_status"] == "RECOVERY"
    assert result["in_cooldown"] is True
    assert result["cooldown_until"] == "2026-12-14T09:50:00+08:00"
    assert scenario.machine.state_history[-1]["reasons"] == [
        "连续 3 次分析正常，确认恢复",
        "自扩容建议或紧急状态恢复，进入 30 分钟冷却期",
    ]


def test_confirmation_reset_when_gap_exceeds_sustained_window(machine):
    # 两次确认分析间隔超过 sustained_minutes（10 分钟）时重新计数：
    # 间隔 30 分钟后的第三次扩容条件分析不算连续第 3 次，仍停留在 HIGH_PRESSURE
    scenario = Scenario(machine)
    assert scenario.tick("SCALE_OUT_RECOMMENDED")["current_status"] == "WATCH"
    assert scenario.tick("SCALE_OUT_RECOMMENDED")["current_status"] == "HIGH_PRESSURE"
    result = scenario.tick("SCALE_OUT_RECOMMENDED", minutes=30)
    assert result["current_status"] == "HIGH_PRESSURE"
    assert scenario.tick("SCALE_OUT_RECOMMENDED")["current_status"] == "HIGH_PRESSURE"
    assert scenario.tick("SCALE_OUT_RECOMMENDED")["current_status"] == "SCALE_OUT_RECOMMENDED"


def test_recovery_count_reset_when_gap_exceeds_sustained_window(machine):
    # 恢复确认计数同样受间隔超限重新计数约束：断档后的前两次正常分析不足以确认恢复
    scenario = Scenario(machine)
    for _ in range(3):
        scenario.tick("SCALE_OUT_RECOMMENDED")
    assert scenario.tick("NORMAL")["current_status"] == "SCALE_OUT_RECOMMENDED"
    assert scenario.tick("NORMAL", minutes=30)["current_status"] == "SCALE_OUT_RECOMMENDED"
    assert scenario.tick("NORMAL")["current_status"] == "SCALE_OUT_RECOMMENDED"
    assert scenario.tick("NORMAL")["current_status"] == "RECOVERY"


def test_state_history_limit_keeps_newest_records():
    # 状态变化记录超过上限（3 条）时只保留最新的 3 条
    scenario = Scenario(build_machine(state_history_limit=3))
    for _ in range(3):
        scenario.tick("SCALE_OUT_RECOMMENDED")
    for _ in range(4):
        scenario.tick("NORMAL")
    history = scenario.machine.state_history
    assert len(history) == 3
    assert history[0]["previous_status"] == "HIGH_PRESSURE"
    assert history[0]["current_status"] == "SCALE_OUT_RECOMMENDED"
    assert history[1]["current_status"] == "RECOVERY"
    assert history[2]["previous_status"] == "RECOVERY"
    assert history[2]["current_status"] == "NORMAL"


def test_insufficient_states_reported_immediately(machine):
    # 指标缺失与无法计算压力分数两个数据状态立即报告，遥测恢复后回到 NORMAL
    scenario = Scenario(machine)
    assert scenario.tick("INSUFFICIENT_METRICS")["current_status"] == "INSUFFICIENT_METRICS"
    assert machine.state_history[-1]["reasons"] == ["本次分析缺少核心指标"]
    assert scenario.tick("INSUFFICIENT_DATA")["current_status"] == "INSUFFICIENT_DATA"
    assert machine.state_history[-1]["reasons"] == ["本次分析无法计算压力分数"]
    assert scenario.tick("NORMAL")["current_status"] == "NORMAL"
    assert machine.state_history[-1]["reasons"] == ["本次分析正常"]


def test_pressure_episode_survives_data_gap(machine):
    # 数据状态不丢弃未确认恢复的压力事件：遥测恢复后继续等待恢复确认
    scenario = Scenario(machine)
    for _ in range(3):
        scenario.tick("SCALE_OUT_RECOMMENDED")
    assert scenario.tick("INSUFFICIENT_METRICS")["current_status"] == "INSUFFICIENT_METRICS"
    result = scenario.tick("NORMAL")
    assert result["current_status"] == "SCALE_OUT_RECOMMENDED"
    assert machine.state_history[-1]["reasons"] == ["指标恢复，压力事件尚未确认恢复"]
    assert scenario.tick("NORMAL")["current_status"] == "SCALE_OUT_RECOMMENDED"
    result = scenario.tick("NORMAL")
    assert result["current_status"] == "RECOVERY"
    assert result["in_cooldown"] is True


def test_snapshot_exposes_state_history_and_cooldown(machine):
    # /api/v1/capacity/decisions 的数据源：状态变化记录与冷却期快照
    scenario = Scenario(machine)
    for _ in range(3):
        scenario.tick("SCALE_OUT_RECOMMENDED")
    for _ in range(3):
        scenario.tick("NORMAL")
    scenario.tick("NORMAL")
    snapshot = machine.snapshot(scenario.now)
    assert snapshot["in_cooldown"] is True
    assert snapshot["cooldown_until"] == "2026-12-14T10:00:00+08:00"
    assert len(snapshot["state_history"]) == 5
    assert snapshot["state_history"][-1]["previous_status"] == "RECOVERY"
    assert snapshot["state_history"][-1]["current_status"] == "NORMAL"
    expired = machine.snapshot(scenario.now + timedelta(minutes=31))
    assert expired["in_cooldown"] is False
    assert expired["cooldown_until"] is None


def test_unknown_status_rejected(machine):
    # 未知的分析状态直接抛出 ValueError，不做静默处理
    now = datetime(2026, 12, 14, 9, 5, tzinfo=TZ)
    with pytest.raises(ValueError, match="未知的分析状态"):
        machine.update({"status": "OUTSIDE_WORKING_HOURS", "pressure_score": 0.0}, [], now)
    with pytest.raises(ValueError, match="未知的分析状态"):
        machine.update(
            {"status": "NORMAL", "pressure_score": 0.0},
            [{"timestamp": now.isoformat(), "status": "OUTSIDE_WORKING_HOURS"}],
            now,
        )


@pytest.fixture
def isolated_main_machine():
    # 集成用例注入新建的 CapacityStateMachine，替换模块级 main.machine，
    # 用例结束后恢复原实例，避免全局累计状态影响重复执行
    import sglang_capacity_advisor.api.main as main

    from sglang_capacity_advisor.state_machine.state_machine import CapacityStateMachine

    original = main.machine
    main.machine = CapacityStateMachine(main.cfg)
    yield main.machine
    main.machine = original


def test_decisions_endpoint_returns_records_and_cooldown(isolated_main_machine):
    # /api/v1/capacity/decisions 返回状态变化记录与 in_cooldown、cooldown_until
    from fastapi.testclient import TestClient

    import sglang_capacity_advisor.api.main as main

    client = TestClient(main.app)
    tz = ZoneInfo(main.cfg["schedule"]["timezone"])
    now = datetime.now(tz)
    start = now - timedelta(minutes=25)
    driven = []

    def drive(status, at):
        outcome = isolated_main_machine.update(
            {"status": status, "pressure_score": 65.0}, list(driven), at)
        driven.append({"timestamp": at.isoformat(), "status": status})
        return outcome

    # 连续三次扩容条件进入扩容建议，再连续三次正常分析确认恢复并开启冷却期
    drive("SCALE_OUT_RECOMMENDED", start)
    drive("SCALE_OUT_RECOMMENDED", start + timedelta(minutes=5))
    drive("SCALE_OUT_RECOMMENDED", start + timedelta(minutes=10))
    drive("NORMAL", start + timedelta(minutes=15))
    drive("NORMAL", start + timedelta(minutes=20))
    outcome = drive("NORMAL", start + timedelta(minutes=25))
    assert outcome["in_cooldown"] is True
    expected_until = (start + timedelta(minutes=55)).isoformat()
    assert outcome["cooldown_until"] == expected_until

    response = client.get("/api/v1/capacity/decisions")
    assert response.status_code == 200
    body = response.json()
    assert body["in_cooldown"] is True
    assert body["cooldown_until"] == expected_until
    assert len(body["state_history"]) == 4
    last = body["state_history"][-1]
    assert last["previous_status"] == "SCALE_OUT_RECOMMENDED"
    assert last["current_status"] == "RECOVERY"
    assert last["reasons"] == [
        "连续 3 次分析正常，确认恢复",
        "自扩容建议或紧急状态恢复，进入 30 分钟冷却期",
    ]
    assert last["pressure_score"] == 65.0
