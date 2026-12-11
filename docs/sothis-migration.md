# HikariBot → Sothis Bot 迁移与交接

## 品牌与范围

- 正式产品名称：**Sothis Bot**；简称：**Sothis**；原名称：HikariBot。
- 开发组织：**SRDS Labs（神人科技）**；全称：**Supreme Realm of Divine Souls**。
- 正式仓库：[srds-labs/SothisBot](https://github.com/srds-labs/SothisBot)。
- Sothis 来自古埃及天狼星女神，象征星辰、光明、时间、秩序与信息传递，继承 Hikari 的光明意象。
- 此次仅迁移 GitHub 仓库及修改源码中的品牌标识。生产升级、服务重启、正式 Release、QQ 平台资料修改均须另行明确授权。

## 仓库迁移记录（2026-12-11）

迁移起点为 `main` 的 `a1165d89f5c182bb1298abf04f0349e8f6271936`，本地与远程一致。
受跟踪文件干净；原有未跟踪文档、脚本及测试临时目录不纳入本次提交。
本地旧 remote 为 `https://github.com/XLightGod/hikari-bot.git`，GitHub 实际源仓库已为 `xyk-one/hikari-bot`。

已使用 GitHub 官方 ownership transfer API，携带 `new_owner=srds-labs`、`new_name=SothisBot`，没有删除重建仓库。
迁移前后仓库 ID 均为 `1032937541`，全部远程 refs 及对应提交完全一致。
逐项回读确认 3 位贡献者、2 个 Star、9 个标签、3 个 Actions Secret 的名称和既有工作流清单保持一致。
迁移时 Issues/PR、Releases/发布附件、milestones、deploy keys 和 webhooks 均为 0；未启用 GitHub Pages。
GitHub 仓库描述和本地 `origin` 已更新。本地共享 Git 配置的其他 worktree 也会看到新 remote。

迁移前完整 Git bundle 已执行 `git bundle verify`，备份位于本机 Git 公共目录的
`sothis-migration-20261211/`，包含 `before.bundle`、原 remote、工作区状态、远程 refs 及迁移前后非敏感资产清单。
这些是本机恢复材料，不提交到仓库。bundle 只备份 Git，不代表备份了生产数据库或全部 GitHub 外部资产。

[GitHub 官方 transfer 说明](https://docs.github.com/en/repositories/creating-and-managing-repositories/transferring-a-repository)
说明历史、贡献及仓库资产随 ownership transfer 保留，旧 Git URL 自动重定向。
不要在旧地址创建新仓库，否则会破坏重定向。某些高使用量仓库的旧名称会被永久保留，不能承诺一定可转回原地址。

## 已修改与保留的名称

| 对象 | 本次处理与理由 |
| --- | --- |
| README、GitHub 描述、项目链接 | 使用 Sothis Bot / SRDS Labs 和新仓库地址 |
| Python 项目元数据 | `hikari-bot` → `sothis-bot`，同步 `uv.lock`；`tool.uv.package = false`，不发布新 Python 包、不改变依赖版本 |
| Python 模块与插件发现 | 保留 `hikari_bot`、`hikari_bot/plugins`；导入路径、相对资源路径、源码编辑器索引保持一致，无需建立第二套模块状态 |
| 用户可见品牌 | 管理页标题、页头、控制台标识、QQ 入口帮助、新 YDK 的作者注释改用新名称 |
| systemd 模板说明 | 只改 `Description`；文件名、工作目录和启动命令不改，未安装到生产 |
| 配置及启动入口 | 保留所有 `HIKARI_*` / `SRBS_*`、`.env.prod`、`bot.py`、`qq_bot.py`、`run_srbs.py` |
| 数据、缓存、日志、会话 | 原文件名和目录继续使用；`hikari.db`、Cookie `__Host-hikari_editor`、日志文件格式不变 |
| API、QQ 指令、插件内部标识 | 路由、消息/事件字段、`hikari-pair` 配对口令前缀、Java/Frida 标识、临时文件前缀、HTTP User-Agent 保持兼容 |
| 历史文档与原始归档 | 保留历史时点的名称、路径、截图描述、版权和贡献者记录，不批量改写旧 YDK/录像 |
| Docker/Compose/镜像 | 受跟踪仓库内没有 Dockerfile、Compose 或镜像发布定义，本次不新增、不改任何 Volume/project/container 名称 |
| 外部网站和 QQ 平台 | `bot.xyk.one`、`ygo.xyk.one`、平台 AppID/账号/头像/显示名不变，平台改名另行授权和验收 |

不需要自动迁移数据：继续读取原位置就是本次兼容方案。未来如需改 Python 模块、环境变量、服务或路径，
应另开迁移任务，先设计旧配置回退、双名称冲突处理和持久化状态迁移，验证后再切换；不要无差别全局替换。
根目录当前没有 LICENSE，GitHub 也未识别许可证；本次没有擅自添加许可证、改变版权人或重写第三方许可。

## 生产只读盘点

2026-12-11 检查时，以下服务均为 active。此记录只描述当时状态，不是新版本上线证明。

| 对象 | 现状及必须保留的路径 |
| --- | --- |
| OneBot 后端 | `bot.service`；`/home/xyk/hikari-bot`；提交 `a1165d8` |
| 官方 QQ | 用户服务 `srbs.service`；`/home/xyk/srbs/current` 指向 `/home/xyk/srbs/releases/history-chart-flow-5s1QFm3t` |
| 文案后台 | 用户服务 `hikari-output-editor.service`，同一 `srbs/current` |
| 源码发布器 | 用户服务 `hikari-source-publisher.service`，管理代码目录独立于 current |
| 手机桥接 | `jihuanshe-bridge.service`；`/home/xyk/hikari-bot/scripts/jihuanshe_bridge` |
| MyCard 转发 | `mycard-spectator-tunnel.service`，本次无变更 |
| 后端本地状态 | `/home/xyk/hikari-bot/hikari_bot/data/`，包含默认 `hikari.db`、日志及功能缓存 |
| MyCard 归档和管理员状态 | `~/.local/share/hikari-mycard/`，包含录像、卡组、数据库、规则、凭据及会话；保持权限 |
| 卡片主库 | `~/.local/share/hikari-card-catalog/catalog.sqlite3` |
| 使用统计 | `~/.local/share/hikari-bot/usage.sqlite3` |
| 官方 QQ 配置与状态 | `~/.config/srbs/`、`~/.local/share/srbs/`；systemd credentials 沿用原名 |

服务器 Git remote 仍为 `git@github.com:ParseeX/hikari-bot.git`；本次不修改生产配置。
服务器安装了 Docker，但机器人已核实为上述 systemd 部署；不据此推断主机上其他容器的归属或修改其挂载。
自建 Docker 用户升级时须显式沿用原 Compose project 名、命名卷及 bind mount 绝对路径，防止新目录名生成空卷。

## CI 与生产隔离

`.github/workflows/deploy.yml` 保持既有 `main` push 自动部署行为和旧服务路径。
迁移提交及补充提交均带 `[skip ci]`，依据 [GitHub 跳过工作流规则](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/skip-workflow-runs)
跳过 push 工作流。此标记只针对该次提交，下一次普通 push 仍可能把迁移代码一并部署，须提前确认生产授权。

新增 `.github/workflows/compatibility.yml` 只响应手动 `workflow_dispatch`，仅授予 `contents: read`，
使用临时配置做依赖锁校验和配置、部署脚本、持久化、MyCard、QQ、文案与源码编辑器回归，不访问生产凭据、不 SSH、不发 Release。
部署脚本测试通过替身命令验证，不会真正重启服务。保留的自动部署工作流不应通过“试跑”验收，以免触达生产。

## 获得生产授权后的升级步骤（尚未执行）

1. 重新确认后端 HEAD、工作区、服务运行时长、官方 current 指向、管理发布器路径和回滚版本均可用。
   检查正在进行的 MyCard 观战和手机会话，选择维护窗口；重启会中断在途连接，不能靠回退代码恢复遗漏消息或录像。
2. 在受限目录保存相关 systemd 配置、remote、原提交和 current 指向。备份现有配置、模板覆盖和状态目录；
   对正在写入的 SQLite 用 SQLite backup API/一致性快照，或在另行授权的停机窗口备份，不能只复制主 `.sqlite3` 文件而遗漏 WAL。
   不把凭据、用户数据和备份提交到 Git，不向日志打印其内容。
3. 验证服务器可读取 `git@github.com:srds-labs/SothisBot.git` 后，再更新服务器 remote。
   保留 `/home/xyk/hikari-bot`，不要重命名目录。后端采用 fast-forward 更新，不用 `reset --hard` / `git clean`。
4. 后端在原目录同步锁定依赖，按授权范围重启 `bot.service`。
   `update.sh` 也可能重启手机桥接：本次修改了桥接 unit 的 Description，其差异会命中现有脚本的 `.service` 变更检测。
   必须将桥接会话中断纳入维护范围；仅更新 OneBot 不会自动更新官方 QQ 的独立 release。
5. 官方 QQ 将审核过的提交构建成新的不可变 release，沿用原环境、profile、credentials、数据与模板覆盖，验证后切换 current。
   分别更新/重启授权的 `srbs.service` 和文案后台；源码发布器继续使用独立管理代码，不能将其 ExecStart 改为 current。
   如只更新后台页面，要确认实际发布机制包含 HTML 资源，不能假设业务 Python 文件同步会覆盖静态页。
6. 检查服务状态、新错误、健康端点、数据库/归档记录连续性、后台登录、QQ 查卡/别名/卡价/MyCard/配对、YDK 导出。
   确认原 Cookie/配置仍可用；真实 QQ 显示必须由客户端验收。观察一轮真实归档，不能把端口监听当成录像成功。
7. QQ 开放平台的正式名称、介绍、头像，以及外部文档/其他仓库引用，另行核对权限、审核要求后更新。
   本次不发布 Release；需要发行时单独决定版本号和发布范围。

## 回滚

- **源码品牌**：对本次提交执行普通 revert，保留后续用户修改；未授权部署时回退提交也必须带 `[skip ci]`。
  本地 Git bundle 可恢复旧 refs，不能用它覆盖现有工作区或用户数据。
- **本地 remote**：原值保存在 `remotes-before.txt`，可恢复；旧 GitHub 地址重定向可用性需先验证。
- **GitHub ownership**：需仓库及目标账号管理权限，再次 transfer 回 `xyk-one` 并尝试旧名 `hikari-bot`；
  旧名称保留策略、组织权限和外部集成影响需重新确认。不要创建替代仓库，也不能把 Git bundle 当作 Issues/Stars 的恢复方式。
- **未来生产升级**：后端恢复维护窗口前记录的代码与依赖；官方 QQ 恢复此前保留的 release/current，按授权重启受影响服务。
  本次没有数据库 schema 改动，不应回灌旧数据库覆盖升级后产生的新消息、录像和用户操作；如发现数据问题另行评估。
- **限制**：代码回滚无法撤销停机、丢失的在途事件、外部通知或 QQ 平台审核。上述步骤未在生产执行。

## 验证与待办

本地在只包含受跟踪源码的隔离副本、空配置和临时用户目录中运行，未读取本机真实配置：

- `uv lock --check --offline` 通过；解析锁文件确认 120 个第三方依赖条目完全不变，仅项目自身更名。
- Python AST、systemd 模板结构、手动 CI 触发器/只读权限检查、`git diff --check` 通过。
- 管理页以本地资源在 1280px 和 390px 浏览器视口渲染，标题和品牌正确、无横向溢出；未登录真实后台。
- Windows 全量首次因 Cairo DLL 搜索路径缺失中断；显式使用已安装的 GTK Cairo 后，结果为 **1437 passed、4 skipped、2 failed、6 errors**。
  `test_official_bus` 的旧合成对象缺少 `price_reports`；在迁移前 `a1165d8` 副本中复现同样错误。
  `test_safe_update` 和源码编辑器测试受进程全局状态/Windows 环境影响；源码编辑器独立进程结果为 **2 passed、6 skipped**，
  跳过原因是 Windows 符号链接权限；原提交的安全更新测试另因找不到 Bash 失败。未为此次品牌任务修改这些历史测试或放宽断言。
- 按文件隔离的本地兼容性回归合计 **156 passed、10 skipped**：部署/持久化 15 passed + 4 skipped，
  官方 QQ 30 passed，QQ 迁移 33 passed，文案后台 36 passed，源码编辑器 2 passed + 6 skipped，MyCard 40 passed。
  `qq_bot.py` 离线入口和 `--help` 正常，不连接 QQ。本机现有 adapter 为 1.7.1，Linux CI 将按项目要求安装 1.7.4。
  不能将上面的全量结果描述为全部通过。
- [GitHub Linux 兼容性 CI](https://github.com/srds-labs/SothisBot/actions/runs/48736938989) 在提交 `45567ef` 上成功：
  **167 passed、0 skipped**（部署/持久化 20，官方 QQ 30，QQ 迁移 33，文案后台 36，源码发布/回滚 8，MyCard 40）。
  QQ adapter 实际安装 1.7.4，离线入口成功；依赖锁校验成功。该项目 `tool.uv.package = false`，没有 wheel/镜像发布构建，
  本次验证为锁定依赖安装、导入/离线启动与回归测试，未发布任何构建产物。
- 推送后再次只读检查：后端仍为 `a1165d8`，官方 current 与全部六项服务的启动时间均和迁移前一致；
  GitHub 只新增上述手动验证运行，没有触发生产部署。迁移主提交为 `af85756`，CI 修正提交为 `45567ef`，均带 `[skip ci]`。
  最后的交接补充只修改本文，不改变已通过 CI 的运行代码和工作流。

本地 `git diff --check` 通过，受跟踪工作区干净，原有未跟踪文件清单与迁移前完全一致。

生产部署、真实 QQ 客户端显示、平台资料更名与正式 Release 均未执行。
仓库转移已直接完成，不需要用户手工创建目标仓库或重新上传代码。
后续如 GitHub App 安装按仓库授权导致组织内不可见，应在组织的 GitHub Apps 安装设置中单独授权 SothisBot，不能通过分享 Token 处理。
