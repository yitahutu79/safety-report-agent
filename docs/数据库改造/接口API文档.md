# 接口 API 文档

## 入口和鉴权

| 入口 | 调用身份 | 路由 |
| --- | --- | --- |
| 综合平台 | 浏览器登录后的同源会话 Cookie | `/api/platform/*`、`/api/projects/*`、`/workspace/library/api/*` |
| 独立资料库及商用 API | 当前域的 `Authorization: Bearer <凭据>` | 下文「独立资料库接口」 |
| 支付异步通知 | 支付平台验签及订单核对 | 商用域根路径的 `POST /api/payment/notify` 与 `POST /api/payment/wechat/notify` |

综合平台按已认证会话选择安全域。浏览器调用资料接口时，把独立资料库路径加上 `/workspace/library` 前缀，例如 `/workspace/library/api/documents`。外部业务系统使用单独部署的商用 API，凭据由对应商用账号在「账号设置」生成。

## 综合平台与报告

除文件上传和下载外，表内写入接口使用 JSON。下表中的 `{pid}` 为当前用户项目编号。后台编写或资料读取返回 202 时，轮询该项目的 `busy`、`current_operation` 和 `error`。

| 方法和路径 | 请求与结果 |
| --- | --- |
| POST `/api/register` | 匿名注册，固定发往商用域。仅接收 `username` 和 `password`。成功返回 201，随后使用 `commercial` 登录。 |
| GET `/api/platform/login-options` | 返回开放的账号类型、注册开关以及待初始化的本机域列表 `setup`。 |
| POST `/api/platform/setup` | 仅限本机直接同源访问。提交 `realm`、`username`、`password` 和启动器签发的 10 分钟有效证明 `proof`。成功后原初始化凭证失效并签发登录会话，无法重复初始化。 |
| POST `/api/login` | 填 `realm`、`username`、`password`，首次初始化登录可填 `realm` 与 `credential`。成功后设置 HttpOnly 会话。 |
| GET `/api/platform/me` | `id`、`name`、`realm`、`role`、`report_access` 等当前会话信息。 |
| GET `/api/platform/isolation` | 主管理员查看部署模式及可见域存储就绪状态。 |
| POST `/api/logout` | JSON 空对象即可请求退出。 |
| GET `/api/report-types` | 可选报告类型，以返回的类型值创建项目。 |
| GET、POST `/api/projects` | 列出当前工作区项目；新建传入 `name`、可选的 `report_type`。 |
| GET `/api/projects/{pid}` | 项目进度、文件、基础字段、当前版本或问题。 |
| POST `/api/projects/{pid}/upload?name=...` | 原文件字节，文件名 URL 编码，单次上限 80,000,000 字节。支持可选 `role`。 |
| POST `/api/projects/{pid}/analyze` | 提交项目资料读取，按进度轮询。 |
| POST `/api/projects/{pid}/facts` | 提交完整 `fields` 数组，保持服务器返回的字段顺序和键。 |
| POST `/api/projects/{pid}/preflight` 或 `/generate` | 检查或编写所选章/小节。编写可传 `chapter_ids`、`instructions`、`model_id`，局部写作传当前版本及选定小节范围。 |
| POST `/api/projects/{pid}/cancel` | 请求停止当前正在执行的操作。 |
| GET `/api/projects/{pid}/report` | 查看报告、引用索引和审核状态。可传 `version` 查看对应历史版本。 |
| POST `/api/projects/{pid}/save-working` | 用 `base_version` 将当前编辑暂存提交为可下载版本。 |
| GET `/api/projects/{pid}/download/report.docx` | 下载已保存版本；可通过 `version` 选择历史版本。 |

## 客户注册

两个入口均从根路径调用 `POST /api/register`，无需凭证。请求为 JSON 对象，登录名去除首尾空白后长度为 2–80 个字符，不接受内嵌空白或控制字符。密码为 6–256 位，不可全为空白或与登录名相同。确认密码只在前端比对。不可提交角色、期限、所属域或套餐。

返回 201 和 `{"ok":true,"activation_required":true}`。注册接口不签发登录凭证。`activation_required` 表示使用付费功能需要开通。新账号登录后，综合入口 `GET /api/platform/me` 返回 `report_access=true`、`free_tier=true`。独立资料库 `GET /api/status` 返回 `free_tier=true`，不进入 `billing_only` 模式。开通后重新请求相应接口刷新权限。

免费账号可创建项目、编写和保存版本、预览获准的公开资料及调用 `POST /api/search`。可订阅后下载的原件在文档列表中标注 `permission=preview` 和 `download_requires_subscription=true`。综合入口的 `GET /api/projects/{pid}/download/*`、`POST /api/projects/{pid}/knowledge-qa` 及资料库的 `GET /api/download`、`POST /api/ask`、`POST /api/compose` 在未开通时返回 HTTP 402 和 `code=subscription_required`。综合入口代理资料库时需加 `/workspace/library` 前缀。客户端应保留编辑状态和提问，开通后由用户重新发起。

参数错误或登录名不可用返回 400。内部域、未初始化或关闭注册返回 404。每个来源 IP 在 300 秒内最多提交 5 次，超出后返回 429，按 Retry-After 提示重试。

## 独立资料库接口

除登录选项、注册、登录、申请找回及重设密码、支付通知、静态登录页外都需`Authorization: Bearer <当前域凭据>`。禁止把token放URL。本机响应no-store，无跨域CORS。

| 路径 | 方法 | 主要参数/用途 |
| --- | --- | --- |
| /api/login-options | GET | 当前入口是否开放自助注册，返回 registration_enabled |
| /api/register | POST | 商用客户注册，字段及状态码见客户注册小节 |
| /api/login、/api/logout、/api/me | POST/POST/GET | username/password；撤销会话；本人信息 |
| /api/password、/api/model | POST、GET/POST | 此密码接口用于凭当前密码改密、首次设置和管理员代设。邮箱改密使用本文末节的独立接口。主账户可配置独立内网模型 |
| /api/status | GET | 当前realm、适配器状态、模型/支付配置状态 |
| /api/documents、/api/categories | GET、GET/POST | 筛选q/department/status/classification/category_id；分类 name/parent_id/category_id。主管理员新建时省略 category_id，修改时传入原 ID。修改时省略 parent_id 保持上级，空字符串移到根目录 |
| /api/category-delete | POST | 主管理员传 category_id 删除空分类。子分类、文档、套餐、有效订阅及待付款或待核账订单仍引用该分类时拒绝删除 |
| /api/bulk-update、/api/export-files | POST | files数组按明确ID批量更新（1—10份）；主管理员ids导出ZIP（1—20份、合计200MB） |
| /api/upload-video | POST | 仅内部管理员或本部门管理员。查询参数 name、department、可选 id，二进制请求体，须提供 Content-Length，最大 512000000 字节。202 返回解析任务编号，进度及统计见 /api/jobs |
| /api/upload | POST | name、content_base64、department、classification、可选id更新、metadata；<=200MB；返回任务ID |
| /api/approve、/api/batch-documents | POST | id；ids/action(approve/retire/delete/restore/category)/category_id |
| /api/grants?id=文件ID | GET | 文件管理者查看管辖范围内的显式授权，返回账号 ID 到权限值的映射 |
| /api/grants、/api/batch-grants | POST | document_id/user_id/mode；ids/user_ids/mode |
| /api/page、/api/video、/api/download | GET | id、revision、page 或 offset。视频 seconds 可选 15 或 120，默认 120。分别返回水印图、带水印片段或另行鉴权的原件 |
| /api/frame-text | GET | id、page、revision，需原文读取权限，返回当前帧的本地 OCR 结果和修订号 |
| /api/video-match | POST | 查询参数 id，正文 query 和 revision，需原文读取权限。返回 matches 数组，每项含原始 blocks 的零基索引及文字匹配、同音候选或近似候选标签 |
| /api/preview | GET | id、可选 revision。原文读取权限。返回 blocks 和 watermark，带视频统计的版本另含 revision、video（frame_times 抽帧秒数、frames、interval、ocr、subtitle_tracks、subtitles、speech 等）。每条文本的 locator 记录起始时间和来源类型 |
| /api/preview-status | GET | id，返回当前 revision、text_access。无访问权限返回 403 |
| /api/reading-guide | GET | id，公开法规的解读、行业、日期与计数。全文权限包含 scenarios、compliance_checks、mandatory_clauses、risk_prompts、emergency_matches，关联预案按本库可见性过滤。仅预览时不返回原文和快照编号。仅问答、禁止访问均拒绝 |
| /api/updates | GET | 仅本域主账户，返回最近 100 条发生变化的快照及可关联的文档修订号 |
| /api/archive-employee | POST | 内部管理员传 id，仅可归档管理范围内已离职回收账号，归档不可撤销 |
| /api/audit?view=page | GET | 主管理员可组合 actor、action、start、end 和 before。日期 YYYY-MM-DD 按北京时间含首尾日，每页 50 条。more 为真时用末行 id 传入 before |
| /api/offboard | POST | 内部域，传员工 id。返回 grants、sessions、keys、jobs 回收数量。部门管理员限本部门普通员工 |
| /api/history、/api/compare、/api/rollback | GET/GET/POST | id；before/after；id/revision恢复成新修订 |
| /api/metadata | GET/POST | id及来源/版本/状态/适用范围；写入形成新修订待审 |
| /api/search、/api/ask、/api/compose | POST | query、filters(ids/category_id/department/classification/filename/extension/industry/validity/match)，compose.task 可选 summary、interpret、plan、summary_joint、plan_joint；async为true时持久任务 |
| /api/jobs、/api/job-result、/api/cancel-job | GET/GET/POST | 当前账号任务；id读取加密暂存的已完成结果；id停止 |
| /api/evaluate | POST | k、cases:[{query,relevant_documents:[文件ID]}]；返回文档级Precision/Recall@K和MRR |
| /api/feeds、/api/check-feed、/api/feed-recommendations | GET/POST、POST、GET | name/url/kind/enabled/feed_id；id立即检查；官方来源推荐 |
| /api/regulation-search | POST | 主管理员查本域已审核公开法规和来源目录。提交 `{"query":"有限空间","online":false}`，关键词 1 至 160 字。仅布尔值 true 启动外部搜索，每位管理员每分钟最多 12 次联网。返回 results、providers、warnings、online、search_links。结果含来源、链接、订阅状态和文档编号，搜索本身不订阅、不入库。 |
| /api/regulation-topics | GET | 主管理员查看法规主题和库内更新线索 |
| /api/snapshots、/api/snapshot | GET | feed_id列表；id安全文本快照，不执行上游HTML |
| /api/users、/api/account、/api/role | GET/POST、POST、POST | 用户CRUD中的创建/列表/禁用/期限/角色；部门受限 |
| /api/api-keys、/api/revoke-key | GET/POST、POST | label/scopes/expires；id撤销；只在创建时返回明文 |
| /api/organizations、/api/members | GET/POST、POST | name/seats；oid/name/expires；主账户席位受套餐限制 |
| /api/plans、/api/orders、/api/subscription | GET/POST、GET/POST、GET | 套餐、订单、当前订阅。创建及核对见下文 |
| /api/checkout | POST | 提交 id 和 channel，返回 PNG 码图或支付宝网页支付链接 |
| /api/payment/status | GET | 查询参数 id，返回 status、expires、server_time |
| /api/payment/cancel、/api/payment/report | POST | 订阅主账号取消订单或提交人工渠道核账提醒 |
| /api/payment/review | POST | 商用主管理员核实实际到账或退回 |
| /api/payment/notify、/api/payment/wechat/notify | POST | 支付宝签名表单、微信支付签名通知。仅在对应商户通道启用后接收 |
| /api/audit、/api/audit-export、/api/audit-verify | GET | 最近一万条、当前域导出、HMAC 日志链校验 |
| /api/statistics、/api/notices、/api/messages | GET、GET/POST、GET/POST | 实际统计、公告与本人留言；/api/reply-message为主账户回复 |

API scope：search、ask、preview、download、documents、manage。scope只收窄账号权限，不能凭download scope越过文件授权。错误400表示参数/依赖等可修正问题，403权限/期限/来源不符合，429限流。后台长任务失败原因在operations记录中，不用反复盲点提交。

### 综合编写、视频批次与运营统计

在综合平台，资料库接口加前缀 `/workspace/library`。`POST /api/compose` 选择 `summary_joint` 或 `plan_joint` 始终返回 202 和任务编号。服务必须已配置本地模型。`query` 为 1—1000 字，`filters.ids` 为 2—20 个不重复的本域文档编号。按每份文件消耗一次检索配额，其余筛选条件保留。仅处理允许读取原文的已启用资料，编写预案时跳过效力未确认的法规。

```json
{"task":"summary_joint","async":true,"query":"按主题归纳依据与待补充材料","filters":{"ids":["替换为文档编号甲","替换为文档编号乙"]}}
```

- `GET /api/job-result?id=任务编号` 返回 `selected_count`、`matched_count`、`sections_total` 与 `documents`。综合模式中每个元素对应一节，包含 `heading`、`paragraphs`、`sources`、`missing` 和 `validity_warnings`。各节引用在本节内解析。`method=exact_names` 表示按清单全称对照。首节保存前可能没有可读结果。
- `GET /api/jobs` 的完成信息包括 `sections_completed` 和 `sections_with_text`。读取结果时再次核对当前权限、修订和法规状态。`POST /api/cancel-job` 传 `id` 停止后续编写，保留已完成节。
- 内部混合批次最多 10 个文件。前端将视频按文件顺序逐个发送到 `POST /api/upload-video`，更新时带原文件 ID。非视频文件新建用 `/api/upload`，批量修订用 `/api/bulk-update`。每个视频一个独立任务，非视频合计最多 200 MB。跨请求的批次不做整体回滚。
- `GET /api/statistics` 通过 `active_accounts`、`active_today` 返回累计及北京时间当日的去重活跃账号。`search_requests`、`ask_requests`、`compose_requests` 分别统计请求。`questions` 统计实际问答取材。`answers` 统计未拦截结果，`blocked_answers` 统计拦截次数。`text_answers` 和 `missing_answers` 仅对新增日志区分有正文与仅缺口。
- 法规解读的 `emergency_matches[].documents[]` 保留 `id/name/revision`，新增 `match_type`、`keyword`、`locator`、`excerpt`。仅文件名匹配时 `match_type=title`，不返回正文摘录。

### 订阅订单和收款

综合平台使用已登录的订阅主账号同源会话，下面的示例路径带 `/workspace/library`。独立资料库使用登录凭据，去掉该前缀。对接客户的专用 API 网关不开放订单路由。公网测试只验证下单、查看码图、关闭后继续及未付款取消。**请勿向真实收款码转账，也不要发送已付款提醒。**

先调用 `GET /workspace/library/api/status` 检查 `payments_configured`、`payment_channels` 和 `alipay_sandbox`，用 `GET /workspace/library/api/plans` 取得可用套餐。以下请求体按 JSON 提交。将示例中的 `<订单号>` 替换为创建订单响应中的 `id`。

| 操作 | 请求 | 成功结果 |
| --- | --- | --- |
| 创建订单 | `POST /workspace/library/api/orders`，`{"plan_id":"basic","period":"monthly"}` | 订单包含 `id`、`status`、`amount_cents`、`expires`、`server_time` 及渠道配置。年付传 `yearly` |
| 查看固定收款码 | `POST /workspace/library/api/checkout`，`{"id":"<订单号>","channel":"manual_wechat"}` | 返回 `image/png`，支付宝固定码使用 `manual_alipay`。同一订单只能绑定一个渠道 |
| 查询订单 | `GET /workspace/library/api/payment/status?id=<订单号>` | `status` 为订单状态，倒计时按 `expires - server_time` 秒计算。订单有效期 30 分钟 |
| 取消未付款订单 | `POST /workspace/library/api/payment/cancel`，`{"id":"<订单号>"}` | `{"status":"voided"}`，仅限本人未超时的待支付订单。不会发起退款 |
| 查看订单及订阅 | `GET /workspace/library/api/orders` 与 `GET /workspace/library/api/subscription` | 订单列表最多 200 条。主账号尚无订阅记录时订阅接口可返回 `null` |

人工核账仅用于已选固定码的订单。下列操作会改变订单或订阅状态，限实际业务或隔离测试环境。

- 客户实际转账后可在未超时前向 `POST /workspace/library/api/payment/report` 提交 `{"id":"<订单号>"}`。不要求付款时间或流水。成功返回 `{"ok":true}`，状态由 `pending` 转为 `review`。只对 `pending` 自动超时，超时状态为 `timed_out`。
- 商用主管理员核实收款方账单后，向 `POST /workspace/library/api/payment/review` 提交 `{"id":"<订单号>","decision":"approve","amount_cents":5000,"trade_no":"<收款方完整流水>"}`。金额为整数分，示例金额仅适用于实际到账和订单均为 50 元。流水须为 8–64 位英文字母或数字，不得在其他订单重复使用。可确认未超时的 `pending` 或已提醒的 `review` 订单，成功后为 `paid` 并更新订阅。
- 仅 `review` 可由管理员通过同一接口提交 `{"id":"<订单号>","decision":"reject","reason":"<退回原因>"}`，原因 1–120 个字符，状态变为 `rejected`。超时或已取消的订单不能通过该接口直接开通。状态不一致时先重新查询，不要重复支付。

官方商户通道需另行开通。结账时 `channel=wechat` 返回微信 Native 订单码 PNG，`channel=alipay` 返回带 `url` 的 JSON。支付平台通过商用站根路径回调，均不加资料库前缀或用户会话。支付宝向 `POST /api/payment/notify` 提交 RSA2 签名表单，正常接收返回文本 `success`。微信向 `POST /api/payment/wechat/notify` 提交含签名请求头的原始通知，处理成功返回 `{"code":"SUCCESS","message":"成功"}`。仅核验成功且符合结算条件的交易更新订阅，最终状态请查订单和订阅。当前公网测试站未接入这两个官方商户通道。

### 文件权限和审计

- 文件权限值为 `deny`、`preview`、`download`、`qa`。每次批量最多 500 个文件与用户组合。授权对象为普通员工或商用客户，管理员按角色和部门确定权限。
- `preview` 只允许当前启用版本的 `/api/page` 与 `/api/video` 带水印视图。普通检索仅返回定位信息。`/api/preview` 是兼容的结构化原文接口，与版本、对比和完整元数据一样需要原文权限。API 凭据还须包含 download 及相应路由范围。
- `qa` 只可通过 `/api/ask` 获取概括和引用定位。`/api/compose` 和报告取材不使用仅预览或仅问答文件。异步结果在读取时复核授权与来源修订。
- 主账户请求 `GET /api/audit-export?format=csv&all=1` 可获取带 UTF-8 BOM 的完整 CSV。JSON 分页使用 `after` 和 `limit`，每次至多 5000 行。后续请求将首次响应的 `through` 原值传回，并以 `next_cursor` 作为新的 `after`，防止导出过程中的新请求延长结果集。返回空行集或游标达到上界即可停止。

## 对接示例

先通过商用测试账号开通只读范围，并使环境变量从受控位置读取凭据。本例向当前域发起检索。

```bash
curl --fail-with-body "$AN_SHE_API/api/search" \
  -H "Authorization: Bearer $AN_SHE_API_TOKEN" \
  -H 'Content-Type: application/json' \
  --data '{"query":"工贸企业重大事故隐患判定标准","filters":{"classification":"public_regulation"}}'
```

检索响应从 `results` 读取候选。同步问答传 `{"query":"…"}`，返回 `paragraphs`、`missing`、`sources`、`validity_warnings`。`paragraphs[].evidence_ids` 对应 `sources[].id`，引用包含文件、位置、所属库及可核对条款。异步问答传 `"async":true`，拿到任务 ID 后在 `GET /api/jobs` 查状态，完成后从 `GET /api/job-result?id=...` 的 `documents` 读取结果。下架、修订或授权取消后，应重新核对任务结果能否读取。

报告接口的无会话访问返回 401。服务错误处理中应保留 HTTP 状态、任务 ID 与业务错误文本，避免将凭据、个人信息或文档原文写入客户对接日志。

## 组合检索和预览复核

`POST /api/search` 每次最多返回 20 条，匹配和排序均在本账号有权检索的资料中进行。以下请求不调用问答模型。

```json
{
  "query": "重大事故隐患",
  "limit": 20,
  "filters": {
    "classification": "public_regulation",
    "filename": "工贸",
    "extension": "docx",
    "industry": "工贸",
    "match": "phrase"
  }
}
```

- `hybrid` 为智能检索，`phrase` 为完整短语，`all` 要求同一片段包含全部以空格分隔的词。全文模式先统一全半角、大小写和空白。分类包含后代分类。
- `/api/preview-status` 和 `/api/reading-guide` 需 preview 范围。读取法规原文还要求可下载及 download 范围。预览专用结果仅含文件和定位等必要信息，问答专用资料不会出现在全文检索结果里。
- `POST /api/offboard` 传入 `{"id":"员工编号"}`。该接口及 `GET /api/updates` 使用 API 密钥时要求 manage 范围，并继续核对管理角色和部门。离职回收只适用于内部域。
- 正文读取触发限频返回 HTTP 429，按 Retry-After 提示等待再重试。预览复核被拒绝时应关闭原件，停止播放并释放预览地址。

## 综合平台任务与安全中心

同源登录会话由综合网关校验，账号域与个人项目目录只从会话推导。下表的项目和文件编号分别为 24 位与 16 位小写十六进制。

| 方法与路径 | 访问范围和内容 |
| --- | --- |
| GET /api/platform/security-center | 仅主管理员。返回 storage、allowed、grants、events、tests、timestamp。本机联合模式或已部署只读汇总任务的内部主管理员可查看商用库计数。日志、权限仅本域。 |
| GET /api/platform/project-center | 当前账号活动项目中的文件、任务与历史生成版本。共享库任务由 /workspace/library/api/jobs?offset=0 以每页 100 条补充。 |
| POST /api/platform/project-file/{pid}/{fid}/video-match | 当前项目视频中文关键词匹配，正文 query，返回 matches |
| GET /api/platform/project-file/{pid}/{fid}/frame-text | page 从 1 开始，对当前项目视频按秒补查画面文字 |
| GET /api/platform/project-file/{pid}/{fid}/preview | 当前项目视频的解析明细，返回 video、blocks、revision。preview-status 供预览期间检查权限。 |
| GET /api/platform/project-file/{pid}/{fid}/page?page=1 | 带水印的 JPEG 帧，页码为整秒加 1。video?offset=0&seconds=15 返回带水印 MP4，时长选 15 或 120 秒。 |
| POST /api/platform/project-file/{pid}/{fid}/share | 仅内部管理员。JSON 提交 sha256，服务端核对文件、账号和部门，强制内部分类。成功返回 id 和 status，重复时 duplicate 为 true。 |
| GET /api/projects/{pid}/qa-status | 读取当前项目问答进度及结果。仅项目问答使用，发起时向 knowledge-qa 提交 scope=project 和 question，选择模型可加 model_id。 |

## 商用 API 客户快速开始

使用服务方提供的商用 API 根地址。请勿使用浏览器工作台地址。客户在「账号设置」创建密钥，只勾选所需权限。密钥仅在创建时显示一次，有效期不超过 366 天。

在解压后的项目根目录执行以下命令。替换示例域名，提示时输入密钥。macOS 可把 python 换成 python3。自动化部署可通过密钥管理服务注入 ANSHE_API_KEY。

~~~sh
python tools/customer_api.py https://api.example.com me
python tools/customer_api.py https://api.example.com documents
python tools/customer_api.py https://api.example.com search "有限空间"
python tools/customer_api.py https://api.example.com ask "已收录资料中有哪些监护要求？请列出出处。"
~~~

| 操作 | 所需权限 | 返回或限制 |
| --- | --- | --- |
| me | 有效密钥 | 当前身份 |
| documents | documents | 可见文件目录 |
| search | search | results 返回匹配资料，mode 指示检索方式，warning 提示降级原因 |
| ask | ask | 需有效订阅及内网模型 |
| 预览与下载 | preview、download 分别授权 | 仍需文件权限，下载原件需开通订阅 |

manage 仅主管理员可用。密钥到期、撤销或账号停用时可能返回 HTTP 403「账号无效、已禁用或已到期」。请核对期限及账号状态，必要时新建密钥并更新调用方。HTTP 403「API凭据不包含此操作范围」表示缺少权限。HTTP 402 表示需开通订阅。HTTP 429 表示请求频繁，请暂停重试。

## 综合平台商用客户接入

使用订阅账号进入「账号设置」，创建有截止时间的 API 密钥。只勾选业务所需权限，密钥保存在客户自己的密钥管理工具中。综合平台为这类调用提供单独的地址。示例程序在未设置环境变量时会隐藏输入。

```sh
python tools/customer_api.py https://report.lijie.website/commercial/v1 me
python tools/customer_api.py https://report.lijie.website/commercial/v1 documents
python tools/customer_api.py https://report.lijie.website/commercial/v1 search "有限空间"
python tools/customer_api.py https://report.lijie.website/commercial/v1 ask "有限空间作业相关条款的适用范围是什么？"
```

| 在根地址后追加的路径 | 请求方法 | 密钥范围 |
|---|---|---|
| /api/me | GET | 当前客户账号 |
| /api/documents、/api/categories | GET | documents |
| /api/search | POST | search |
| /api/ask、/api/compose、/api/cancel-job | POST | ask |
| /api/jobs、/api/job-result | GET | ask |
| /api/preview、/api/page、/api/preview-status、/api/reading-guide | GET | preview，并核对文件授权 |
| /api/download | GET | download 和下载授权 |

请求头使用 `Authorization: Bearer <API密钥>`。请勿在地址栏附带密钥。仅接受商用客户账号密钥，账号、文件、套餐及额度继续由商用库校验。浏览器 Cookie 不参与客户接口认证。密钥格式缺失返回 401，需有效订阅时返回 402，密钥到期、撤销、权限不足等返回 403，未开放的路径或方法返回 404，超出频率返回 429。服务端在「审计记录」留存 API 请求日志。客户接口不提供用户管理、项目或订单操作。

## 本人改密和邮箱找回

以下路径对应综合平台。已登录操作使用本人会话，独立资料库去掉前缀 /workspace/library 并使用该域的登录凭据。API 密钥无权调用这些账号接口。按当前会话所属的账号域校验发信设置权限、邮箱绑定、验证码与密码。共用发件邮箱时两域仍独立管理账号与会话。POST 请求为同源 JSON 对象，邮箱及验证码仅通过请求体提交。

| 方法与路径 | 请求字段及返回 |
| --- | --- |
| GET /workspace/library/api/recovery/info | 返回 `configured`、`email_masked` 和 `has_password`。`configured` 包括可用的共用发信配置，送达须另验。`email_masked` 指当前账号已绑定的收件邮箱。 |
| POST /workspace/library/api/password | 本人提交 username、current_password、password。凭证首次设置无旧密码。管理员重设其他授权账号时指定 user_id。成功返回 ok 和 login_required。 |
| GET /workspace/library/api/recovery/sender | 仅本域主管理员。返回发信方式 `mode`、脱敏发件地址 `masked` 及适用的共用状态标志，见下表。 |
| POST /workspace/library/api/recovery/sender | 仅本域主管理员。提交 `operation=configure`、`email`、`authorization`、`current_password`。固定向指定的 QQ 发件邮箱本身发送测试信。投递请求获接受后加密保存，返回 `ok`。停用仅提交 `operation=remove` 和 `current_password`，保留用户验证邮箱。`environment`、`shared` 和 `shared_unavailable` 模式不接受本接口的配置或停用操作。 |
| POST /workspace/library/api/recovery/bind-request | 提交 email 和 current_password。校验本人密码后发送绑定码。 |
| POST /workspace/library/api/recovery/bind-confirm | 提交 email 和 code。成功后返回 ok，绑定或更换本人邮箱。 |
| POST /workspace/library/api/recovery/change-request | 本人登录后仅提交 `email`，必须匹配本账号已验证的完整地址。申请修改登录密码验证码，成功返回 `ok`。 |
| POST /workspace/library/api/recovery/change-confirm | 仅提交 `email`、`code`、`password`。无需当前密码，不接受指定登录名或用户编号。新密码 6 至 256 位，不能全为空白或与登录名相同。成功返回 `ok`，登录名与绑定邮箱保留，同一账号全部旧登录会话失效。 |
| POST /api/recovery/request?realm=internal | 无需登录。提交 realm、username、email。订阅账号将查询参数与正文的 realm 同时改为 commercial。服务可用时，对格式正确的申请统一返回 ok，账号匹配后异步投递。 |
| POST /api/recovery/reset?realm=internal | 提交 realm、username、email、code、password。域选择规则同上。重置成功返回 ok，随后需要重新登录。 |

### 发件邮箱状态

| `mode` | 管理端含义 |
| --- | --- |
| `environment` | 当前服务由 SMTP 环境变量管理。 |
| `qq` | 当前域已单独设置 QQ 发件邮箱。 |
| `shared` | 订阅端使用共用发件邮箱，设置页只读。 |
| `shared_unavailable` | 订阅端已启用共用通道，当前无法使用。请核对内部发件服务及通道。 |
| `none` | 未配置发件服务。 |
| `error` | 本域发件配置读取失败。 |

- `publishes_shared=true` 表示内部端向订阅端提供共用通道。更换或停用发件邮箱会影响依赖该通道的用户。
- `fallback_shared=true` 仅在订阅端已有独立 QQ 发件配置且已启用共用通道时出现。移除独立配置后将改用共用通道，此标志不代表通道当前可用。
- 订阅端优先使用本端 SMTP 环境配置，其次为本端已保存的 QQ 发件配置。在 `shared` 和 `shared_unavailable` 模式下，`masked` 为空字符串，订阅端接口不返回内部发件地址或授权码。投递时，本机专用邮件通道接收收件地址、操作用途和验证码，按固定订阅邮件模板发信。

### 验证码与错误处理

独立资料库可以省略 realm，若传入则必须属于本域。code 为 8 位数字字符串，需保留开头的 0。验证码 10 分钟内有效，只能使用一次。邮箱改密与登录页找回共用同一账号的 60 秒发送间隔，重新申请后仅最新验证码可用。绑定邮箱、登录后修改密码、登录页找回密码的验证码不能互换。改密或找回成功后，客户端须重新登录。

参数有误或验证码失效返回 400，身份校验失败返回 401 或 403，请求过频可返回 429，未配置发信服务返回 503。错误说明在 error 字段。验证码、密码和授权码不得记入客户端日志。
