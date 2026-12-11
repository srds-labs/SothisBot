# 测试与验证

## 范围与现状

生产验证面向官方 QQ、已运行的后台共享服务、MyCard 归档/网页、卡库与卡价、文案编辑器、源码发布器和部署边界。2026-12-12 通过 SSH 只读确认后台及三个用户服务 active，后台提交为 `deb9733`；官方 QQ 使用独立 release，测试仓库通过不等于该 release 或真实客户端通过。

仓库使用 pytest 8（`uv.lock`），混合 pytest 函数与 unittest/异步 TestCase；无全局 conftest、pytest 默认配置或覆盖率阈值。优化前有 132 个测试文件、920 个 `test_*` 函数（不等于参数展开后的用例数），81 处跨测试模块导入。已有参数化与临时 SQLite/HTTP mock 夹具，不应为了减少数量删掉边界场景。

`tests/suites.json` 明确分组和排除原因。`production` 是所有生产组的并集，不是扫描整个仓库运行所有测试。当前不安排 `test_local_llm.py`：README 明确聊天模块未启用。比赛功能尚未迁入官方 QQ，不为它新增或安排迁移验证。保留生产后台现有测试以及删除功能、数据兼容、权限隔离的保护性契约，不能把“名称含 legacy”当作未投产依据。功能投产或退役时同步核对清单；新增测试未分类会报错，避免静默漏测。

## 运行入口

以下 `uv run` 前缀同时提供锁定的后台依赖及官方 QQ adapter；Windows 若只有 Python 模块入口，可将 `uv` 写成 `python -m uv`。

```sh
uv run --frozen --python 3.12 --with nonebot-adapter-onebot==2.4.6 --with-requirements qq-official.requirements.txt python scripts/run_tests.py tests/test_help_menu.py
```

后文以 `python scripts/run_tests.py ...` 展示可替换的命令尾部，执行时保留上述前缀，或使用同一套已准备好的隔离虚拟环境。

显式 `--with nonebot-adapter-onebot==2.4.6` 与当前 uv.lock 一致：仅叠加 QQ requirements 时，uv 的临时环境可能遮蔽底层 OneBot adapter，导致共享后台测试收集失败。本次 Linux 实测已复现并验证该补充参数恢复导入；将来升级锁文件时同步核对版本。

| 修改级别 | 条件与命令尾部 |
| --- | --- |
| 低风险 | 纯文档检查链接、`git diff --check`、`git status --short`；无需 pytest。仅输出模板/菜单用 `python scripts/run_tests.py tests/test_help_menu.py tests/test_qq_custom_menu.py`；涉及命令分流不再视为纯文案 |
| 局部 | `python scripts/run_tests.py tests/test_help_menu.py::test_common_help_commands_are_recognized`；或文件加 `-k name`。最终覆盖本次修改相关的正常、异常和边界行为，不只跑曾失败的节点 |
| 模块 | `python scripts/run_tests.py --group mycard`，按下表补充消费者；多个 `--group` 自动去重 |
| 完整生产回归 | `python scripts/run_tests.py --group production`；核心状态/权限、公共接口、跨模块、依赖升级、生产阶段验收必须执行。Linux 上运行，不包含未投产功能 |

每次仓库交付仍执行 `git diff --check` 和 `git status --short`。配置或依赖改变时补充 `uv lock --check`；单纯文案不反复检查依赖锁。语法检查仅针对改动 Python 文件（`python -m py_compile 文件`），不能代替功能测试。

## 模块与依赖

| 分组 | 拥有的生产模块 | 修改时关注的消费者/额外验证 |
| --- | --- | --- |
| `qq` | `qq_official/`、官方事件、菜单、每日一卡、绑定、通知 | 单个功能优先文件；协议、权限、平台状态或通用投递接口变化执行 production |
| `cards` | 卡片主库、别名、检索、卡图与同步 | 补充 qq 对应卡片/别名/卡图文件；身份映射或公共 catalog 接口变化执行 production |
| `mycard` | `services/mycard*`、归档、采集、统计、网页、卡组渲染 | `test_qq_migration.py`、`test_front_decks_reply.py`、`test_history_markdown.py`；使用卡图时补充 cards。仅 MyCard 内部变化可用模块验证；归档结构/公共接口变化执行 production |
| `prices` | Cardrush、集换社、桥接、报价/曲线与日报 | `test_qq_card_actions.py`、`test_qq_migration.py`；卡片身份变更补充 cards；跨模块数据契约变化执行 production |
| `media` | 解析、音视频、翻译、裁定 | `test_official_shared_video.py`、`test_qq_migration.py`；路由变化补充 qq |
| `editors` | output editor、source publisher、组合模板 | `test_help_menu.py`、`test_qq_custom_menu.py`；事务/发布路径与权限变化补充 deployment，公共权限变化执行 production |
| `persistence` | SQLite、迁移、repository 与旧数据 API | 生产核心数据模块，改动执行 production，使用合成数据而非生产库 |
| `deployment` | 元数据、部署脚本、隔离契约、测试入口自身 | 改动单个脚本先对应文件；依赖/启动/全局配置改变执行 production；工具自身变更可只验证 runner 和受影响命令 |

分组是人工维护的导航，不是自动依赖分析器。`test_catalog_service`、`test_qq_migration`、`test_qq_alias_choices` 等同时被其他测试导入；改夹具时用 `rg -n 'from test_catalog_service|import test_catalog_service' tests` 查消费者，注意字符串里的子进程脚本。共享数据模型、入口初始化、schema 不能只凭文件名选单组。

## 隔离、输出与结果复用

- 在无真实 `.env*` 的临时源码副本运行；入口遇到配置文件会拒绝执行。入口为子进程设置空配置、临时 HOME/XDG 目录并清除继承的业务环境变量；这不是网络沙箱，新增用例仍须 mock 外部调用，不启动真实入口或读取生产数据。已有用例可能写源码相对路径，生产工作树不作为测试工作目录。
- 每文件独立 pytest 进程，保持现有 CI 的隔离方向；NoneBot 初始化及 `sys.modules` 改动使直接 `pytest tests` 不可靠。未证明无污染前不合并进程或启用 xdist。
- 默认每文件一行摘要；失败显示短 traceback，跳过显示原因，warning 数保留在摘要，完整输出保存在 `.cache/test-runs/<时间>/`。不会使用 `--disable-warnings`、修改断言、忽略退出码或遇到首个失败就中止剩余文件。`summary.json` 保存时间、日志行数/字节、退出码；收集错误和零选中也返回失败。
- `--list` 只列范围、不导入测试；`--verbose` 展开全部输出；`--durations 10` 将慢用例明细写入日志。需要深入定位时在同一隔离环境对失败文件直接运行 `python -m pytest -q --tb=long 文件`。
- 不缓存“已通过”来自动跳过测试，不把 `--lf` 当交付验证。连续迭代仅复用代码、依赖、环境及夹具均未受影响的结果；说明复用范围。默认保留 pytest/uv 缓存，不反复安装依赖或清空缓存；首次冷启动和后续热缓存计时分开解释。
- 无关失败记录节点、源码版本、环境、复现命令和原因；不自行修改业务、放宽断言或标记 xfail。本地/模拟结果、Linux 检查、CI、生产服务及真实 QQ 验收分别报告。

## 审查结论与待确认优化

现有 AGENTS.md 本身没有要求每次全量回归，问题在于缺少明确命令和作用域。手动 compatibility workflow 只覆盖部署、持久化、编辑器、QQ、部分归档，不能称为完整回归；原先它与 deploy workflow 的进程分组方式不完全一致。本次仅统一两者的测试命令为分文件入口并修正 adapter 参数，保留测试范围、工作流触发及生产发布逻辑。

测试成本主要来自重复解释器/NoneBot 初始化、内嵌子进程、HTTP/渲染/数据库夹具与真实等待。AST 静态统计有 40 处 subprocess 调用、37 处 sleep 调用（不含字符串脚本；sleep(0) 多为必要的调度让步）。不能据此认定重复用例可删。当前没有证据支持删除具体测试。

以下后续方案需确认后实施：

1. 将跨文件导入的构造器/夹具迁到无业务初始化副作用的 helper/conftest，逐批比较收集项和通过结果，再考虑合并干净文件以减少进程启动；不直接全仓重构。
2. 对缓存 TTL 测试（如 `test_mycard_front_cache.py` 的实际 1.05 秒等待）使用可控时钟；保留真正的并发/调度测试。这涉及测试语义，当前不改。
3. 调查 SQLite 文件字节比较失败，确认只读连接/WAL checkpoint 是否改变物理表示；如需改为逻辑快照，必须同时保留“无业务写入”的检测能力，再审批断言变更。
4. 建立一次生产范围的行/分支覆盖率基线（新增开发工具、合并子进程数据），识别实际缺口后再定阈值；不因未测得覆盖率而声称已提高，也不使用用例总数代替覆盖率。

本次未删除或改写现有用例、断言或测试语义。未投产测试保留在仓库，但不进入默认生产计划。

## 2026-12-12 实测记录

环境：Linux、Python 3.12.3、pytest 8.4.2，`deb9733` 的临时源码副本，加本次测试入口/清单；后台依赖 uv.lock，QQ adapter 1.7.4、OneBot adapter 2.4.6。测试未加载生产配置。Windows 另验证测试入口、部署配置与 persistence，共 22 passed；pyflakes、YAML 解析、uv lock 检查及 diff 检查通过。

- 首轮 131 个生产测试文件耗时 **255.23 秒**，pytest 原始输出 **1,281 行 / 103,890 字节**。包含前述 adapter 遮蔽导致的收集/子进程失败，不能当作有效的全量通过或公平性能基线。
- 修正验证命令后定向复验，并加入入口自身 7 项检查；按每文件最新结果合并为 **1566 passed、4 failed、0 skipped**（132 文件）。这是首轮加定向复验的合并结果，不是声称在最终环境中重新跑过一次全量。两批复验分别 33.69 秒、23.70 秒，未重复运行其余已通过文件。
- 临时副本的 `update.sh` 曾含 CRLF；核对 Git blob 为 LF 后仅恢复副本的换行，部署测试通过，没有改仓库脚本。
- 同一环境、同一组 `test_help_menu.py` + `test_alias_undo_button.py`、相同 97 项通过，对比完整 pytest 输出（`--verbose`）与默认摘要：**25 行 / 2,342 字节 → 3 行 / 268 字节**，字节减少 **88.6%**，70 条 warning 计数仍在摘要，完整 warning 内容留在日志。耗时分别 **12.33 秒 → 19.89 秒**；单次采样存在负载/缓存波动，未观察到执行提速，不能宣传速度提升。主要节省来自缩小验证范围及减少对话日志，而不是减少断言执行。

剩余失败均位于未改动的既有测试和业务代码，未设为 xfail：

| 文件/节点 | 当前表现 | 定向复现命令尾部 |
| --- | --- | --- |
| `cardrush/test_artwork_price_identity.py::test_urara_three_pser_versions_match_distinct_histories_without_writing` | SQLite 文件字节改变，1 failed | `python scripts/run_tests.py tests/cardrush/test_artwork_price_identity.py` |
| `test_query_card_alias.py::test_query_lists_all_aliases_for_canonical_card_without_writes` | SQLite 文件 hash 改变，2 个参数失败 | `python scripts/run_tests.py tests/test_query_card_alias.py -k without_writes` |
| `test_official_bus.py::test_full_group_messages_dispatch_only_commands_and_preserve_passive_context` | 合成 Queries 对象缺少 `price_reports`，1 failed | `python scripts/run_tests.py tests/test_official_bus.py -k full_group_messages` |

前两类尚未判断是否存在业务写入，不能直接改成更弱的断言；第三类需确认后修复测试替身并重新验证。所有失败都会继续使生产完整回归返回非零，不因此阻止与之无关、已验证的测试工具交付。
