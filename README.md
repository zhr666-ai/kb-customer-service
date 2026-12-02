# 知识库型客服子模块

本目录是独立的客服问答实现，**不修改、不依赖项目根目录的任何现有文件**。所有数据与配置都留在本目录内。

## 目录结构

```
智能客服/
├── config.py                  # 配置加载、校验与原子保存
├── database.py                # SQLite 数据层：知识/商品/用户/消息/工单/指标
├── accounts.py                # 用户账号：注册、登录、PBKDF2 密码散列
├── knowledge_base.py          # 知识条目数据结构、JSON/SQLite 持久化、增删改查
├── matcher.py                 # 中文 n-gram + BM25 + 别名/关键词加分
├── intent.py                  # 规则意图路由与订单号槽位提取
├── tools.py                   # 订单/退款/发票查询工具
├── handoff.py                 # 转人工工单创建与 SQLite/JSONL 持久化
├── livechat.py                # 实时人工会话：排队/接入/双向消息/长轮询
├── metrics.py                 # 问答分布、知识盲区、满意度（CSAT）采样
├── products.py                # 商品目录：SQLite 持久化、列表/详情/增删改查
├── llm.py                     # 可选大模型润色层：受控改写 + 数字校验 + 缓存
├── guardrails.py              # PII 脱敏、注入识别、承诺表述拦截
├── service.py                 # 客服编排：路由、工具、工单、兜底、多会话
├── cli.py                     # 命令行交互入口
├── api.py                     # HTTP API + 静态前端服务
├── config.json                # 可选配置文件（不存在时用代码默认值）
├── data/app.db                # SQLite 主库（首次启动从 JSON 导入种子数据）
├── data/faq.json              # 示例知识库种子（57 条，含商品知识）
├── data/orders.json           # 示例订单数据，接入真实订单服务时替换
├── data/products.json         # 示例商品种子（8 件）
├── data/users.json            # 可选兼容文件；默认账号写入 app.db 的 users 表
├── data/tickets.jsonl         # 兼容旧数据的人工工单记录
├── data/live_log.jsonl        # 人工会话结束时归档的对话记录
├── data/gaps.jsonl            # 兼容旧数据的未命中问句采样
├── data/feedback.jsonl        # 兼容旧数据的回答评价
├── tests/
│   ├── test_service.py        # 核心链路单测
│   ├── test_api_extended.py   # 接口与静态资源测试
│   ├── test_capabilities.py   # 意图、工具、工单、护栏测试
│   ├── test_startup.py        # 启动期端口守卫
│   ├── test_products.py       # 商品目录与管理员商品接口
│   └── test_live_and_metrics.py  # 实时会话、评价、盲区、缓存
│   └── test_embed_and_security.py  # 挂件、来源白名单、限流
├── widget/
│   ├── widget.js              # 一行 script 引入的悬浮挂件（自包含，无依赖）
│   └── demo.html              # 第三方站点接入演示页
├── web/                       # 完整前端项目（原生 ES Modules，无需构建）
│   ├── index.html             # 工作台（管理员 + 用户）
│   ├── embed.html             # 嵌入式对话页（仅聊天，供 iframe 使用）
│   ├── css/                   # tokens / base / layout / components / pages / responsive / cs-chat / embed / auth
│   ├── assets/products/       # 商品图（p1001.jpg…p1008.jpg + 占位图）
│   ├── assets/brand/          # 品牌插画（登录页、聊天欢迎语）
│   └── js/
│       ├── main.js            # 入口与路由注册
│       ├── embed.js           # 嵌入页入口：只挂聊天、以访客身份渲染
│       ├── router.js          # hash 路由
│       ├── api.js             # 请求封装与错误处理
│       ├── store.js           # 状态管理与本地持久化
│       ├── utils.js           # 转义、校验、格式化工具
│       ├── components/        # shell / sidebar / topbar / authScreen / modal / confirm / toast / icons / 表单
│       └── pages/             # chat / live / knowledge / products / dashboard / settings
└── README.md                  # 本说明
```

## 快速运行

在本目录打开终端，使用 Python 3.10+（后端仅需标准库；前端为原生 HTML/CSS/JS，无需 npm 构建）：

```bash
python cli.py                    # 命令行客服
python cli.py --kb data/faq.json --config config.json
python api.py --port 8765        # 完整前端：http://127.0.0.1:8765/
python api.py --port 8765 --admin-password my-secret   # 自定义管理员密码
python api.py --port 8765 --force   # 端口被旧实例占用时，先停止旧实例再启动
python -m unittest discover -s tests -v
```


管理员默认密码为 `123456`（代码常量 `DEFAULT_ADMIN_PASSWORD`），可通过环境变量 `KB_ADMIN_PASSWORD` 或启动参数 `--admin-password` 修改。请在生产使用前更换默认密码。

### 大模型润色（可选）

命中知识库后，可以调用 OpenAI 兼容接口把规则答案改写得更自然；没有任何 Key 时会自动回退到确定性的多知识源拼接，不影响使用。

```bash
KB_LLM_API_KEY=sk-xxx KB_LLM_BASE_URL=https://api.openai.com/v1 KB_LLM_MODEL=gpt-4o-mini python api.py --port 8765
```

| 环境变量 | 默认 | 说明 |
|---|---|---|
| `KB_LLM_API_KEY` | 空 | 未设置视为未启用 |
| `KB_LLM_BASE_URL` | `https://api.openai.com/v1` | 兼容接口地址，可换成国内中转 |
| `KB_LLM_MODEL` | `gpt-4o-mini` | 模型名 |

润色层只允许改写已命中的答案，输出会校验数字必须出现在源资料中，并拦截“绝对/百分百/保证最低”等承诺；超时、报错、校验失败都直接回退，不会把模型编造的内容返回给用户。设置页可以查看是否检测到 Key，并可关闭 `llm_enabled`。

### 重复启动与端口占用

启动前会先探测端口，三种情况的行为都是明确的，不会静默退出：

| 情况 | 行为 | 退出码 |
| --- | --- | --- |
| 端口空闲 | 正常启动并写入 `data/server.pid` | 0 |
| 端口上是本服务旧实例 | 提示「已在运行」并给出原地址与 PID，不重复启动 | 2 |
| 端口上是本服务旧实例 + `--force` | 确认身份后停止旧实例，再启动新实例 | 0 / 3 |
| 端口被其他程序占用 | 报错并提示占用进程 PID 与换端口命令，**不结束对方进程** | 3 |
| 端口在启动瞬间被抢占 | 报错并提示重试或更换端口 | 3 |

判定依据是 `/api/health` 返回的 `service: "kb-customer-service"` 标识，只有标识匹配且 PID 记录一致时才会执行 `--force` 接管，因此不会误杀同端口的其他服务。

## 嵌入式接入（悬浮挂件）

客服可以作为悬浮挂件嵌入任意站点，只需一行 `script`：

```html
<script src="http://127.0.0.1:8765/widget.js"
        data-position="right"
        data-title="在线客服"></script>
```

挂件会自动注入右下角气泡，点击后在 iframe 中展开对话面板（iframe 与宿主页面样式完全隔离）。未展开时默认在 9 秒后主动弹出一次，并在页面滚动过半或鼠标离开页面时再次尝试触发；同一浏览器 24 小时内只主动弹一次。

| 属性 | 说明 | 默认 |
| --- | --- | --- |
| `data-origin` | 服务端来源，脚本被反代或 CDN 代理时指定 | 脚本自身的 origin |
| `data-position` | `right` / `left` | `right` |
| `data-offset` / `data-bottom` | 距屏幕右侧与底部的像素 | `20` / `20` |
| `data-open` | `1` 表示加载后自动展开 | 不自动展开 |
| `data-auto-open-delay` | 主动弹出延迟秒数；设 `0` 关闭主动弹窗 | `9` |
| `data-title` | 面板标题（无障碍标签与页面标题） | `在线客服` |

宿主页面可通过 `window.KBCS` 控制：`open()` / `close()` / `toggle()` / `isOpen()` / `setBadge(n)`。挂件与 `iframe` 之间用 `postMessage` 通信，收到 `kbcs:ready` 才认为加载成功；若 6 秒内未就绪，面板会提示「站点可能未加入白名单」，而不是白屏。

服务启动后可直接访问 `http://127.0.0.1:8765/widget/demo.html` 查看接入效果；要验证“真正跨源”，再在 `widget/` 目录执行 `python -m http.server 8770`，访问 `http://127.0.0.1:8770/demo.html`，并给服务加 `--allow-origin http://127.0.0.1:8770`。

### 来源白名单

跨站调用默认是关闭的。启动时显式放行需要嵌入的站点源：

```bash
python api.py --port 8765 --allow-origin http://127.0.0.1:8770
python api.py --port 8765 --allow-origin https://shop.example.com --allow-origin https://m.example.com
```

也可以用环境变量 `KB_ALLOWED_ORIGINS`（逗号分隔）。规则：

- 未配置白名单时**只允许同源**：管理后台、本地页面、健康探针不受影响，第三方站点调用 `/api/*` 一律 403。
- CORS 响应头回显具体来源并附带 `Vary: Origin`，不再是 `*`。
- `OPTIONS` 预检同样受白名单约束。
- 传 `*` 可放开所有来源，仅建议在完全受控的内网使用。

### 限流

默认每 IP 每 60 秒 30 次问答，超出返回 `429` 并带 `Retry-After`。调整方式：

```bash
python api.py --port 8765 --rate-limit 60/60     # 每 IP 每 60 秒 60 次
KB_RATE_LIMIT=10/60 python api.py --port 8765    # 环境变量等价写法
```

限流只作用于 `/api/chat`、`/api/handoff` 与人工会话接口，不影响后台刷新；登录、注册另有独立的每 IP 10 次 / 60 秒限制。单条提问另有 1000 字符上限（前端输入框限制 500），超长返回 400。

### 本地跑通嵌入演示

```bash
cd widget && python -m http.server 8770 --bind 127.0.0.1   # 模拟第三方站点
python api.py --port 8765 --allow-origin http://127.0.0.1:8770
```

访问 `http://127.0.0.1:8770/demo.html` 即可看到气泡与展开面板；把白名单去掉再刷新，面板会显示未授权提示，可用于验证白名单确实生效。


CLI 中输入 `/help` 可查看 `/list`、`/add`、`/delete`、`/reload`、`/tickets`、`/clear` 等命令。
前端必须通过 `api.py` 提供的服务访问，直接在文件系统打开 `web/index.html` 会因浏览器 ES Module 安全策略而失败。

## 前端页面与交互

前端位于 `web/`，采用无构建的原生 ES Modules，模块职责如下：

| 页面 | 路由 | 权限 | 主要功能 |
|---|---|---|---|
| 在线客服 | `#/chat` | 全部用户 | 电商客服风格问答：品牌插画欢迎语、顶部「在售商品」横条（前 4 件，可进橱窗/看详情）、商品图文卡与详情弹窗、快捷问题、表情、发送中/失败重试；空闲超 30 分钟或人工结束自动新建会话，9 秒无消息主动弹出问候卡 |
| 商品橱窗 | `#/catalog` | 全部用户 | 普通顾客的商品浏览入口：搜索、分类筛选、商品卡、价格/库存/低库存提示、详情弹窗、「问问客服」预填问句并跳回对话页、「返回对话」 |
| 人工坐席 | `#/live` | 仅管理员 | 会话队列（排队/服务中/已结束）、未读计数、接入会话、双向实时对话、结束会话、坐席昵称 |
| 知识库管理 | `#/knowledge` | 仅管理员 | 搜索、分类/状态筛选、表格列表、商品缩略图与关联商品标记、新增/编辑表单校验、启停切换、删除确认、索引同步 |
| 商品管理 | `#/products` | 仅管理员 | SQLite 商品列表与增删改查：新增/编辑弹窗、删除确认、图片/价格/库存/上下架维护、搜索筛选、低库存预警、详情弹窗 |
| 数据概览 | `#/dashboard` | 仅管理员 | 知识条目、注册用户、商品数、命中率、满意度、人工会话；知识盲区一键带问句跳到新增知识表单、服务质量、分类分布、最近会话与工单 |
| 系统设置 | `#/settings` | 仅管理员 | 阈值与话术表单、数值范围校验、大模型润色开关与 Key 检测、保存后立即生效、当前配置预览 |

普通用户的界面只展示「商品橱窗」这一项业务入口，不展示知识库、商品管理、数据概览等管理员导航；即使用户手动修改 hash 到管理员路由，前端路由守卫会跳回问答页，后端接口也会返回 401。

组件按职责拆分在 `web/js/components/`（布局壳、侧栏、顶栏、弹窗、确认框、Toast、图标、知识表单）与 `web/js/pages/`（页面级模块）。样式按 tokens / 基础 / 布局 / 组件 / 页面 / 响应式分层。

交互约定：

- 会话记录按账号保存在浏览器 `localStorage`，后端按 `session_id` 隔离上下文并归档消息；清理浏览器数据会清掉会话，但不会影响知识库。
- 会话不需要手动“新建”：打开对话页时若当前会话空闲超过 30 分钟或人工服务已结束，会自动在列表顶部新建一条并提示；发送消息时也会做同样检查。
- 空闲会话 9 秒内没有任何消息时，页面会弹出主动问候卡（同一账号 24 小时内最多一次），点击问题可直接发送；外部挂件也有独立的主动弹出策略。
- 问「有哪些商品 / 卖什么 / 商品列表」时，客服会直接列出当前所有在售商品的编号、名称、价格、分类和库存，商品增删改后自动同步，不依赖静态 FAQ。
- 商品知识命中后，回答下方展示商品卡（图片、价格、库存、状态、描述），点击「查看」打开详情弹窗；知识条目配置了 `image` 时还会展示回答配图。
- 商品橱窗的「问问客服」会把「商品名怎么样？」写入 `sessionStorage`，跳回对话页后自动发送，得到商品图文介绍。
- Enter 发送消息，Shift+Enter 换行；建议问题点击后直接发送。
- 所有写操作（新增、编辑、删除、启停、保存配置）都有二次确认或表单校验，并有 Toast 反馈。
- 请求失败会显示内联错误和重试入口，不会静默失败。
- 转人工：点击「转人工」或采纳 AI 的转人工建议后进入实时人工通道，顶部状态条显示「排队中 / 客服已接入 / 已结束」；坐席回复会自动出现在对话中，无需刷新，排队期间可取消。
- 每个会话的长轮询游标（`version`）随会话一起保存在本地，刷新页面后从上次位置继续，不会重复渲染历史消息。
- 每条智能客服回答下方有「👍 有用 / 👎 没用」，提交后立即变为已评价状态；管理员在数据概览里能看到满意度与未命中问句。
- 界面固定为浅色主题；桌面端为侧栏 + 内容区布局，≤780px 时侧栏变为抽屉，表格转为卡片。

## 身份与权限

- 首次打开页面进入统一的登录 / 注册界面：普通用户可直接注册账号，页面底部提供「管理员登录」入口，切换后只需输入管理员密码。
- 普通用户账号默认保存在 SQLite `data/app.db` 的 `users` 表，密码使用 PBKDF2-SHA256 加盐散列，不存明文；用户名 2–20 位（中文、字母、数字、下划线），密码 6–64 位。显式传入 `--users-file` 时仍兼容旧 JSON 模式。
- 管理员账号固定为 `admin`，密码由启动参数 `--admin-password` 或环境变量 `KB_ADMIN_PASSWORD` 决定（默认 `123456`），不写入用户表。
- 登录令牌保存在浏览器 `localStorage`，通过请求头 `X-Auth-Token` 发送，有效期 8 小时；服务重启后需重新登录。
- 知识库增删改查、商品增删改查、索引重载、配置读写、人工坐席等接口要求管理员身份；普通用户只能使用问答与转人工，手动改 hash 进入管理员路由会被前端守卫拦回，后端接口仍返回 401。
- 每个账号的会话记录按用户名隔离保存在 `localStorage`，换账号登录不会看到彼此的对话；服务端 `messages` 表同时按用户名归档问答消息。

## SQLite 数据层

默认数据库为 `data/app.db`，使用 WAL、线程本地连接与写锁；表结构：

| 表 | 内容 |
|---|---|
| `users` | 普通用户账号、PBKDF2 密码散列、角色 |
| `knowledge` | 知识条目（含 `product_id`、`image`） |
| `products` | 商品（价格、库存、描述、图片、上下架） |
| `messages` | 问答消息归档（会话、用户名、角色、时间） |
| `tickets` | 人工工单 |
| `feedback` | 好评/差评 |
| `gaps` | 未命中问句聚合 |
| `counters` | 问答/命中/转人工等计数器 |
| `meta` | 种子导入标记、运行元信息 |

首次启动从 `data/faq.json`、`data/products.json` 导入种子并写入 `meta` 标记；之后增删改查只写数据库。`GET /api/analytics` 的 `database` 字段返回各表行数与库路径。

## 知识库数据结构

`data/faq.json` 格式：

```json
{
  "version": 1,
  "updated_at": "2026-12-01T00:00:00+00:00",
  "items": [
    {
      "id": "ret_001",
      "question": "如何申请退货？",
      "answer": "申请退货请按以下步骤操作……",
      "aliases": ["怎么退货", "退货流程"],
      "category": "商品咨询",
      "keywords": ["退货", "售后", "申请"],
      "priority": 10,
      "enabled": true,
      "product_id": "P1001",
      "image": "assets/products/p1001.jpg",
      "updated_at": "2026-12-01T00:00:00+00:00"
    }
  ]
}
```

| 字段 | 说明 |
|---|---|
| `id` | 稳定标识；留空时按标准问法生成 10 位哈希 |
| `question` | 标准问法，必填，检索权重最高 |
| `answer` | 回答正文，必填 |
| `aliases` | 用户常见别称/口语说法，参与精确匹配与召回 |
| `category` | 分类；值为 `人工服务` 时命中即标记为建议转人工 |
| `keywords` | 领域关键词，提供额外加分 |
| `priority` | 同分时的排序优先级，越大越靠前 |
| `enabled` | `false` 时条目不参与检索 |
| `product_id` | 可选，关联商品编号；命中后自动带出商品卡 |
| `image` | 可选，回答配图路径；为空时取关联商品图 |
| `updated_at` | 更新时间；新增/更新时自动生成 |

首次启动时会把 `data/faq.json` 与 `data/products.json` 导入 `data/app.db` 并用 `meta` 表标记，之后增删改查只写数据库，不会重复导入。旧 JSON 文件保留作为种子和兼容数据源。

## 配置说明

可选创建 `config.json`，只写需要覆盖的字段即可；未写字段使用代码默认值。

| 配置项 | 默认值 | 含义 |
|---|---|---|
| `top_k` | 3 | 最多返回几条候选知识 |
| `min_score` | 0.20 | 原始匹配分低于此值的候选直接丢弃 |
| `min_confidence` | 0.34 | 归一化置信度低于此值走兜底回复 |
| `high_confidence` | 0.60 | 介于门槛与此值之间时，回答后附转人工提示 |
| `exact_bonus` | 0.80 | 与标准问法/别名完全一致时的加分 |
| `contains_bonus` | 0.35 | 与标准问法/别名互为子串时的加分 |
| `keyword_bonus` | 0.12 | 关键词覆盖率的加分上限 |
| `context_max_turns` | 3 | 用于“那它呢”这类短追问的近期轮数 |
| `chinese_ngrams` | [1,2,3] | 中文切词粒度 |
| `single_char_weight` | 0.35 | 中文单字 gram 的降权系数 |
| `llm_enabled` | `true` | 是否允许大模型润色已命中的答案；无 Key 时自动降级 |
| `llm_model` | 空 | 覆盖 `KB_LLM_MODEL`，留空读环境变量 |
| `fallback_text` | 见 `config.py` | 未匹配到知识时的兜底话术 |
| `handoff_hint` | 见 `config.py` | 低置信度时附带的转人工提示 |
| `handoff_text` | 见 `config.py` | 创建工单后的回复模板，`{ticket_id}` 会替换为工单号 |
| `small_talk` | 见 `config.py` | 问候语/致谢语的固定回复映射 |

示例 `config.json`：

```json
{
  "top_k": 3,
  "min_confidence": 0.40,
  "fallback_text": "抱歉，这个问题我暂时答不上来，请转人工咨询。"
}
```

## 检索与兜底逻辑

1. 问题先做归一化与分词；疑问词/语气词（如“怎么”“如何”“吗”）会先整词剥离，再切词，降低无关问题靠“怎/么/呢”拿虚高分的风险。
2. 长问句还会校验主题覆盖度：主题字词（如“量子”“奶茶”）大部分不在候选条目中时，即使“配方”等通用词重合也判为无关，避免跨商品误命中。
3. 对每条知识按字段加权建索引：标准问法 ×3、别名 ×2、关键词 ×1.5、分类 ×1。
4. 用 BM25 计算基础分，再叠加精确匹配、子串匹配、关键词覆盖加分。
5. 置信度按 `score / (score + 1)` 归一化到 0~1。
6. 最佳候选置信度低于 `min_confidence` 或无候选时，返回 `fallback_text`，并标记 `needs_human=true`，同时给出几条推荐问题。
7. 命中但置信度不足 `high_confidence` 时，正常回答并附转人工提示。
8. 短追问（如“那运费谁出”）会拼接上一轮问题参与检索，上下文只保留最近若干轮。

## 业务工具、工单与护栏

在原始 FAQ 链路之前增加一层轻量编排，命中业务意图时优先办理，未命中时仍走原有检索：

| 能力 | 触发示例 | 行为 |
|---|---|---|
| 订单查询 | `查询订单 20261201001`、`订单到哪了` | 返回状态、商品、金额与脱敏物流单号 |
| 退款进度 | `我的退款到哪了`、`退款进度` | 区分未申请、处理中、已完成、已拒绝 |
| 发票状态 | `发票状态 20261201001` | 返回可开票、已开具或不可开票原因 |
| 槽位补全 | 先 `查订单`，再发订单号 | 追问订单号，最多两次；可发“算了”取消 |
| 转人工工单 | `转人工`、`投诉` | 创建工单并返回工单号，投诉标记为高优先级 |
| 输入护栏 | 手机号、身份证、银行卡、邮箱 | 服务端会话与工单记录脱敏，响应返回 `redactions` 计数 |
| 注入拦截 | “忽略之前的指令/系统提示词” | 返回固定拒绝话术，标记 `source=guardrail` |

边界处理：

- 订单号支持 8–20 位数字，可带 `ORD-` 前缀；11 位手机号不会被误判为订单号。
- 未找到订单时返回明确提示与转人工建议，不会编造物流或退款信息。
- 订单数据文件缺失或损坏时返回“订单服务暂时不可用”，FAQ 链路不受影响。
- 工单写入采用追加模式并加进程内锁；原因为空或超过 200 字会被拒绝。
- PII 脱敏只作用于服务端保存的会话与工单文本，业务查询仍使用原始输入；浏览器本地会话记录不在服务端控制范围内。

`data/orders.json` 关键字段：

| 字段 | 说明 |
|---|---|
| `order_id` | 订单号，8–20 位；与用户输入提取结果匹配 |
| `status` | 订单状态文本，如待发货、待收货、已签收、已完成 |
| `amount` / `items` | 金额与商品列表（`title`、`quantity`） |
| `logistics` | `carrier`、`tracking_no`、`latest`；可为 `null` |
| `refund.state` | `none` / `processing` / `completed` / `rejected` |
| `invoice.state` | `available` / `issued` / `not_available`；不可开票时可带 `reason` |

## API

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/health` | 健康状态、服务标识、进程 PID、知识条目数、会话数、SQLite 路径与大模型是否就绪（公开） |
| POST | `/api/auth/register` | 注册普通用户，`{"username","password"}`，返回令牌（公开） |
| POST | `/api/auth/login` | 账号密码登录，`{"username","password"}`；`admin` 走管理员密码（公开） |
| POST | `/api/auth/logout` | 注销当前令牌（公开，幂等） |
| GET | `/api/auth/session` | 查询当前登录身份，返回 `authenticated`、`username`、`role`（公开） |
| POST | `/api/admin/login` | 管理员密码登录，返回令牌（公开，兼容旧入口） |
| POST | `/api/admin/logout` | 注销当前令牌（需管理员） |
| GET | `/api/admin/session` | 查询当前身份（公开） |
| GET | `/api/knowledge` | 列出全部知识条目（需管理员） |
| POST | `/api/knowledge` | 新增知识（需管理员） |
| PUT | `/api/knowledge/{id}` | 更新知识（需管理员） |
| DELETE | `/api/knowledge/{id}` | 删除知识（需管理员） |
| POST | `/api/reload` | 重新加载知识库索引（需管理员） |
| GET | `/api/config` | 读取当前生效配置（需管理员） |
| POST | `/api/config` | 保存配置并立即生效（需管理员） |
| GET | `/api/tickets` | 人工工单列表，最多 50 条（需管理员） |
| GET | `/api/catalog` | 公开只读商品目录，仅返回上架商品，含 `items`、`total`、`categories`（无需登录） |
| GET | `/api/products` | 商品列表，含 `items`、`total`、`categories`（需管理员） |
| POST | `/api/products` | 新增商品，`{"id?","name","category","price","stock","image","description","on_shelf"}`（需管理员） |
| GET | `/api/products/{id}` | 商品详情（需管理员；不存在返回 404） |
| PUT | `/api/products/{id}` | 更新商品（需管理员） |
| DELETE | `/api/products/{id}` | 删除商品（需管理员；硬删除，关联商品卡会消失） |
| GET | `/api/llm/status` | 大模型配置状态（是否检测到 Key、模型名，需管理员） |
| POST | `/api/handoff` | 手动创建人工工单，`{"session_id":"...","reason":"..."}`（公开） |
| POST | `/api/chat` | 客服问答，可带 `session_id`（公开） |
| POST | `/api/live/start` | 发起/复用人工会话，`{"session_id","visitor_id","reason"}`（公开） |
| POST | `/api/live/message` | 访客在人工会话中发消息（公开，校验 `visitor_id` 归属） |
| GET | `/api/live/poll` | 访客长轮询拉取增量，参数 `session_id`、`visitor_id`、`since`、`timeout`（≤25 秒） |
| GET | `/api/live/sessions` | 坐席会话队列与统计（需管理员） |
| GET | `/api/live/feed` | 坐席长轮询拉取增量（需管理员） |
| POST | `/api/live/claim` | 接入会话，`{"session_id","agent"}`（需管理员） |
| POST | `/api/live/reply` | 坐席回复，`{"session_id","text","agent"}`（需管理员） |
| POST | `/api/live/close` | 结束会话并归档（需管理员） |
| POST | `/api/feedback` | 回答评价，`{"rating":"up|down","session_id","message_id","source"}`（公开） |
| GET | `/api/gaps` | 未命中问句聚合列表（需管理员） |
| GET | `/api/analytics` | 问答分布、命中率、CSAT、人工会话、知识条目统计（需管理员） |
| GET | `/widget.js` | 嵌入挂件脚本（公开，受来源白名单约束） |
| GET | `/embed` | 嵌入对话页，供挂件 iframe 使用（公开，受来源白名单约束） |

管理员接口需在请求头携带 `X-Auth-Token: <登录返回的令牌>`；未携带或令牌失效时返回 401。访客轮询与发消息会校验 `visitor_id` 与会话归属，不匹配返回 403。跨站来源不在白名单内返回 403，`/api/chat`、`/api/handoff`、`/api/live/start`、`/api/live/message`、`/api/feedback` 超出限流返回 429（含 `Retry-After`）。长轮询接口不计入限流。

静态资源使用 `ETag` + `If-None-Match` 协商缓存：内容未变时返回 304，既保证改版立即生效，也避免每次刷新重下全部前端资源。

对话请求示例：

```bash
curl -X POST http://127.0.0.1:8765/api/chat \
  -H "Content-Type: application/json" \
  -d "{\"query\": \"怎么退货\", \"session_id\": \"demo-1\"}"
```

原有字段保持不变（`answer`、`matched`、`source`、`confidence`、`needs_human`、`suggestions` 等），新增字段均为增量：

| 字段 | 说明 |
|---|---|
| `intent` | `faq` / `order` / `refund` / `invoice` / `handoff` / `complaint` |
| `tool` | 实际调用的工具名，未调用时为 `null` |
| `tool_ok` | 工具是否成功，未调用时为 `null` |
| `ticket_id` | 转人工生成的工单号 |
| `pending_slot` | 当前等待用户补充的槽位，如 `order_id` |
| `redactions` | 本次输入中被脱敏的 PII 数量 |
| `compliance_flags` | 回答中命中的绝对承诺词 |
| `guardrail_flags` | 输入中命中的注入/越狱特征 |

非 API 路径统一回退到前端首页；静态文件路径做了目录穿越防护。

## 边界与后续扩展

- 当前版本在 FAQ 之外增加了**只读业务查询**与**转人工建单**；退款、改签等写操作仍未接入，只在回答中给出办理指引。
- 订单数据来自本地 `data/orders.json` 示例文件，不连接真实订单系统、支付系统或 CRM；上线前需替换 `tools.py` 的 `execute()` 数据来源。
- 账号、知识、商品、消息、工单、盲区与评价默认写入 SQLite `data/app.db`（WAL 模式）；可通过 `KB_DB_PATH` 指定其他库文件。旧的 JSON/JSONL 路径在显式传参时仍然兼容，便于测试与迁移。
- 工单未对接企业微信、钉钉、Jira 等外部系统；管理员可通过 `GET /api/tickets` 查看。
- 商品支持后台新增、编辑、删除与上下架，数据落 SQLite；删除为硬删除，关联商品卡会立即消失，但历史知识条目里的 `product_id` 不会自动清理。商品图片仍放在 `web/assets/products/`，不提供上传接口。
- 消息支持纯文本、表情、商品图文卡与回答配图；没有图片/文件上传。满意度评价（好评/差评）与知识盲区已采集，但会话质检、转化漏斗、坐席绩效等运营分析尚未实现。
- 大模型是“润色层”而非“自由问答”：只改写已命中的知识答案，不做多轮规划或工具调用；没有 Key 时完全走规则链路。
- 满意度与盲区数据默认落 SQLite；历史很大时仍建议定期归档。静态资源已启用 `ETag` 协商缓存，但未做构建压缩与内容哈希长缓存。
- 示例知识库中的客服电话为占位内容，上线前必须替换为真实业务信息。
- 若需接入现有 `无尽藏` 文档，只需把内容整理成 `question` / `answer` / `aliases` 结构，通过知识库管理页面录入或导入 `data/faq.json` 后再初始化数据库，无需改动其他代码。
- 已支持跨站嵌入（`widget.js` + `/embed` + 来源白名单 + 限流），并补上实时人工通道：访客转人工后进入排队，坐席在工作台接入后可双向对话。实时性用**版本号 + 长轮询**（单次挂起 12 秒）实现，不是 SSE/WebSocket；因此是「准实时」（消息延迟通常在 1 秒内），且每个在线会话占用一个线程。
- 人工会话保存在服务进程内存：**服务重启会丢失未结束的会话**，已结束的会话在关闭时归档到 `data/live_log.jsonl`。演示够用；多实例部署需要换成共享存储与消息队列。

## 关键假设

1. **普通用户 + 单管理员**：普通用户可注册、登录，管理员仍是单一共享口令；没有细粒度角色与组织架构，适合本机或内网演示，生产环境应替换为正式认证服务。
2. **会话双层存储**：前端会话历史按账号保存在浏览器 `localStorage`，后端将问答消息归档到 SQLite `messages` 表，并按 `session_id` 保留近期上下文用于指代消解；人工会话在进程内存中维护，关闭时归档。
3. **知识来源是 FAQ**：假设业务内容可整理为“标准问法 + 别名 + 回答”，因此没有接入 `无尽藏` 的向量库或文档解析流程。
4. **纯静态前端**：假设部署形态是本机或内网单端口服务，因此不引入 React/Vue 与构建链，直接由 `api.py` 提供静态资源。
5. **示例数据仅用于演示**：退货政策、服务时间、电话等均为占位内容，正式使用前需替换，并通过知识库管理页面或 `data/faq.json` 录入真实内容。
6. **业务工具是只读演示**：订单、退款、发票状态来自本地 `data/orders.json`，不执行退款、改签等写操作，也不会回传真实用户隐私数据。
