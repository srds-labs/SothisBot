# Sothis Bot 开发约定

## 品牌与仓库

- 正式名称 Sothis Bot，简称 Sothis；开发组织 SRDS Labs。项目介绍不再展示旧品牌或组织名称释义。
- 正式仓库为 `https://github.com/srds-labs/SothisBot`，由原仓库 ownership transfer 迁入；不得删除重建仓库或重写历史以消除旧名称。
- 默认中文沟通和 Git commit message；已有英文代码注释沿用文件风格。
- 保留原作者、版权和第三方许可；当前根目录未提供 LICENSE，不得自行选定许可证或将组织名称替换为历史版权人。

## 兼容边界

- Python 导入名和 NoneBot 插件路径统一使用 `sothis_bot`；项目元数据名为 `sothis-bot`，`tool.uv.package = false`。
- 用户于 2026-12-11 明确选择彻底迁移技术名称，不保留旧名称的运行时兼容入口。当前配置使用 `SOTHIS_*`，官方 QQ 使用 `SOTHIS_QQ_*`。
- 保留 `bot.py`（OneBot）、`qq_bot.py` / `run_sothis_qq.py`（官方 QQ）的隔离，不能因更名混用凭据或加载另一入口的插件。
- 配置、数据目录、服务名和入口的迁移清单见 `docs/sothis-runtime-migration.md`。旧迁移文档仅记录历史时点，不能据此恢复旧技术名称。
- 新导出文件可显示新品牌，历史归档和既有用户数据不得为了更名批量改写。
- 修改技术标识符前必须提出明确的兼容及迁移方案，涉及数据和产品行为的选择先确认。

## 修改与验证

- 先只读检查 `git status`、相关代码和部署影响；保留无关修改及未跟踪文件，只提交本次任务文件。
- 使用 `uv.lock` 固定依赖；官方 QQ 独立依赖见 `qq-official.requirements.txt` / `qq-official.lock`。新增生产依赖先确认。
- 测试必须使用临时配置和合成凭据，禁止读取或输出真实 `.env`、Token、Cookie、密码和私钥。
- 按风险运行相关 pytest、`git diff --check`、`git status`；明确报告跳过、失败和未运行项目，不能用本地模拟替代真实 QQ 验收。
- 手动 Actions 工作流 `Sothis Bot compatibility checks` 仅做隔离验证，不允许加入 SSH、发布或生产密钥。

## 生产与交付

- `main` 普通推送会通过 `.github/workflows/deploy.yml` 调用服务器 `update.sh` 并重启服务。未授权生产变更的提交必须带 `[skip ci]`；推送前重新检查所有工作流触发器。
- 仅文档修改不自动授权生产部署或重启；用户明确授权配置和数据路径迁移时，可在该范围内准备更新与恢复材料。涉及在途数据损失时，按全局约定确认切换窗口。正式 Release、QQ 平台资料改名和历史数据内容改写仍须对应的明确授权。
- 允许只读检查服务器；可回滚修改也要先说明对象、影响、备份及恢复路径。不要以 Git 推送绕过生产授权。
- 更新说明应区分仓库完成、CI 结果、生产生效和 QQ 客户端验收。当前迁移及升级步骤见 `docs/sothis-runtime-migration.md`。
