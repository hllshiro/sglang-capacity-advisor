from __future__ import annotations
from pathlib import Path

import yaml

# 配置加载集中在本模块，服务启动时读取一次 config/config.yaml。
CONFIG_PATH = Path("config/config.yaml")
cfg = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))
