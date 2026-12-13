---
name: gui-session
description: '在正在运行的 dsh web GUI 里操作会话：①在工作区分组内新建可见会话并下发启动命令；②向已有会话投递消息（唤醒、续聊、steer 插话），实现会话间接力。Use when: 用户说"起个会话"、"新开一个 GUI 会话"、"传启动命令"、"叫醒那个会话"、"让 A 去叫 B"、"给某会话发一句"、"插话/打断它"、"会话列表里我要看得见"。'
argument-hint: '新建: [--command 启动命令] [--title 标题] [--workspace 路径] | 投递: --session <id> [--mode queue|steer] --command 消息'
user-invocable: true
---

# gui-session — 起会话 / 给会话投消息

> 两种模式，**同一个脚本**：
> - **新建模式**（默认）：在目标工作区分组内建会话，可带启动命令。
> - **会话间模式**（`--session <id>`）：向已有会话投递一条消息；这是 DSH 里唯一能让"另一个 GUI 会话"动起来的路径。

## 0 何时用

| 场景 | 用它？ |
|---|---|
| 用户要一个"界面上看得见"的新会话 | ✅ 新建模式 |
| 用户要把任务丢给已有会话（唤醒 / 续聊 / 接力） | ✅ 会话间模式 |
| 要让正在跑长任务的会话改方向 | ✅ `--mode steer` |
| 需要拿到结构化结果 / 并行编排 | ❌ 用 `subagent` / `workflow` |
| 一次性跑完就走、不需要界面 | ❌ 用 `dsh headless` |

## 1 两条命令

```bash
S=~/.agents/skills/gui-session/scripts/dsh_session.py

# ① 新建：当前 cwd 对应的工作区 + 启动命令 + 校验回执
python3 $S --title "夜间回归" --command "跑一遍 tests/，失败贴前 20 行" --expect "OK"

# ② 唤醒/续聊已有会话
python3 $S --session session-xxxx --command "汇报一下进度"

# ③ 插话改向：目标正在跑长任务时，把消息插到它下一个 step
python3 $S --session session-xxxx --mode steer --command "停止剩余步骤，只回复 STEERED-OK"

# 其他：只建空会话 / 指定工作区 / 看账本
python3 $S --title "待办"
python3 $S --workspace /path/to/project --command "读 docs/STATUS.md"
python3 $S --list-workspaces

# ④ 指定模型 + 思考深度（先 --list-models 查合法 id）
python3 $S --title "Astra 会话" \
  --provider openai-codex --model gpt-6.3-astra --effort medium \
  --command "只回复 SESSION-ASTRA-OK" --expect "SESSION-ASTRA-OK"
python3 $S --list-models
```

## 2 投递语义（选错会白等一轮）

| `--mode` | 落到收件箱 | 何时被处理 | 打断正在跑的工具？ |
|---|---|---|---|
| `queue`（默认） | `next-turn` | **当前回合结束后**开新回合 | 否（回合照常跑完） |
| `steer` | `next-step` | **当前回合的下一个 step 边界** | 否（在飞的那条工具调用照跑完） |

实测（`sleep 20` 三步任务，02:04:33 同时注入）：

- `steer` 组：消息 02:04:46 才被消费——因为模型卡在 `sleep 20` 工具调用里；之后直接回 `STEERED-OK`，第 3 步没跑。**同一回合，turn 未结束。**
- `queue` 组：三步全跑完、`TURN-END` 之后才消费，**新开 turn** 回复。

⚠️ `steer` 是"改方向"，不是"抢时间"。真要中止，得 abort/cancel，不是这两个 mode。

## 3 前置检查（任一失败 → 停）

| 检查 | 方法 | 期望 |
|---|---|---|
| 服务在跑 | `pgrep -fa "dsh web"` | 有进程，cmdline 带 `--port`（脚本自动探测） |
| 凭证在 | `~/.dsh/.credentials.yaml` 含 `client-connection/browser-session` | 有 `payload.secret` |
| 目标会话存在 | `--session <id>` 时该 id 在某个工作区的 `sessionIds` 里 | 不在 → 退出码 3 |

## 4 参数

| 参数 | 作用 |
|---|---|
| `--command / -c` | 要投递的消息；省略 = 只建空会话 / 不改动 |
| `--session` | 复用已有会话（不新建）；会话间通信靠它 |
| `--mode` | `queue`（默认）或 `steer`，见 §2 |
| `--title / -t` | 会话标题（新建或改名） |
| `--workspace / -w` | 目标工作区路径/ID/标题；默认当前 cwd |
| `--expect` | 等回执出现指定文本（默认最多 90s），超时退出码 5 |
| `--wait` | 只按 transcript 增长判断回执时的最长等待秒数 |
| `--preset` | agent preset（默认交给服务端） |
| `--provider` / `--model` | 模型路由，**须同给**；`session/create` 本身不带模型，靠随后的 `session/selectModel` |
| `--effort` | 思考深度（reasoning effort）；合法值依模型而定，`--list-models` 可查 |
| `--list-models` | 打印 `默认模型 + 各 provider/model/efforts` 后退出 |
| `--register` | cwd 未注册时用 `workspace/create` 注册（新增工作区，先确认） |
| `--json` / `--list-workspaces` | 机器可读输出 / 打印账本 |

## 5 脚本内部动作

1. 探测端口 → authority `127.0.0.1:N`
2. 用持久签名密钥自签 `v1.*` cookie（见 §9）
3. 解析目标：`--session` 走账本反查；否则 `path/id/title → workspaceId`（realpath 精确匹配）
4. 新建：`session/create {request:{workspaceId}}` —— 服务端 `workspace.attachSession()`，会话才进分组
5. 选模型（可选）：`session/selectModel {request:{sessionId, provider, model, reasoningEffort?}}`，必须在投递之前
6. 投递：`session/prompt {request:{sessionId, mode, content:[{type:"text",...}]}}`
7. 校验：新建看 `sessionIds` 是否含新 id；投递看 transcript/inbox；模型看 projcache 的 `modelSelection.lastUsed`

## 6 验证（不接受"创建成功"就算完）

**新建模式**
- 退出码 0 + `分组校验 : 已挂到工作区 ✓`
- 带 `--expect` 时 `回执 : 已见到「…」`

**会话间模式**
- 投递成功后立刻看收件箱归属：
  `~/.dsh/storages/session_projcache/sessions/<id>.json` → `rows.inbox.val`，
  `steer` 应进 `next-step`，`queue` 应进 `next-turn`（若已被消费则为空，属正常）
- 最终看 transcript：`zstd -dc <sid>/session.v4.jsonl.zstd | grep <消息片段>`，
  确认 user 消息落在**同一 turn 内**（steer）还是 `turn/end` 之后（queue）

## 7 失败处理

| 现象 | 处理 |
|---|---|
| `401 unauthorized` | 不重试；密钥与 `~/.dsh/.credentials.yaml` 不一致，让用户重开一次 GUI URL |
| `URLError` / 连不上 | `dsh web` 没在跑。**不要**自己起 `dsh web`（新端口 = 另一个 GUI），报告并问 |
| 目标会话不在账本（退出码 3） | 用 `--list-workspaces` 或 `agent` 的会话列表确认 id；未注册会话无法用 `--session` |
| `gateway/arguments-invalid` | 参数名对不上（`request` vs `_request`），查 `references/protocol.md` |
| 回执超时（退出码 5） | 消息已投递、只是还没回；报 sessionId 让用户点开看，**别重复投递** |
| `steer` 没生效 | 目标可能正卡在长工具调用里；等它这一步结束，或改用 abort |

## 8 边界（明确不要做）

- ⛔ **不要重启 `dsh web`**：当前会话就跑在这个进程里。
- ⛔ **不要用 `dsh headless` 冒充 GUI 会话**：只带 cwd，必然进「未分组」。
- ⛔ **不要手改 `workspace.json`**：服务持有内存状态，会覆盖。
- ⛔ **注入的消息来源不可辨**：接收方看到的是 `source.kind="user"`，和用户手打无法区分。
  消息内容里必须自带来源前缀（如「【来自 <会话名>】」），不要伪装成用户本人。
- ⛔ 不要把它当消息总线高频刷；一次一个明确指令。
- ⛔ cookie 只发 `127.0.0.1`。

## 9 安全说明（对用户必须可见）

本技能读 `~/.dsh/.credentials.yaml` 里持久化的 cookie 签名密钥，自签本机 `v1.*` cookie，
**等价于以用户浏览器身份**调用本机 Web 服务——绕过的是应用层鉴权，不是文件沙箱。
仅限本机、用户自己的 workspace、用户明确要求的操作。
长期正规方案是 `dsh-webhook`（受支持的"事件 → Workspace 会话"通道）。

细节：wire 格式/descriptor/错误码 → `references/protocol.md`；
会话间通信的机制、实验数据、与 subagent 的分工 → `references/inter-session.md`。
