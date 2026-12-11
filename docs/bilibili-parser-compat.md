# Bilibili parser compatibility

## 2026-12-11：官方 QQ 音视频下载的当前规则

以下规则取代本文较早记录中的作者检索、候选按钮、封面、文字报错及多媒体续发；旧 OneBot 入口不变。

- 有原链接、BV/av 号时直接下载；无原链接的 B 站卡片只按完整标题搜索。检查前三页最多 60 条，标题做显示字符规范化、BV 去重后，恰好一个同名视频直接下载；多条同名则比较同一卡片 `preview` 与所有候选 `pic` 的图片内容，只有一个高度吻合且明显领先时下载。不同作者同名也进入封面筛选；不搜索作者或去掉标点重搜。搜索范围内唯一或标题与封面一致均不能证明必然是原视频。
- 封面匹配仅用于多条完整同名候选，不读取来源图标、聊天发送者头像或其他卡片图片。按比例、颜色和结构比较，兼容缩放及 JPEG 压缩；大幅裁剪、近似/相同封面、缺图或任何候选无法验证均不选。使用现有 Pillow，无额外依赖。图片限制为受信任图片 CDN、单张 2 MiB/1200 万像素、累计 32 MiB、并发 4、最多 60 个候选；封面阶段最多 30 秒，计入整体 5 分钟。阈值及限制位于 `sothis_bot/services/cover_match.py`。
- 每次最多回复一个成功下载的视频或音频。零条/多条无法消歧、无标题、无音轨、参数错误、未启用、忙碌、超时、解析/下载/上传失败均静默；不发送文本、封面、候选按钮或续页提示。`ym` 未接入，也静默。
- `bm BV号 [分集]`（也接受 `bmBV号`）下载原音轨并真实转码为 MP3，只发送一条语音；不改成文件或视频、不截断、不变速、不拆条。其他解析结果中的音频也统一转码。
- 音频输出最多 19,000,000 字节（低于 QQ 20 MB 软限制），以 18,000,000 字节作为编码目标。按完整时长选择 128/96/64/48/32/24/16 kbps 中能容纳的最高档；低于 64 kbps 使用单声道，极长音频音质明显下降。30/60/120 分钟分别约 14.4 MB；这是本地编码容量，不是 QQ 已验收的时长。
- `bm` 原音轨上限 512 MiB，逐块核验实际下载量；不经过视频时长检查。下载及处理总超时 300 秒（5 分钟），语音发送超时 300 秒。超过最低码率容量、格式异常、QQ 拒绝时长/上传/发送均静默，不进行消息重试或文件回退。
- 大于 4,000,000 字节的音视频提前分片上传，保留原来的语音/视频媒体类型。下载回复按官方单聊/群聊 60 分钟窗口核验，其余业务的原有回复策略不变。
- 视频输出最多 29,000,000 字节（低于 QQ 30 MB 视频软限制），以 28,000,000 字节作为编码目标，统一为 H.264/AAC MP4 并前置播放索引。兼容的小视频只重新封装、保留原画质；其他视频按完整时长降低码率、分辨率及帧率，保持比例和音轨，不截断、不变速、不拆段、不转文件。
- 视频取消固定 8 分钟限制；源文件上限 512 MiB，普通流下载累计核验各路实际下载量（含重试）。最低画面码率 48 kbps，不足以容纳完整视频时静默；B 站预先按最低码率容量推导时长上界，约 77 分钟，带音轨转码可容纳时长更短。源画质最高普通 1080P，受匿名权限影响。标题搜索最多 30 秒，搜索、下载及处理合计最多 300 秒（5 分钟），视频发送另限 300 秒。
- 音频参数集中在 `sothis_bot/services/voice_audio.py`，视频参数在 `sothis_bot/services/video_media.py`；共享原文件上限在 `voice_audio.py`。使用服务器已有 FFmpeg，不新增生产依赖；隔离进程不继承生产 `.env`。
- 平台依据：[QQ 富媒体类型、20 MB 语音 / 30 MB 视频软限制及降级规则](https://bot.q.qq.com/wiki/develop/api-v2/server-inter/message/rich-media.html)、[分片/直传接口](https://bot.q.qq.com/wiki/develop/api-v2/autogen/api/v2_users_user_openid_files.post.html)、[被动回复窗口](https://bot.q.qq.com/wiki/develop/api-v2/server-inter/message/overview.html)。仅本地转码成功不能代表 QQ 已接受长语音或长视频，客户端播放时长仍需实际验收。


The runtime uses `nonebot-plugin-parser==2.6.6` (the version in `uv.lock`).
`sothis_bot/plugins/parser_compat.py` loads a repository-owned adapter; upstream
site-packages are not modified. There is no upstream configuration for disabling
only Bilibili video cards in this version.

The adapter changes only:

- Media requests to `bilivideo.com` and its subdomains get `Range: bytes=0-`.
  Existing Range headers are preserved. The CDN returned HTTP 567 without Range,
  but 206 with Range for the same failing URL on 2026-11-14.
- Direct Bilibili video results skip the summary card and use the original media
  renderer. Video thumbnails, media failure notices, size/duration limits and
  audio/video merging are unchanged. Dynamic posts, image/text posts, reposts,
  other platforms and parser commands keep their existing behavior.

The two wrapped upstream methods are `StreamDownloader._download_file` and
`ImageRenderer.render_messages`. On a parser upgrade, inspect these signatures,
run `python -m pytest tests/test_parser_compat.py`, and verify one real media
download plus rendering with the installed dependency. An upgrade warning is
logged for versions other than 2.6.6. Do not assume a package upgrade alone fixes
CDN errors.

Rollback: remove only `sothis_bot/plugins/parser_compat.py` from the deployed
plugin directory and restart `sothis-bot.service`. The service helper and tests are
inert without that plugin. No configuration migration is required.

## 官方 QQ 的转发视频入口（2026-11-17）

官方 [群消息结构](https://bot.q.qq.com/wiki/develop/api-v2/autogen/event/group_message_create.html)
将卡片地址放在 `ark_data.fields.jump_url`，转发消息可放在 `msg_elements`。
适配器 1.7.4 的普通正文转换不会展开这些字段，嵌套 `QQReplyMessage` 还会丢弃卡片数据。
因此直接转发可能把外层 QQ 分享地址交给解析器，得到“暂无可用解析器”。

官方入口现在在 SDK 转换前有界提取 B 站视频/短链接，沿用原下载流程，群聊无需 @，
私聊相同。只处理已识别视频，保留 SDK 的作者、会话和回复目标验证；不更改第三方包，
不执行卡片标题/转发内容里的命令，也不展开并行消息（101）。多条转发仅处理首个识别到的视频链接，
不承诺下载整个聊天记录中的所有视频。深度超过 4 层或第 64 个以后的元素不扫描。

带 B 站来源标签但没有可用地址的卡片，按用户于 2026-11-17 确认的方案搜索完整标题。
检查前三页、每页 20 条，去重后只有一条完整同名结果就直接下载，多条时提供作者/时长
按钮（每页 8 条、只允许发起者、10 分钟过期）；按钮长标签最多 24 字，正文保留完整信息。
搜索结果唯一不代表全站唯一，可能命中同名或搬运视频，不能保证与原卡片对应。
无完整同名结果、缺少标题或搜索失败时明确提示需要原视频链接；不自动下载模糊匹配结果。
未知来源卡片和普通链接的处理不变。解析关闭开关、事件去重、体积/时长限制及
“直接发视频，不先发预览卡片”的既有修复保留。

2026-11-17 按用户要求：普通链接未匹配到任何解析器时静默，不再发送“此链接暂无可用解析器”。
群聊和私聊相同，文案后台移除这一停用提示；已经识别内容的下载失败、超时等提示保留。

回归入口：`tests/test_official_shared_video.py`，覆盖原始 Dispatch、群聊/私聊、
嵌套及扁平转发、缺失地址、域名伪装、解析关闭、重复事件和命令隔离。
这些模拟测试不代表真实 QQ 卡片已验收；客户端仍需用户转发验证。
回退官方修复时切回发布前的 `sothis-qq/current` 版本并重启 `sothis-qq`；原 OneBot 服务与数据不变。

用户反馈 QQ 小程序卡片仍提示缺少链接后，已对比原 OneBot 生产环境的
`nonebot-plugin-parser 2.6.6`：其入口从 `meta.detail_1.qqdocurl`、
`meta.news.jumpUrl`、`meta.music.jumpUrl` 取址，下载器并不靠标题搜索视频。
官方入口兼容卡片或 fields 中实际存在的 meta/raw，保留旧分支优先顺序，
仍只接受 B 站视频地址。此兼容测试通过不代表官方确实下发这些旧字段，
用户两次实际转发确认此类官方小程序卡片仅带 title/source/preview/source_logo，
没有 jump_url、meta/raw 或 BV 号；据此改为上述经用户确认的标题搜索方案。
这属于替代体验，不宣称恢复了旧版按原地址精确定位的行为。

按需诊断 `share_probe.py` 默认关闭。运维可把未来一小时以内的 Unix 到期时间写入
`~/.local/share/sothis-qq/shared-video-probe-until`，每个进程最多记录三张缺失地址卡片的
`SOTHIS_QQ_SHARE_SHAPE`。只记录固定字段名、类型及地址类别，不记录正文、标题、用户、
群、完整 URL 或参数；删除标记立即关闭，到期也会自动关闭。此信息用来确认上游
是否提供旧字段，不以增加猜测或搜索策略替代真实载荷验证。
