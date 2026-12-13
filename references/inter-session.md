# inter-session — 会话间通信的机制、语义与边界

> 2026-12 实测。动作清单在 `SKILL.md` §1–§8；本文件只解释"为什么"和"能推到哪"。

## 1 没有原生通道，只有共同的可写平面

DSH 的 Session 是彼此隔离的：独立上下文、独立 transcript、独立沙箱与审批。
**不存在** session→session 的消息 API。能做到"叫醒另一个会话"，靠的是三个事实叠加：

1. 每个会话都能在本机跑 `bash`；
2. `dsh web` 进程对外暴露 `session/prompt` RPC（GUI 自己就调它）；
3. cookie 签名密钥持久化在 `~/.dsh/.credentials.yaml`，可被本机进程读取并自签。

于是"通信"实际上是：

```
会话A 的 bash → 签 cookie → POST /api/session/prompt → sessionController
              → agent.followup()/steer() → 消息落到 B 的收件箱 → B 开回合
```

**这是一次客户端调用，不是会话协议**：没有发件人身份、没有 ack、没有返回通道。

接收方看到的是一条普通用户消息：

```json
{"type":"user/message","data":{
  "content":[{"type":"text","text":"..."}],
  "source":{"kind":"user","rpcId":"skill-ab1814a7-…"}}}
```

`source.kind` 恒为 `user`。**注入与用户手打不可区分**——所以消息里必须自带来源前缀。

## 2 收件箱有两个队列

`dsh-agent-loop` 的 `ReactLoopInbox` 维护两个 pending 列表，`claim()` 在每个 step 边界：

```js
claim(target, turn) {
  const claimed = mutate("next-step", 0, nextStep.length, [], false)        // 永远先吃 next-step
  if (target === "next-turn") claimed.push(...mutate("next-turn", 0, 1, [], false))
  return claimed
}
```

对应三种投递：

| API | 目标队列 | 唤醒 | RPC 暴露 |
|---|---|---|---|
| `followup(msg)` | `next-turn` | ✅ | ✅ `mode:"queue"`（默认） |
| `steer(msg)` | `next-step` | ✅ | ✅ `mode:"steer"` |
| `inject(msg)` | `next-step` | ❌ | ❌ 无 |

## 3 实测数据（A/B，同一时刻注入）

靶子任务：三步，每步一条 `sleep 20; echo STEPn`。02:04:33 同时注入。

**A 组 `steer`**

```
02:04:23 CALL bash  sleep 20; echo STEP2
02:04:33 ← 注入 "停止剩余步骤，立即只回复 STEERED-OK"
02:04:46 RESULT                       ← 工具照跑完（23s），未被中断
02:04:46 USER   "停止剩余步骤…"        ← 同一 turn 内被消费
02:04:46 ASST   turn1 step3 "STEERED-OK"
02:04:46 TURN-END turn1 completed      ← 第 3 步没跑，STEP2 也没汇报
```

**B 组 `queue`**

```
02:04:33 ← 注入 "补充一句：这一步做完后只回复 QUEUED-OK"
02:04:46 ASST turn1 step3 STEP2 完成
02:05:10 ASST turn1 step4 STEP3 完成
02:05:10 TURN-END turn1 completed
02:05:10 USER   "补充一句…"           ← 回合结束后才被消费
02:05:14 ASST turn2 step1 "QUEUED-OK"
02:05:14 TURN-END turn2 completed
```

结论：

- `steer` = **下一个 step 边界插话**，同回合内生效；**不 abort 模型请求、不打断在飞工具调用**。
- `queue` = **下一轮再说**，当前任务保证跑完；延迟至少一个回合。
- 两者都只让模型"看见"新内容，是否照做由模型判断。

## 4 四种可用模式

| 模式 | 做法 | 适用 |
|---|---|---|
| **唤醒**（fire-and-forget） | `--session X --command "..."` | 丢个任务，不关心结果 |
| **续聊** | 同上，但消息是接着上下文说的 | 想让人接手看得到的会话 |
| **接力 / ping-pong** | A 跑脚本叫醒 B；B 再跑脚本叫醒 A | 多会话协作、要"看得见"的链路 |
| **改向** | `--mode steer` | 长任务跑偏了，立刻改目标（但抢不了时间） |

回执只能靠轮询：`--expect` 阻塞等 transcript 出现指定文本，或直接看
`~/.dsh/storages/session_projcache/sessions/<id>.json` 的 `rows.inbox.val`
（`next-step` / `next-turn`，被消费后为空）。

## 5 边界与坑

| 坑 | 说明 |
|---|---|
| 来源不可辨 | 接收方看到 `kind:"user"`；必须自带「【来自 X】」前缀，否则等于冒充用户 |
| 无鉴权分级 | 任何能跑 bash 且读得到 `~/.dsh` 的会话，都能向任意工作区的任意会话投递 → 是注入面 |
| 无 ack | `accepted:true` 只代表"进队列了"，不代表被处理 |
| 无顺序保证 | 多源并发投递按服务端串行接收，顺序不保证；同一会话多源写入会交错 |
| 审批各自为政 | 接收方按**它自己的** sandbox / approval 跑；`approval: ask` 且无 answerer 时，需要提权的操作直接 fail closed |
| 卡在工具调用里 | `steer` 也进不去正在执行的工具；长 `sleep`/长编译期间注入只能等 |
| 回合边界才能进 | 目标正忙时 `queue` 一定排在回合后；要"立刻"只能 abort |

## 6 选型：别把会话注入当万能胶

| 需求 | 正确工具 | 理由 |
|---|---|---|
| 要返回值、要隔离上下文 | `subagent` / `subagent_fork` | 有返回值、有父子关系 |
| 大规模并行编排 | `workflow` | 结构化结果 + 阶段 |
| 一次性任务、不要界面 | `dsh headless` | 独立进程、跑完即退 |
| 外部事件 → 新会话（正式集成） | `dsh-webhook` | 记录 `source.kind:"webhook"`，可审计 |
| 人要在界面上看得见、能接手 | **本技能** | 唯一能让 GUI 会话动起来的路径 |
