---
name: htc-production
description: Run or resume an HTC POD product folder through paired gallery and listing chats, PSD verification, native Workbench rendering, cloud image handoff, and final workbook delivery.
---

# HTC POD 生产

用户在已准备的商品目录启动时按完整生产执行。用户明确只做其中一步时，遵守给定范围。读取插件随附的 `htc-pod-production`、图像角色的 `htc-general-pod-generator` 或上架角色的 `htc-listing-workflow`。优先读上架表模板的实际产品行、父子行和首 SKU，再读产品资料，使用实拍核对。已有模板内容照抄；仅新填的下拉字段使用原表允许的值。文案、命名与 Excel 由 Codex 自查推进。

本机使用已信任的插件 Stop Hook。生产中阶段结果用进度消息交代，完成阶段就立即读 `get_batch_state` 执行本角色后续。只有实际发出的首套轮播等待用户回复。上架角色独立工作结束且云图未到时可以交回执行权，由图像角色收到云图后自动唤醒。不要请用户发「继续」驱动阶段切换。

## 开工及对话配对

1. 用 `htc-production.start_batch` 登记商品目录、稳定批次编号和当前图像对话 ID。复用返回的已存在批次、标题和请求号。用 `check_workbench` 检查原生套图 MCP；缺少时按总调度的本机部署规则修复。工作台连接、资料补齐、轮播规划、上架预填可以并行。
2. `dispatch_listing` 时用 `record_batch_event` 写入 `reserve_listing`（`image_thread`）。只有调用返回 `changed=true` 的图像对话可执行一次新建。用户启动该完整生产后按其双对话要求直接调用宿主的创建工具，使用状态返回的标题、同商品目录、批次路径及预约编号。在新对话正文放入实际资料路径、角色、批次路径、`$htc-production` 和 `$htc-listing-workflow`。新对话只负责 SKU、命名、预填和正式上架表，启动时读取状态并调用 `listing_started`。图像对话用 `bind_listing`（`image_thread`、`listing_thread`）登记；若子对话比绑定先就绪，读取状态后重试登记。只有宿主返回实际对话 ID 才可绑定。
3. `reconcile_listing` 表示已有创建预约。通过该批预约编号和固定标题查已有对话再绑定。工具暂不可用，或创建结果未知时，继续能做的轮播和资料工作，并在工具恢复后核对原预约。上架流程发布本批 `sku_mapping`（`listing_thread`、`mapping`），使用 JSON `{"items":[{"sku":"SKU001","slot":1}]}`，行覆盖套图计划的所有 SKU 图位。预填可独立完成的内容并实际保存草稿后，登记 `listing_draft_ready`（`listing_thread`、`workbook`）。配对两边的工作目录使用同一个商品目录。

## 唯一人工审核及图像交付

1. 新建或实际改版的轮播沿用插件随附的 HTC 通用 POD，根据真实商品资料按[轮播策划和成图自查](references/gallery-quality.md)登记每张图新增的购买信息、场景、构图和画面证据，再开始完整成图。保留同场景无印花底图和印区资料供 PSD 使用。并排打开实际导出的全套图和手机缩略图，去掉重复卖点、姿态、景别和只换道具的重复场景。登记 `gallery`（`version`、`overview`、`review`）通过后，把完整无灰层轮播和实际套印效果通过进度消息发给用户，实际发出后登记 `gallery_review_sent`（`image_thread`、`version`）。用户同意当前版本时用 `approve_gallery`（`version`、`approval`）登记，同一轮立即继续 PSD。已通过的同版轮播直接续跑。
2. 制作或修复 PSD 使用插件随附的 `pod-psd-authoring`。优先复用已确认 PSD，其次使用同场景干净底图。导入只有成品轮播的图位时，逐实例做产品轮廓、可印区、遮挡及透视。不同道具、接缝、五金和前景各自处理。折边看长距离连续网格，布面看褶皱和光影，硬边看高反差满版的漏圈与越界。复杂曲面需要时使用 Photoshop 原生变形并复测。遵循原生 Photoshop 锁。
3. 原尺寸查看制作前叠图和 Photoshop 隔离实换，包括高反差满版、网格及透明印花。再从实际套图工作台导出生产所用的全部图位，核对场景、印花位置、遮挡、亮度和灰层。失败按图号和实例自动返修，重跑受影响的图位。用 `psd_verified`（`version`、`psd`、`review`、`workbench_trial`）记录。原生 `visual-review.json` 和邻近的 `evidence-index.json` 使用同一 PSD 哈希。工作台试导 JSON 使用 `{"psd_sha256":"…","gray_layers_hidden":true,"slots":{"1":{"path":"01.png","sha256":"…","status":"pass","observations":["轮廓与印花贴合"]}}}`；图片路径相对试导报告，所有产物位于本批。

## 生产、回填与收口

1. 基于同批 PSD、SKU 映射和实际 MCP 场景 ID 写工作台清单，用 `submit_workbench_batch`（`batch_dir`、`manifest`）预检并提交原生工作台。默认边套边传，JPG 1000×1000，质量 80，72 PPI。插件保存原 `plan_id`、`request_id` 和真实工作台批次 ID。恢复时始终用原请求。
2. 图像对话定稿后立即交接产品名称、标题、五点和描述，上架方按总调度回执规则收到后应用。排队和上传用 `wait_batch_progress`（`batch_dir`、`action: poll_workbench`）跟进原工作台。链接齐全后插件落盘并校验所有 SKU 图位。图像角色收到 `notify_listing_cloud` 后用当前 Codex 宿主工具唤醒已绑定的上架对话，附固定交接编号、清单路径、SHA-256 以及行数。确定通知已发送后登记 `cloud_handoff_sent`（`image_thread`、`listing_thread`、`manifest_sha256`）。恢复时先查该次交接或接收回执，避免再次唤醒同一动作。
3. 上架方收到 `apply_cloud` 时直接回填，以 `listing_finished` 记录 `listing_thread`、`workbook`、`manifest_sha256`、`applied_count`、`missing_required`，按 SKU 起止、品名和六位日期命名。仅明确的必填缺项阻挡正式表，沿用总调度的默认值和资料顺序先补齐。图像角色用 `wait_batch_progress`（`action: wait_sku_mapping` 或 `wait_listing_final`）跟进配对方的状态。完成正式表后执行 `finish_cleanup`，按已有规则整理，并登记 `production_finalized`（`image_thread`）完成批次。
4. 排队、当前没有新链接、临时超时或 Photoshop 忙均由当前角色等待或重试。只有恢复办法用尽的真实阻塞才登记 `continuation_blocked`（本角色 `thread_id`、当前 `action`、`detail`，写明具体错误、尝试和缺少的依赖），继续其他未阻塞动作。用户明确要求暂停才登记 `pause_batch`（`thread_id`）。恢复已修通的阶段时登记 `resume_batch`（`thread_id`），沿用原批次和请求号。
