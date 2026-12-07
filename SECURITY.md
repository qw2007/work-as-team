# 安全策略

## 报告漏洞

**不要开 public issue**。请走 GitHub 的私下渠道：

- 打开 <https://github.com/qw2007/work-as-team/security/advisories/new>（Security → Report a vulnerability），
  或直接给维护者发邮件（GitHub 个人主页里的公开邮箱）。

请在报告里尽量给出：影响面（哪个端点 / 哪个门禁 / 哪条守卫）、复现步骤、以及你认为的正确行为。
**不要**在报告里贴真实的 API Key、生产库连接串、服务器 IP 或个人联系方式；需要时用占位值描述。

## 支持范围

这是自部署的单实例系统，没有版本分支策略：**只有 `main` 最新提交接受安全修复**。
历史 tag 与旧镜像不单独打补丁。

## 威胁模型（这套系统假设什么）

明确写出来，避免把"设计上的取舍"当成漏洞重复报告：

1. **单用户、可信运维**。没有多账号、没有权限模型；`/api` 用会话 cookie 保护，`/v1` 用 `SERVICE_TOKEN`。
   能拿到 `.env` 的人等价于管理员，这不是漏洞。
2. **审批必须由人做**。HG1–HG5 的批准/驳回要求写 `actor`，账本记「谁决定的」；
   自动化替人点批准属于使用方式问题，不是提权。
3. **模型产出不可信**。LLM 写的代码只在沙箱容器里执行，挂载矩阵与网络出口由 `templates/*.yaml`
   的 `sandbox` 段与 `sandboxd` 决定；沙箱逃逸、越权挂载、绕过门禁**是**安全问题，欢迎报告。
4. **门禁是数据不是代码**。`config/gates.yaml` 可以改命令，但不能加载任意脚本；
   若发现某条门禁写法能执行模板之外的代码，请报告。
5. **外部依赖按最小信任处理**。LiteLLM 网关、PostgreSQL、Redis、Kaggle CLI 各自跑在容器里，
   互信仅限 compose 网络内部。

## 仓库里没有、也不接受提交的东西

- 真实 API Key / Token（`config/providers.env`、`.env` 都被 `.gitignore` 挡住，只存在于部署机）
- 真实主机 IP、域名、账号名、邮箱、手机号（文档里一律是 `203.0.113.x` / `owner@example.com` /
  `100000000` / `your-aliyun-account` 这类占位）
- 生产库导出、`.dump`、以及 `_audit/`、`workspaces/` 下的运行产物

提交前本地会跑两道检查（见 `scripts/pii-scan.sh`、`scripts/history-value-check.sh`），
pre-commit 里也已挂上；被拦下说明补丁里混进了真值，请改占位而不是改检查。

## 已知的、被接受的风险

- **预算门是"先花后拦"**：单次模型调用结束后才结算，极端情况下一次调用可能超出该阶段预算，
  下一次调用前才被拦。见 `work-as-team-plan-design/docs/` 里的说明。
- **急停是协作式**：正在进行的模型调用不会被强杀，只在下一个检查点生效。
- **`/v1/docs/{name}` 只暴露仓库内白名单文档**，不是通用文件读取口；若有绕过白名单的路径写法，请报告。
