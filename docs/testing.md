# 测试与验证

## 范围与现状

生产验证面向官方 QQ、已运行的后台共享服务、MyCard 归档/网页、卡库与卡价、文案编辑器、源码发布器和部署边界。2026-12-12 通过 SSH 只读确认后台及三个用户服务 active，后台提交为 `deb9733`；官方 QQ 使用独立 release，测试仓库通过不等于该 release 或真实客户端通过。

仓库使用 pytest 8（`uv.lock`），混合 pytest 函数与 unittest/异步 TestCase；共享 fixture 由 `tests/conftest.py` 按需加载，覆盖率由 `.coveragerc` 配置，不设强制阈值。第一阶段优化前有 132 个测试文件、920 个 `test_*` 函数（不等于参数展开后的用例数），81 处跨测试模块导入。已有参数化与临时 SQLite/HTTP mock 夹具，不应为了减少数量删掉边界场景。

`tests/suites.json` 明确分组和排除原因。`production` 是所有生产组的并集，不是扫描整个仓库运行所有测试。当前不安排 `test_local_llm.py`：README 明确聊天模块未启用。比赛功能尚未迁入官方 QQ，不为它新增或安排迁移验证。保留生产后台现有测试以及删除功能、数据兼容、权限隔离的保护性契约，不能把“名称含 legacy”当作未投产依据。功能投产或退役时同步核对清单；新增测试未分类会报错，避免静默漏测。

官方 QQ 测试群聊天使用独立的 Responses 客户端，与未启用的 OneBot 本地模型分开。`qq` 组含 `test_qq_chat*.py` 和 `test_setup_qq_chat.py`，使用模拟 HTTP、临时用量库、合成 QQ 事件与模拟服务管理。麦麦接入还需运行 editors 组。涉及跨群授权与消息投递执行 Linux production。独立麦麦实例使用临时目录、模拟上游验证双群与未选择群，不得连接生产凭据或把联调当成实群验收。真实接线脚本不作为测试命令执行。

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

分组是人工维护的导航，不是自动依赖分析器。卡库及 matcher fixture 已迁入 `tests/support/`，函数作用域的 `catalog` 与 `matchers` 由 conftest 提供；仍有 `test_qq_migration`、`test_qq_alias_choices` 等被其他测试导入。改夹具时同时搜索 fixture 参数、`support` 导入和跨测试模块导入，注意字符串里的子进程脚本。共享数据模型、入口初始化、schema 不能只凭文件名选单组。

## 隔离、输出与结果复用

- 在无真实 `.env*` 的临时源码副本运行；入口遇到配置文件会拒绝执行。入口为子进程设置空配置、临时 HOME/XDG 目录并清除继承的业务环境变量；这不是网络沙箱，新增用例仍须 mock 外部调用，不启动真实入口或读取生产数据。已有用例可能写源码相对路径，生产工作树不作为测试工作目录。
- 每文件独立 pytest 进程，保持现有 CI 的隔离方向；NoneBot 初始化及 `sys.modules` 改动使直接 `pytest tests` 不可靠。未证明无污染前不合并进程或启用 xdist。
- 默认每文件一行摘要；失败显示短 traceback，跳过显示原因，warning 数保留在摘要，完整输出保存在 `.cache/test-runs/<时间>/`。不会使用 `--disable-warnings`、修改断言、忽略退出码或遇到首个失败就中止剩余文件。`summary.json` 保存时间、日志行数/字节、退出码；收集错误和零选中也返回失败。
- `--list` 只列范围、不导入测试；`--verbose` 展开全部输出；`--durations 10` 将慢用例明细写入日志。需要深入定位时在同一隔离环境对失败文件直接运行 `python -m pytest -q --tb=long 文件`。
- 不缓存“已通过”来自动跳过测试，不把 `--lf` 当交付验证。连续迭代仅复用代码、依赖、环境及夹具均未受影响的结果；说明复用范围。默认保留 pytest/uv 缓存，不反复安装依赖或清空缓存；首次冷启动和后续热缓存计时分开解释。
- 无关失败记录节点、源码版本、环境、复现命令和原因；不自行修改业务、放宽断言或标记 xfail。本地/模拟结果、Linux 检查、CI、生产服务及真实 QQ 验收分别报告。

## 第一阶段审查结论（历史）

现有 AGENTS.md 本身没有要求每次全量回归，问题在于缺少明确命令和作用域。手动 compatibility workflow 只覆盖部署、持久化、编辑器、QQ、部分归档，不能称为完整回归；原先它与 deploy workflow 的进程分组方式不完全一致。本次仅统一两者的测试命令为分文件入口并修正 adapter 参数，保留测试范围、工作流触发及生产发布逻辑。

测试成本主要来自重复解释器/NoneBot 初始化、内嵌子进程、HTTP/渲染/数据库夹具与真实等待。AST 静态统计有 40 处 subprocess 调用、37 处 sleep 调用（不含字符串脚本；sleep(0) 多为必要的调度让步）。不能据此认定重复用例可删。当前没有证据支持删除具体测试。

以下是第一阶段提出的方案；用户已授权第二阶段实施，落实情况见后文：

1. 将跨文件导入的构造器/夹具迁到无业务初始化副作用的 helper/conftest，逐批比较收集项和通过结果，再考虑合并干净文件以减少进程启动；不直接全仓重构。
2. 对缓存 TTL 测试（如 `test_mycard_front_cache.py` 的实际 1.05 秒等待）使用可控时钟；保留真正的并发/调度测试。这涉及测试语义，当前不改。
3. 调查 SQLite 文件字节比较失败，确认只读连接/WAL checkpoint 是否改变物理表示；如需改为逻辑快照，必须同时保留“无业务写入”的检测能力，再审批断言变更。
4. 建立一次生产范围的行/分支覆盖率基线（新增开发工具、合并子进程数据），识别实际缺口后再定阈值；不因未测得覆盖率而声称已提高，也不使用用例总数代替覆盖率。

第一阶段未删除或改写现有用例、断言或测试语义。未投产测试保留在仓库，但不进入默认生产计划。

## 2026-12-12 第一阶段实测记录

环境：Linux、Python 3.12.3、pytest 8.4.2，`deb9733` 的临时源码副本，加本次测试入口/清单；后台依赖 uv.lock，QQ adapter 1.7.4、OneBot adapter 2.4.6。测试未加载生产配置。Windows 另验证测试入口、部署配置与 persistence，共 22 passed；pyflakes、YAML 解析、uv lock 检查及 diff 检查通过。

- 首轮 131 个生产测试文件耗时 **255.23 秒**，pytest 原始输出 **1,281 行 / 103,890 字节**。包含前述 adapter 遮蔽导致的收集/子进程失败，不能当作有效的全量通过或公平性能基线。
- 修正验证命令后定向复验，并加入入口自身 7 项检查；按每文件最新结果合并为 **1566 passed、4 failed、0 skipped**（132 文件）。这是首轮加定向复验的合并结果，不是声称在最终环境中重新跑过一次全量。两批复验分别 33.69 秒、23.70 秒，未重复运行其余已通过文件。
- 临时副本的 `update.sh` 曾含 CRLF；核对 Git blob 为 LF 后仅恢复副本的换行，部署测试通过，没有改仓库脚本。
- 同一环境、同一组 `test_help_menu.py` + `test_alias_undo_button.py`、相同 97 项通过，对比完整 pytest 输出（`--verbose`）与默认摘要：**25 行 / 2,342 字节 → 3 行 / 268 字节**，字节减少 **88.6%**，70 条 warning 计数仍在摘要，完整 warning 内容留在日志。耗时分别 **12.33 秒 → 19.89 秒**；单次采样存在负载/缓存波动，未观察到执行提速，不能宣传速度提升。主要节省来自缩小验证范围及减少对话日志，而不是减少断言执行。

第一阶段剩余失败如下（第二阶段已修复，保留此表作为历史复现记录），未设为 xfail：

| 文件/节点 | 当前表现 | 定向复现命令尾部 |
| --- | --- | --- |
| `cardrush/test_artwork_price_identity.py::test_urara_three_pser_versions_match_distinct_histories_without_writing` | SQLite 文件字节改变，1 failed | `python scripts/run_tests.py tests/cardrush/test_artwork_price_identity.py` |
| `test_query_card_alias.py::test_query_lists_all_aliases_for_canonical_card_without_writes` | SQLite 文件 hash 改变，2 个参数失败 | `python scripts/run_tests.py tests/test_query_card_alias.py -k without_writes` |
| `test_official_bus.py::test_full_group_messages_dispatch_only_commands_and_preserve_passive_context` | 合成 Queries 对象缺少 `price_reports`，1 failed | `python scripts/run_tests.py tests/test_official_bus.py -k full_group_messages` |

第一阶段当时尚未判断前两类是否存在业务写入，第三类也未获修复替身的授权；当时所有失败仍使回归返回非零。第二阶段调查及修复结论见后文。


## 覆盖率与辅助设施

在同一 `uv run` 前缀后执行：

```sh
python scripts/run_tests.py --group production --coverage
```

`--coverage` 默认关闭；采集行和分支，不设置 fail-under、不为提高数字添加 omit/exclude。使用 coverage.py 的 [subprocess patch](https://coverage.readthedocs.io/en/7.18.0/config.html#run-patch) 覆盖内嵌 Python 子进程，按进程保存并合并数据。嵌套子进程已用独立 smoke 验证：子进程中命中的分支被记录，未命中的分支仍显示缺失。原始分片、`coverage.json`、`coverage.log` 保存在本次报告目录；合并或生成报告失败会使入口非零退出，不伪装成测试通过。

统计范围固定为 `sothis_bot/`、`scripts/`、`deploy/`，包含这些目录里未执行的文件；测试辅助代码和第三方库不进入分母。未投产代码没有额外安排测试，但可能作为未覆盖文件出现在总览中，不能把总览称为“已投产功能覆盖率”。根目录启动器不在此分母中，其测试仍运行；真实 QQ、网络和生产配置验收不由覆盖率替代。重点结合模块明细，而非只看总分。

- `tests/support/catalog.py`：每文件进程内只初始化一次合成模板，commit 后明确 close，确保 WAL 数据落入主库；每个测试复制独立数据库。模板只供读取，不将可写连接或业务状态提升到 session 作用域。两个隔离用例验证写入副本不会改变模板。
- `tests/support/matchers.py`：只在 fixture 调用时导入并注册替身，monkeypatch 自动恢复 `sys.modules` 和命令注册；不在 conftest 导入时初始化 NoneBot。
- `tests/support/sqlite.py`：以逻辑 dump、schema、user_version/application_id 前后对照，并用 SQLite authorizer 记录被测路径新连接的 DML/DDL/版本写入尝试（含线程）；写后回滚或空更新也失败。辅助设施本身有负向测试。它面向本项目使用 `sqlite3.connect` 的查询路径，不是覆盖其他进程/驱动的通用数据库防火墙。
- 已替换 3 项失败及同类价格历史测试的物理字节断言；WAL checkpoint 在逻辑内容不变时改变主库字节的情况有确定性复现。真实归档文件完整性、未打开的 opaque 旧数据、明确关闭且无 WAL 的隔离数据库仍可保留字节断言，不进行全仓机械替换。
- `tests/support/clock.py`：墙上时间由测试推进，sleep 仍挂起 Future，保留取消语义。仅替换被测模块的 asyncio 代理，不全局替换 asyncio.sleep。调度用例验证第一次刷新、推进一个周期、再次刷新、取消正在等待的任务；不需要原来的 1.05 秒实际等待。真正的超时/并发、调度让步及取消测试保留。

`summary.json` 的 `seconds` 是总时长，`results[].seconds` 是每个 pytest 子进程时长；差值 `overhead_seconds` 包括日志/摘要处理、临时目录清理，覆盖率模式下还包含合并和报告。因此性能比较必须采用相同 coverage 模式，并区分总时长与入口自身开销。


## 第二阶段失败分类与执行约定

- **过时断言（SQLite）**：原来报告的 3 个 SQLite 失败不是查询改变业务内容。逻辑快照和写审计验证为只读；辅助测试能稳定复现“WAL checkpoint 改变文件字节、内容不变”。在覆盖率基线中同一参数化测试又多失败了一个卡名参数，进一步确认该断言受连接回收/物理持久化时机影响。
- **过时替身（官方总线）**：手写 SimpleNamespace 未包含新增的 `price_reports`。现在用真实 `Queries(None, state=...)` 初始化全部属性，只替换本测试要观察的 handle；保留原有去重、权限过滤、被动消息上下文和跨群断言。
- **环境问题（第一阶段）**：uv overlay 遮蔽 adapter 和临时源码副本的 CRLF，已通过明确版本参数与 Linux/LF 副本解决；第二阶段前后使用同一依赖与换行策略，没有将环境错误标为跳过。
- **实际业务修改**：本阶段未发现需要修改业务逻辑才能解决的失败；未改动 `sothis_bot/` 或生产服务配置，不部署、不重启。

共享 fixture 的每用例副本和 authorizer 负向检查增加了可靠性测试；原有测试函数、参数化场景和断言意图保留。跨测试模块的静态 ImportFrom 数量从 81 降为 70，尚余的依赖逐步处理，不为追求一次归零批量重构。卡库 seed 是函数测试的合成输入缓存；卡库导入本身的直接测试依然每次执行，不将缓存当成对导入逻辑的替代验证。


## 2026-12-12 第二阶段量化结果

Linux / Python 3.12.3 / pytest 8.4.2 / coverage.py 7.18.0；QQ 1.7.4、OneBot 2.4.6。优化前采用 `2413237` 的测试，加同一覆盖率采集入口及配置；优化后采用本次修改。二者顺序运行在不同临时源码副本，不并行争用资源；分母完全相同，为 15,585 条语句、5,228 个分支。原有 pytest 文件中的收集项数量全部保持不变，仅入口检查增加 2 项、辅助设施新增 8 项。

| 指标 | 优化前 | 优化后 |
| --- | ---: | ---: |
| 完整生产回归 | 1565 passed / 5 failed / 0 skipped | 1580 passed / 0 failed / 0 skipped |
| 通过率 | 99.68% | 100% |
| 全量耗时（开启覆盖率） | 431.39 秒 | 413.72 秒（减少 4.09%） |
| 行覆盖率 | 79.96%（12462/15585） | 80.06%（12477/15585） |
| 分支覆盖率 | 68.96%（3605/5228） | 69.19%（3617/5228） |
| 行+分支综合覆盖率 | 77.20% | 77.33% |
| 默认终端输出，含失败详情 | 201 行 / 14,240 字节 | 135 行 / 9,686 字节 |
| 保留的原始 pytest 日志 | 673 行 / 56,075 字节 | 614 行 / 51,852 字节 |

默认输出减少主要因为失败详情不再出现，日志机制本身保持不变，未屏蔽 warning。统计排除了 uv 安装日志。覆盖率新增 15 行、12 个分支；逐文件比较已执行行和分支集合，没有减少项，不只是总百分比提高。全量为单次配对采样，不能将 4.09% 作为所有机器上的稳定收益；日常性能另见下面的多轮采样。

关键模块优化后基线（只表示该生产测试集合所覆盖的源码）：

| 模块 | 行覆盖 | 分支覆盖 |
| --- | --- | --- |
| 官方 QQ | 2978/3636（81.90%） | 988/1410（70.07%） |
| MyCard archive | 3097/3416（90.66%） | 938/1150（81.57%） |
| card_catalog.py | 271/281（96.44%） | 95/104（91.35%） |
| persistence | 267/303（88.12%） | 50/66（75.76%） |
| scripts | 1382/2021（68.38%） | 478/770（62.08%） |
| deploy | 38/140（27.14%） | 11/44（25.00%） |

部署工具覆盖较低，静态脚本契约检查不等于执行了所有部署分支；本阶段没有为提高该数字执行生产部署。后续按真实风险补充合成环境用例，不为未投产功能安排测试，也不设一个统一覆盖率门槛。

原始证据在本机 `.cache/test-audit-phase2/`，Linux 隔离副本及覆盖率分片位于 `/tmp/sothis-tests-phase2-AeC635/{before,after}/.cache/test-runs/`；均为合成数据测试产物，不含生产配置。Git 交付采用 `[skip ci]`，业务源码、部署工作流、服务及官方 release 不变。


### 日常测试耗时与入口开销

不启用覆盖率，选同一组 187 项：`test_alias_undo_button.py`、`test_help_menu.py`、`test_mycard_front_cache.py`、`test_card_search_tolerance.py`。在同一个解释器及依赖环境中按前/后、后/前、前/后交替运行，避免固定先后顺序；每次仍用全新的临时配置、HOME 和用例数据，不跨轮复用通过结果。

| 指标 | 优化前 | 优化后 |
| --- | --- | --- |
| 三轮耗时 | 16.881 / 15.286 / 16.955 秒 | 11.006 / 10.702 / 10.377 秒 |
| 中位数 | 16.881 秒 | 10.702 秒（减少 36.60%） |
| pytest 进程之外的中位开销，含入口 Python 启动 | 0.062 秒 | 0.060 秒 |
| 每轮终端输出 | 5 行 / 412 字节 | 5 行 / 411 字节 |
| 结果 | 每轮 187 passed | 每轮 187 passed |

这组样本专门覆盖被优化的共享夹具和调度测试，不将 36.60% 外推为整个项目的收益。原第一阶段 12.33 → 19.89 秒是两次单样本，未控制负载，不能归因于摘要入口；本次入口外层开销约 0.06 秒，没有复现数秒的固有开销。保留安全的文件级隔离，不通过合并污染风险较高的进程追求速度。

完整回归、子进程覆盖率 smoke、逐文件收集数量/执行行/执行分支对比、辅助代码 pyflakes、改动 Python 语法、uv lock 与 git diff 检查均已完成。仓库原有的测试分组和分级验证策略不变；覆盖率仅按需运行。
