# Sothis 运行配置与路径迁移

用户于 2026-12-11 选择统一全部当前技术名称，同时迁移配置与数据路径，不保留旧名称兼容读取。本文描述目标布局和切换要求；实际执行结果另行记录，不能把目标布局当作生产已生效。

## 当前名称

| 对象 | 新名称 / 默认位置 |
| --- | --- |
| Python 模块与插件目录 | `sothis_bot` / `sothis_bot/plugins` |
| 项目与后台目录 | `sothis-bot` / `~/sothis-bot` |
| 官方 QQ 独立发布目录 | `~/sothis-qq` |
| 官方启动器 | `run_sothis_qq.py` |
| 官方适配器 | `SothisQQAdapter` |
| 后台服务 | `sothis-bot.service` |
| 官方服务 | `sothis-qq.service` |
| 文案与源码服务 | `sothis-output-editor.service` / `sothis-source-publisher.service` |
| 卡盒导入任务 | `sothis-jhs-official-import.service` |
| 官方配置 / 状态 | `~/.config/sothis-qq` / `~/.local/share/sothis-qq` |
| MyCard 归档 | `~/.local/share/sothis-mycard` |
| 卡片主库 | `~/.local/share/sothis-card-catalog/catalog.sqlite3` |
| 使用统计 | `~/.local/share/sothis-bot/usage.sqlite3` |
| 后台状态库 | `sothis_bot/data/sothis.db` |
| 配置变量前缀 | `SOTHIS_*`，官方配置为 `SOTHIS_QQ_*` |
| 后台 Cookie | `__Host-sothis_editor` |
| 官方按钮标记 | `sothis-qq:` |

MyCard、Cardrush、集换社等第三方名称及通用配置项保持原含义。`MYCARD_ARCHIVE_DIR`、`CARD_CATALOG_PATH` 等键名不变，但值须指向新位置。Git 历史、原作者和第三方版权、历史录像及卡组正文不作批量替换。

## 部署配置

Python 3.10–3.13；后台依赖使用 `uv.lock`，官方独立环境使用 `qq-official.requirements.txt` / `qq-official.lock`。新环境需要安装 Playwright Chromium；CairoSVG 需要系统 Cairo 库。

后台默认读取 `.env.prod`，可以通过 `SOTHIS_ENV_FILE` 指定其他配置文件。模板见 [配置示例](../.env.example)。官方入口使用独立 profile 与 systemd credentials，不读取后台凭据。

GitHub Actions 的 `main` 普通 push 会经 SSH 执行 `~/sothis-bot/update.sh`，更新后台代码与依赖并重启 `sothis-bot.service`。所需 Actions Secret 名称为 `SERVER_HOST`、`SERVER_USER`、`SERVER_SSH_KEY` 和可选的 `SERVER_PORT`。只在 GitHub 设置中安全填写，不能写入源码。用户已确认这是个人项目：代码改动验证后直接提交、推送和部署，接受重启造成少录当前对局，无需另行确认。仅文档提交可使用 `[skip ci]`，不重启服务。

`update.sh` 可通过 `SOTHIS_BOT_DIR` 指定后台目录。QQ 独立 release 不随后台普通推送自动更新；两个入口须分别验证。手动 `Sothis Bot compatibility checks` 工作流只做隔离验证。

### 官方 QQ 群录像转视频

仅在官方 QQ 独立服务中为 `SOTHIS_QQ_REPLAY_RENDERER` 指定受控 Linux 渲染器的绝对路径。未配置时不接单。按原有群权限接收消息，免 @ 需 QQ 开启[接收所有消息](https://bot.q.qq.com/wiki/develop/api-v2/autogen/event/group_message_create.html)并允许非 @ 事件。仅从事件顶层单个群文件的 QQ 附件地址下载，禁止重定向，下载限时 30 秒。

渲染器在单次私有工作目录运行，参数为 `--input <input.yrp 绝对路径> --output <新建 video.mp4 绝对路径> --speed 1.5`。应禁网、限制资源、隐藏聊天和重建整局，失败返回非零。调用方不继承业务环境，单进程组限时 20 分钟，最多同时处理一局并排队一局。使用系统已有的 prlimit、ffprobe 和 ffmpeg 检查视频及按需整段压缩至 29 MB 内。按 QQ [被动回复时限](https://bot.q.qq.com/wiki/develop/api-v2/server-inter/message/overview.html)给视频投递预留 5 分钟。结果仅回复原消息，不另发文件。切换前须在隔离目录验证渲染器和转码，回滚可撤掉该变量并恢复原独立 release。

## 切换要求

1. 保存受影响的源码、发布指针、服务定义和配置；确认数据目录的源与目标、剩余磁盘空间以及恢复路径。保留官方独立 release 中的现有差异，不拿后台代码直接覆盖。
2. 在空配置、临时用户目录和合成凭据下验证改名后的源码、插件加载、QQ 离线入口、数据库读取和发布流程。
3. 确认维护窗口，再停止所有受影响的数据写入进程；包括后台、官方服务、发布器以及读取归档的统计服务。活动观战可能因此失去尚未收到的录像，代码回滚不能恢复这些在途数据。
4. 对 SQLite 使用 backup API 保存一致性副本并执行 `PRAGMA quick_check`；目录改名时保持数据库及 WAL/SHM 文件成组、保留文件权限。只移动数据位置，不重写历史内容。
5. 同步改名模块、配置目录、数据目录、数据库文件与服务；仅更新配置键名及已确认的路径字段，不能对密钥值、用户文本或整个数据库做字符串替换。
6. 检查虚拟环境脚本的绝对路径、发布 symlink、systemd credentials、定时任务及工具箱统计服务的读取路径。新旧单位不能同时运行，否则会重复采集或投递。
7. 回读配置与权限，验证数据库完整性、记录数量、服务连接及真实归档增长；网页检查和 QQ 客户端验收分别记录。Cookie 改名后需要重新登录，旧按钮可能失效。

## 恢复

切换前必须保存旧源码、配置、服务启用状态与目录映射。失败时停止新服务，将同一份最新运行数据移回旧目录，恢复原配置、发布指针和服务定义，再启用原服务。已有数据库备份只用于数据损坏时的单独恢复，不能直接回灌覆盖迁移后新增的数据。

仅恢复代码不够：导入目录、环境变量、systemd credentials 与数据路径必须成套恢复。历史发布副本及旧迁移文档作为恢复记录保留，不再作为当前运行路径示例。

## 2026-12-11 切换前验证

- 当前源码、入口、测试与部署模板已使用新技术名称；依赖清单和锁文件内容未变。
- Linux 隔离环境按文件运行 128 个测试文件：首次 1446 passed、3 failed。修正 Windows 打包产生的部署脚本换行后，该文件复验 1 passed；最终有 1447 项通过、2 项既有失败。
- 两项失败分别为价格历史测试比较 SQLite 文件字节、通知测试的合成对象缺少 `price_reports`；均在改名前的源码和相同隔离环境中复现，未为更名任务改动业务或放宽断言。
- 官方 QQ 独立发布副本保留原有代码差异，仅转换技术名称；官方入口、迁移、文案和发布器回归合计 107 passed，离线启动通过。
- Python 语法、文档链接及 `git diff --check` 通过。服务器配置和 Git 已备份，10 个数据库的一致性副本全部通过 `PRAGMA quick_check`。
- 此记录时生产服务仍使用原目录，尚未提交、推送或执行运行目录切换；QQ 客户端未验收。

## 2026-12-11 生产切换完成

用户进一步明确授权立即切换，接受当前在采对局中断，并授权提交、推送到 `main`。源码提交为 `ed7719b`，带 `[skip ci]`；GitHub 回读确认该提交没有触发 push 工作流。

- 后台仓库已 fast-forward 到该提交并迁至 `~/sothis-bot`，模块与状态库分别改为 `sothis_bot` 和 `sothis.db`；工作区干净。
- 官方运行根目录迁至 `~/sothis-qq`，当前发布为 `releases/sothis-runtime-20261211`。独立源码发布器使用 `~/sothis-qq/source-manager`，保留原版本差异，不从后台仓库覆盖其业务实现。
- 官方配置、状态、MyCard 归档、卡片主库和使用统计均移至本文的新位置。仅更新配置键与路径字段；凭据值和权限已核对不变，历史录像与卡组内容未改写。
- 后台、官方 QQ、文案、发布器、手机桥接和网站统计六项服务均 active，检查时 `NRestarts=0`。官方日志确认重新连接；旧服务定义已退役，没有同时运行新旧实例。
- Cardrush 代理的配置引用已更新；MyCard 观战隧道没有重启，PID 与启动时间保持不变。
- 工具箱的统计服务路径及相关文档已同步，独立仓库提交为 `c97c918`，17 项统计服务测试通过。此项未重新发布工具箱前端。
- 迁移后的 10 个数据库再次通过完整性检查。切换前的录像数为 144459、卡组观测数为 113946；切换后检查分别为 144467、113952，确认实际归档继续增长。
- 榜单、卡组统计和文案页面的回环 HTTP 检查返回 200，未登录会话接口返回 401。公网使用常见浏览器 User-Agent 访问页面和榜单返回 200；默认脚本 User-Agent 被拒绝。网站统计接口返回 200，卡组历史、覆盖统计和机器人使用统计均为 available。手机桥接健康检查正常，实际版本查询返回 50 条，价格查询返回 1 条。

恢复材料保存在服务器受限目录 `~/sothis-rename-s7t4z_af/`：`backup/` 包含配置、Git bundle 和 10 个一致性数据库副本；`retired-units/` 保留原服务文件；`migration_helpers.py`、`migrate.py` 和 `switch.json` 记录转换、恢复操作与切换状态。该目录含私密配置，不应上传 Git 或公开分享。

需要恢复时先重新核对当前改动和新增数据，再使用保存的目录映射与原配置成套恢复；不要在服务运行时直接覆盖数据库，也不要不经检查重复执行迁移脚本。已中断的在途观战不能靠回滚补回。真实 QQ 客户端显示、按钮与登录体验未在本次任务中验收。
