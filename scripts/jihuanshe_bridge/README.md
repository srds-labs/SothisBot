# 集换社手机桥接

机器人通过本机 HTTP 服务调用已授权 OPPO 上的微信小程序，再与原有 Cardrush SQLite 库合并结果。微信登录态留在手机内；HTTP 不提供任意脚本执行入口。

## 用户使用

发送 `卡价 原石之皇脉`（或 `卡价查询 原石の皇脈`、卡密），等待罕贵列表，再回复编号或 `SR`、`UTR` 等列表中的名称。选择有效期 3 分钟，回复 `取消` 结束。同一罕贵下不同卡包编号分别展示，不合并成一个价格。原来的尾部罕贵和卡包过滤仍支持，例如 `卡价 原石之皇脉 SR LOCR`。

- 集换社：该版本 `min_price` 为人民币最低价，价格历史最新日期的 `price` 为集换价；不使用 `avg_price` 冒充集换价。
- Cardrush：读取原有数据库最新买取记录，保留日元；数据库无记录与接口故障分别提示。最终结果省略括号说明和日期，查询过程只显示选择列表和结果。
- 先用卡片库解析日文原名，原文查询集换社。上游 `name_origin` 实际为中文别名，用中文正式名/别名辅助核对，不能当日文名过滤。
- 原文无结果时，使用 Unicode NFKC 等价写法补查，例如 `The Fallen ＆ The Virtuous` → `The Fallen & The Virtuous`；展示仍保留日文原名，结果继续校验卡名，排除同时命中的卡套。
- Cardrush 按卡片名称、完整编号及罕贵同时核对，避免把日亚版、其他卡包或类似名称混入。

### 日版价格查询

发送 `日版价格查询 原石之皇脉` 或 `日版卡价查询 原石之皇脉`，按相同流程选择罕贵。仅显示人民币日版最低价和 Cardrush 日元买取价，不读取或展示集换价。

按用户指定的字面规则匹配卖家出品备注：包含 `日版`，或单独的 `日` 字（前后为空白、标点或文本边界）。`今日发货`、`日文`、无备注均不匹配。使用 `remark_only`，缺失时读取 `remark`；不根据卡片日文名称、卖家所在地或无备注推断日版。此结果表示备注匹配，不验证实物产地。

完整读取卖家分页后，按卖家最低出品价由低到高读取具体出品，跳过零库存和已下架条目。找到匹配价格后，仅继续检查起价更低的卖家。同一罕贵的不同卡包分别处理；没有匹配与读取失败分别提示。最多读取 100 页，每个版本受查询超时限制；分页不完整、页数变化或低价卖家详情失败时不把部分结果当作最低价。这种查询需要读取备注，通常比普通卡价查询慢。

## 已验证环境与边界

OPPO Android 16、Frida 17.18.0。微信 8.0.79（3182）和 8.0.80（3200，2026-11-24 验证业务上下文与生命周期方法）的运行库均在已验证 SHA-256 列表中；未知运行库仍拒绝使用，微信升级后需重新验证。8.0.80 的 Java 业务运行对象接口保持兼容，旧版单一校验值曾在升级后阻止全部查询恢复。

后台执行通过已定位的 JS 运行对象直接调用 `resume()` / `pause()`，不再访问混淆后的私有字段。微信 8.0.79 曾使旧路径 `hl.a.b` 失效，表现为上下文恢复成功后立即出现 `RPCException`；这类错误与 ADB 授权失败分属不同阶段。

日常连接使用手机主动建立的 SSH 反向通道，不依赖无线 ADB 端口、电脑 USB 或虚拟屏。ADB 仅用于首次安装和维修。手机 Magisk `service.d` 在开机后启动监护脚本，分别监护 SSH 客户端、受限 SSH 服务和既有 Frida 服务；子进程退出后约 5 秒重启，断网时有限等待后重新连接。

手机 SSH 和 Frida 只监听环回地址。服务器上的反向端口为 `127.0.0.1:19245`（固定控制操作）和 `127.0.0.1:19246`（Frida）。手机连接密钥使用独立服务器账号 `sothis-jhs-tunnel`，只能建立这两个反向监听，不能在服务器执行命令；服务器控制密钥只能调用 `android/control.sh` 的固定操作，不能开启终端、转发或执行任意 shell。两端都固定主机公钥，不使用 `StrictHostKeyChecking=no`。私钥在使用它的设备上生成，不复制个人电脑密钥。

正常查询解除该小程序进程冻结并恢复 JS 循环，完成后若小程序不在前台则暂停循环；微信和小程序无需置顶，息屏也可查。会话失效时临时唤醒，经过微信正常入口重新打开小程序，然后回桌面并恢复原来的息屏状态。休眠和锁屏分别判断，避免手机已解锁但屏幕休眠时找不到入口。系统要求密码或首次解锁时报告 `awaiting_unlock`，等待用户正常解锁后重试，不关闭锁屏设置。

专用、长期供电手机可启用 `JHS_KEEP_FOREGROUND=1`：恢复成功后保留小程序前台，不再主动返回桌面或按息屏键；恢复失败仍恢复原来的屏幕状态。原后台模式仍是未配置时的默认行为。2026-12-19 后续观察发现，当前手机的后台模式出现持续 `js_not_started` 和频繁重建，前台常驻是针对这一现象验证的新模式，不能把早期短测成功当作全天稳定。

`JHS_DARK_PANEL=1` 必须与前台模式同时启用，并先安装 `android/foreground-display.sh`、`panel.jar` 和更新后的固定 SSH 控制脚本。它关闭主物理面板，不创建虚拟屏幕；系统保持 Awake，小程序保持前台。连接 AC/USB 时临时启用常亮，正常结束或 120 秒没有健康会话心跳后恢复面板及原设置；开机也会清理上次异常退出遗留的常亮设置。正常心跳只续租，不反复关闭用户手动点亮的面板。脚本没有任意命令入口，不更改解锁凭据，手机电源键仍可使用。

面板帮助程序源码为 `android/PanelPower.java`，Windows 上已有 JDK、Android SDK 36 和 build-tools 36.0.0 时运行 `android/build-panel.ps1`，输出 `.cache/jhs-panel/panel.jar`。把 JAR 和脚本安装到 `/data/adb/sothis-jhs/`，分别设置 600、700；同步 `android/control.sh` 和 `android/99-sothis-jhs.sh` 前先备份旧文件。停用时先调用固定操作 `foreground-display stop`，关闭两个环境开关并重启桥接，再恢复备份；若服务器不可达，手机端租约仍会自行到期。当前设备短测：亮屏前台 6/6 次成功，物理面板 Off 时 4/4 次成功；尚不代表全天可用率。

冷恢复从 `dumpsys activity activities` 的当前 ActivityRecord 关联到小程序 ProcessRecord，并核对 PID、进程名、启动时钟与开机标识，避免跨重启误认同号进程。只清理本服务记录且身份仍一致的小程序进程，不结束主微信或其他小程序。停止 SSH 模式的桥接不删除手机端常驻服务。

查询串行经过手机，单次失败有限重试并允许一次上下文重建。并发占用手机时返回忙；请求开始后每个 RPC 上限 25 秒，上游响应阶段最多 20 秒。启动和冷恢复可能短暂显示微信，耗时几十秒，不保证上游接口始终及时响应。

参考 [Magisk 自启脚本说明](https://topjohnwu.github.io/Magisk/guides.html)、[Android 首次解锁与 Direct Boot](https://developer.android.com/privacy-and-security/direct-boot)、[OpenSSH 授权与限制](https://man.openbsd.org/sshd.8)。

### 自动恢复与监测

- 每批通过校验的扫描数据会刷新健康和查价时间，含正常空库存。持续扫描时只续关屏租约和检查 SSH 连接，空闲 10 秒后恢复会话检查。普通查询优先。一般失败 5 秒后重试，等待用户解锁、版本适配或离线时每 30 秒检查。
- SSH 模式每秒读取 Linux `/proc/net/tcp` 的环回反向监听 inode。监听重建立即唤醒检查、清除旧的恢复冷却，并要求重新查价；即使断开和重连发生在两次采样之间，也可通过 inode 变化识别。不发送未认证的 SSH 探测连接，端口重现不等于查价恢复。
- 启动、微信版本变化、上下文重建、故障恢复，以及距离上次验证满 1 分钟时，真实查询一个固定版本的价格。默认 ID `119467`，可用 `JHS_HEALTH_VERSION_ID` 调整；无在售价格也是有效响应。不写入价格库或历史。
- 维护循环或 HTTP 操作连续 240 秒没有进展时触发重启。整个进程停止响应时由 60 秒 watchdog 发现，异常退出后等待 10 秒重启。恢复必须重新查价验证，不能仅凭端口打开或进程 active 判断。
- `/v1/health` 要求桥接密钥，返回缓存状态，不直接操作手机。维护时间超过 4 分钟或真实查价验证超过 10 分钟，监测方视为过期。

官方 QQ 独立运行每分钟监测，沿用管理通知主题中已授权且主动订阅的收件人，不推断数字 QQ 身份，不发送群消息。连续两次异常才提醒，持续故障每小时提醒一次，查价验证通过后提醒恢复；微信更新也会提醒。旧 OneBot 插件不负责官方 QQ 的通知。

通知先进入既有官方队列，取得 `api_accepted` 回执后才确认状态。排队、处理中和结果不明不算投递成功；队列与回执都持久保存，重启后继续核对。明确失败或过期会重试；结果不明至少等待 10 分钟再尝试，可能产生重复提醒。平台接受不等于已在用户客户端阅读。QQ 平台离线、暂停主动消息或达到配额时，无法保证立即收到提醒。

通知状态位于 `~/.local/share/sothis-qq/migration/jihuanshe-monitor/`。监测只覆盖当前手机和一张卡的基础查价，不保证全部卡片或卖家备注接口都正常。

原因码包括 `connection`（手机通道）、`awaiting_unlock`（需正常解锁）、`runtime_unsupported`（运行库未适配）、`runtime_unavailable`（运行库未就绪）、`business_context`（业务或登录会话）、`price`（实际查价失败）和 `maintenance`（检查循环异常）。版本不兼容不靠反复重连解决。

### 2026-12-19 实机验收

本次为 OPPO Android 16、微信 8.0.80（3204）；当前运行库仍匹配已验证校验值。测试使用独立 HTTP 端口与会话状态，随后切换生产。

| 场景 | 实际结果 |
| --- | --- |
| 手机息屏查价 | 返回真实最低价和集换价，约 3.3 秒，查询后仍息屏 |
| 结束本服务的小程序进程 | 约 29 秒恢复新进程并重新查价 |
| 阻断专用 SSH 连接 3 分钟 | 检测到断连、自动重连，实际产生故障提醒 |
| 服务器桥接进程 SIGSTOP | systemd 自动重启，约 102 秒后真实查价通过 |
| 手机真实重启 | 修复开机兼容目录后复测：约 57 秒控制通道自动回连，约 202 秒恢复实际查价，未用 ADB 修复 |
| 官方 QQ 通知 | 初始、故障与恢复通知取得平台 `api_accepted` 回执；不等同于客户端已读 |

首次重启测试失败于 Android 清理兼容目录，人工修复后的结果未计为自动恢复验收；上述重启数据来自随后独立重测。整夜连续运行和设置锁屏密码后的首次解锁尚未实测。

当日恢复调度优化后的隔离实机复测：结束专用 SSH 客户端后自动回连，监听出现约 0.7 秒后开始检查，约 35.7 秒后实际查价通过；结束本服务记录的小程序进程后约 34 秒恢复。两次均恢复息屏。此次未再次重启手机，不能把这两个时间当作新版开机恢复实测。

### 限时可用率观察

`availability.py /明确的观察目录 --duration 86400` 使用已有 `JHS_ACCESS_TOKEN`，每 10 秒独立读取健康快照，每 60 秒通过 HTTP 实际查询默认版本。两种采样各有独立线程，不与桥接进程共生；实际查价超时 50 秒，不能把卡住的请求无限计为等待。观察期间会增加少量只读请求。

使用本目录的 `jihuanshe-availability@.service` 模板，以新的时间戳作为实例名启动，读取既有 EnvironmentFile；与桥接互不依赖，异常退出后自动重启。首次启动写入固定起止时间，重启沿用原窗口，窗口结束后退出，汇总后停用该实例。`samples.jsonl` 只保存时间、结果、固定原因码和耗时；`report.json` 汇总成功、失败和缺测，`metadata.json` 不含凭据。原始响应、价格和认证头不落盘。沿用同一实例名不会重新开始一整天。

健康快照超过 90 秒未更新或价格验证超过 180 秒视为失败。每分钟的独立查价仅在空闲时执行，忙时跳过的次数在缺测中用 `deferred_in_unknown` 单列，不计为实查成功。健康快照仍每 10 秒采样。报告分别列出实际查价成功率、健康采样比例与监测覆盖率，并另给将缺测计为未成功的保守比例。时间估算中每个快照最多代表之后 10 秒，延迟补采不能填平中间的空档。基础查价不代表全部卡片、卖家备注或 QQ 客户端端到端可用率。

## SSH 安装与服务器配置

桥接沿用独立 Python 环境和本目录 `requirements.txt`。手机系统 OpenSSH 9.0p1 在本机无法加载生成的密钥，使用独立的 Termux OpenSSH 10.6p2 / OpenSSL 4.1.1 运行包。包来源、版本与 SHA-256 记录在 `android/runtime-packages.json`；维护时应跟进上游安全更新并重新做认证、权限与断线测试。

在 Linux 上用 `python scripts/jihuanshe_bridge/prepare_ssh_runtime.py /明确的输出路径/runtime.tar.gz` 重建，下载固定清单并逐包校验，不执行 deb 安装脚本。包仓库可能移除旧版本，应保留已验证的运行包备份。运行包与私钥分开保存。

手机专用目录 `/data/adb/sothis-jhs/` 权限 700，放置 `runtime/`、准备、控制和监护脚本、配置、固定主机公钥及私钥；私钥和授权文件权限 600。兼容包还需要空的 `/data/data/com.termux/files/usr/var/empty`、`files/home`，以及 `files/usr/bin/bash` 指向 `/system/bin/sh`。Android 会在开机清理未注册应用目录，`prepare-runtime.sh` 因此等系统启动完成后重建专用空目录，并为隔离用户设置目录元数据；父目录保持 root 专用。不安装 Termux 应用，不覆盖已有 Termux 数据；检测到已安装 Termux 时拒绝准备，须单独核验配置。首次解锁前若这些路径尚不可访问，会继续等待，控制通道此时也可能暂时不可用。

1. 通过可信 USB 在手机生成 `tunnel_ed25519` 和 `host_ed25519`；服务器生成 `phone_control_ed25519`。只交换公钥。
2. 创建独立系统账号 `sothis-jhs-tunnel`，shell 为 nologin，手机公钥授权使用 `restrict,port-forwarding`。应用 `server-sshd.conf.example` 的 Match User 规则：只许两个环回反向端口，拒绝正向转发和所有登录会话；每 15 秒检查存活，连续两次无回应关闭旧连接并释放端口。先 `sshd -t` 和 `sshd -T -C ...` 验证，再 reload，保留原管理连接及配置备份。反向端口必须空闲。
3. 手机授权文件给服务器控制公钥加 `restrict`，使用本目录 `android/sshd_config`；固定授权文件通过 root 的 AuthorizedKeysCommand 读取，以兼容 Android `/data` 的系统所有权，仍启用 StrictModes。填充两个 `ssh_config.example`，经可信连接固定双方主机公钥。
4. 将 `prepare-runtime.sh`、`control.sh`、`supervise.sh` 安装到专用目录（权限 700）。放置已核验的 Frida 服务端 `/data/local/tmp/sothis-jhs-frida`（权限 700），先手动运行监护，再验证服务器能执行 `ssh -F ~/.config/jihuanshe-bridge/ssh_config -T jhs-phone ping` 且任意命令被拒绝。
5. 将 `android/99-sothis-jhs.sh` 安装为 `/data/adb/service.d/99-sothis-jhs.sh`（权限 700）。不改其他 Magisk 自启脚本。

服务器桥接配置示例（配置文件权限 600，不提交真实凭据）：

```text
JHS_TRANSPORT=ssh
JHS_SSH_CONFIG=/home/xyk/.config/jihuanshe-bridge/ssh_config
JHS_FRIDA_PORT=19246
JHS_STATE_DIR=/home/xyk/.local/share/jihuanshe-bridge/state
JHS_ACCESS_TOKEN=REPLACE_WITH_RANDOM_BRIDGE_SECRET
```

`JHS_TRANSPORT=adb` 仍保留维修路径，需要原有 `JHS_ADB_SERIAL`、`JHS_FRIDA_BINARY`，该模式停止时会清理它管理的服务端。不要让 ADB 和 SSH 两个桥接同时操作一台手机。

复制 systemd 单元至 `/etc/systemd/system/jihuanshe-bridge.service`，核对用户、路径和回滚文件后执行 daemon-reload 与重启。官方 QQ 继续使用现有 `services.json` 的环回 bridge_url 和 systemd `sothis-qq-jhs-token` 凭据；此次不更换 HTTP 密钥。普通 main 推送会更新共享后台，但官方 QQ 独立 release 需要另行更新并保留既有差异。

固定接口均要求 `Authorization: Bearer <桥接密钥>`：

- `POST /v1/versions`，JSON `{"name_jp":"原石の皇脈"}`。
- `POST /v1/prices`，JSON `{"version_ids":[504446]}`，最多 20 个不同正整数。
- `POST /v1/listings`，JSON `{"card_version_id":504446,"pages":[1,2]}`，每批最多 5 页，页码不超过 100。
  在售行的 `seller_name` 来自公开显示名，可缺省。按同一行的 `seller_user_id` 匹配卖家详情，不能用商品编号推断商家。
  仅 `pages:[1]` 可选 `prefetch:true`，默认预取预算 3.2 秒。夜间比价另传 `background:true`、`number`、`rarity`、`card_id`，空闲时在同一会话按起价连续读，每批最多 5 项，不设整版预取时限。普通请求排队或调用端断开时在下一批前让出手机，返回 `yielded:true`。保留单批超时。`prefetched_pages`、`prefetched_sellers` 只供本次查价复用，可能不完整。调用端仍须校验版本、过滤品相、按需补查并计算最低价。补查也传 `background:true`。
- `POST /v1/listing-details`，JSON 包含 `card_version_id`、`seller_ids`，每批最多 5 个卖家；只返回卡片标识、出品价格、库存和备注，不返回卖家联系方式。

不要把完整请求头或配置文件写入日志。排障可查看 `journalctl -u jihuanshe-bridge.service`，日志只输出失败类型和查询阶段。

恢复失败会记录固定的 `stage`，例如 `open_miniapp`（打开并定位小程序）、`runtime_version`（运行库检查）、`business_context`（登录后的业务环境），不输出异常正文或登录信息。服务显示 `active` 后仍需调用 `/v1/versions` 确认手机查询可用。

## 回滚

先通过保留的 USB 维修通道操作。在手机创建 `/data/adb/sothis-jhs/disabled` 并停止已核对 PID 的专用监护进程，停用 `99-sothis-jhs.sh`；停用服务器专用通道账号的公钥并回退本任务追加的 Match User 配置，保留其他账号及授权。恢复桥接 env、systemd 单元与代码备份，daemon-reload 后重启；官方 QQ 将 current 指针切回旧 release。原无线 ADB 可能仍不可用，回滚恢复的是原配置，不承诺原链路恢复。专用密钥和运行包确认不再使用后再清理；Termux 兼容路径只清理本任务创建且仍为空或仍为该符号链接的项目，不删除后来安装的应用数据。没有迁移或写入价格数据库和历史。


### 简中版本查价

`/v1/versions`、`/v1/card-versions`、`/v1/prices` 接受可选 `game_sub_key`：默认 `ocg`（兼容原调用），另允许 `sc`。其余分区拒绝。版本详情、最低价和集换价历史请求始终使用同一分区。简中完整详情核对 `language=sc`、卡片归属和版本 ID；同一卡片尚无简中发行时允许完整空列表，失败不会当成空列表。

官方入口复用已核验的集换社卡片 ID 查询简中完整列表；缺少日版版本时先搜简中，再校验完整卡片身份。简中版本在进程内最多缓存 256 张卡、1 小时，价格实时读取；不写入旧日版卡库/快照，重启后自动重查。查询界面的“简中”是选择分组，原 N/SR/SER 等罕贵度仍在各版本旁显示，不冒充日本罕贵度或关联 Cardrush。原 OneBot 和抓取任务继续默认日版。
