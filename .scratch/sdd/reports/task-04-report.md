# TASK-04 报告：目录结构迁移

## 一、任务范围

简报 task-04-brief.md「目的」原文：「把当前平铺的 app/ 迁到文档第四章的目标目录结构，为后续阶段的模块扩展留出边界。本任务只做文件迁移、导入路径更新、启动命令与测试路径更新，不改任何业务逻辑。」

简报「范围外」原文：「不改任何业务逻辑、打分公式、阈值语义、状态机规则、样本过滤与基线计算。」「不写数据库代码（那是 T7）、不写预测模型（那是 T10）。」「不改 API 的请求与响应结构（那是 T6）。」

执行中遵循的迁移边界：app/analyzer.py、app/metrics.py、app/state_machine.py 三个文件整体搬运且内容零修改（app/metrics.py 按内容改名为 prom_client.py，理由见第二节）；app/main.py 迁入 api/main.py 后保留 run_analysis、periodic_worker、lifespan、app 与五个路由的原有内容，仅更新导入行并把拆出的函数与配置读取、日志初始化移到对应模块；拆入 analysis/metrics.py 与 capacity/recommendation.py 的函数体逐行保持迁移前内容，唯一被改写的字符串是简报「附加要求」点名的那一行 notes 说明文本（处理方式见第八节）。

## 二、文件去向清单

基线（commit 9fc02ec）的 app/ 平铺目录只有五个文件：__init__.py、analyzer.py、main.py、metrics.py、state_machine.py。五个文件的去向与简报「需求」第 1 条的映射一致：

- app/__init__.py → src/sglang_capacity_advisor/__init__.py（空文件，内容未修改）
- app/analyzer.py → src/sglang_capacity_advisor/analysis/analyzer.py（整体搬运，内容未修改）
- app/metrics.py → src/sglang_capacity_advisor/analysis/prom_client.py（整体搬运，内容未修改，文件名改变）。这个文件装的是 PrometheusClient，文件名按内容改成 prom_client.py，与 analysis/metrics.py 的指标查询函数区分开。
- app/state_machine.py → src/sglang_capacity_advisor/state_machine/state_machine.py（整体搬运，内容未修改）
- app/main.py → src/sglang_capacity_advisor/api/main.py（拆分后保留的部分，见下）

app/analyzer.py、app/metrics.py、app/state_machine.py 用 git mv 搬运，提交里保留为改名，文件历史连续；tests/conftest.py、tests/test_analyze.py、tests/test_analyzer_math.py、tests/test_baseline_filter.py、tests/test_history_slots.py、tests/test_prom_client.py、tests/test_recommendation.py、tests/test_requirements.py、tests/test_same_slot.py、tests/test_state_machine.py、tests/test_working_window.py 共 11 个文件同样用 git mv 搬运到 tests/unit/ 同名文件。

原 app/main.py 的内容按职责拆分，analysis/metrics.py 与 capacity/recommendation.py 两个模块的内容来自这次拆分：

- src/sglang_capacity_advisor/api/main.py：run_analysis、periodic_worker、lifespan、app 与五个路由（/health、/api/v1/capacity/advice、/api/v1/capacity/history、/api/v1/capacity/decisions、/api/v1/config）
- src/sglang_capacity_advisor/analysis/metrics.py：selector_query、instant_metrics、history_metrics 三个函数与 Prometheus 客户端模块变量 prom
- src/sglang_capacity_advisor/capacity/recommendation.py：make_recommendation
- src/sglang_capacity_advisor/utils/config_loader.py：CONFIG_PATH 与 cfg 两行配置加载
- src/sglang_capacity_advisor/utils/logging.py：日志初始化与 get_logger

新建的文件：

- src/sglang_capacity_advisor/persistence/database.py：预留骨架
- src/sglang_capacity_advisor/prediction/models.py：预留骨架
- 七个空 __init__.py：src/sglang_capacity_advisor/api/__init__.py、analysis/__init__.py、capacity/__init__.py、state_machine/__init__.py、persistence/__init__.py、prediction/__init__.py、utils/__init__.py
- tests/integration/README.md、tests/e2e/README.md：预留目录的说明文件
- data/.gitkeep、logs/.gitkeep、docs/.gitkeep、scripts/.gitkeep

app/ 平铺目录已清空并删除，符合验收第 1 条。

## 三、导入路径改动方式

简报第 5 条原文：「模块之间用绝对导入（`from sglang_capacity_advisor.analysis.analyzer import analyze`），禁止相对导入。」「禁止 try-except 包住 import。需要的库直接 import，缺失就让它当场崩溃。」「每个新增的 __init__.py 保持为空或只写必要的 re-export，不写 docstring。」

源码侧的导入清单：

- src/sglang_capacity_advisor/api/main.py（第 9 至 15 行）：
  ```python
  from sglang_capacity_advisor.analysis.analyzer import analyze, in_working_window
  from sglang_capacity_advisor.analysis.metrics import history_metrics, instant_metrics
  from sglang_capacity_advisor.analysis.prom_client import PrometheusError
  from sglang_capacity_advisor.capacity.recommendation import make_recommendation
  from sglang_capacity_advisor.state_machine.state_machine import CapacityStateMachine
  from sglang_capacity_advisor.utils.config_loader import cfg
  from sglang_capacity_advisor.utils.logging import get_logger
  ```
- src/sglang_capacity_advisor/analysis/metrics.py：`from sglang_capacity_advisor.analysis.analyzer import weekly_slots`、`from sglang_capacity_advisor.analysis.prom_client import PrometheusClient`、`from sglang_capacity_advisor.utils.config_loader import cfg`
- 其余模块没有跨模块导入。

测试侧的导入逐文件改动（只动 import 行与 fixture 注入对象，断言一行未改）：

- tests/unit/test_analyze.py:6：`from sglang_capacity_advisor.analysis.analyzer import analyze`
- tests/unit/test_analyzer_math.py:1：`from sglang_capacity_advisor.analysis.analyzer import metric_score, percentile, ratio_score`
- tests/unit/test_baseline_filter.py:6：`from sglang_capacity_advisor.analysis.analyzer import analyze`
- tests/unit/test_history_slots.py:4：`from sglang_capacity_advisor.analysis.analyzer import weekly_slots`
- tests/unit/test_prom_client.py:1：`from sglang_capacity_advisor.analysis.prom_client import PrometheusClient`
- tests/unit/test_working_window.py:4：`from sglang_capacity_advisor.analysis.analyzer import in_working_window`
- tests/unit/test_same_slot.py:4：`from sglang_capacity_advisor.analysis.analyzer import date_exclusion, same_slot_candidates`
- tests/unit/test_recommendation.py：`import sglang_capacity_advisor.capacity.recommendation as recommendation`、`from sglang_capacity_advisor.analysis.metrics import selector_query`、`from sglang_capacity_advisor.capacity.recommendation import make_recommendation`；fixture recommendation_cfg 原来重绑 main.cfg，现在重绑 recommendation.cfg（make_recommendation 读取的模块级 cfg 变量随函数一起搬到 capacity/recommendation.py，fixture 注入的配置字典与恢复逻辑不变）
- tests/unit/test_state_machine.py：第 6 行与 fixture 内的 `from sglang_capacity_advisor.state_machine.state_machine import CapacityStateMachine`；fixture 与接口用例里的 `import app.main as main` 改为 `import sglang_capacity_advisor.api.main as main`（保留别名 main，用例代码不动）
- tests/unit/conftest.py:6：CONFIG_PATH 的 `parents[1]` 改为 `parents[2]`（测试文件多了一层目录，指向的 config/config.yaml 不变）
- tests/unit/test_requirements.py:3：REQUIREMENTS_PATH 的 `parents[1]` 改为 `parents[2]`（指向的 requirements.txt 不变）

全仓库检索确认：没有一处相对导入，没有用 try-except 包裹 import。

## 四、预留骨架与逻辑搬运

简报第 2 条原文：「src/sglang_capacity_advisor/persistence/database.py：预留给 T7 数据库与持久化。本任务建模块与空的类或函数骨架，附注释写明预留给哪个阶段。」「src/sglang_capacity_advisor/prediction/models.py：预留给 T10 时间序列预测。同上。」「src/sglang_capacity_advisor/utils/config_loader.py：把当前配置加载逻辑从 api/main.py 里抽出来放这里，行为不变。」「src/sglang_capacity_advisor/utils/logging.py：日志初始化集中到这里，行为不变。」「骨架必须是可导入、可运行的空实现或原逻辑搬运，禁止写假装工作的假实现（例如返回硬编码结果的假函数）。预留给未来阶段的模块只放结构与注释。」

实现结果：

- persistence/database.py：第一行注释「预留给 T7 的数据库与持久化阶段；本任务只建立模块结构，具体实现由 T7 编写。」，下面只有一个空类 Database（pass）。可导入，无任何返回值，无假装的数据库行为。
- prediction/models.py：第一行注释「预留给 T10 的时间序列预测阶段；本任务只建立模块结构，具体实现由 T10 编写。」，下面只有一个空类 ForecastModel（pass）。
- utils/config_loader.py：CONFIG_PATH = Path("config/config.yaml") 与 cfg = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8")) 两行原样搬运，加载时机与迁移前一致（模块导入时读取一次），相对路径不变（服务从仓库根目录启动）。
- utils/logging.py：模块顶部 logging.basicConfig(level=logging.INFO)，加一个函数 def get_logger(name: str) -> logging.Logger 返回 logging.getLogger(name)。api/main.py 第 17 行 `log = get_logger("capacity-advisor")`，logger 名称、级别、格式与迁移前一致。
- analysis/metrics.py 保留 from __future__ import annotations（原 app/main.py 同一行的等价处理，函数注解在较老 Python 上仍可导入）。

## 五、启动命令改动

简报第 4 条原文：「README 的启动命令改为新路径（uvicorn 的模块路径从 app.main:app 变为 sglang_capacity_advisor.api.main:app）。」「仓库里如果有 Dockerfile、启动脚本、systemd 单元、compose 文件，同步更新模块路径。」「scripts/、data/、logs/ 目录建出来，data/ 与 logs/ 下放 .gitkeep 并在 .gitignore 里排除运行时产物。」

- README 第 3 节改为「目录结构与启动」，先给出新目录结构，再给启动命令：
  ```bash
  uvicorn --app-dir src sglang_capacity_advisor.api.main:app --host 0.0.0.0 --port 8088
  ```
- Dockerfile：COPY app ./app 改为 COPY src ./src，CMD 改为 ["uvicorn", "--app-dir", "src", "sglang_capacity_advisor.api.main:app", "--host", "0.0.0.0", "--port", "8088"]。
- docker-compose.yml 不含模块路径或源码路径，无需改动。
- 仓库里没有 systemd 单元文件与启动脚本，scripts/ 本次建立为空目录（.gitkeep）。
- .gitignore 追加 data/*、!data/.gitkeep、logs/*、!logs/.gitkeep，运行时产物不进版本库。

## 六、测试目录分层结果

简报第 3 条原文：「现有测试全部移到 tests/unit/。」「建 tests/integration/ 与 tests/e2e/ 目录，各放一个 .gitkeep 或说明文件，写明预留给哪个阶段（集成测试与端到端测试）。」「pytest.ini 的 testpaths 改为指向新的测试根目录，pythonpath 改为指向 src。」「所有现有测试必须继续通过，一个都不许减少、不许弱化。」

- tests/unit/：10 个测试文件与 conftest.py，全部 git mv 过来。
- tests/integration/README.md 内容：「本目录预留给集成测试阶段的测试用例。」
- tests/e2e/README.md 内容：「本目录预留给端到端测试阶段的测试用例。」
- pytest.ini 最终内容：testpaths = tests，pythonpath = src（testpaths 的具体所指见第九节第 2 条）。
- 测试运行命令（仓库根目录执行）：
  ```
  D:\Project\AI\sglang-capacity-advisor\.venv\Scripts\python.exe -m pytest -v
  ```
  结果：collected 118 items，118 passed。用例数量与迁移前一致，断言文本与断言结构一行未改。

## 七、服务启动验证

启动命令（README 命令在本机虚拟环境里的等价执行，工作目录为仓库根目录）：

```
D:\Project\AI\sglang-capacity-advisor\.venv\Scripts\python.exe -m uvicorn --app-dir src sglang_capacity_advisor.api.main:app --host 0.0.0.0 --port 8088
```

验证到的结果：

- 服务启动成功，日志出现「Application startup complete.」与「Uvicorn running on http://0.0.0.0:8088」。
- GET /health 返回 200，内容 {"status":"ok","service":"sglang-capacity-advisor"}。
- GET /api/v1/capacity/decisions 返回 200，内容 {"state_history":[],"in_cooldown":false,"cooldown_until":null}，符合状态机初始快照。
- GET /analyze 返回 404。仓库现有代码没有 /analyze 这条路由，分析能力对应的路由是 /api/v1/capacity/advice（见第九节第 3 条的判断）。
- GET /api/v1/capacity/advice?force=true 返回 502，服务端日志显示 PrometheusError: Prometheus request failed: HTTPConnectionPool(host='localhost', port=9090) 无法建立连接（ConnectionRefusedError，WinError 10061）。502 是 advice 路由对 PrometheusError 的原有映射（src/sglang_capacity_advisor/api/main.py 第 78 至 79 行），迁移前行为相同。

验证停在哪一步：接口路由注册、请求处理、配置读取、分析链路执行到 Prometheus 查询这一步全部走通，Prometheus 查询无法返回数据。缺什么条件才能验证到完整链路：一台可访问的 Prometheus 服务（已抓取 SGLang 与 DCGM 指标），并且 config/config.yaml 的 prometheus.url 指向它。本机 9090 端口没有 Prometheus 服务；尝试用 Docker 启动 prom/prometheus 容器补足验证时沙箱拒绝访问 Docker（permission denied，连接 docker API 的命名管道），本会话不允许申请权限扩大，因此没有伪造任何 Prometheus 响应，也没有跳过该验证。

服务启动阶段的周期任务 periodic_worker 执行了一次分析，同样因 Prometheus 不可达记录 ERROR 日志「capacity analysis failed」后继续运行，该容错行为是迁移前的原有内容。

## 八、简报附加要求的处理

简报「附加要求」点名 app/main.py 第 78 行的说明文本里有一处对比句式，来自最初的提交 2ffd610，要求迁移时改写成不带对比的正常表述，并自查迁移后新写的注释与文档，保持全局约束的语言规则。

核对结果：app/main.py 第 78 行是 notes 列表里说明文本的后半段字符串，以对比句式衔接前半段，其具体文本是「把现有 TP 从 2 随意改成 3」。

迁移后该说明文本（src/sglang_capacity_advisor/capacity/recommendation.py 第 16 至 19 行）改写为：

「当前是 1 个 TP=2 模型副本；优先评估增加一个完整 TP=2 副本。把现有 TP 从 2 随意改成 3 的做法不属于水平扩容。」

「不属于水平扩容」的表述与 README 第 7 节扩容语义的既有说明一致，语义内容保持迁移前含义。tests/unit/test_recommendation.py 断言的 notes 文本（「不输出确定扩容数量」）所在分支未改动。

迁移后新写的注释与文档（各 __init__.py 为空、database.py 与 models.py 的注释、config_loader.py 的注释、test_recommendation.py 的注释改动处、test_same_slot.py 的注释改动处、README 的新增段落、tests/integration/README.md、tests/e2e/README.md、本报告）逐处自查对比句式、单字缩写与互联网公司黑话词三类违禁表述，无一出现。检索工具的自查范围是 src、tests 与 README，查对比句式的各种形式与互联网公司黑话词，无匹配；单字缩写一项只覆盖迁移后新写的文本，src 与 tests 里既有的注释属于迁移前文本，本轮不修改代码，未做处置，遗留事项见第十一节第 4 条。

## 九、对简报验收标准的逐条自检

第 1 条原文：「目标目录结构完整建立，app/ 平铺目录清空并删除。」
自检：通过。src/sglang_capacity_advisor/ 下 api、analysis、capacity、state_machine、persistence、prediction、utils 七个包与 tests/unit、tests/integration、tests/e2e、config、docs、scripts、data、logs 全部就位，app/ 目录已删除。

第 2 条原文：「`D:\Project\AI\sglang-capacity-advisor\.venv\Scripts\python.exe -m pytest -v` 全部通过，用例数量与迁移前一致。」
自检：通过。118 passed，与迁移前同为 118 个用例，无一减少，断言无一弱化。

第 3 条原文：「服务能用 README 写的新命令启动，/analyze、/api/v1/capacity/decisions 两个接口可用。」
自检：服务启动与 /api/v1/capacity/decisions 通过。/analyze 在仓库现有代码里不存在（404），分析能力对应 /api/v1/capacity/advice；该接口的验证推进到 Prometheus 查询一步后停止，原因与缺失条件见第七节。本条按上述对应关系自检为部分满足。

第 4 条原文：「README 写清新目录结构与新启动命令。」
自检：通过。README 第 3 节「目录结构与启动」给出分层结构与 uvicorn 新命令，第 6 节的模块路径引用同步更新为 src/sglang_capacity_advisor/state_machine/state_machine.py。

第 5 条原文：「报告写清每个文件的去向、导入路径改动方式、启动命令改动、遗留问题。」
自检：通过，见第二、三、五、十一节。

## 十、设计判断（简报未定义处的实现选择）

1. src/ 目录进入 Python 模块搜索路径的方式：简报未定义。实现选择 uvicorn 的 --app-dir src 参数（README 命令与 Dockerfile CMD 一致）。论证：模块路径 sglang_capacity_advisor.api.main:app 与简报要求完全一致，src 目录的搜索路径配置写在命令行里，不依赖环境变量，也无需在代码里修改 sys.path。测试侧的等价机制是 pytest.ini 的 pythonpath = src，与简报第 3 条一致。
2. testpaths 的具体所指：简报未进一步展开。实现选择 testpaths = tests。论证：目标结构里 tests/ 下分 unit、integration、e2e 三层，tests/ 是测试根目录，指向它可以同时发现三层用例；只指向 tests/unit 会让后续加入的集成测试与端到端测试默认不被收集。当前集成与 e2e 目录只有说明文件，收集数量不受影响。
3. utils/logging.py 的形状：简报未定义函数形态。实现选择 get_logger(name: str) 函数加模块级 logging.basicConfig(level=logging.INFO)。论证：调用方显式给出 logger 名称，多个模块各自取 logger 时不需要重复书写 getLogger；basicConfig 保留原级别 INFO，与迁移前日志输出一致。
4. 预留骨架的形状：简报写「空的类或函数骨架」。实现选择空类（Database、ForecastModel，类体为 pass）加一行阶段注释。论证：类名点明模块未来的职责边界，pass 不产生任何行为，不会出现返回硬编码结果的假函数。
5. 简报点名的 /analyze 与仓库接口的对应关系：简报未定义 /analyze 的请求响应形状。实现选择把 /api/v1/capacity/advice 作为分析接口验证对象。论证：仓库现有 API（README 第 4 节与 api/main.py 的路由）里分析能力就是该路由，简报「范围外」写明「不改 API 的请求与响应结构（那是 T6）」，新增 /analyze 别名路由属于接口结构变化，超出本任务范围。
6. analysis/metrics.py 顶部保留 from __future__ import annotations：原 app/main.py 顶部有同一行，搬运函数注解时保持等价处理，导入行为不变。

## 十一、疑虑与遗留问题

1. 简报验收第 3 条点名的 /analyze 路由在仓库现有代码里不存在，本次没有新增该路由（接口变化属 T6 范围）。如果后续任务要求 /analyze 这个路径，需要在 T6 里决定接口结构。
2. 分析接口的完整链路（Prometheus 查询返回数据、分析结果生成）没有验证到，原因与缺失条件见第七节；接口本身的路由注册、请求处理与错误映射已验证。
3. requirements-dev.txt 里含有对人工智能助手的约束条款等与 Python 开发依赖无关的历史内容，本任务范围外未处理。
4. src 与 tests 里部分迁移前的注释含单字缩写：把「判定」写成单字的谓词写法（analysis/analyzer.py 与 tests/unit/test_baseline_filter.py 若干处，单字后接 anomalous、high_pressure、normal 等状态词）。本轮只允许修改本报告文件，生产代码与测试一行未动，未处置，留待后续任务统一清理。迁移后新写的注释与文档没有此问题。
