from pathlib import Path

REQUIREMENTS_PATH = Path(__file__).resolve().parents[2] / "requirements.txt"


def test_requirements_declares_tzdata():
    # Windows 没有系统时区数据库，ZoneInfo 需要 tzdata 包提供，必须声明进生产依赖
    lines = [line.strip() for line in
             REQUIREMENTS_PATH.read_text(encoding="utf-8").splitlines()]
    assert "tzdata>=2024.1" in lines
