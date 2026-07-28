---
title: Discord 无损归档与 Forum 同步规格
---

# Discord 无损归档与 Forum 同步规格

## 1. 目标与非目标

### 1.1 目标

`discord-cli` 必须忠实保存 canonical Discord Message Object，再从 canonical raw 层生成便于分析的规范化字段和派生文件。普通文字频道、公告频道和 Forum public threads 共用同一条消息采集、SQLite upsert、附件下载和归档导出链路。

本规格交付以下能力：

- 普通频道历史按页无上限回填、断点恢复和旧记录内容补全。
- Forum active 与 archived public threads 完整发现和串行消息同步。
- 完整保存 embeds、attachments、components、reactions、回复关系、编辑时间和消息来源字段。
- Discord attachments 可选流式下载、原子落盘、SHA-256 校验和失败恢复。
- 从 SQLite 生成 canonical raw JSONL、规范化消息、embed、链接、reaction、附件和 manifest 文件。

### 1.2 非目标

- 不读取 type `12` private threads 或 type `16` `GUILD_MEDIA`。
- 不发送、回复、编辑、删除消息，不创建、归档或修改 thread，不执行 reaction 写操作。
- 不自动下载任意外部 embed URL；只下载 Discord Message Object 的 `attachments` 数组中、host 属于 Discord CDN 的文件。
- 不保存 Discord token、cookie、请求头或账号接口返回的邮箱、手机号。
- 不恢复 Discord 已删除、当前账号已失权或接口不再返回的消息和附件。
- 不恢复消息编辑历史；只保存抓取时的当前内容和 `edited_timestamp`。
- 不恢复 reaction 历史变化；只保存抓取时的 reaction 汇总快照。
- 不在采集层判断“是否套利”、计算利润或生成成功交易事实表；这些属于后续独立 pandas 分析规格。
- 不把 Forum 自动加入 `dc sync-all`，不做多频道并发抓取、持续轮询或后台任务。
- 不提交 upstream PR；功能只维护在用户自己的 fork 和本地安装中。

## 2. 已验证事实

### 2.1 本地数据损失

2026-07-29 对实际 SQLite 和归档文件的只读核对结果：

| 范围 | 消息数 | `raw_json IS NULL` | 含附件占位符的消息 | 以 embed 占位符开头的消息 |
| --- | ---: | ---: | ---: | ---: |
| 已选 SolanaMevBot 普通频道合计 | 336,920 | 336,920 | 8,232 | 96,408 |
| `success` | 96,582 | 96,582 | 3 | 96,406 |
| `chinese` | 199,011 | 199,011 | 6,605 | 2 |

`success` 中 `65,088` 条只剩 `[embed: Profitable Arbitrage Detected]`，`31,318` 条只剩 `[embed: Arbitrage Alert]`。反馈中的 `96,407` 应修正为本地复算值 `96,406`。

根因位于 API 到数据库之间：`_parse_message` 只返回扁平字段，未把原始 payload 传给 `MessageDB.insert_batch`；数据库虽然已有 `raw_json` 列，但全部写成 `NULL`。现有 `INSERT OR IGNORE` 还会阻止重抓时补全同一 `msg_id`。

### 2.2 Embed 真实样本

2026-07-29，Browser Bridge 在 `success` 消息 `1531623756370284545` 上确认页面包含：

- `Net Gains`: `+0.026 SOL`、`$1.88 USD`；
- 完整 wallet URL：`4BQ6ATUt26GFdiYQfht23iwfKyYD9D7XbL5ATqNGk3xK`；
- 状态 `SWQOS`；
- 完整 route mint URL；
- 完整 transaction signature：`3XckY9BCgkpQwkVc57QjDr14CXaC9xMGmem3CMhdwTE9m65yYC4m6qaW53gZQLrvj3wJ3DkURKQEb8j4ezv16QUB`；
- Solscan、Circular 链接和 `0.000005 SOL` fee。

同一消息在现有本地归档中只剩 `[embed: Profitable Arbitrage Detected]`。页面可见标签会缩写 wallet 或 mint，但链接目标保存完整值；派生链接不得使用缩写标签替代完整 URL。

### 2.3 Attachment 真实样本

Browser Bridge 在 `chinese` 消息 `1531494595634925670` 上确认两个 attachment：

- `1531494595219947690/image.png`；
- `1531494595588784239/image.png`。

两者均具有带 `ex`、`is`、`hm` 的有效 Discord CDN 签名 URL。2026-07-29，第一张图片先在 Discord UI 中完整加载，再由本分支代码下载器通过集合消息端点重新取得 signed URL 并实际落盘：PNG `2075×885`、`124,328` bytes、SHA-256 `d6ab471e26a0b9fb2dbf85f7a742486e3e16498b4629678af374f59c060d818d`。这证明当前账号重新读取仍存在的旧消息时，可以取得并下载原始附件；完整频道恢复仍须完成第 7、9.3 节状态机后验收。

### 2.4 官方接口边界

- Message Object 包含 `embeds`、`attachments`、`reactions`、`components`、`message_reference`、`referenced_message`、`edited_timestamp`、`flags`、`type`、`webhook_id` 和 `application_id` 等字段。
- Get Channel Messages 每页最多 100 条；`before`、`after`、`around` 互斥。
- 本地 user-token 对 `GET /channels/{channel_id}/messages/{message_id}` 实测返回 `403`；同一认证使用 `GET /channels/{channel_id}/messages?around={message_id}&limit=1` 成功返回目标完整 Message Object 与当前有效 attachment URL。代码必须校验响应中存在精确目标 ID。
- Attachment Object 包含 `id`、`filename`、`content_type`、`size`、`url`、`proxy_url`、`width`、`height`、`description` 和 `ephemeral` 等字段。
- Discord attachment CDN URL 的 `ex`、`is`、`hm` 是短期签名参数；重新获取消息会得到当前有效 URL。
- Forum 是 type `15`，Forum post 是 type `11` public thread。官方 active threads 来自 guild 级接口，archived public threads 按 `archive_timestamp` 分页。2026-07-29 实测本地 user token 对 `/guilds/{guild_id}/threads/active` 返回 `403`；Discord Web 对 Forum 使用 `/channels/{forum_id}/threads/search`。CLI 只在 guild active route 返回 `403` 时按 Web 客户端的 channel-scoped search 分页回退。
- 2026-07-29 对 `smb-tools` 执行真实 `forum-sync --attachments-dir`：发现 `30` 个 public threads，保存 `772` 条唯一消息且 `raw_json` 全部非空；发现 `130` 个 attachments。初始下载器因把 `declared_size` 当作 CDN 响应大小拒绝 `7` 个转码对象，实测这些记录存在 `.png` 文件名配 `image/jpeg` 或 `image/webp` 的 Discord 元数据。`declared_size` 只作为来源元数据保存，下载证据以实际文件大小和 SHA-256 为准。

核对来源：

- `https://docs.discord.com/developers/resources/message`
- `https://docs.discord.com/developers/reference#signed-attachment-cdn-urls`
- `https://docs.discord.com/developers/topics/threads`
- `https://docs.discord.com/developers/resources/channel`
- `https://docs.discord.com/developers/resources/guild`

## 3. 当前系统上下文

`src/discord_cli/client.py` 负责 Discord HTTP 和 `_parse_message`；`src/discord_cli/db.py` 负责 SQLite；`src/discord_cli/cli/discord_cmds.py` 协调 `history`、`sync`、`tail` 与 `sync-all`；`src/discord_cli/cli/data.py` 从 SQLite 流式导出。

必须保留以下现有行为：

- 普通频道 `history`、`sync`、`tail`、查询和现有 `export` 命令继续可用。
- `(platform, channel_id, msg_id)` 继续是消息唯一键。
- 不带 `--all` 的 `dc history` 仍默认最多获取 1,000 条。
- 现有文本、JSON、YAML 导出兼容；新增归档导出不能改变旧格式。
- `dc sync-all` 不展开 Forum。

## 4. 权威数据与所有权

### 4.1 原始消息

SQLite `messages.raw_json` 是 Discord 消息语义 canonical raw 层的唯一持久化权威。它保存 API 返回的完整 Message Object，只允许执行第 4.5 节规定的 CDN 短期签名清理，因此不是逐字节 HTTP 响应副本；不删 embeds、attachments、components、reactions、references、mentions、flags、来源或当前编辑状态。

`messages` 现有扁平列和新增索引列是 `raw_json` 的查询投影。发生冲突时以本次 API payload 重新派生并更新，不允许投影反向覆盖原始层。

### 4.2 Thread

新增 `threads` 表，只保存 Forum post 元数据。Forum 父子关系由 `threads.thread_id -> threads.parent_id` 表达。thread 的同步游标、完成状态和错误只归 `sync_state`；thread 内回复仍由消息的 `message_reference` 表达，不创建语义不明确的统一 `parent_message_id`。

### 4.3 Attachment

新增 `attachments` 表，保存 Message Object 中 attachment 的元数据、规范化 CDN URL和下载状态。文件字节由 `local_path` 指向，`sha256` 和 `downloaded_bytes` 证明本地文件内容。

Embed 图片、按钮和外部链接仍属于 `raw_json`；它们进入链接派生文件，但不进入 `attachments` 表，也不自动下载。

### 4.4 同步状态

新增 `sync_state` 表，按 channel、thread 或 Forum parent ID 保存同步状态。channel/thread 行保存历史回填游标、历史完成状态、最新端水位线、最后成功时间和最后错误；Forum parent 行只保存 thread 发现是否完整、完成时间和发现错误。游标只在对应 API 页面成功写入 SQLite 后推进。

### 4.5 唯一保留变换

持久化前递归检查 URL。host 校验必须复用第 9.2 节的同一个精确 validator；只有同时满足以下条件时才删除 query 中的 `ex`、`is`、`hm`：

- scheme 为 `https`；
- host 精确等于 `cdn.discordapp.com` 或 `media.discordapp.net`，并同时满足第 9.2 节的 userinfo、port 与 path 约束；
- path 包含 `/attachments/`。

其余 query、外部 URL、完整 snowflake、wallet、mint、transaction signature、文本和标签原样保留。下载使用内存中的原始签名 URL；持久化层不保存短期签名。

## 5. SQLite 模型

### 5.1 消息表增量迁移

保留现有 `messages` 表并新增：

```sql
ALTER TABLE messages ADD COLUMN message_type INTEGER;
ALTER TABLE messages ADD COLUMN author_bot INTEGER;
ALTER TABLE messages ADD COLUMN webhook_id TEXT;
ALTER TABLE messages ADD COLUMN application_id TEXT;
ALTER TABLE messages ADD COLUMN edited_timestamp TEXT;
ALTER TABLE messages ADD COLUMN reply_to_message_id TEXT;
ALTER TABLE messages ADD COLUMN last_fetched_at TEXT;
```

迁移必须先通过 `PRAGMA table_info(messages)` 检查字段，只添加缺失列。`raw_json` 已存在，不重复创建。

### 5.2 Thread 表

```sql
CREATE TABLE IF NOT EXISTS threads (
    thread_id             TEXT PRIMARY KEY,
    guild_id              TEXT NOT NULL,
    parent_id             TEXT NOT NULL,
    name                  TEXT NOT NULL,
    type                  INTEGER NOT NULL,
    owner_id              TEXT,
    last_message_id       TEXT,
    message_count         INTEGER,
    total_message_sent    INTEGER,
    archived              INTEGER NOT NULL,
    locked                INTEGER NOT NULL,
    archive_timestamp     TEXT,
    applied_tags_json     TEXT NOT NULL DEFAULT '[]',
    first_discovered_at   TEXT NOT NULL,
    last_discovered_at    TEXT NOT NULL
);
```

### 5.3 Attachment 表

```sql
CREATE TABLE IF NOT EXISTS attachments (
    channel_id            TEXT NOT NULL,
    message_id            TEXT NOT NULL,
    attachment_id         TEXT NOT NULL,
    guild_id              TEXT,
    thread_id             TEXT,
    filename              TEXT NOT NULL,
    description           TEXT,
    content_type          TEXT,
    declared_size         INTEGER NOT NULL,
    width                 INTEGER,
    height                INTEGER,
    canonical_url         TEXT NOT NULL,
    canonical_proxy_url   TEXT,
    ephemeral             INTEGER NOT NULL DEFAULT 0,
    download_status       TEXT NOT NULL,
    local_path            TEXT,
    downloaded_bytes      INTEGER,
    sha256                TEXT,
    last_attempt_at       TEXT,
    last_error            TEXT,
    PRIMARY KEY (channel_id, message_id, attachment_id)
);
```

`download_status` 只允许 `not_requested`、`pending`、`downloaded`、`failed`、`missing`。下载完成必须同时具有非空 `local_path`、`downloaded_bytes` 和 64 位小写十六进制 `sha256`。

### 5.4 同步状态表

```sql
CREATE TABLE IF NOT EXISTS sync_state (
    target_id             TEXT PRIMARY KEY,
    target_kind           TEXT NOT NULL,
    history_before        TEXT,
    history_complete      INTEGER NOT NULL DEFAULT 0,
    newest_message_id     TEXT,
    discovery_complete    INTEGER NOT NULL DEFAULT 0,
    discovery_completed_at TEXT,
    last_synced_at        TEXT,
    last_error            TEXT
);
```

`target_kind` 只允许 `channel`、`thread` 或 `forum`。普通频道和 thread 使用相同历史恢复状态机；`forum` 行的历史字段保持空值/`0`，只由 thread 发现事务更新 `discovery_complete`、`discovery_completed_at` 和 `last_error`。开始一次发现前先把 `discovery_complete` 置为 `0`；active/archived/active 全部分页成功、thread 元数据同事务写入后才置为 `1`。任何发现失败均保持 `0` 并记录清理过的错误摘要。

## 6. 消息解析与 Upsert

### 6.1 解析合同

新增 `canonicalize_message(raw_message, context) -> dict`，输出：

- 清理短期 CDN 签名后的完整 `raw_json`；
- 现有 `msg_id`、`channel_id`、sender、content、timestamp、guild/channel 名称；
- `message_type`、`author_bot`、`webhook_id`、`application_id`、`edited_timestamp`；
- `reply_to_message_id = message_reference.message_id`，不存在时为 `NULL`；
- `last_fetched_at` 取本次 API payload 被接收后的 UTC 时间，由调用方对一页消息使用同一个时间点；
- 从 attachments 数组派生的附件记录；
- 仅供当前请求下载使用、不会持久化的签名 URL。

兼容性 `content` 继续保留消息正文，并可附加现有 `[attachment: filename]` 和 `[embed: title]` 占位符；分析不得把该扁平字段当作原始事实源。

### 6.2 Upsert 合同

新增严格接口：

```text
MessageDB.upsert_messages_strict(messages) -> WriteStats
WriteStats(inserted, updated, unchanged)
```

- 新 `msg_id` 计入 `inserted`。
- 唯一键已存在且 canonical `raw_json` 或除 `last_fetched_at` 外任一语义投影字段变化时更新并计入 `updated`。
- 语义内容完全相同计入 `unchanged`，但仍把 `last_fetched_at` 更新为本次观察时间；观察时间变化本身不改变 WriteStats。
- SQLite 失败回滚当前页并抛出异常。

现有 `insert_batch` 调用严格接口并只返回 `inserted`，捕获 SQLite 异常后保留既有 warning 与返回 `0` 的兼容行为。所有新的完整归档和 Forum 路径直接使用严格接口，不能把写库失败当成“新增 0 条”。

每次 upsert 同一事务内替换该消息的 attachment 元数据；已经 `downloaded` 且 SHA-256 有效的本地状态不得被新的 API 元数据重置。

所有远程消息入口都必须先经过同一个 `canonicalize_message` 再写库。现有 `history`、`sync`、`tail`、`sync-all` 不得继续调用只返回占位符的旧解析器；未请求附件下载时也必须保存 canonical raw 和 attachment 元数据。

## 7. 普通频道完整回填

`discord dc history CHANNEL` 新增：

```text
--all
--refresh
--attachments-dir DIR
```

- 不带 `--all` 时保持默认 1,000 条和现有 `--before` 行为。
- `--all` 与显式 `--limit/-n`、`--before` 互斥，从 `sync_state.history_before` 恢复；无状态时从最新页开始向历史端读取，直至空页或不足 100 条。
- `--refresh` 只与 `--all` 联用，清除该目标的新实现回填游标并重新从最新页读取；不删除任何消息、thread、attachment 或本地文件。
- 每页先 canonicalize，再严格 upsert，再处理附件，最后推进 `history_before`。
- 历史端完成后以本地最新 `msg_id` 为 `after` 游标补到当前端，并写 `newest_message_id`。
- `before` 下一游标取原始页最小 `msg_id`；`after` 下一游标取原始页最大 `msg_id`。游标不前进立即失败，禁止无限循环。
- 提供 `--attachments-dir` 时，开始分页前先执行第 9.3 节的未完成附件恢复；恢复结果不改变消息分页检查点。

现有 336,920 条 `raw_json=NULL` 记录通过各频道一次 `--all --refresh` 重新获取并原位补全，不新建重复消息。

## 8. Forum 发现与同步

### 8.1 命令

```text
discord dc forum-posts FORUM [--json|--yaml]
discord dc forum-sync FORUM [--refresh] [--attachments-dir DIR] [--json|--yaml]
```

`FORUM` 第一版必须是完整 Forum snowflake。CLI 请求 `/channels/{forum_id}` 并要求 `type == 15` 和非空 `guild_id`；否则在任何 SQLite 写入前失败。

`forum-posts` 只访问 Discord API并输出发现结果，不写 SQLite。`forum-sync --refresh` 在发现成功后重置本次发现 thread 的新实现同步游标，再从每个 thread 最新页重新读取；不删除消息、thread、attachment 或本地文件。

### 8.2 Thread 发现

顺序固定为：

1. 获取一次 `/guilds/{guild_id}/threads/active`；若且仅若 user token 收到 `403`，改用 `/channels/{forum_id}/threads/search?archived=false&limit=25&offset=N` 完整分页。两条路径都过滤 `parent_id == forum_id` 且 `type == 11`。
2. 完整分页 `/channels/{forum_id}/threads/archived/public`。
3. 再按第 1 步相同路径获取一次 active threads。
4. 按 `thread_id` 合并，后取得对象覆盖先前对象。

archived `has_more=true` 时，下一页 `before` 使用本页最旧非空 `thread_metadata.archive_timestamp`。Web search `has_more=true` 时按本页实际 thread 数推进 `offset`。空页、缺失游标或重复游标均为发现失败，不能把结果标成完整。

### 8.3 Thread 消息

开始发现前先把 Forum parent 的 `discovery_complete` 置为 `0`。发现成功后在一个事务中 upsert 全部 thread 元数据、为每个新 thread 创建 `history_complete=0` 的 `sync_state` 行，并把 Forum parent 的 `discovery_complete` 置为 `1`；再按 `(thread_id)` 升序逐 thread 串行同步。每个 thread 复用第 7 节的历史状态机、canonical message、严格 upsert 和 attachment 下载器。

单个 thread 失败时只在该 thread 的 `sync_state.last_error` 记录清理过的摘要，保留已提交页面并继续下一个 thread；命令最终输出完整失败列表并退出 `1`。thread 全部成功时退出 `0`。发现阶段失败则 Forum parent 的 `discovery_complete` 保持 `0`，命令立即退出 `1`。

## 9. Attachment 下载

### 9.1 启用与目录

未提供 `--attachments-dir` 时只保存 attachment 元数据，状态为 `not_requested`。提供目录时，每个文件写入：

```text
<attachments-dir>/<channel-or-thread-id>/<message-id>/<attachment-id>-<safe-filename>
```

`safe-filename` 只取 basename，移除路径分隔符和控制字符；标识和数据库中的原始 `filename` 不修改。

### 9.2 网络与落盘安全

- Discord API client 含 Authorization header，只访问 `discord.com/api/v10`。
- CDN 下载必须使用独立、无 Authorization、无 cookie 的 `httpx.AsyncClient`。
- attachment 下载 URL 只接受 `https`、无 userinfo、无显式端口，host 小写后精确等于 `cdn.discordapp.com` 或 `media.discordapp.net`，且 path 以 `/attachments/` 开头；拒绝子域后缀匹配、IP、其他端口和混淆 host。
- CDN client 固定 `follow_redirects=False`，任何 `3xx` 都标记失败，最大重定向次数为 `0`。
- 使用 `stream` 分块写入同目录 `.part` 文件，同时累计实际字节数和 SHA-256；流完整结束后先 `flush` 并 `fsync` `.part`，再 `os.replace` 原子改名并 `fsync` 父目录，最后提交数据库 `downloaded` 证据。
- `downloaded_bytes` 必须等于实际文件大小。Discord API 的 `declared_size` 是来源元数据；Discord CDN 可能返回 JPEG/WebP 转码对象，因此两者不一致不构成失败，必须分别保留。
- 已有文件只有在数据库 SHA-256、实际字节数和重新计算 SHA-256 一致时才跳过。
- 失败不回滚已持久化消息；attachment 标记 `failed`，目标归档保持 `partial`。

下载器不把签名 URL写入日志、结构化输出、SQLite、manifest 或异常文本。捕获 `httpx` 异常后只输出错误类型、HTTP 状态和 attachment ID，不使用可能包含 request URL 的原始异常字符串。

### 9.3 状态与恢复

状态转换固定如下：

| 当前状态 | 事件 | 下一状态 | 文件处理 |
| --- | --- | --- | --- |
| `not_requested` / `failed` | 取得 fresh signed URL，准备下载 | `pending` | 先在事务中提交 `pending`，再开始网络请求 |
| `pending` | 进程启动或重跑发现 | `failed` | 删除该 attachment 的 `.part`，保留最终文件待完整校验 |
| `pending` | 下载流结束并完成实际大小与 SHA-256 计算 | `downloaded` | `os.replace` 发布最终文件后提交证据字段 |
| `pending` | 网络、host、redirect 或文件错误 | `failed` | 删除 `.part`，清空未完成证据并记录清理过的错误摘要 |
| 任意非 `downloaded` | fresh Message Object 不再含该 attachment，或消息明确返回 404 | `missing` | 删除 `.part`，不删除其他用户文件 |
| `downloaded` | 本地文件、大小或 SHA-256 复验失败 | `failed` | 不信任现有文件；重新取得 fresh URL 后覆盖同名最终文件 |

提供 `--attachments-dir` 的 `history --all` 和 `forum-sync` 每次运行都先扫描目标范围内全部 attachment。每个 attachment 按 `(channel_id, message_id, attachment_id)` 升序：

1. `downloaded` 先按数据库字节数与 SHA-256 复验本地文件；有效则跳过且不发网络请求，缺失或不一致则转 `failed`。
2. 崩溃遗留的 `pending` 先转 `failed` 并删除对应 `.part`。
3. 对 `not_requested`、`failed`、`missing` 调用 `GET /channels/{channel_id}/messages?around={message_id}&limit=1`，校验响应含精确目标 ID 后取得当前 Message Object 和 fresh signed URL；同一消息的多个附件共用这一次响应。直接单消息资源端点在当前 user-token 运行时返回 `403`，不得使用。
4. 若消息成功返回但指定 attachment ID 已不存在，标记 `missing`；瞬时 API 错误只标记 `failed`，不得误判 `missing`。
5. 每个 attachment 每次命令只执行一次 CDN 下载尝试；失败留给下一次命令重试，不在同一进程内循环。
6. 附件恢复不清除或推进 `history_before`、`newest_message_id`；分页处理新消息时仍可直接使用该页内存中的 signed URL。

`missing` 仍属于未完成状态，后续重跑继续重新获取消息；只有 `downloaded` 且本地复验通过才能跳过。

## 10. 本地归档导出

新增本地只读命令：

```text
discord archive TARGET -o OUTPUT_DIR
```

`TARGET` 可解析为已存普通 channel 或 Forum parent ID。普通 channel 导出其 `channel_id`；Forum 通过 `threads.parent_id` 聚合所有已存 thread 消息。名称匹配不唯一时拒绝猜测。

`OUTPUT_DIR` 是归档根目录。完整附件归档要求同步时把 `--attachments-dir` 指向 `OUTPUT_DIR/attachments`；该目录是按 attachment ID 命名、内容经 SHA-256 验证的稳定资源区。归档生成位于 `OUTPUT_DIR/generations/<generation-id>/`，使用相对于 generation 的 attachment 路径；已下载文件位于 `OUTPUT_DIR` 之外时，manifest 标记 `portable=false`，总体状态不能是 `completed`。归档命令不擅自复制或移动外部文件。

每次导出先创建同一文件系统内的 `OUTPUT_DIR/.staging-<generation-id>/`，完整写入并 fsync 第 10 节全部文件和目录，再原子 rename 为 `OUTPUT_DIR/generations/<generation-id>/`。最后创建指向新 generation 的临时相对 symlink，并用一次 `os.replace` 原子切换 `OUTPUT_DIR/current`。`current` 是唯一发布入口；切换前的任何失败都不得改变旧 `current`。首次发布时允许不存在 `current`；generation ID 已存在则拒绝覆盖。失败 staging 可由本次命令清理，但不得删除已发布 generation、attachment 或来源不明文件。

原子生成以下文件：

| 文件 | 一行/一条语义 |
| --- | --- |
| `messages.raw.jsonl` | `message_id`、context 与 nested canonical `raw_message`；缺失 raw 时 `raw_message=null` |
| `messages.normalized.jsonl` | SQLite 查询投影 |
| `messages.csv` | 一条消息一行的扁平分析表 |
| `threads.jsonl` | Forum thread 元数据；普通频道不生成 |
| `message-embeds.jsonl` | 每个 embed 一行，保留完整 embed object 与 `embed_index` |
| `message-embed-fields.csv` | 每个 embed field 一行 |
| `message-links.csv` | content、embed、component、attachment 中每个链接一行 |
| `message-reactions.csv` | 每个 reaction 汇总一行 |
| `attachments.jsonl` | attachment 元数据、下载状态、相对路径、字节数和 SHA-256 |
| `manifest.json` | 计数、边界、完整性、字节数、SHA-256、失败和生成时间 |

`message-embed-fields.csv` 固定字段：

```text
message_id,embed_index,field_index,embed_title,embed_description,embed_url,
embed_author_name,embed_author_url,embed_timestamp,embed_footer_text,
field_name,field_value,field_inline
```

`message-links.csv` 固定字段：

```text
message_id,source_type,source_index,label,url,position
```

`message-reactions.csv` 固定字段：

```text
message_id,reaction_index,emoji_id,emoji_name,emoji_animated,count,
count_details_normal,count_details_burst,me,me_burst,burst_colors_json,observed_at
```

`observed_at` 必须等于该消息 `messages.last_fetched_at`，表示 reaction 汇总随哪一次 Message Object 抓取而观察到；它不表示 reaction 创建时间，也不提供历史变化。reaction 缺失的消息不生成占位行。

`source_type` 至少区分 `content`、`embed_url`、`embed_description`、`embed_field`、`embed_author`、`embed_footer`、`component`、`attachment`。URL 和 label 分开保存；地址、mint 和 signature 不从缩写 label 推断，只保留完整 URL 中的事实。

链接按 Message Object 的原始数组顺序深度优先遍历：content、每个 embed 的 `url -> description -> author.url -> footer.text -> fields[name,value] -> image.url -> thumbnail.url -> video.url`、components 子树、attachments 的 canonical `url/proxy_url`。结构化 URL 直接采用字段值；自由文本只识别 Markdown `[label](https://...)` 与裸 `https://` URL，使用同一个线性扫描器，结尾标点 `.,;:!?)]}` 不计入裸 URL。`source_index` 是对应顶层 embed/component/attachment 的零基索引，content 固定为 `0`；`position` 是该 source 内按出现顺序的零基索引。相同 URL 在同一 source 内重复出现也逐项保留，不跨 source 去重。Markdown label 与 URL 分开保存，fixture 必须覆盖缩写 label 指向完整 wallet、mint 和 signature URL。

所有 JSONL 按 `(timestamp, msg_id)` 升序，embed/field/link/reaction 使用稳定 index 作为次级排序。CSV 使用 UTF-8 和标准库 `csv` 模块，不手写转义。CSV 计数按解析后的数据记录数计算，不使用物理换行数。

## 11. 完整性与输出合同

### 11.1 远程同步统计

普通 `history --all` 至少输出：

```yaml
fetched_messages:
inserted_messages:
updated_messages:
unchanged_messages:
attachments_discovered:
attachments_downloaded:
attachments_failed:
history_boundary_reached:
current_boundary_reached:
oldest_message_id:
newest_message_id:
```

`forum-sync` 另输出：

```yaml
discovered_threads:
completed_threads:
failed_threads:
failures: []
```

### 11.2 Manifest 状态

归档只有同时满足以下条件才是 `completed`：

- 目标历史端已确认完成，最新端具有本次同步水位线；
- SQLite 目标消息数等于唯一 `msg_id` 数；
- `messages.raw.jsonl`、`messages.normalized.jsonl` 和 `messages.csv` 条数均等于 SQLite 唯一消息数；
- 每条消息 `raw_message` 非空；
- 提供过附件目录时，全部 attachment 均为 `downloaded`，本地字节数和 SHA-256 复验一致；
- attachment 文件全部位于归档根目录内并使用相对路径，`portable=true`；
- Forum parent 的 `sync_state.discovery_complete=1` 且有完成时间；`threads.parent_id` 命中的每个已发现 thread 都必须存在 `sync_state.target_kind='thread'` 行，且 `history_complete=1`、`newest_message_id` 和 `last_synced_at` 非空、`last_error` 为空。缺少状态、未尝试或只完成历史端均为 `partial`。

未请求附件下载时可形成“消息内容 completed、附件 bytes not_requested”的分项状态，但总归档状态必须为 `partial`。任何 raw 缺失、附件失败、thread 失败、计数不一致或边界未确认也必须为 `partial`。

## 12. 错误合同

- 404 Forum 映射 `forum_not_found`；非 type `15` 映射 `not_a_forum`；thread 发现分页错误映射 `forum_discovery_failed`。
- 同时提供 `after` 与 `before`、`--all` 与显式 `--limit` 或 `--before`、普通频道 `--refresh` 无 `--all` 均为 usage error，退出 `2`。
- 远程、SQLite、游标或下载失败输出结构化 error/failure 后退出 `1`，不输出 traceback、token、请求头、cookie、签名 URL 或完整响应体。
- 单 attachment 失败和单 thread 失败保留已完成工作并继续可隔离范围，最终总体退出 `1`。
- 归档导出使用 generation staging；全部文件完成并 fsync 后原子发布 generation，再以一次 symlink `os.replace` 切换 `current`。失败时不改变上一份 `current`。

## 13. 目标文件

| 文件 | 责任 |
| --- | --- |
| `src/discord_cli/client.py` | 原始 Message Object 分页、单消息读取、Forum 校验与 thread 发现 |
| `src/discord_cli/message_data.py` | message canonicalization、CDN 签名清理、投影和派生行 |
| `src/discord_cli/attachments.py` | CDN allowlist、流式下载、原子文件与 SHA-256 |
| `src/discord_cli/db.py` | additive migration、严格 upsert、threads、attachments、sync state 和归档查询 |
| `src/discord_cli/cli/discord_cmds.py` | 普通历史状态机、Forum 命令和同步统计 |
| `src/discord_cli/cli/archive.py` | 本地归档文件、CSV/JSONL、manifest 和原子发布 |
| `src/discord_cli/cli/main.py` | 注册 `archive` 命令 |
| `tests/test_client.py` | API 与分页合同 |
| `tests/test_message_data.py` | raw 保留、签名清理、投影、完整标识测试 |
| `tests/test_attachments.py` | 下载网络隔离、流式哈希、原子性和恢复测试 |
| `tests/test_db.py` | migration、upsert、状态与查询测试 |
| `tests/test_discord_cmds.py` | 普通/Forum 同步、恢复、失败和输出测试 |
| `tests/test_archive_cli.py` | 全部归档文件、排序、计数、manifest 和原子发布测试 |
| `tests/fixtures/discord_messages.py` | 不含凭证的 embed、reply、component、reaction、attachment payload fixtures |
| `README.md` | 英文命令和完整性说明 |
| `README_CN.md` | 中文命令和完整性说明 |
| `SCHEMA.md` | 结构化输出与归档文件合同 |

不删除用户归档、不重写现有 JSON 文件、不自动清理 `.part` 之外的文件。

## 14. 验收标准

- `AC-1`：完整 Message Object 经 canonicalization 后保留 embeds、attachments、components、reactions、references、mentions、flags、来源和编辑字段，仅清理 Discord attachment URL 的 `ex/is/hm`。
- `AC-2`：重抓已有 `msg_id` 能把 `raw_json=NULL` 原位补全，准确区分 inserted、updated、unchanged，重复运行不增加唯一消息数。
- `AC-3`：additive migration 在现有 336,920 条数据库上不删除、不复制消息，旧命令保持兼容。
- `AC-4`：`history --all` 每页严格落库并推进检查点，中断后恢复；历史端和最新端均有明确边界，游标不前进时失败。
- `AC-5`：Forum 合并双 active 快照和全部 archived public 分页，按 thread ID 去重，Forum parent 持久化发现完整状态；每个发现的 thread 创建独立未完成状态并逐一串行同步，缺状态或未完成 thread 不得形成 completed manifest。
- `AC-6`：attachment 元数据完整，签名 URL不持久化；启用下载时使用无认证 CDN client，严格执行 host/port/userinfo/零 redirect 合同，文件流式写入、flush/fsync、原子发布并在目录 fsync 后保存实际字节数与 SHA-256；所有失败输出均不含签名 query。
- `AC-7`：attachment 状态严格遵循第 9.3 节；重跑先复验所有 downloaded 文件，损坏或失败项按单消息刷新 signed URL，每次命令每个附件至多下载一次，且不会重复请求已验证文件。
- `AC-8`：归档命令生成第 10 节全部适用文件，稳定排序，CSV 正确转义，完整 ID/地址/signature 不缩写；generation 未完整时不切换 `current`，完整 generation 通过一次原子 symlink 替换发布。
- `AC-9`：raw、normalized、CSV、SQLite 唯一消息和 manifest 计数一致；Forum thread 数和附件计数也一致。
- `AC-10`：通过 `GET /channels/1354605676093247588/messages?around=1531623756370284545&limit=1` 获取并精确校验固定 `success` 消息，API canonical raw embed 非空；canonicalization 与归档派生结果保留完整 wallet、route mints、transaction signature、profit、fee 和链接，并逐项对照同一消息的 Browser 页面。
- `AC-11`：`chinese` 消息 `1531494595634925670` 至少一张图片由代码下载器实际落盘，尺寸可读，实际字节数与数据库一致，SHA-256 复算一致；输出不含签名 query。
- `AC-12`：reply fixture 与真实样本保存 `message_reference.message_id` 和 `referenced_message`；Forum 父关系只来自 `threads.parent_id`。
- `AC-13`：bot/webhook/application/message type 可区分用户讨论、自动播报和应用消息；每条消息保存 `last_fetched_at`，reaction 派生行以该值明确标记 observed-at 快照。
- `AC-14`：`uv run python -m pytest`、`uv run ruff check .`、`uv build` 全部通过，本地 `discord` 安装来自当前 fork 并显示新命令。
- `AC-15`：现有 `history`、`sync`、`tail` 和 `sync-all` 的所有远程写库路径均保存 canonical raw 与 attachment 元数据；`sync-all` 仍不展开 Forum。
- `AC-16`：从 `/Users/mike` 对 Forum `1372373379381854268` 执行真实 `forum-posts`，确认父频道 type `15`、发现至少一个 parent 匹配的 public thread，并读取其中一个明确 thread 的至少一条消息；不执行全量 Forum 同步。

## 15. 测试映射

| 验收标准 | 测试与证据 |
| --- | --- |
| `AC-1` | `tests/test_message_data.py`：完整 fixture、嵌套字段和精确 URL 清理 |
| `AC-2`、`AC-3` | `tests/test_db.py`：旧 schema fixture、三类 upsert 计数、`last_fetched_at` 更新和唯一键 |
| `AC-4`、`AC-15` | `tests/test_client.py`、`tests/test_discord_cmds.py`：双游标拒绝、before/after、检查点、中断恢复、重复游标，以及 history/sync/tail/sync-all 的 canonical 写库 |
| `AC-5` | `tests/test_client.py`、`tests/test_discord_cmds.py`、`tests/test_archive_cli.py`：Forum parent 发现状态、每 thread 初始状态、过滤、双 active、多页 archived、串行顺序、未尝试/未完成 partial 和失败 |
| `AC-6`、`AC-7` | `tests/test_attachments.py`：MockTransport 验证无 Authorization/cookie、精确 host、userinfo/port、零 redirect、签名错误脱敏、状态转换、fresh Message refetch、downloaded 本地复验、分块、大小、SHA、文件与目录 fsync、`.part` 和重跑 |
| `AC-8`、`AC-9` | `tests/test_archive_cli.py`：所有文件、完整标识、链接顺序、排序、计数、哈希、partial/completed、generation 发布和切换前失败保持旧 `current` |
| `AC-10` | 从 `/Users/mike` 获取固定 `success` message ID 的真实 API payload，并与相同 Browser 消息逐项核对 |
| `AC-11` | 从 `/Users/mike` 对指定 Chinese message 执行单附件真实下载并独立复算文件大小、图片尺寸和 SHA-256 |
| `AC-12`、`AC-13` | `tests/test_message_data.py`、`tests/test_archive_cli.py`：reply/thread/source/reaction fixtures、每消息 observation 时间与 reaction CSV 派生行 |
| `AC-14` | 全量测试、lint、build、本地安装来源和 CLI help |
| `AC-16` | 从 `/Users/mike` 对 Forum `1372373379381854268` 真实发现 posts，并读取一个明确 thread 的一条消息 |

真实验收先使用临时 SQLite 和临时附件目录，成功后才在用户确认的正式数据库与项目归档路径执行全量回填。

## 16. 迁移、兼容与回滚

所有数据库变化均为 additive。启动时创建新表和索引，并只添加缺失列；不删除、不重建 `messages` 表。旧版本可忽略新增列和表，因此代码回滚不要求删除数据。

新 upsert 会补全旧行并更新当前 Discord 状态。原来的 `messages.json` 文件保持不动，直到新链路完成真实回填、导出到新临时目录、完成计数和 SHA-256 交叉验证；替换或移动旧归档必须另获用户明确授权。

成功交易派生分析在本规格完成且目标归档达到内容完整条件后另写独立 spec，不与采集实现混合提交。

## 17. 实现切片

- [ ] `S1` 无损消息 canonicalization 与投影
  - **结果：** 完整 Message Object 被稳定保存，索引字段、attachment 元数据和派生行可从同一原始事实生成。
  - **依赖：** 无。
  - **系统范围：** 纯数据转换，不访问网络或 SQLite。
  - **数据决策：** `raw_json` 是权威；只删除 Discord attachment URL 的短期签名参数。
  - **文件：** `src/discord_cli/message_data.py`、`tests/test_message_data.py`、`tests/fixtures/discord_messages.py`。
  - **验收标准：** `AC-1`、`AC-12`、`AC-13`。
  - **验证：** `uv run pytest tests/test_message_data.py -q`；`uv run ruff check src/discord_cli/message_data.py tests/test_message_data.py tests/fixtures/discord_messages.py`。
  - **审查门：** 只读审查字段保真、签名清理边界和来源语义。

- [ ] `S2` Additive schema 与严格 upsert
  - **结果：** 旧数据库无损迁移，重复消息能补全 raw 并给出准确写入统计。
  - **依赖：** `S1`。
  - **系统范围：** SQLite messages、threads、attachments、sync state。
  - **数据决策：** 投影来自 raw；attachment 已下载状态在元数据刷新时保留。
  - **文件：** `src/discord_cli/db.py`、`tests/test_db.py`。
  - **验收标准：** `AC-2`、`AC-3`。
  - **验证：** `uv run pytest tests/test_db.py -q`；`uv run ruff check src/discord_cli/db.py tests/test_db.py`。
  - **审查门：** 只读审查 migration、事务边界、计数和旧调用兼容性。

- [ ] `S3` Attachment 下载器
  - **结果：** Discord attachment 可安全流式下载、哈希、原子发布并恢复失败。
  - **依赖：** `S1`、`S2`。
  - **系统范围：** CDN 网络边界、文件系统、attachment 状态。
  - **数据决策：** 签名 URL仅驻留内存；数据库只保存 canonical URL和内容证据。
  - **文件：** `src/discord_cli/attachments.py`、`tests/test_attachments.py`。
  - **验收标准：** `AC-6`、`AC-7`。
  - **验证：** `uv run pytest tests/test_attachments.py -q`；`uv run ruff check src/discord_cli/attachments.py tests/test_attachments.py`。
  - **审查门：** 只读安全审查 token 隔离、host/redirect、路径、原子性和哈希。

- [ ] `S4` 普通频道全量可恢复回填
  - **结果：** `history --all --refresh` 按页补全旧 raw，支持附件目录和双端边界。
  - **依赖：** `S1`、`S2`、`S3`。
  - **系统范围：** Discord 消息分页、同步状态、SQLite 和附件协调。
  - **数据决策：** channel 与 thread 共用同一消息页和检查点合同。
  - **文件：** `src/discord_cli/client.py`、`src/discord_cli/cli/discord_cmds.py`、`tests/test_client.py`、`tests/test_discord_cmds.py`。
  - **验收标准：** `AC-4`、`AC-15`。
  - **验证：** `uv run pytest tests/test_client.py tests/test_discord_cmds.py -q`；`uv run ruff check src/discord_cli/client.py src/discord_cli/cli/discord_cmds.py tests/test_client.py tests/test_discord_cmds.py`。
  - **审查门：** 只读审查分页终止、检查点提交、恢复和无并发保证。

- [ ] `S5` Forum 发现与同步
  - **结果：** Forum posts 完整发现，逐 thread 使用无损消息与附件链路同步。
  - **依赖：** `S4`。
  - **系统范围：** Forum/thread API、threads 表和同步协调。
  - **数据决策：** Forum 父关系归 threads；消息回复关系归 raw message。
  - **文件：** `src/discord_cli/client.py`、`src/discord_cli/cli/discord_cmds.py`、`tests/test_client.py`、`tests/test_discord_cmds.py`。
  - **验收标准：** `AC-5`、`AC-12`、`AC-16`。
  - **验证：** `uv run pytest tests/test_client.py tests/test_discord_cmds.py -q`；`uv run python -m pytest`；`uv run ruff check .`。
  - **审查门：** 只读审查 active/archived 完整性、thread 失败隔离和父子语义。

- [ ] `S6` 分析友好的原子归档导出
  - **结果：** 普通 channel 和 Forum 可从 SQLite 生成全部原始、投影和 manifest 文件。
  - **依赖：** `S1`、`S2`、`S5`。
  - **系统范围：** SQLite 只读查询、JSONL/CSV、完整性与原子文件发布。
  - **数据决策：** 所有派生文件可由 raw 和上下文重建，不成为第二事实源。
  - **文件：** `src/discord_cli/cli/archive.py`、`src/discord_cli/cli/main.py`、`tests/test_archive_cli.py`、`SCHEMA.md`。
  - **验收标准：** `AC-8`、`AC-9`。
  - **验证：** `uv run pytest tests/test_archive_cli.py -q`；`uv run python -m pytest`；`uv run ruff check .`。
  - **审查门：** 只读审查完整 ID、稳定排序、CSV、计数、partial/completed 和失败原子性。

- [ ] `S7` 文档、本地安装与真实小样本
  - **结果：** 文档和本地 CLI 与实现一致，success embed 与 Chinese attachment 完成真实闭环验证。
  - **依赖：** `S6`。
  - **系统范围：** README、构建、本地 uv tool、临时数据库、Browser 对照和单附件下载。
  - **数据决策：** 不新增业务结构；真实结果只记录必要 ID、计数、文件证据和失败原因。
  - **文件：** `README.md`、`README_CN.md`、`SCHEMA.md`。
  - **验收标准：** `AC-10`、`AC-11`、`AC-14`、`AC-16`。
  - **验证：** `uv run python -m pytest`；`uv run ruff check .`；`uv build`；`discord dc --help`；`discord archive --help`；固定 success message、固定 Chinese attachment 与固定 Forum parent 三个真实小样本。
  - **审查门：** 只读审查真实输出、Browser 一致性、本地安装来源和凭证隔离。

- [ ] `S8` 正式数据回填
  - **结果：** 用户指定频道依次完成 raw 补全、附件下载和新归档交叉验证，为后续成功交易分析提供完整输入。
  - **依赖：** `S7`。
  - **系统范围：** 用户正式 SQLite、项目附件目录和归档目录；仍保持单频道串行。
  - **数据决策：** 不覆盖旧归档；新归档先写独立目录，达到 completed 后等待用户决定替换范围。
  - **文件：** 不修改仓库生产代码；生成路径由用户在执行前确认。
  - **验收标准：** `AC-2`、`AC-6`、`AC-9`。
  - **验证：** 每个频道核对 SQLite count/distinct/raw、边界、JSONL/CSV 行数、attachment bytes/SHA 和 manifest。
  - **审查门：** 每个频道扩大抓取前审查前一频道的真实计数、速率、失败和磁盘占用。
