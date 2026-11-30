# JobClaw BOSS · 本地求职助手

基于 [VPC-byte/jobclaw](https://github.com/VPC-byte/jobclaw) 的 Python 二次开发版本，重点完善普通 Chrome 下的 BOSS 岗位采集、条件筛选、LLM 匹配及可核验的投递流程。面向个人本地使用，并非 BOSS 官方产品或云端托管服务。

> 本项目包含开源复现与 AI 辅助开发。原项目提供基础框架；本版本的改进范围见 [改进说明](docs/CHANGES.md)。不将原项目能力声明为独立原创。

## 功能

- **普通 Chrome 扩展**：复用用户手动登录的 BOSS 会话，采集岗位并补全详情；登录失效、验证码或状态异常时暂停。
- **可配置筛选**：城市搜索与多选、日薪下限、实习属性、评分阈值；信息不完整的岗位保留待核验。
- **关键词参考库**：按开发、工程、数据、产品方向分级；默认折叠，最多选择 10 个词，优先关键词先遍历城市。
- **LLM 匹配**：通过 LangChain 调用模型，生成匹配结果和岗位招呼语；模型配置从本地环境变量读取。
- **投递控制**：用户勾选合适岗位后启动发送；先核验会话对象，再发送简历图片与招呼语。支持停止与紧急停止。
- **保守去重**：已有沟通标记、岗位 ID 和本地历史共同约束；结果不明记录为待核验，不自动重发。
- **结果查看**：公司／岗位／城市搜索、定位聊天、折叠列表、隐藏无效岗位及恢复已有采集结果。

## 界面

![使用虚构示例数据展示的岗位助手](docs/assets/panel-demo.png)

## 快速开始（Windows）

需要 Python 3.11+、Google Chrome，以及自行申请的模型 API 凭据。以下命令在项目根目录的 PowerShell 执行：

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
Copy-Item .env.example .env
Copy-Item profiles/example.yaml profiles/me.yaml
```

编辑 `.env` 填入模型 API Key；编辑 `profiles/me.yaml` 填入真实经历、技能和求职条件。画像及岗位描述会发送到所配置的模型服务商，调用可能产生费用。

1. 在 Chrome 打开 `chrome://extensions/`，启用开发者模式，选择“加载已解压的扩展程序”，选中 `chrome-extension` 文件夹。
2. 双击 `启动岗位助手.cmd`，或执行 `.\.venv\Scripts\python.exe -m jobclaw.cli serve --profile profiles/me.yaml`。
3. 点击扩展按钮打开岗位助手，首次选择本地生成的 `.jobclaw/extension-pairing.json` 连接文件。
4. 自行登录 BOSS，设置城市和关键词，再点击采集。采集与评分不会自动发送消息。
5. 要使用简历图片投递，先把自己的 JPEG 简历复制为 `.jobclaw/resume.jpg`（10 MB 以内）。检查内容、岗位和接收方后再启动勾选岗位的投递。

当前 BOSS 图片发送使用一张本地 JPEG；没有实现按岗位自动切换多个图片版本。不要把图片配置、连接文件、Cookie、简历或投递记录上传到 GitHub。

## 运行测试

本次发布的本地检查结果见 [验证记录](docs/VALIDATION.md)。

测试使用模拟岗位和浏览器页面，不需要真实 BOSS 登录、真实简历或模型密钥，也不应发送真实消息。

```powershell
.\.venv\Scripts\python.exe -m playwright install chromium
.\.venv\Scripts\python.exe -m pytest -q
```

## 架构与状态

```mermaid
flowchart LR
    A[Chrome 扩展：采集与会话检查] --> B[本地带令牌的 HTTP 服务]
    B --> C[规则筛选]
    C --> D[LLM 匹配与招呼语]
    D --> E[用户勾选并启动投递]
    E --> F[核验接收方与图片发送证据]
    F --> G[发送招呼语并写入历史]
    F --> H[结果不明：暂停并等待人工核验]
```

服务仅监听 `127.0.0.1`，检查连接令牌与扩展来源。本地历史用于防止重复操作；手动删除历史或跨设备操作会削弱去重能力。

## 范围与限制

- 主要维护路径是 Windows + Chrome 扩展；上游兼容代码中的其他平台和旧浏览器模式并非本版本重点验收范围。
- 页面结构变化、网络中断和平台验证可能影响采集或发送；存在测试覆盖不等于所有真实页面已稳定可用。
- 发送证据表示页面状态，不保证招聘方已阅读或回复。遇到不明状态先人工核对，勿反复点击发送。
- 使用前了解目标平台规则并控制操作频率；不绕过登录验证或验证码，不提供无限批量投递保证。

## 开源来源与许可证

原项目：[VPC-byte/jobclaw](https://github.com/VPC-byte/jobclaw)。本版本保留原始 [MIT LICENSE](LICENSE) 及版权声明，依据该许可证进行修改和再分发。第三方依赖仍遵循各自许可证；MIT 许可不代表招聘平台对自动化访问的授权。
