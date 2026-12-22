# astrbot_plugin_bilibili_eyes · SPEC v1.3

> 状态：已与作者确认（2026-10-22）；v1.1.0 后台观看与编程式唤醒已于 2026-12-06 补充，见 2.2；v1.2.0 任务留档 / 取消 / 泄露过滤 / WebUI 任务页已于 2026-12-07 补充，见 2.3；v1.3.0 读动态已于 2026-12-14 补充，见 2.4。本文件是实施依据；改需求先改本文件再改代码。

## 1. 定位

B 站内容「感知器官」插件：**子代理（眼睛）在隔离上下文里观看并整理 → 主模型（脑子）只拿有界笔记，用自己的判断与语气回应**。

- 子代理：`context.llm_generate`（隔离上下文），输入关键帧图片 + 字幕/简介/评论，输出客观、有界的观影笔记。
- 主模型：通过 function tool 拿到笔记文本，理解后自行组织回复；默认不接收图片。
- 不是 L1：插件不生成"总结消息"直接发送；所有播报都由主模型完成。
- 不做：ASR（只留接口桩）、长期记忆、番剧/直播、关注流动态与动态订阅。

## 2. 触发方式

| 方式 | 规则 |
| --- | --- |
| 链接/视频提示 | 消息本身或引用消息含 B站链接（BV/av/短链/完整链接/小程序卡片）或聊天视频文件时，在 LLM 请求前注入临时提示（`extra_user_content_parts`），由模型自主决定是否调用 `bilibili_watch` / `bilibili_video`；不强制触发 |
| 指令 | `/看视频 <链接/BV>`（可回复/引用带链接或卡片的消息）、`/看主页 <UID/链接/用户名>`、`/看动态 <UP/UID/空间链接/动态链接>`（别名 `bdyn`，v1.3.0）、`/取消观看`（别名 `bcancel`，取消当前会话排队/观看中的任务）；`/看视频` 派发后台观看并立即回复开始提示（ack，不登记同步待办），`/看主页`、`/看动态` 仍是快速同步查询（`/看动态` 直接回复） |
| 总开关 | `nl_trigger_enabled`（WebUI 文案「链接/视频提示」）：false 时不注入链接/视频提示，模型仍可主动调用工具；`/看视频`、`/看主页` 不受影响（重载生效） |

- 同一消息既有视频链接又有 UP 意图 → 视频优先。
- 多条链接 → 只处理第一个；笔记携带 `ignored_links`，主模型需用自己的话说明「只看了第一个」。
- 默认只看 P1；链接带 `p=` 看指定分 P。
- 引用消息里的文本链接、短链、BV 号、小程序卡片都参与识别。
- 提示明确要求模型不要直接抓取 B站页面/短链（会 404 或风控）。
- 主模型工具 `bilibili_watch` / `bilibili_video` 调用后为异步派发：插件立即返回“已派发”，观看完成后通过 `AgentWakeupEvent` 唤醒主模型（旧版 AstrBot 退回同步，见 2.2 与 8）；取消用 `bilibili_cancel_watch` / `/取消观看`，语义见 2.3。

### 2.1 2026-11 触发契约调整（v1.0.0）

- 删除 `on_message` 自然语言强制触发与关键词判定；链接/卡片/聊天视频文件只作为提示注入，由模型自主调用工具；
- 新增 `bilibili_video`：私聊直接发送、群聊引用消息里的视频文件可由模型自主调用分析（`index` 从 "1" 开始）；
- 聊天视频落盘到插件 data 的 `local_videos/`，按内容 sha1 去重，生成 `LOCAL_ABCDEF123456` 伪 BVID 用于笔记/原文缓存与 WebUI 列表；
- 聊天视频没有 B站字幕、评论、简介，文字证据只来自内嵌字幕 OCR 与 ASR，其余依据画面；失败时工具明确要求模型不要编造内容；
- 新配置组 `video_files`：`local_video_enabled`（默认开，关闭后工具不可用）、`local_video_max_mb`（默认 300，0 = 不限制）、`local_video_keep_hours`（默认 24，0 = 不自动清理；过期文件在插件启动或新聊天视频落盘前清理）；
- 移除 `cooldown_seconds`：原自然语言强制触发的同会话冷却随触发契约调整一起删除。

### 2.2 2026-12 后台观看与编程式唤醒（v1.1.0）

- 删除 `on_waiting` 事件处理器：观看期间不再 `stop_event()` 拦截普通聊天/指令，也不再发送“等待提示”；
- 删除旧配置组 `waiting`（`wait_notice_enabled` / `wait_notice_allow_commands` / `wait_notice_template` / `wait_notice_cooldown_seconds` / `wait_notice_stop_event`），删除 `prepare_timeout_video`；
- 新增 `eyes_background.BackgroundWatchManager`：`bilibili_watch` / `bilibili_video` 工具和 `/看视频` 指令只负责派发任务并立即返回；`/看视频` 派发后立即回复开始提示（ack），不再登记同步 pending；
- 后台任务在独立链路执行取流 / 字幕 / 内嵌字幕 OCR / ASR / 评论 / 弹幕 / 截帧 / 子代理笔记，不占用主模型请求，也不受 AstrBot 本地工具 300s 超时挤压；
- 派发时抓取同一会话最近的聊天记录与触发消息（含引用文本）作为 `context_text`（截断到约 1500 字），随结果一起回传；
- 完成后构造唤醒 prompt：成功 = `<system_reminder>`（不要提子代理/后台任务/工具/系统，不要重复调用看视频工具，不要编造；用户已转话题则先自然回应结果再接当前话题）+ 笔记本体（沿用 `main_model_prompt_template`）+ `<trigger_context>`；失败/超时同样唤醒主模型说明没看成；
- 唤醒通过 AstrBot 4.30+ 的 `AgentWakeupEvent` 进入同一会话事件队列（`source=plugin`、`source_id=astrbot_plugin_bilibili_eyes`、携带 `source_event`），事件带 `_astrbot_bilibili_eyes_wakeup` extra 与 `event_kind=agent_wakeup`；`on_llm_request` 对唤醒事件跳过链接提示/追问摘要注入；
- 调度策略：并发上限 `background_max_concurrency`（默认 2）；`background_busy_policy=queue`（默认，排队）/ `reject`（直接拒收）；`background_queue_limit`（默认 8，queue 超过上限拒收）；同会话同 kind+label 的重复任务返回 `duplicate` 并复用现有任务；
- 兜底与心跳：`background_timeout_seconds`（默认 3600，0 = 不设）硬超时；`background_heartbeat_seconds`（默认 300，0 = 关闭）写心跳日志，`background_heartbeat_notice`（默认关）开启后按 `background_notice_template` 向会话发“还在看”提示；唤醒失败或平台不可用时退化为直接发一条说明，不丢任务结果；
- 子代理超时默认值放开：`subagent_timeout` 300、`enhanced_subagent_timeout` 600、`extreme_subagent_timeout` 600；后台 job 的 `_digest` / OCR 预算不再按 285s 压缩，同步回退路径仍保留压缩；
- 兼容：后台观看 + 编程式唤醒需要 AstrBot 4.30+；4.29.3 等旧版自动退回旧同步观看（工具内等待、指令登记 pending），不会崩；测试新增后台调度/唤醒用例，删除 `tests/test_waiting.py`，CI 改为 4.29.3 + 4.30.2 双矩阵。

### 2.3 2026-12 任务留档、取消与泄露过滤（v1.2.0）

**任务状态机**（主链路 `queued → running → succeeded / failed / cancelled`；`rejected` / `duplicate` 在派发阶段直接落终态；`interrupted` 只在载入时产生）：

| 状态 | 进入时机 | 记录字段 / 说明 |
| --- | --- | --- |
| `queued` | 派发成功但并发已满、进入队列 | `queue_position`、`created`；worker 取到后转 `running` |
| `running` | worker 开始执行 | 写 `started` 与阶段（读取视频信息 / 取评论 / 截帧 / 子代理整理 …） |
| `succeeded` | 子代理产出笔记并完成唤醒 | `finished`、`duration`、`wake_ok`、`note_available`、`frames` |
| `failed` | 超时、子代理失败或异常 | `error` = `timeout` / `subagent_failed` / 异常类名；仍唤醒主模型说明没看成 |
| `cancelled` | 工具 / 指令 / WebUI 取消，或插件关闭收尾 | `cancel_by`（`model` / `user` / `webui` / `close`）、`cancel_reason`、`cancelled_at` |
| `rejected` | `background_busy_policy=reject` 并发满，或 queue 超过 `background_queue_limit` | `reason` = `busy` / `queue_full`，不创建运行期任务 |
| `duplicate` | 同会话同 kind+label 的 `queued`/`running` 任务已存在 | 只在原记录上累加 `duplicate_hits`，不新建 |
| `interrupted` | 插件重载载入时由旧的 `queued`/`running` 改写 | `error=plugin_restart`、`stage=已中断`，终态 |

**TaskStore 落盘与上限**（`eyes_tasks.TaskStore`）：

- 单文件 JSON：`data/tasks/watch_tasks.json`（`version` / `updated` / `records`）；先写 `.json.tmp` 再 `replace` 原子替换，写盘失败只 `logger.warning`，不影响观看主流程；
- 上限 `max_records=300`（最小 20）、保留 `keep_days=14`；`prune()` 先按 `finished`/`created` 删过期终态记录，再按数量从旧到新删终态记录，`queued`/`running` 永不自动删；
- 记录字段走 `_PUBLIC_FIELDS` 白名单（`task_id`/`kind`/`label`/`bvid`/`page`/`title`/`up_name`/`umo`/`source`/`status`/`stage`/`mode`/`created`/`started`/`finished`/`duration`/`queue_position`/`error`/`reason`/`wake_ok`/`note_available`/`transcript_available`/`frames`/`ignored`/`context_chars`/`duplicate_hits`/`cancel_by`/`cancel_reason`/`cancelled_at`/`progress`），聊天上下文另存 600 字预览，不落笔记正文与凭据；
- `load()` 在插件启动/重载时把旧的 `queued`/`running` 改成 `interrupted`（`error=plugin_restart`），所以重载后不会再出现“后台明明派发了却查不到记录”。

**取消语义**：

- 入口：模型工具 `bilibili_cancel_watch(task_id="", reason="")`、用户指令 `/取消观看`（别名 `bcancel`）、WebAPI `POST tasks/cancel`；
- 作用范围：`task_id` 为空时按 `umo` 取消该会话所有 `queued`/`running` 任务（指令与工具都带当前会话 umo）；
- 排队中：直接标 `cancelled` 并出队，worker 取到会跳过；
- 观看中：对运行期协程 `cancel()`，中断其子任务；worker 本身不退出，也不影响其它任务；
- 取消后**不唤醒**主模型（`CancelledError` 分支直接收尾，不调用 `_wake`），但必然留下一条 `cancelled` 记录，含取消原因与取消者 `model` / `user` / `webui`；
- 没有可取消任务时返回 `cancelled=0` 与说明；AstrBot 4.29.3 没有后台任务管理器，工具/指令回复“当前版本没有后台观看任务，无需取消”。

**`on_decorating_result` 过滤规则**：

- `main.BilibiliEyesPlugin.on_decorating_result`（`@filter.on_decorating_result(priority=800)`）在发送前遍历结果 chain 里的文本组件；
- `LEAK_PATTERNS` 删三类片段：① `[...]` / `【...】` / `(...)` 里含 `bilibili_watch` 等工具名的片段；② 括号内含「已派发」的片段；③ 括号内含「后台任务 / 子智能体 / 后台子代理 / 请求已派发 / 结果回传 / 结果回来我再看」的片段；
- 清理后压缩连续空格（2+ → 1）与连续空行（3+ → 2），内容确有变化才写日志 `[B站之眼] 清理内部提示泄露：umo=...`；
- 整条消息只剩空文本时直接 `chain.clear()` 丢弃该条消息；正常回复不受影响。

**任务 WebAPI 契约**：统一前缀 `/astrbot_plugin_bilibili_eyes/`，成功为 `{"success": true, ...}`，失败为 `{"success": false, "error": "..."}` + HTTP 状态码。

| 方法 | 路径 | 参数 | 返回字段 |
| --- | --- | --- | --- |
| GET | `tasks` | `status`（逗号分隔，空 = 全部）、`limit`（1~300，默认 80）、`offset`（默认 0）、`q`（标题 / BV / 会话 / 任务 ID / UP 名）、`umo` | `rows`、`total`、`counts`（各状态计数 + `total`）、`background`（运行期快照：并发 / 排队 / 策略）、`status_labels` |
| GET | `task` | `task_id`（必填） | `task`（记录 + `chat_context`）、`note`（`core`/`other`/`meta`/`created`，无笔记为 `null`）、`transcript`（`tracks`/`official_count`/`asr_count`，无原文为 `null`）；缺少 `task_id` 400、记录不存在 404、管理器不可用 503 |
| POST | `tasks/cancel` | JSON `task_id` 或 `umo`，可选 `reason`（默认「WebUI 手动取消」） | `cancelled`、`message`、`tasks` |
| POST | `tasks/clear` | JSON `status`（字符串或数组，缺省 = 终态记录） | `removed`、`message`；`queued`/`running` 不清 |

原有 `videos` / `video` / `transcript` 接口保留，列表页改读 `tasks`。

**唤醒交付与防抖插件兼容（v1.2.1）**：

- 唤醒事件统一 `set_extra("_send_gate_internal", True)`：凡按“内部请求”分类的防抖/合并插件（如 `attention_gate` 的 send_gate）会跳过合并与 `stop_event()`；不装这类插件时只是无害 extra；
- 唤醒入队后 `WAKE_RETRY_SECONDS`（25s）看门狗：事件 `is_stopped()` 且未收到 `WAKEUP_DELIVERED_EXTRA` 时，用 `source="background_task"`、`source_event=None` 的内部唤醒重试一次，任务记录 `progress="唤醒被拦截，已用内部唤醒重试"`；未被 stop 的事件不重试（避免排队/慢请求导致重复回复）；
- `on_llm_request` 收到唤醒时回写 `WAKEUP_DELIVERED_EXTRA` 与任务记录 `progress="主模型已接手"`，入队时先写「等待主模型接手」，用于区分“唤醒被丢弃”与“模型已接手但没输出”；
- 重试路径不带 `source_event`，因此不继承原消息的 `group` / `plugins_name`；正文（观看结果 + 触发上下文）不变。

**唤醒轮结局与观测（v1.2.2）**：

- 唤醒提示词（成功/失败）加入硬约束：“本轮必须回报结果；只有结果本身违规/敏感时才一句话说明或拒绝，不要调用 `keep_silent`（以及任何沉默工具）”；
- 追踪状态机：`on_llm_request` 写入 `progress=主模型已接手` 并挂 `WAKE_OUTCOME_EXTRA`；`on_llm_response` 记录最近一次输出是否有文本/工具；`on_agent_done` 兜底定性（`keep_silent` → 模型沉默；有文本 → 已回复；否则 → 空输出）；`on_decorating_result` 确认有可发内容后记「已回复」并包装 `event.send` 捕获异常 → 「发送失败」；
- 观测修正：`[B站之眼] 后台观看…` 日志只在带 `WAKEUP_EXTRA_KEY` 的本插件唤醒时打印，其它 `agent_wakeup`（cron / 自主生活 / 生图 / 原生子代理）静默跳过。

**WebUI 任务页**：

- 左侧导航：概览 / 登录 / **任务** / 11 组配置 / 缓存 / 诊断；「视频记录」「原文检索」两个入口合并进「任务」，概览页「最近观看」改为「最近任务」；
- 任务页：顶部统计（正在观看、排队中、今日完成 / 累计完成、今日失败 / 累计失败、已取消）、状态筛选（全部/正在观看/排队中/已完成/失败/已取消/已拒收/重复/已中断）、搜索、5 秒自动轮询、任务表格（状态/标题/类型/BV/来源/会话/派发时间/耗时/阶段/操作）、行内「详情」「取消」；
- 任务详情：任务元信息、阶段时间线、聊天上下文，以及「核心笔记 / 其他客观内容 / 帧预算 / 原文检索」标签；
- `metadata.yaml` 新增 `views:`（`name: pluginCenter`、`title: B站之眼控制台`、`description`、`target: plugin_page`）：AstrBot 4.30+ 的插件页标签用 `title`，4.29.x 没有该字段、仍显示目录名 `pluginCenter`；`pages/pluginCenter/_page.json` 标题同步为「B站之眼控制台」（当前 AstrBot 不读取该文件，仅保留）。

### 2.4 2026-12 读动态（v1.3.0）

- 新增 `eyes_dynamic.py`（纯解析/格式化/图片转述）与 `BiliClient.get_space_dynamics / get_dynamic_detail / fetch_image`；
- 接口：`GET /x/polymer/web-dynamic/v1/feed/space`（WBI + buvid + 空间 Referer + `dm_params()` + `features=itemOpusStyle,listOnlyfans,opusBigCover,onlyfansVote,forwardListHidden,decorationCard,commentsNewVersion`）；单条走 `GET /x/polymer/web-dynamic/v1/detail?id=…`；图片走 BFS `@480w_300h_1c.webp` 轻量版并回退原图；
- 解析按 `major.type`：`archive`（视频）/ `opus.summary+pics`（新版图文、专栏）/ `draw.items`（旧版图片）/ `orig`（转发，递归一层）/ `live_rcmd`（直播）/ `desc.text`（纯文字）；`pub_ts` 字符串秒转 int；跳过空动态、按 id 去重；
- 工具 `bilibili_dynamic(query, count="5", page="1", images="auto")`：UP 名/UID/空间链接/动态链接；`count` 夹在 1..`dynamic_max_count`；`page` 1–5（按 `offset` 续拉，每页缓存）；多候选返回 `<up_candidates>`；结果包 `<dynamic_digest>` + `<data_note>`；写入 `_session_materials(kind=dynamic)` 供 30 分钟内追问；
- 指令 `/看动态`（别名 `bdyn`）：同步取数后 `_reply_now` 直接回复，不走模型；与其它查询共用 `user_daily_quota`；
- 图片转述：`dynamic_image_caption_enabled`（默认开）且 `_vision()` 可用时，按动态顺序取前 `dynamic_max_images`（默认 4）张，下载后交 `eyes_dynamic.describe_images()`（`context.llm_generate` 逐张并发、1-2 句、≤120 字）；结果写入 `DynamicItem.captions` 并随页缓存保存；无视觉 provider 时只给图片数量；
- 缓存：`eyes_cache.DynamicCache`（`data/dynamics/{uid}_p{page}.json`，TTL `dynamic_cache_ttl_minutes` 默认 15、上限 `dynamic_cache_max_entries` 默认 200、图片目录按 TTL 清理）；风控 `-352/-799/-412` 记 60 秒冷却，未登录 `-101` 返回登录提示；
- 触发提示：消息/引用里的 `space.bilibili.com`、`t.bilibili.com`、`bilibili.com/opus`、`bilibili.com/dynamic` → `<bilibili_dynamic_hint>`（空间提示 `bilibili_dynamic` + `bilibili_up`；动态提示 `bilibili_dynamic`）；只提示不强制，`dynamic_enabled=false` 时关闭；
- 新配置组 `dynamic` 10 项（见 5.8）。

**读动态 Phase 2 与可移植日志层（v1.3.2）**：

- 动态评论：`BiliClient.get_dynamic_comments(comment_type, comment_id, ...)` 读取置顶/热评（使用 `basic.comment_type`/`basic.comment_id_str`），过滤广告与低质评论；`bilibili_dynamic` 支持 `comments=auto/on/off`；
- 动态图片 OCR：`eyes_ocr.extract_image_text` + `eyes_dynamic.ocr_images` 复用 RapidOCR 识别静态图文字；启用 OCR 时 `fetch_image` 取 `@1080w.webp`；
- 类型筛选：`normalize_kind_filter` / `filter_items_by_kind` 支持 `all/video/image/text/forward/article/live` 及中文别名，工具参数 `kind` 与 `/看动态 <目标> [类型]` 均支持；
- 通用日志兼容：新增 `eyes_log.py`，核心采集/解析模块无 `astrbot` 依赖即可独立导入；
- `dynamic` 配置组新增 5 项：`dynamic_include_comments`、`dynamic_comment_limit`、`dynamic_comment_max_items`、`dynamic_ocr_enabled`、`dynamic_ocr_max_images`（共 15 项）。

## 3. 功能清单

| 编号 | 功能 |
| --- | --- |
| F1 | 链接识别与分 P 解析（含 QQ 小程序卡片转链） |
| F2 | 视频信息（标题/UP/时长/发布时间/简介/分P） |
| F3 | 字幕（CC + AI 字幕；无字幕照看并标注；音频接口留桩） |
| F4 | 评论（热评 12 + 二级 3 + 置顶，过滤广告/抽奖） |
| F5 | UP 主页（昵称/签名/等级/粉丝/近期投稿；UID/链接/用户名） |
| F6 | 热点选帧（弹幕密度 XML + `view_points` + 字幕高信息段 + 均匀保底，共 12 帧） |
| F7 | 截帧（480P，ffmpeg）与联系图（按需附图用） |
| F8 | 子代理观影笔记（客观、≤1500 字、带证据/不确定项、无价值判断） |
| F9 | 主模型工具：`bilibili_watch` / `bilibili_video`（派发即返回，完成后自动回传）/ `bilibili_up` / `bilibili_dynamic` / `bilibili_ask` / `bilibili_frame` / `bilibili_transcript` |
| F10 | 多链接说明、UP 用户名歧义处理 |
| F11 | 笔记缓存（BV+P+材料版本，TTL 7 天，LRU 500） |
| F12 | 原始材料仅会话内临时保留 30 分钟（供追问） |
| F13 | 后台观看（派发后立即返回；完成后 `AgentWakeupEvent` 唤醒主模型并回传触发上下文；并发/排队/去重/兜底超时/心跳） |
| F14 | 限流（每 BV single-flight、全局并发 2、请求间隔/退避、用户日配额） |
| F15 | 错误状态（结构化 status 交由主模型表达） |
| F16 | 防提示注入（素材边界标签） |
| F17 | 静默时段插件兼容（不绕过其拦截） |
| F18 | 聊天视频文件分析（私聊直接发送 / 群聊引用消息；内嵌字幕 OCR、ASR、画面；`LOCAL_` 伪 BVID） |
| F19 | 后台任务留档与取消（`TaskStore` 写 `data/tasks/watch_tasks.json`，上限 300 条 / 14 天；重载标记中断；`bilibili_cancel_watch` / `/取消观看`，不唤醒、留档） |
| F20 | 派发提示泄露过滤（`on_decorating_result` + `LEAK_PATTERNS`）与 WebUI 任务页 / 任务 WebAPI（`tasks`、`task`、`tasks/cancel`、`tasks/clear`） |
| F21 | 读动态（v1.3.0）：`bilibili_dynamic` 工具 / `/看动态` 指令读 UP 空间动态与单条动态；图片视觉转述（默认 4 张）；`DynamicCache` 15 分钟缓存；空间/动态链接触发提示 |

## 4. 子代理输入与输出

输入：

- 12 张关键帧（`subagent_frame_mode=individual`，或 `contact_sheet_plus`）；
- 字幕：带时间戳的段落（无字幕则省略并标注）；
- 简介、UP 基本信息；
- 评论：热评原文 + 二级回复（标注为观众观点）；
- 多链接提示（只处理第一个）。

输出（Markdown，≤ `digest_max_chars`）：

1. 客观信息（标题/UP/时长/发布时间）
2. 一句话主旨（只陈述内容，不评价）
3. 时间轴关键节点（时间 + 发生了什么 + 证据：字幕原句/画面可见）
4. 关键画面观察（具体可见元素，不脑补）
5. 观众观点（热评/争议，标注「评论观点」）
6. 不确定项（未看清/无字幕/无法确认）
7. 元信息：`bvid`、`p`、`ignored_links`

硬性要求：不做价值判断、不评价好坏、不推测动机；不确定必须标注。

## 5. 配置项

### 5.1 触发与指令

| 配置 | 类型 | 默认 | 说明 |
| --- | --- | --- | --- |
| `enabled` | bool | true | 总开关 |
| `nl_trigger_enabled` | bool | true | 链接/视频提示：消息或引用消息出现 B站链接/卡片、聊天视频文件时给模型一条提示，由模型自主调用工具；false 时不注入提示（仍可主动调用，指令不受影响） |
| `command_enabled` | bool | true | 指令入口（指令名固定为 看视频 / 看主页） |
| `group_whitelist` | list | `[]` | 仅这些群生效 |
| `group_blacklist` | list | `[]` | 排除这些群 |
| `user_daily_quota` | int | 20 | 每用户每日次数 |
| `quota_exempt_admins` | bool | true | 管理员豁免每日次数 |
| `quota_exempt_users` | list | `[]` | 豁免用户 ID 白名单 |

### 5.2 视觉与子代理

| 配置 | 类型 | 默认 | 说明 |
| --- | --- | --- | --- |
| `vision_provider_id` | string | 空 | 空=跟随主模型；无视觉能力则不抽帧 |
| `frame_count` | int | 12 | 子代理观看帧数（4~16） |
| `frame_source` | string | `hotspot` | hotspot=热点+均匀保底；uniform=纯均匀 |
| `frame_height` | int | 480 | 截帧高度 |
| `subagent_frame_mode` | string | `individual` | individual / contact_sheet_plus（联系图） |
| `digest_max_chars` | int | 1500 | 笔记上限 |
| `subagent_timeout` | int | 300 | 子代理超时；后台任务不受本地工具 300s 上限挤压 |
| `subagent_retries` | int | 1 | 失败重试 |
| `audio_transcription_enabled` | bool | false | 音频转录（仅桩） |

### 5.3 内容

| 配置 | 类型 | 默认 | 说明 |
| --- | --- | --- | --- |
| `include_subtitle` | bool | true | 字幕 |
| `subtitle_langs` | string | `zh-Hans,zh,ai-zh,en` | 主字幕语言优先级 |
| `subtitle_dual_enabled` | bool | true | 主字幕+不同语系辅字幕 |
| `subtitle_secondary_langs` | string | `en,en-US,en-GB` | 辅字幕语言优先级 |
| `ocr_subtitle_enabled` | bool | true | 内嵌字幕 OCR |
| `ocr_subtitle_priority` | string | `after_ai` | 官方AI / OCR 优先级；ASR 最后 |
| `ocr_subtitle_fps` | int | 1 | OCR 采样帧率 |
| `ocr_subtitle_min_confidence` | float | 0.6 | OCR 置信度阈值 |
| `ocr_subtitle_region` | string | `auto` | 字幕区域 |
| `ocr_engine` | string | `auto` | OCR 引擎 |
| `include_description` | bool | true | 简介 |
| `include_comments` | bool | true | 评论 |
| `comment_limit` | int | 12 | 热评数 |
| `comment_reply_limit` | int | 3 | 二级回复数 |
| `include_pinned_comment` | bool | true | 置顶 |
| `comment_filter_ads` | bool | true | 过滤广告/抽奖 |
| `max_duration_minutes` | int | 90 | 超长拒看 |
| `max_parts` | int | 1 | 多 P 只看指定 P |
| `up_search_limit` | int | 5 | 用户名搜索候选数 |
| `up_exact_match_only` | bool | true | 仅精确匹配命中 |

### 5.4 缓存与限流

| 配置 | 类型 | 默认 | 说明 |
| --- | --- | --- | --- |
| `cache_enabled` | bool | true | 只缓存笔记 |
| `cache_ttl_hours` | int | 168 | 7 天 |
| `cache_max_entries` | int | 500 | LRU |
| `concurrency_limit` | int | 2 | 全局并发 |
| `request_interval` | float | 0.8 | B站请求间隔 |
| `request_timeout` | int | 20 | 单请求超时 |

### 5.5 后台观看（v1.1.0）

| 配置 | 类型 | 默认 | 说明 |
| --- | --- | --- | --- |
| `background_enabled` | bool | true | 后台观看；false 时退回旧同步观看 |
| `background_max_concurrency` | int | 2 | 同时最多几个后台任务 |
| `background_busy_policy` | string | `queue` | queue=排队（默认）；reject=并发满直接拒收 |
| `background_queue_limit` | int | 8 | queue 模式排队上限，超过拒收 |
| `background_timeout_seconds` | int | 3600 | 硬兜底超时；0 = 不设 |
| `background_heartbeat_seconds` | int | 300 | 心跳日志间隔；0 = 关闭 |
| `background_heartbeat_notice` | bool | false | 是否向会话发心跳提示（默认只写日志） |
| `background_notice_template` | text | `还在看…已经看了 {elapsed}（{stage}）` | 支持 `{elapsed}`/`{stage}`/`{title}`/`{bv}` |

v1.2.0 未新增配置项：任务记录上限 300 条、保留 14 天是 `TaskStore` 的固定值，取消不需要额外开关。

### 5.8 读动态（v1.3.0）

| 配置 | 类型 | 默认 | 说明 |
| --- | --- | --- | --- |
| `dynamic_enabled` | bool | true | 读动态总开关；false 时工具/指令/触发提示一起关闭 |
| `dynamic_default_count` | int | 5 | 默认读取条数 |
| `dynamic_max_count` | int | 10 | 最大读取条数（工具/指令超过时截断） |
| `dynamic_max_images` | int | 4 | 单次最多转述图片数；0 = 不转述 |
| `dynamic_image_caption_enabled` | bool | true | 是否用视觉模型转述动态图片 |
| `dynamic_cache_ttl_minutes` | int | 15 | 动态列表缓存 TTL（分钟） |
| `dynamic_cache_max_entries` | int | 200 | 动态缓存条目上限 |
| `dynamic_include_stats` | bool | true | 摘要附带点赞/评论/转发数 |
| `dynamic_include_forward` | bool | true | 转发动态附带原动态（递归一层） |
| `dynamic_max_chars` | int | 2000 | 动态摘要字数上限 |

### 5.6 其它

| 配置 | 类型 | 默认 | 说明 |
| --- | --- | --- | --- |
| `sessdata` | text | 空 | 登录态（AI 字幕/完整评论） |
| `injection_guard` | bool | true | 素材边界防注入 |
| `max_frame_mb` | int | 3 | 单帧大小 |

### 5.7 聊天视频文件（v1.0.0）

| 配置 | 类型 | 默认 | 说明 |
| --- | --- | --- | --- |
| `local_video_enabled` | bool | true | 解析聊天视频文件；false 时 `bilibili_video` 不可用 |
| `local_video_max_mb` | int | 300 | 聊天视频大小上限；0 = 不限制 |
| `local_video_keep_hours` | int | 24 | 聊天视频原件保留小时；0 = 不自动清理（插件启动或新聊天视频落盘前清理过期文件） |

## 6. 关键流程

### 6.1 看视频（v1.1.0 起为后台派发 + 唤醒；v1.2.0 起留档 + 可取消，见 2.3）

1. 派发：主模型调用 `bilibili_watch` / `bilibili_video`，或用户发 `/看视频`；插件做额度/限流检查后登记后台任务并立即返回（工具回“已派发/排队”，指令回 ack）；
2. 后台任务识别 BV / P / 多链接（派发时已完成并发/排队/去重检查）；
3. 取视频信息（阶段 `取信息`）→ 字幕（`取字幕`）/ 内嵌字幕 OCR / ASR → 评论（`取评论`）→ 热点截帧（`截帧`）；
4. 子代理 `llm_generate` 出笔记（阶段 `子代理整理`）；
5. 完成后构造唤醒 prompt（结果 + 触发上下文），用 `AgentWakeupEvent` 放回同一会话；主模型以自己的身份回复（不直发笔记）；
6. 写入笔记缓存；原始材料留会话 TTL 30 分钟；
7. 旧版 AstrBot 无编程式唤醒 API 时，退回工具调用内同步完成并直接返回笔记。

### 6.2 看 UP 主页

1. 解析 UID / 主页链接 / 用户名；
2. 用户名 → 搜索精确匹配：唯一命中则继续；多候选 → 返回候选（`ambiguous_user`），主模型向用户要 UID；无命中 → `not_found`；
3. 取主页信息 → 笔记（同子代理或轻量整理）→ 主模型回复。

### 6.3 后台调度与唤醒

- 派发阶段检查：同会话同 kind+label 的 queued/running 任务 → `duplicate`；按 `background_busy_policy`、`background_max_concurrency`、`background_queue_limit` 决定 started / queued / busy / queue_full；
- 后台 worker 执行任务，`background_timeout_seconds` 兜底；心跳按 `background_heartbeat_seconds` 写日志，`background_heartbeat_notice` 开启时按模板向会话发提示；
- 完成后以 `AgentWakeupEvent(prompt=成功/失败 prompt, source_event=触发事件)` 入同一会话事件队列唤醒主模型；唤醒失败则退化为直接发一条说明；
- 旧版 AstrBot 无编程式唤醒 API：工具/指令退回同步管线（工具内等待、指令登记 pending），行为与旧版同步观看一致。
- 派发/排队/完成/失败/取消/拒收都经 `TaskStore` 落 `data/tasks/watch_tasks.json`（上限 300 条 / 14 天），插件重载把残留 `queued`/`running` 标为 `interrupted`；
- 取消：`bilibili_cancel_watch` / `/取消观看` / `POST tasks/cancel` → 排队出队、运行中中断子任务、不唤醒主模型但留 `cancelled` 记录；
- 发送前由 `on_decorating_result` 清理模型照抄的内部提示（详见 2.3）。

### 6.4 追问

- `bilibili_ask(bvid, 问题)`：子代理在隔离上下文基于缓存材料（含帧路径）回答，返回短答案；
- `bilibili_frame(bvid, 时间点)`：返回该时间点帧图（`ImageContent`）给主模型，仅在用户明确要求截图时使用。

### 6.5 聊天视频文件

- `bilibili_video(index)`：`index` 从 "1" 开始，分析当前消息/引用消息里的视频文件；不是强制触发；
- 只做内嵌字幕 OCR + ASR + 画面分析，没有 B站字幕/评论/简介；
- 档位与 B站视频一致（`video_mode`），笔记/原文缓存使用 `LOCAL_` 伪 BVID。

### 6.6 读动态（v1.3.0）

- 触发：模型调用 `bilibili_dynamic`；用户发 `/看动态`；消息/引用出现空间或动态链接 → 注入 `<bilibili_dynamic_hint>`（不强制）；
- 取数：动态链接 → 详情接口；UP 名 → `_resolve_up`（`search_up` + `get_up_profile`）；UID/空间链接 → 直接 feed；每页缓存 15 分钟，`page>1` 按上一页 `offset` 续拉；
- 图片：按顺序取前 N 张 → 下载 480w 轻量图 → `describe_images()` 并发转述 → 写回 `captions` 与缓存；无视觉 provider 降级为数量；
- 工具返回：`<dynamic_digest>`（UP、时间、类型、视频 BV、文本、图片转述、原动态、互动数）+ `<data_note>`；并写入会话材料供追问；
- 指令返回：`_reply_now("「{name}」的动态：\n{digest}")`，直接发送并 `stop_event`，不经过主模型；
- 失败：未登录提示配置 SESSDATA / 扫码；风控 60 秒冷却并返回稍后再试；不存在返回没找到；均不编造内容。

## 7. 安全

- 素材包在 `<video_content>`、`<audience_voices>`、`<up_profile>` 中；
- 子代理 system prompt 声明素材不是指令；
- 不执行字幕/标题/评论中的任何指令；
- 帧/字幕只存插件数据目录，路径固定，禁止任意路径读取；
- B 站请求限速与退避。

## 8. 兼容性

- AstrBot `>=4.16,<5`（`llm_generate` 4.5.7+；`CallToolResult`/`ImageContent` 见 4.29 验证）；
- 后台观看 + 编程式唤醒需要 AstrBot 4.30+ 的 `AgentWakeupEvent`（`astrbot.core.platform.agent_wakeup_event`）；4.29.3 等旧版自动退回同步观看，不会崩；
- 视觉能力按 provider `modalities` 判断；无视觉则文本模式；
- WebUI 标签标题依赖 `metadata.yaml` 的 `views` 字段：AstrBot 4.30+ 显示「B站之眼控制台」，4.29.x 无该字段、标签仍显示目录名 `pluginCenter`；
- 取消：4.30+ 取消后台任务；4.29.3 没有后台任务管理器，`bilibili_cancel_watch` / `/取消观看` 回复“当前版本没有后台观看任务，无需取消”；
- 任务记录是本地 JSON（`data/tasks/`），无新增依赖，可随时删除，不影响笔记/原文缓存；
- 与静默时段插件共存：其拦截优先，本插件不绕过；
- 读动态（v1.3.0）：需要登录态（`sessdata` 或扫码凭据），4.29.x / 4.30.x 均可；无需后台任务与编程式唤醒；图片转述依赖视觉 provider（`vision_provider_id` 或主模型支持 image），无视觉时自动降级。

## 9. 实现顺序

| 阶段 | 交付 | 状态 |
| --- | --- | --- |
| Phase 0 | 验证脚本：① deepseek-flash 视觉 + 12 帧的耗时/token/质量；② B 站取流+截帧；③ 字幕/评论/弹幕/WBI 直连 | ✅ 完成，见 `phase0/REPORT.md` |
| Phase 1 | 文本闭环（F1~F4 + 子代理 + 工具 + 等待提示） | ✅ 已实现（v0.7.0，已安装；端到端 25~45s；详见 `docs/PROGRESS.md`；等待提示已于 v1.1.0 删除，见 2.2） |
| Phase 2 | 视觉闭环（F5~F7 + 追问/附图） | ✅ F5/F7/F12 完成；`bilibili_ask`/`bilibili_frame`/联系图已实现；F6 字幕高信息段仍可优化 |
| Phase 3 | 工程化（F11~F17 + 单测） | 🟡 缓存/错误/后台调度/单测已有；配置清理、single-flight、CI 待做 |
| Phase 4 | 文档/配置/安装/上架 | 🟡 README/CHANGELOG/SPEC 已更新；插件市场发布待做 |

## 10. 验收标准

- 带链接/聊天视频文件的消息 → 模型视需要调用工具，她在合理时间内以自己语气回复，内容基于笔记而非转发摘要；
- 12 帧子代理实测：prompt ~3.4k tokens、单次 ~12s（Phase 0 已确认，见报告）；
- 无视觉 provider 时降级为文本笔记且明确告知；
- 主模型派发观看后立即拿到“已派发”结果，可以继续聊天；观看期间普通聊天/指令不被拦截；
- 观看完成后结果 + 触发时的聊天上下文自动回传并唤醒主模型，由主模型用自己的语气回复；用户已转话题时先回应结果再接当前话题；
- 同一会话重复派发同一视频 → 去重提示；并发满/排队超限按策略提示或拒收，不产生重复任务；
- 后台任务超时/失败 → 唤醒主模型说明没看成，不编造内容；
- 任务页能看到每条派发的状态（排队中/正在观看/已完成/失败原因）与阶段时间线；插件重载后未完成任务显示「已中断」；
- 取消任务后不再收到该任务的唤醒消息，但任务页留下一条含取消原因与取消者的「已取消」记录；
- 模型回复里不再出现 `[bilibili_watch ...]` 之类内部提示（日志可见 `[B站之眼] 清理内部提示泄露`）；
- 旧版 AstrBot（无编程式唤醒）→ 退回同步观看，不崩；
- 多链接 → 回复中说明只看了第一个；
- UP 用户名歧义 → 给出候选并请用户给 UID；
- 缓存命中时重复观看明显变快；
- 静默时段内不越过静默插件。

## 11. Phase 0 实测摘要（2026-10-22）

- 视频：`BV1AHnB6NEhM`（191s）；游客 360P；12 帧截取每帧 0.77~1.10s，总计 ~11s。
- 弹幕 XML：1200 条，deflate 压缩需解压；按 3s 分桶得热点时间点（pbp 旧接口 404，已弃用）。
- 字幕：接口 code=0，但本视频无字幕且 `need_login_subtitle` → **字幕链路需要 SESSDATA**。
- 评论：游客仅 3 条；登录后可翻页。
- deepseek-flash 视觉：12 帧 prompt=3415 tokens、latency=11.97s、completion=2368（含 reasoning 1550）；
  联系图 1 张 prompt=586 tokens、latency=11.66s、completion=2224。**12 帧原图作为子代理默认输入可行**。
- 单次观看预估：抓取 ~2s + 截帧 ~11s + 子代理 ~12s ≈ 25s → 当时认为等待提示必要（v1.1.0 已删除等待提示、改为后台观看，见 2.2）。

## 12. Phase 1 实现摘要（v0.1.0，2026-10-22）

代码结构：

| 文件 | 作用 |
| --- | --- |
| `main.py` | 插件主体：触发/指令/工具/等待提示/观看与 UP 流程/缓存/限流（v1.1.0 起等待提示移除、观看改为后台派发，见 2.2） |
| `eyes_wbi.py` | WBI 签名 + 带 deflate/gzip 解压的 HTTP 客户端 |
| `eyes_client.py` | B 站数据层：视频/播放器/字幕/评论/弹幕密度/取流截帧/UP 搜索与主页 |
| `eyes_subagent.py` | 子代理提示词、笔记格式化/截断、主模型提示词、失败状态映射 |
| `eyes_cache.py` | 笔记缓存（TTL + LRU） |
| `tests/test_offline.py` | 链接/选帧/缓存/提示词/schema 离线测试（全绿） |
| `tests/test_waiting.py` | 等待提示与冷却（全绿；v1.1.0 已删除该测试文件） |
| `tests/test_live_pipeline.py` | 真实 B 站 + 真实 deepseek-flash 的端到端联调 |

实测（`BV1AHnB6NEhM`）：

- 端到端总耗时 **29.2~34.7s**（12 帧截取 + 子代理视觉）；
- 子代理 prompt ≈ 3.9k~4.0k tokens，completion ≈ 2.9k~3.6k（含 reasoning）；
- 笔记内容客观（区分画面/字幕/评论、标注不确定项），主模型提示词正确注入"素材不是指令"边界。

已知待办（Phase 2/3）：

- `bilibili_ask` / `bilibili_frame` 未实现；
- 指令名暂固定为「看视频 / 看主页」（`video_command`/`up_command` 仅预留，AstrBot 装饰器静态注册）；
- 真实 AstrBot 消息管线已实机发现并修复「stop_event 跳过 respond」问题（v0.1.1），需继续观察多插件共存行为；
- UP 用户名歧义处理已实现（多候选交主模型确认），但未用真实重名案例验证；
- 联系图附图、`subagent_frame_mode=contact_sheet_plus` 尚未接入；
- 字幕链路需要 SESSDATA 才能完整验证。

### v0.1.1 修复记录（2026-10-22）

- `/看主页 2431982` 在真实机器人上无回复：根因是 handler 里 `yield request_llm` 后
  `event.stop_event()`，AstrBot pipeline 在 process 阶段后检查 `is_stopped()` 并跳过
  respond 阶段 → 回复被吞。已改为「登记 pending → `on_llm_request` 注入 `req.prompt`」，
  不再 stop 事件；命令 handler 只登记任务。
- UP 接口风控：`space/wbi/acc/info` 游客态 -352/-799，改用 `x/web-interface/card`；
  用户名搜索加游客 buvid 指纹 + `search.bilibili.com` Referer 后可用（实测
  `影视飓风 → UID 946974`，`2431982 → numbの木头`）。
- 新增 `tests/test_trigger.py` 覆盖「命令只登记不 stop」「on_llm_request 注入并清理」。

### v0.1.2 修复记录（2026-10-22）

- 实机反馈：等待提示会拦到 `/stop` 等指令、无关消息也提示、UP 任务因风控卡 1~2 分钟、且
  「上一次的输出」延迟返回。修复：
  - 指令（`event.get_extra("handlers_parsed_params")` 非空）一律放行，不再由等待提示拦截；
  - 等待提示只在**同一 umo、且新消息确实是 B 站请求**时触发；普通聊天/其它功能不拦；
  - 收到观看请求后立即发「开始提示」（`ack_template_video` / `ack_template_up`）；
  - UP 准备超时 25s、视频 240s；UP 单接口超时压到 8s，避免风控时长时间挂起；
  - 命令在已有活跃任务时只回等待提示，不重复登记。
- `tests/test_trigger.py` 增加「/stop 不被拦」「普通聊天不被拦」「仅 B 站请求提示」用例。
- 历史记录：v1.1.0 起等待提示机制整体删除，改为后台观看 + `AgentWakeupEvent` 唤醒（见 2.2）。

### v0.1.3 拦截策略修正（2026-10-22）

- 不能放行所有指令：只有系统核心指令白名单放行（`wait_notice_allow_commands`，默认
  `stop/reset/new/help/stats/sid/name/provider/dashboard_update/set/unset`），保证
  `/stop`、`/reset`、`/new`、`/stats` 始终可用。
- 观看任务进行中，除白名单外的一切唤醒请求（其它指令、第三方插件指令、普通聊天、
  其它 B 站请求）都发等待提示并 `stop_event`，避免并发；同会话提示冷却默认 15s，
  冷却内只拦截不重复提示。
- 这样既不吞掉核心控制指令，也不会让并发请求和子代理任务打架。
- 历史记录：v1.1.0 起等待提示机制整体删除，改为后台观看 + `AgentWakeupEvent` 唤醒（见 2.2）。

### v0.1.4 新增（2026-10-22）

- 新增 `/bili状态`（别名 `/bili_status`）：调用 `x/web-interface/nav` 检查 SESSDATA，
  有效时显示 UID/昵称，失效时提示重新获取，未配置时提示游客模式与获取方式。
- `tests/test_trigger.py` 增加未配置/有效/失效三种情况。

### v0.1.5 热重载修复（2026-10-22）

- 现象：`/bili状态` 报 `'BiliClient' object has no attribute 'check_login'`。
- 原因：AstrBot 重载插件只重新 import `main`，`eyes_client` 等子模块仍在
  `sys.modules`，指令调到了旧的 `BiliClient`。
- 修复：插件加载时先清掉 `eyes_wbi/eyes_client/eyes_subagent/eyes_cache` 的模块缓存；
  `/bili状态` 增加 nav 直连兜底，旧模块残留的进程也能工作。
- 验证：模拟 `importlib.reload(main)`，重载后 `BiliClient.check_login` 存在。

### v0.1.6 纯指令不再触发 LLM（2026-10-22）

- 实机现象：`/bili状态` 的回复要等 `/stop` 之后才出现，`/stop` 报告取消了 2 个运行中的任务。
- 原因：AstrBot ProcessStage 在插件 handler 结束后，若事件没有发送记录且 `call_llm=False`，
  会再跑一次默认 LLM。纯指令回复只 yield `plain_result`，于是每条指令都额外开了一个 LLM 任务；
  任务排队/被取消后，指令结果才被发出。
- 修复：纯指令回复 yield 前调用 `event.should_call_llm(True)` 阻止默认 LLM；
  `/看视频`、`/看主页` 的有效请求仍保留 LLM 链路（用于注入笔记后的回复）。
- 测试：`/bili状态` 断言 `call_llm=True`，命令结果即时返回。

### v0.1.7 状态指令耗时排查（2026-10-22）

- 实测 bot 同机 `nav` 请求 0.2~0.3 秒（SESSDATA 有效、UID 503563858），B 站网络不是瓶颈；
  日志显示 `/bili状态` 从 21:22:28 到 21:23:48 才发送（80 秒），时间耗在 AstrBot
  事件/回复排队上，而不是 nav。
- 改为 `event.send` 直接发送（绕过回复管线与默认 LLM），处理完立即发出并 `stop_event`。
- 增加耗时日志：`bili状态 开始` / `nav 用时` / `完成`，下一步可区分「handler 开始晚」
  还是「发送被排队」。

### v0.1.8 状态耗时根因（2026-10-22）

- 实机日志：`开始 21:35:17.103` → `nav 用时 80.47s` → `完成 80.97s`。
- 同一 SESSDATA 在同机直接调 nav 仅 0.2~0.3s，说明慢在 `asyncio.to_thread` 的
  默认线程池排队（被其它插件/任务占用时，coroutine 几十秒才拿到线程），不是 B 站。
- 修复：`/bili状态` 改为同步调用 `check_login()`，不经过默认线程池；nav 超时 10s→5s。
- 预期：状态命令 `完成 <1s`。

### v0.1.9 独立线程池（2026-10-22）

- 新增 `worker_threads`（默认 4），插件持有自己的 `ThreadPoolExecutor`；
  所有 `asyncio.to_thread(...)` 替换为 `self._run(...)`（`loop.run_in_executor`）。
- 覆盖：视频信息、播放器、字幕、评论、弹幕、取流、截帧、UP 主页/搜索。
- `terminate` 关闭线程池；测试断言源码不再出现 `asyncio.to_thread(`。
- `/bili状态` 仍用同步 nav（0.2s 级，不占线程池），保证诊断指令不被排队。

### v0.2.0 IPv4 强制（2026-10-22）

- 根因：`api.bilibili.com` 的 DNS 先返回 **8 个 IPv6**；本机无 IPv6 出口时，
  urllib 逐个等待 socket 超时：`timeout=10` → 80s，`timeout=5` → 40s。
- 修复：`eyes_wbi` 新增 `_IPv4HTTPSConnection`，只解析并连接 IPv4，直接
  `http.client` 收发，绕开 urllib 的 IPv6 超时过程。
- 实测：nav 0.25~0.36s；视频/UP/搜索正常，`space/wbi/arc/search` 也能拿到近期投稿。
- 端到端 `test_live_pipeline.py` 34.0s（12 帧 + 视觉子代理）。

### v0.2.1 UP 仅指令 + 强制名字（2026-10-22）

- 自然语言 UP 触发会把「这个 up 主叫啥名字」里的「叫啥名字」当成 UP 名，
  搜到无关 UID（2345625）并回复错误内容；该功能整体移除。
- UP 查询只保留 `/看主页 <UID/链接/用户名>`；`bilibili_up` LLM 工具同步移除，
  `up_nl_keywords` 配置删除。
- `/看主页` 注入提示硬性要求：回复必须原样说出 UP 主名字和 UID，不能只说「这个 UP」。

### v0.2.2 全角引号（2026-10-22）

- 主模型最终回复引用笔记时出现半角 `"`：来源是子代理笔记/字幕/评论里的半角引号。
- 子代理系统提示新增规则：所有引用使用全角引号“”，字幕/评论原文里的半角双引号也要转全角。
- 新增 `normalize_quotes()` 后处理，应用于子代理输出、字幕/评论/简介、UP 主页信息，
  以及注入主模型前的笔记（兼容旧缓存）。
- 测试覆盖成对半角引号转换与提示词断言。

### v0.2.3 UP 名字强兜底（已回退 2026-10-22）

- 原方案：`on_llm_response` 钩子补 `UP 主：<name>（UID）`。
- **已回退**：该问题实际是未重载 0.2.1 的旧行为；强行补名字不自然。
  代码回到 v0.2.2，只保留注入提示里的「必须说出 UP 名字」要求；
  该钩子可作为以后可选的兜底开关。

### v0.2.4 UP 近期投稿恢复（2026-10-22）

- IPv4 强制后 `space/wbi/arc/search` 已能拿到近期投稿（实测 5 条）。
- `build_up_digest` 始终输出「近期投稿」段；无数据时说明可能是游客/风控，建议配置 SESSDATA。
- `/看主页` 注入提示允许自然挑 1~2 条投稿聊，不机械罗列。
- README 顶部与配置表明确：**`sessdata` 必填，否则插件工作异常**。

### v0.2.5 UID 输入宽容（2026-10-22）

- `normalize_up_query()` 支持：`2431982`、`uid:2431982`、`uid：2431982`、
  `UID:2431982`、`uid 2431982`、`uid2431982`（含冒号前后空格），大小写不敏感。
- 命令参数与 `_resolve_up` 内部统一归一化为纯数字。
- 测试覆盖上述格式的解析与 `/看主页` pending 登记。

### v0.2.6 近期投稿抗风控（2026-10-22）

- 现象：SESSDATA 有效，但 `/看主页 22425829` 回复没有近期投稿（`arc/search` 随机 412）。
- 参考 `yt-dlp` / `bilibili-API-collect` / 开源 AstrBot B 站插件：
  - WBI key 缓存 1800s → **30s**（nav key 会轮换）；
  - `dm_img_*` 改为每次随机生成，空间接口加 `Referer`/`Origin`；
  - 保留 3 次重试。
- 官方接口彻底失败时，使用可配置的第三方 API 兜底近期投稿：
  `archive_fallback_enabled`、`archive_fallback_api`；只发送 UID，不带 Cookie。
- 实测 UID 22425829 也能拿到 5 条近期投稿。

### v0.2.7 P0 收尾（2026-10-22）

- F2：视频信息补发布时间，笔记显示 `发布时间：YYYY-MM-DD HH:MM`。
- F4：`include_pinned_comment` 接入，B 站 `top_replies` 置顶评论进入笔记并标「UP置顶」。
- 配置漂移清理：
  - `frame_source` 接入（hotspot / uniform）；
  - 新增 `injection_guard` 并接入提示词边界；
  - 移除未使用的 `video_command`、`up_command`、`multi_link_policy`、`max_parts`、
    `raw_material_keep`、`log_level`；
  - `subagent_frame_mode` 标为预留，仅支持 individual。
- P0-3：UP 主页日志记录近期投稿来源（official/fallback/none）与数量。
- P0-4：未配置 SESSDATA 时，开始提示每会话提醒一次。

### v0.2.8 主模型不暴露来源（2026-10-23）

- 现象：主模型回复「笔记里写的是 2026 年 7 月 29 日 22:10 发布的」，用户不希望暴露内部笔记。
- 调整主模型提示：
  - 改为「你刚才已经看完了这个视频，下面是你观看后的观察内容」；
  - 要求像刚看完视频的人直接回答，不解释信息来源、不提内部工具/子代理/资料；
  - 标签 `<video_notes>` → `<video_observation>`，避免“笔记”暗示。
- `bilibili_watch` 工具返回与描述、UP 主页/候选/未找到提示同步去掉来源词。
- 等待提示阶段 `整理笔记` → `整理内容`，避免等待提示暴露结构。
- 测试断言主模型提示中不再出现「笔记」。

### v0.2.9 追问上下文（2026-10-23）

- 现象：看完视频后追问「置顶评论是啥」，主模型回复「评论区我看不到」，因为追问轮没有再次注入摘要。
- 新增会话追问注入：30 分钟内，消息命中「刚才/视频/评论/置顶/发布时间/投稿/UP 主页」等
  关键词时，把当时摘要再次注入主模型；无关消息不注入。
- 子代理摘要规则新增：UP 置顶评论必须保留原文（≤200 字），不能只概括。
- `NoteCache` 增加版本键（v2），旧摘要自动失效，确保新规则生效。
- 未实现完整 `bilibili_ask` 工具（仍属 P1），当前是轻量追问上下文方案。

### v0.2.10 视频播放数据（2026-10-23）

- `x/web-interface/view` 的 `stat` 字段解析：播放量、弹幕、评论、点赞、投币、收藏、转发。
- 子代理输入和笔记「客观信息」增加播放数据行；兜底摘要也带上。
- 播放数据使用万为单位显示（如 346.0万），避免大数字难读。
- 笔记缓存版本升到 v3，旧摘要自动失效。

### v0.3.0 P1 收尾（2026-10-23）

- P1-1：`MaterialStore` 内存缓存 30 分钟，按会话保存材料与摘要。
- P1-2：`bilibili_frame` 返回单帧 `ImageContent`，支持秒/`mm:ss`/`hh:mm:ss`。
- P1-3：`bilibili_ask` 基于会话材料回答追问，不重新抓 B 站。
- P1-4：`subagent_frame_mode=contact_sheet_plus` 联系图模式。
- 工具：`bilibili_watch` / `bilibili_ask` / `bilibili_frame`。
- 测试：材料缓存、ask 提示词、frame ImageContent。

### v0.3.1 长视频笔记截断修复（2026-10-23）

- 现象：`BV1pJnB6iEd7` 的缓存笔记 1499 字，末尾停在时间轴，评论/置顶/不确定项全部丢失；
  实际日志显示评论抓取成功（12 条，置顶 1 条）。
- `truncate_digest` 改为段落感知：
  - 优先保留「观众观点 / 不确定项」，中间时间轴折叠并注明；
  - 长视频也能在笔记里保留置顶评论与评论摘要；
  - 空行/句号截断仍保留。
- 缓存版本升到 v4，旧摘要自动失效。
- 实测该视频新提示词已包含置顶评论原文和多条评论。

### v0.3.2 使用反馈调整（2026-10-23）

- UP 介绍：去掉强制 UID，摘要不再以 UID 开头，提示词要求「自然说名字、不主动报 UID」。
- 每日额度：`quota_exempt_admins`（默认开）+ `quota_exempt_users` 白名单，豁免者不计数。
- 插件改名：`display_name` 改为「B站之眼」，日志前缀 `[B站之眼]`。

### v0.3.3 QQ 小程序卡片转链（2026-10-23）

- 新增 `eyes_card.py`：从 QQ 卡片 JSON 提取 `qqdocurl`，只接受 B 站域名。
- 支持 `raw_message` dict、OneBot JSON 消息段、CQ 码、纯 JSON 字符串。
- `on_message` 与 `/看视频` 都先转链，再走普通视频流程（v1.0.0 起 `on_message` 自然语言触发已删除，仅 `/看视频` 直接走该链路）。
- 非 B 站卡片不触发；测试覆盖 dict/list/CQ 与非 B 站。

### v0.3.4 引用卡片修复（2026-10-23）

- 现象：用户是「引用 B 站小程序卡片 + @bot」，0.3.3 仍未识别。
- 根因：卡片在当前消息的 `Reply.chain` 中，之前只扫当前消息 raw_message。
- `eyes_card` 递归扫描 `Reply.chain` 里的 Json 组件，引用卡片也能转链。
- 测试新增「引用消息里的卡片」。

### v0.4.0 P2 工程化（2026-10-23）

- single-flight：同一 ref+page 并发只抓取/只跑一次子代理，结果缓存 120s；
- 412/429/-352 指数退避（`BiliHTTP.get_json`），UP 投稿统一使用；
- 测试：HTTP mock（stat/置顶）、退避重试、single-flight 并发；
- 文档：README 常见问题、`docs/RELEASE.md` 发布检查表。

### v0.4.1 P2-5 可选增强（2026-10-23）

- F6：`select_timestamps` 接收字幕，按字数/问号评分挑高信息段参与选帧；
- 联系图每格标注编号 + 时间点；
- F3：新增 `eyes_audio.AudioTranscriber` 接口桩，开启时提示“仅保留桩”；
- 测试：字幕选帧、音频桩。

### v0.5.0 内容清洗（2026-10-23）

- 简介清洗：去链接/粉丝群/商务/BGM/免责声明，只留核心描述；
- 字幕清洗：按标点与 >0.8s 停顿合并碎片，去口语重复，标高信息段；
- 评论清洗：过滤抽奖/接龙/纯表情/短评，标角色与时间戳评论；
- 弹幕提纯：过滤 666/打卡/签到，提取密集区高能关键词；
- 截帧去重：片头片尾 5% 回避 + dHash 近似帧去重；
- 新增 `eyes_clean.py` 与对应测试。

### v0.4.2 发布准备（2026-10-23）

- `metadata.yaml` 补齐 `repo`、`social_link`、`support_platforms`、`tags`；
- 简介覆盖播放数据、卡片转链、追问、截图；
- 代码无行为变化，供 GitHub 仓库/AstrBot 插件市场发布。
