from pathlib import Path

import pytest
import yaml

CONFIG_PATH = Path(__file__).resolve().parents[2] / "config" / "config.yaml"


@pytest.fixture
def config() -> dict:
    # 测试以 config/config.yaml 的实际结构与取值为准；每个用例拿独立副本，便于按场景调整输入
    return yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))
