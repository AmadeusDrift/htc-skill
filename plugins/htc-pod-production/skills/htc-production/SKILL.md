---
name: htc-production
description: 在准备好的 HTC 商品目录启动或恢复图像和上架两个真实对话，完成轮播实套审核、排队上传、命名和正式上架表。
---

# HTC POD 生产

本入口控制双对话配对、人工审核和正式发布。只加载本包相邻的 [总调度](../htc-pod-production/SKILL.md)、[通用图像](../htc-general-pod-generator/SKILL.md)、[上架](../htc-listing-workflow/SKILL.md) 和 [PSD](../pod-psd-authoring/SKILL.md)。子流程的制作方法用同包版本；开工、权限、目录、回执与收口按本入口执行。用户明确限定范围时按该范围。

## 开工与醒目提醒

图像对话用 `start_batch(product_dir,batch_id,image_thread,host_id)`。传当前宿主的真实 threadId，host_id 可省略；同批恢复使用返回的原 ID、路径和请求。用 `set_thread_title` 将当前及上架对话设为返回的固定标题。上架对话从交接给出的 batch_dir 直接 `get_batch_state`，只执行自己的角色。每次工具返回先看 `notices`，有 `level=action` 就在当前对话顶端显示 **需要处理**、谁能处理、具体做法和提醒文件链接；继续执行本角色 `next_by_role` 中已有条件的工作。

`start_batch` 会检查本项目实际 Stop Hook。初装或更新后由设备使用者在 Codex 设置的 Hooks 或 CLI 的 /hooks 信任当前版本。调用 `check_workbench` 实测 taotu 及备用 yuntu，再按[注册规则](../htc-pod-production/references/production-folder.md#首次注册与连接自检)处理明确未注册的兼容安装。原工作台可用时照常开工。缺模板时资料放回商品的“上架样板”或“上架表模板”，原批次登记 `refresh_inputs(thread_id)`。

## 建第二个对话，直到有人接手

先在当前宿主发现 list_threads、read_thread、create_thread、send_message_to_thread 和 set_thread_title。逐项检查自己能用的工具及本用户授权。服务暂时无响应则原预约自动再查；宿主明确拒绝或没有相应工具时把具体缺项写入提示。目标对话仍在执行时先等其状态和回执；已结束而有未完成交接时，按授权发消息唤醒原对话。

1. 主对话执行 `record_batch_event` 的 `reserve_listing(image_thread)`，持久保存预约。先按宿主、项目目录、固定标题和消息中的预约号查重。标题用于寻找，预约号和批次路径用于核身。
2. 仅在宿主工具可用且当前用户已明确授权创建这个真实上架对话时调用创建。可沿用这位用户实际给出的常设授权；打包文件不代表新同事授权。先登记 `begin_listing_creation(image_thread,reservation)`，只有此次返回 changed=true 才创建一次。分发中给出两边真实 ID（已知项）、固定标题、host_id、商品目录、批次路径、预约号、原样板、角色及本包入口。新对话先处理命名和草稿。
3. 返回实际 threadId 后，用 `bind_listing(image_thread,listing_thread,reservation,id_kind="threadId",host_id,project_dir)`。排队、断开或只返回 clientThreadId 时登记 `listing_creation_unknown(image_thread,reservation,client_thread_id?)`，沿原预约查。查询仍待定就登记 `listing_lookup_pending`，继续其他工作。只有原宿主能够证实请求未创建，才登记 `listing_creation_absent(image_thread,reservation,host_id,confirmed_absent=true,evidence)` 再尝试。
4. 主对话绑定成功时立即在进度消息显示“上架对话已建，正在等开工回执”和上架标题，自动跟进。商品根会同时出现“【待接手·上架对话】”。上架对话自己登记 `listing_started(listing_thread,reservation)` 后，提示自动撤下。若它先于主对话就绪，可一并传入 host_id、project_dir 和 id_kind="threadId" 领取原预约。只有开工回执能确认接手。
5. 无创建工具、实际授权或权限时，立即登记 `pairing_issue(thread_id,action="create_listing",kind,detail,owner,remedy,impact)`。kind 选 permission_denied、authorization_missing 或 tool_missing。无发消息权限时 action 用对应的 notify_start、notify_copy、notify_cloud 等。运营看到的提示须明确：已有对话就点开原对话复制接手指令；没有对话且本人无创建权限，就把商品根的 **【需处理·对话权限或接手】** 提示交给项目管理员或有权限同事。临时服务连接或结果未知走原预约等待。
6. 每个 notify_* 看 handoffs 的目标和 token，核对是否已收到回执或有在途消息。先 `wake_attempt(thread_id,kind,token,target_thread)`；仅新获发送机会且有授权时调用宿主唤醒原对话。登记 `wake_result` 同字段及 result=sent、unknown 或 unavailable。通知正文包含批次绝对路径、发件和收件角色、token、文件路径及 SHA-256。外部权限恢复后 `resolve_issue(thread_id,action)`。同一交接重发时沿用 token。消息权限与创建权限分开核对。

## 首套审核和并行上架

上架对话临时结束时优先唤醒原对话。确需换人时，由原上架对话主动登记 release_listing(thread_id,old_listing_thread,reservation)，或由主对话提供同宿主已归档的原对话证据。使用返回的新预约接手同一批，原 SKU、草稿和工作台请求继续沿用。

- 图像角色按[首套细则](references/gallery-quality.md)登记 gallery_plan(image_thread,version,plan) 和 gallery(image_thread,version,overview,review)，包含所有实售规格、各自完整图位和真实四类实套。将工具返回的 gallery.review.display_paths 每张图片单独一行用 Markdown 图片语法发到图像对话。实际发送后 gallery_review_sent(image_thread,version) 会查该对话本地记录。用户明确通过当前版本，立即 approve_gallery(image_thread,version,approval=用户原话)。用户要求改图时提交更高版本。会话记录写入稍迟由系统重读。
- 定稿文案按[交接格式](../htc-pod-production/references/listing-copy-handoff.md)在本批落盘后，图像角色登记 copy_published(image_thread,copy)，上架角色读到后登记 copy_received(thread_id,sha256)。登记草稿 listing_draft_ready(listing_thread,workbook)。产品、标题、五点、描述、命名和字段由 Codex 自查。
- 上架角色从 state.template 的工作表、有效行、首 SKU、父子关系与机读图片列出发，登记 sku_mapping(listing_thread,mapping)。JSON 顶层 items；每行 sku、slot、variant、template_key 和 scene_key（有真实 template_id、scene_id 可直接用）、source_path、source_sha256、sheet、cell，按需 parent_sku、role、keyword 和 group_id。图片命名使用同包上架 Skill 的 scripts/name_artwork.py 先筛再写，命中 Jeep 等避用词由上架对话立即按图改名并复扫。SKU 和图片命名写实际副本，产品命名保留实际成果。可在 mapping.delivery_files 按五个业务目录名列出本批文件，每项 path、sha256、可选 name。图像角色验收后登记 mapping_received(thread_id,sha256)。
- 首套审核通过后制作 PSD。遵守同机 Photoshop 原生互斥锁。逐图和逐实例核实印区形状、透视、遮挡、灰层、满版、网格和透明原生实换。调用 capture_workbench_trial(batch_dir,template_id,source)，按原操作返回的任务号续查；完整截图交 Codex 目检。登记 psd_verified(image_thread,version,templates)，逐个列 template_key、template_id、variants、psd、review、workbench_trial。出现问题由图像对话返修重试。

## 云图、正式表与收口

提交返回 recovery_wait 时用 wait_batch_progress(batch_dir,"submit_workbench",thread_id) 等到本次退避结束，再用原 manifest 提交。试导等待时按返回的任务号间隔查询，继续其他已就绪的工作。

- 用 submit_workbench_batch 提交同批实际场景和源图清单，默认边套边传 JPG 1000×1000、质量 80、72 PPI。用 wait_batch_progress(batch_dir,action,thread_id) 跟进本角色队列、对方回执及接手。超时、排队、PS 占用和部分上传失败自动重试原请求；回执未知先查原任务。需要备用云图时先核对已停原传输、成品和上传授权。
- 上架对话看到 receive_cloud 时读取本批 cloud 并登记 cloud_received(thread_id,sha256)。收到定稿和全量云图后 listing_finished(listing_thread,manifest_sha256,applied_count) 会用冻结样板、草稿和对应 SKU 图位实际生成、重开并校验正式表。可选 workbook 指本批已登记草稿。每个适用售卖行包装长度统一为 0.01 英寸，原填 0.1 也改；包装重量空值默认 0.1 磅，其他已有商品数据按样板继承。
- 正式上架表重开核对后，插件在同一目录生成库存补充 CSV。按正式表中的可售子 SKU 或独立 SKU 各写一行，依次为 `Default`、SKU、`5`、`GOOD` 和两个空日期字段。父 SKU 无库存行。
- 图像对话收到 finish_cleanup 就 production_finalized(image_thread)，核对已整理清单。给运营直接发正式上架表 `listing_final.path` 和库存补充表 `listing_final.inventory.path` 的可点击链接。两份表放在商品根“01_上架表”。其余打开“年月日第N批”即分别看到第一工作流成果、SKU命名、产品命名、图片命名、其他相关资料。批次结果目录用于技术恢复。
- 若确有外部缺项，continuation_blocked(thread_id,action,kind,detail,owner,remedy,impact) 记录当前阶段的 missing_material 或 dependency_missing、影响的 SKU/字段和责任人。解决后恢复该阶段。pause_batch 只用于用户要求暂停；恢复用 resume_batch(thread_id,action?)。每次只跟进本角色的下一步。首套发审后才等人审核。Codex 关闭后已提交的工作台任务按原系统运行，再打开任一已绑定对话并恢复原批次即可接续。

