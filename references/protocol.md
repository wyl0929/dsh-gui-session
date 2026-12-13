# protocol — dsh web RPC 与会话分组的实际机制（2026-12 实测）

> 只记录"为什么这么做"和"出错时查什么"。动作清单在 `SKILL.md`。

## 1 为什么 `dsh headless` 进不了分组

`session.create` 支持两种定位方式（`dsh-api-session-controller`）：

| 入参 | 行为 |
|---|---|
| `cwd` | 只决定 `SessionHeader.cwd`，不写任何 Workspace 账本 → 界面上「未分组」 |
| `workspaceId` | 解析 workspace 后 `await workspace.attachSession(sessionId)`，把 id 插到该 workspace 的 `sessionIds` 首位 |

`dsh headless` 是 CLI 启动，没有 `workspaceId` 这个概念，所以永远只走 `cwd`。
GUI 的分组读的是 registry（`~/.dsh/storages/workspace.json` → `tables.workspaces[<id>].sessionIds`），
不是按目录扫出来的，所以 headless 会话再刷新也归不了组。

## 2 鉴权（为什么需要 cookie）

`/api/*` 全部经过 `HostConnectionService.admit()`：

```
isTrustedApiRequest(request, trustedHosts)  → 失败 403
browserAuth.isAuthenticated(request)        → 失败 401 "unauthorized"
```

- 进程启动时生成**随机 launch token**（内存里，`PROCESS_LAUNCH_TOKENS`，不可从磁盘恢复）；
  `dsh web` 打印带 `?token=` 的 URL，浏览器访问该 URL 时换取 cookie。
- cookie 名：`dsh-auth-` + base64url(sha256(authority))，authority 形如 `127.0.0.1:3080`。
- cookie 值：`v1.<body>.<sig>`
  - body = base64url(JSON{version:1, authority, issuedAt, expiresAt})，毫秒时间戳
  - sig = base64url(HMAC-SHA256(**secret 原始 32 字节**, body))
  - `expiresAt - issuedAt <= cookieMaxAgeDays`（默认 30 天），否则判无效
- `secret` 持久化在 `~/.dsh/.credentials.yaml`：
  `records["client-connection/browser-session"].payload.secret`（base64url，解码后 32 字节）。
  服务端首次启动没有就生成一次，之后一直复用 → 所以本技能可以自签 cookie，且重启后仍有效。

⚠️ 这绕过的是应用层鉴权（等价于用户浏览器），不是文件沙箱。

## 3 wire 格式（unary RPC）

HTTP：`POST http://127.0.0.1:<port>/api/<endpoint>`，`Content-Type: application/json`，带上面那个 cookie。

```json
{ "type": "client-request", "rpcId": "<uuid>", "method": "<endpoint>", "payload": { "args": { ... } } }
```

响应：`{ "type": "server-response", "rpcId": "...", "result": { "ok": true, "value": ... } }`，
失败时 `result.ok=false` 且 `result.error={code,message,details}`；
信封/参数不合法返回 `gateway/arguments-invalid`、`gateway/bad-request`。

`endpoint` 就是 URL 路径最后两段拼起来（`session/create`、`session/prompt`、`workspace/create`）。
流式方法（`session/follow`、`workspace/follow`）走 `WS /api/remote.mux`，本技能不用。

## 4 用到的 descriptor 参数形状（严格 schema，多一个字段都会拒）

| endpoint | args |
|---|---|
| `session/create` | `{request:{workspaceId?, cwd?, sessionId?, agentPreset?}}`，`workspaceId` 与 `cwd` 互斥；**不含模型字段** |
| `session/selectModel` | `{request:{sessionId, provider, model, reasoningEffort?}}`，返回 `{selected:{provider, model, reasoningEffort?}}` |
| `session/modelCatalog` | `{}`，返回 `{default:{provider,model}, routableProviders:[…], groups:[{id,name,models:[{id,name,reasoning:{efforts:[…], defaultEffort?}}]}]}` |
| `session/rename` | `{request:{sessionId, title}}` |
| `session/prompt` | `{request:{requestId, sessionId, mode:"queue"\|"steer", content:[{type:"text", text}]}}` |
| `session/list` | `{_request:{cursor?}}`（注意是 `_request`，不是 `request`） |
| `workspace/create` | `{request:{path}}` |
| `workspace/rename` | `{request:{workspaceId, title}}` |

`session/create` 返回 `{sessionId, agentPreset?}`。

**模型与思考深度**：`session/create` 没有模型参数，建会话后单独调 `session/selectModel`
（对已存在会话同样适用，等于中途换模型）。合法 `provider/model/effort` 以
`session/modelCatalog` 为准，别硬编码：effort 枚举按模型不同（DeepSeek 是
`off/low/high/max`，Codex 是 `minimal/low/medium/high/xhigh/max`），传错会 `session/...` 失败。
选择结果落在 projcache 的 `modelSelection.lastUsed`，实际使用的模型记在
`assistant/message.data.message.source`（`provider`/`model`）。

## 5 落盘位置与校验

- 会话：`~/.dsh/sessions/--<path 用 - 连接>--/<sessionId>/session.v4.jsonl.zstd`（zstd 压缩的 JSONL）
- 投影缓存：`~/.dsh/storages/session_projcache/sessions/<sessionId>.json`（标题、token、用量、sandbox 模式等）
- 工作区账本：`~/.dsh/storages/workspace.json`（**服务持有内存副本，别手改**）

校验一个会话是否真的跑过：`zstd -dc <file> | grep -c "<期望文本>"`。

## 6 曾踩的坑

| 坑 | 现象 | 正解 |
|---|---|---|
| HMAC 用字符串密钥 | 一直 401 | secret 要先 base64url 解码成 32 字节再用 |
| 参数少写 `_request` | `gateway/arguments-invalid: missing "_request"` | 按 §4 的表 |
| 用 headless 想进分组 | 会话在「未分组」 | 必须走 `session/create{workspaceId}` |
| 想重启服务让新会话出现 | 会断掉当前页面（我还跑在那个进程里） | 不需要重启：服务端创建的会话是实时推送的 |
| 手改 workspace.json | 被服务内存状态覆盖 | 走 RPC，或重启后由服务重新加载 |

## 7 长期方案

`dsh-webhook` 是官方"把外部事件变成 Workspace 会话"的通道（`WebhookSessionRequest` 要
`workspacePath/title/prompt/agentPreset/permissionPreset`，内部自己 attach + followup）。
需要注册规则插件 + provider 适配器（如 GitHub）。接通后就不必自签 cookie。
