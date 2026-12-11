# 官方 QQ 卡片原视频地址能否通过其他接口补取

核验日期：2026-12-11（Asia/Tokyo）。调查范围为 QQ 官方公开文档、腾讯官方 SDK 源码和 OneBot 标准；没有调用生产凭据、发送测试消息、升级依赖或修改运行服务。

## 结论

截至本次核验，**没有在官方 QQ 群聊／C2C 公开文档及所检查的官方 SDK 中找到“凭消息 ID、卡片标识或引用索引补取原始卡片／跳转地址”的可用 API**。官方有“获取指定消息”功能，但它接收子频道 `channel_id`，不能据此宣称支持 QQ 群聊或 C2C。此结论限定于公开、可核验能力，不等于证明腾讯内部或未公开灰度接口绝对不存在。[官方获取指定消息](https://bot.q.qq.com/wiki/develop/pythonsdk/api/message/get_message.html)、[官方 botpy 实现](https://github.com/tencent-connect/botpy/blob/e25f3e84bad7217357d8200a9d12939b58285b84/botpy/api.py#L481-L495)

项目这次收到的三张卡片，脱敏诊断显示 `ark_data.fields` 均只有 `title`、`source`、`preview`、`source_logo`，未提供原链接或 BV。该观察来自本次排障的服务端记录；没有保留卡片原文，也没有检查 QQ 客户端自身的完整载荷。因此不能把结论扩大为“所有官方卡片永远没有地址”，也不能断言这三张在 OneBot 接口下收到的数据相同。

## 1. 可读取的事件数据与缺失数据

官方 C2C／群聊事件的 `ARKData.fields` 把 `jump_url` 列为跳转链接，`source` 为来源名称，`preview` 为预览图；事件另有 `msg_elements` 表达引用、转发等嵌套内容。有 `jump_url` 或明确视频身份时可直接解析；字段缺失时，文档没有给出按卡片标题、图片或 `ark_type` 补取跳转地址的方法。[C2C 事件](https://bot.q.qq.com/wiki/develop/api-v2/autogen/event/c2c_message_create.html)、[群聊事件](https://bot.q.qq.com/wiki/develop/api-v2/autogen/event/group_message_create.html)

`MessageScene.ext` 的公开说明列出 `msg_idx`（消息索引，用于引用）、`ref_msg_idx`（引用的消息索引）、`auth_token`（鉴权令牌）。这些字段的存在不能证明有相应的拉取接口，也不能把它们当成 BV 号、可解码的视频地址或小程序页面路径。[C2C 字段说明](https://bot.q.qq.com/wiki/develop/api-v2/autogen/event/c2c_message_create.html)

## 2. 接口与 SDK 交叉核对

| 检查对象 | 实际能力／边界 |
| --- | --- |
| 官方“获取指定消息” | `GET /channels/{channel_id}/messages/{message_id}`，参数明确为子频道 ID；不是 QQ 群 OpenID 或用户 OpenID |
| `botpy` | `get_message(channel_id, message_id)` 使用上述频道路径；群／C2C 部分提供发送消息、上传文件，没有对应的获取消息方法 |
| `botgo` | `Message`／`Messages` 注释明确为拉取频道消息；群／C2C 提供发送、撤回，资源路径中对应消息 ID 的路由用于撤回 |
| 旧 `bot-node-sdk` | `messageApi` 的 GET 操作基于频道消息路径 |
| 新 `qqbot-nodejs` | C2C／群路径覆盖发消息、富媒体上传／分片、流式消息；所查路由和消息 API 未发现原卡片或消息补取功能 |

来源：[botpy](https://github.com/tencent-connect/botpy/blob/e25f3e84bad7217357d8200a9d12939b58285b84/botpy/api.py)、[botgo 接口定义](https://github.com/tencent-connect/botgo/blob/fe31c0dfe469001e0f783d2f07e7de7bd08b403f/openapi/iface.go#L69-L104)、[botgo 路由](https://github.com/tencent-connect/botgo/blob/fe31c0dfe469001e0f783d2f07e7de7bd08b403f/openapi/v1/resource.go#L26-L36)、[旧 Node SDK](https://github.com/tencent-connect/bot-node-sdk/blob/998051528aaa21fd952c31bcf60389ea8094e361/src/openapi/v1/message.ts)、[新 Node SDK 路由](https://github.com/tencent-connect/qqbot-nodejs/blob/5763781b09a1b85fd688d6e7cb9ec5d6fcaadae5/src/protocol/api/routes.ts)、[新 Node SDK 消息 API](https://github.com/tencent-connect/qqbot-nodejs/blob/5763781b09a1b85fd688d6e7cb9ec5d6fcaadae5/src/protocol/api/messages.ts)。

本次另从官方站点当前文档前端资源枚举 `api-v2` 路径，得到 404 个路径字符串（包含 `.md`／`.html` 重复项，不代表 404 个独立 API）。群／C2C 消息相关公开路径为消息发送、撤回、文件上传及 C2C 流式发送；未找到 GET 消息详情、卡片 raw 或 resolve 路由。导航枚举只能作为辅助证据，不能排除未收录接口。[官方消息概述入口](https://bot.q.qq.com/wiki/develop/api-v2/server-inter/message/overview.html)

另外核对了容易误用的接口：小程序跳转接口说明的是打开开发者自己的小程序后通过 `options.extendData` 获取频道上下文，图片素材管理查询的是当前机器人已上传的有效图片；两者都不是读取他人 B 站卡片原始路径的接口。[小程序接口](https://bot.q.qq.com/wiki/develop/api-v2/server-inter/channel/miniapp/interface.html)、[图片素材管理](https://bot.q.qq.com/wiki/develop/api-v2/server-inter/message/material-management.html)

## 3. 引用、历史缓存和 OneBot 接口不能混用

新的官方 `qqbot-nodejs` 的 `quoteRef` 从本地存储读取引用消息，未命中时使用当前事件已推送的 `msg_elements`，不向服务端补拉；`historyBuffer` 同样是本地保存收到的内容。增加缓存可以保留已经拿到的字段，但不能恢复从未下发的跳转信息。[引用处理](https://github.com/tencent-connect/qqbot-nodejs/blob/5763781b09a1b85fd688d6e7cb9ec5d6fcaadae5/src/middleware/quote-ref.ts#L132-L203)、[历史缓存](https://github.com/tencent-connect/qqbot-nodejs/blob/5763781b09a1b85fd688d6e7cb9ec5d6fcaadae5/src/middleware/history-buffer.ts)

网上常见的 `get_msg`、`get_forward_msg` 是 OneBot 11 标准接口。它们是否能够拿到完整卡片还取决于 OneBot 实现及实际消息，不能拿官方 Bot 的 OpenID／消息 ID 直接调用或混用其凭据。[OneBot 11 公开 API](https://github.com/botuniverse/onebot-11/blob/master/api/public.md#get_msg-获取消息)

## 4. 对“直接下载原视频”的可行判断

- 官方入口收到原链接、短链接或 BV／av 等明确视频身份：可以沿用直接解析，不需要标题搜索。
- 官方入口只有标题和图片：本次未找到可验证的公开补取 API；不能把标题搜索结果当作原卡片的精确身份。
- 用户从 B 站复制原链接后发送：提供了可精确解析的输入，不依赖同名搜索。
- 若希望保留“只转发卡片就精确下载”的体验，可另行比较同一张卡片在既有 OneBot/NapCat 入口的实际数据；这是不同接入通道的方案，尚未验证，也不在本次调研中部署。
- 若要继续确认官方是否存在应用级灰度能力，应向 QQ 开放平台明确询问“群／C2C 的 `miniapp` 卡片缺少 `jump_url` 时，有无原始卡片／页面路径补取 API、需要什么权限”；本次没有向外发送工单。

本次是接口可用性调查，不是已实现的新下载路径。没有为了验证而猜测并调用未公开路由，也没有通过消息发送或客户端自动化制造额外数据。
