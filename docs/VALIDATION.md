# 发布验证（2026-11-25）

环境：Windows、Python 3.13；Playwright 1.64.1、LangChain 1.4.7、langchain-openai 1.7.3、Pydantic 2.14.1、pytest 9.2.0。

- 完整回归首次执行：196 passed、1 failed、1 skipped。唯一失败是旧测试依赖未发布的个人画像文件。
- 已将该测试改为自行创建虚构画像；修复后的测试与新增的公开包检查合计 2 passed。其余测试之后未改动，没有再次重复全量执行。
- Windows 下跳过的是 POSIX 文件权限测试，原因是 Windows 使用 ACL。
- 新增检查确认 QQ 邮件查询、连接和发送接口均返回 404。
- 示例画像通过 CLI 校验；Python 源文件通过编译检查。
- 扩展截图在隔离浏览器环境生成，仅使用示例设置，不包含真实招聘对话和账号。
- 发布文件不含个人画像、简历、API Key、连接令牌、Cookie、投递历史、日志或运行目录。令牌模式扫描的一处命中是 tests/test_auth.py 中明确标注 test-token 的虚构测试值。

测试使用模拟数据，不代表本轮进行了真实投递，也不保证招聘网站未来不改变页面结构。GitHub Actions 配置用于后续提交的持续验证，其运行结果应以仓库实际页面为准。
