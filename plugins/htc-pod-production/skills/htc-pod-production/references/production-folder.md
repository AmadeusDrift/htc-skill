# 生产目录与交接

## 固定商品目录

新商品以团队共享区的「文件夹示例」为准。用产品名建立商品目录，保留下列输入结构。空白示例用于复制目录，开工前按实际产品补齐资料、上架表模板和本批印花。

```text
商品目录/
├─ 产品资料/
│  ├─ 产品图片/         实物正面、侧面、细节及其他参考
│  └─ 产品信息.md       上架表和产品图片之外的补充信息
├─ 上架表模板/          原始类目表，已填一条可售数据或完整的一组父子数据
└─ 印花/                本批原图，父子体按实际售卖关系分组
```

新批结果由 Codex 另外建立在同一商品目录的 `批次结果/` 下。既有商品可沿用已明确的实际输入路径，开工时登记对应关系。

## 工作区资料怎么用

只在已识别的商品目录中找资料。优先用固定目录，也可用用户已明确指定的文件。先把找到的实际绝对路径、用途、适用规格与已核实事实登记到同一份批次记录，开工指令里的本批更正也一起登记。按各角色需要传递资料，避免两边重复盘点。

| 资料 | 怎么用 |
| --- | --- |
| `上架表模板/` 里的源 `.xlsx` 或 `.xlsm` | 优先识别适用模板、单品或父子体、规格、有效样板行以及本批首 SKU。按机器属性读表，已有值照录。临时文件、草稿及旧批次正式表均排除。 |
| `产品资料/产品信息.md` 和该商品的规格资料 | 模板不可用或字段缺失时，补齐产品结构、可售规格、印花限制等已知事实。图片与文案共用这些事实。 |
| `产品资料/产品图片/` | 区分实拍和视觉参考。用实拍核对外观、颜色、结构与可见细节，供轮播和 PSD 使用。精确尺寸、重量、材质成分及实际印制边界从有依据的资料取得。 |
| `印花/` | 用作换花原稿及识图命名来源，按已确定的印花与规格对应关系登记。 |
| 本批已确认的轮播、PSD、SKU 映射和文案 | 续跑时按已登记的版本、路径和适用范围复用。 |

图像对话从本批记录取商品事实、产品图片、可印范围或限制及代表性印花，再启动本机通用 POD。上架对话从同一记录取样板路径、有效商品行、首 SKU 来源和印花分组，启动命名与预填。每个缺项只影响相关工作，能用的资料先用。


本批首 SKU 按上架工作流的 `references/structured-input.md` 解析并登记来源。用户在本批上架表已填可用首 SKU 时直接采用。空白或暂不能确定首号只挂起正式编号，图片分支和其他已就绪工作照常启动。

上架草稿按 `htc-listing-workflow` 的 `references/listing-template.md` 填写：商品本体尺寸默认英寸、净重默认磅，换算后保留两位小数。售卖行的运输包装长度一律为 0.01 英寸，原填 0.1 也改为 0.01。包装宽、高空白各默认 0.01 英寸，空白包装重量默认 0.1 磅，其他已有值沿用样板。仅对 Codex 补填的下拉和多选字段使用实际合法选项及模板格式，按写入清单校验。无法确认事实或选项时只挂起受影响的字段。

## 新版轮播接入

调用本机 HTC 通用 POD 时，沿用本批记录里的已核实商品事实，传入产品实拍和视觉参考的实际路径、颜色规格及其印花对应关系、可印范围或限制、目标市场和语言，以及本批明确的图位和文字要求。已有对应规格的确认资料直接复用。图像对话按通用 POD 自行从这些资料提炼核心卖点，关联能拍清卖点的结构、动作、材质或其他画面证据。证据不足的字段单独记录，先做能确认的图位。

1. **一份方案贯穿生图和验收。** 逐图记录买家问题、卖点及来源、镜头、画面证据、正式文字和印花实例，作为提示词和成图复查的同一份依据。说明图的主副标题、留白、商品明度及接触阴影按通用 POD 执行。
2. **视觉样张直接用实际图位。** 新做或整体改版且有叠字说明图时，任选一张实际说明图先定字体层级、商品与印花的分量和明度。Codex 自查通过后复用这张图，并把同套视觉规则带到其余适用图位。继续做整套的同时，上架对话照常识图、命名和预填。
3. **首套一起发审。** 发审前用通用 POD 的逐图验收规则检查实际导出。有问题就修对应图位。登记合格首套的图位顺序、方案版本、审核路径和文案版本，供后续 PSD 和套图复用。文案仍在自查定稿后立即交接。只有新做或改版的完整首套发审时需要等人工反馈。

## 批次输出目录和写入权限

原样板和资料只读。技术批次位置、角色 ID、工作台请求和写入锁以 start_batch 返回为准。图像、套图、上架角色在各自技术目录保存冻结证据和草稿。

商品目录 / 01_上架表 放各批最新正式工作簿。商品目录 / 年月日第N批 下，第一工作流成果、SKU命名、产品命名、图片命名、其他相关资料各自独立。旧版与草稿归入其他相关资料。通过 listing_finished 发布并由 production_finalized 实际归集，向运营直接发送正式文件链接。

## 阶段的输入与完成状态

| 阶段 | 必要条件 | 可复用结果 |
|---|---|---|
| 商品事实及轮播文案 | 可识别的产品、规格及事实依据 | 商品事实来源、适用变体、标题模板、五点、描述及版本 |
| 盘点与识图 | 可用印花路径，能判断哪些是本批原图 | 原始路径和 SHA-256、分组、候选图案关键词 |
| SKU 分配及 SKU 命名图片 | 本批明确首号、商品模式、父子关系及后缀已确认，已检查可访问的 SKU 碰撞 | 冻结的 SKU、原图、哈希、父 SKU 及对应副本 |
| 关键词命名图片 | 本批原图已识别，有符合命名规则的关键词 | 即时写出 `上架交付/02_关键词命名图片/`，登记实际路径 |
| 最终平台标题 | 定稿模板含 `{关键词}`，完整标题扫描和修订通过 | 写入最终标题及文案记录，沿用两套已交付的命名图片路径 |
| PSD 可投入套图 | 新建或修订轮播完成原流程的用户审核或明确委托审核，并通过真实换图验收；复用同版 PSD 时沿用适用的审核证据 | PSD 实际绝对路径、SHA-256、有效场景和平台图位顺序、适配和方向设置、审核依据及验收状态 |
| 上架表草稿 | 可识别的原始样板、对应行角色与 SKU | 保留原格式的工作簿版本，先写已确认字段并标记待补列、SKU 和图位 |
| 正式上架表 | 重开校验通过，工作簿结构及补填值有效，无明确必填缺失 | 按 SKU 范围、品名和交付日期命名的上架表 |

本批根目录保留一份 `批次记录.json`（历史批次可沿用已登记的等价记录），给每个阶段记录状态、产物路径和具体待补项。首次读取时登记实际资料来源、首 SKU 和上架样板组，后续复用。待补重量等上架字段独立标记，标题尚在生成时先推进识图、分组和条件齐全的 SKU 工作。收悉补充信息后更新同一批记录。只作示例或历史复用的 SKU 不当作本批起号。

## 首次注册与连接自检

1. 在本机首次启动总调度时先检查 `codex mcp get taotu --json`。仅将明确的「找不到服务器 taotu」视为未注册。配置读取错误或 CLI 不可用时查明原因。已有可用的入口直接复用；有自定义 `--data-root` 时沿用实际配置。发现同名入口指向其他安装或配置目录时先核对，禁止覆盖仍在使用的配置。
2. 明确未注册时先找工作台 1.1.0 或兼容后续版本。安装版读取当前用户安装器的 `InstallLocation` 和 `DisplayVersion`。使用已确认的便携版时，把 `$taotuApp` 指向它的 `resources\app` 绝对路径，并读取其中的 `package.json` 核对版本。检查内置 Python 和 MCP 脚本均存在后，直接为当前用户注册。

   ```powershell
   $install = Get-ItemProperty -LiteralPath 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\YuntuMockupWorkbench'
   $taotuApp = Join-Path $install.InstallLocation 'resources\app'
   $taotuPython = Join-Path $taotuApp 'python\runtime\python.exe'
   $taotuEntry = Join-Path $taotuApp 'workbench\mcp_stdio.py'
   if (-not (Test-Path -LiteralPath $taotuPython -PathType Leaf) -or
       -not (Test-Path -LiteralPath $taotuEntry -PathType Leaf)) {
       throw '工作台缺少内置 MCP 运行环境'
   }
   codex mcp add taotu -- $taotuPython -I -B $taotuEntry
   if ($LASTEXITCODE -ne 0) { throw '工作台 MCP 注册失败' }
   codex mcp get taotu --json
   ```

   工作台明确使用独立数据目录时，在注册命令末尾追加 `--data-root` 和与工作台一致的绝对目录。注册失败时记录原因，不反复提交同一注册命令。缺少兼容工作台时提示升级到稳定版；其他已就绪阶段继续。
3. 注册成功或发现已有入口后，实际调用 `get_capabilities`。该查询可按需启动后台。核对 `workbench_version`、`api_version`、`data_root` 和 `tools`。新批至少需要 `plan_batch`、`submit_batch` 和 `get_batch`。当前聊天尚未加载新注册的工具时，新开或重载已授权的执行会话后再验；无法重载时说明注册已完成、连通性待验证，当前阶段继续做资料和草稿。禁止仅凭 `mcp get` 成功就标为可套图。
4. 成功后在本批登记版本与配置目录。后续本批含套图、查询批次或断线恢复时重查能力，确保读取同一工作台配置。正式出图仍先走批次预检。

### 备用云图工作台 yuntu

1. 首次执行云图批次时检查 `codex mcp get yuntu --json`。已注册时沿用当前安装、自定义启动参数和 `--data-root`，直接做连接自检。仅在 CLI 明确返回「找不到服务器 yuntu」时进入注册步骤。配置读取错误或同名入口归属不清时先查原配置。
2. 明确未注册时，从当前用户已确认的云图安装目录取文件。自定义安装优先用该机「云图工作台」卸载记录的 `InstallLocation` 或已核实的实际路径。以下示例使用默认目录，自定义安装时把第一行替换为该绝对目录。在真实用户环境核对产品名、1.5.2 或更高版本以及两个内置脚本，随后直接注册。

   ```powershell
   $yuntuDir = Join-Path $env:LOCALAPPDATA 'Programs/yuntu-workbench'
   $yuntuExe = Join-Path $yuntuDir '云图工作台.exe'
   $yuntuEntry = Join-Path $yuntuDir 'resources/mcp/server.cjs'
   $yuntuTransfer = Join-Path $yuntuDir 'resources/mcp/transfer.cjs'
   $yuntuVersion = (Get-Item -LiteralPath $yuntuExe -ErrorAction Stop).VersionInfo
   if ($yuntuVersion.ProductName -ne '云图工作台' -or [version]$yuntuVersion.ProductVersion -lt [version]'1.5.2' -or
       -not (Test-Path -LiteralPath $yuntuEntry -PathType Leaf) -or
       -not (Test-Path -LiteralPath $yuntuTransfer -PathType Leaf)) {
       throw '备用云图需要 1.5.2 或更高版本及完整 MCP 文件'
   }
   codex mcp add yuntu --env ELECTRON_RUN_AS_NODE=1 -- $yuntuExe $yuntuEntry
   if ($LASTEXITCODE -ne 0) { throw '备用云图 MCP 注册失败' }
   codex mcp get yuntu --json
   ```

3. 实际调用 `yuntu.get_capabilities({})`。新注册的工具尚未载入当前会话时，在重载或新开的已授权执行会话中验证。登记 `workbench_version`、`data_root`、`account_scope` 和工具列表，核对 PSD 账号和组、`submit_upload`、`get_upload`、`control_upload` 以及 `service.reachable`、`service.upload_available`。缺少兼容安装、连接或上传许可时，记录备用通道的具体状态，原 `taotu` 继续边套边传。备用提交条件见[备用云图接管](yuntu-handoff.md)。

## 调用套图工作台 MCP

1. 使用已通过自检的连接。用 `list_templates` 按实际 PSD 路径和哈希查找既有 `template_id`。需要导入时调用 `import_templates`，参数 `paths` 为实际绝对路径列表。返回 `task_id` 时用 `get_operation` 的 `operation_id` 查询，直接返回已导入数量时接着查询模板。用 `get_template` 核对场景和兼容性。出现兼容问题时记录具体图位，继续其他已具备条件的阶段。
2. 在本批 `套图交付/` 下保存工作台的 JSON 清单并登记路径。`templates` 每项包含 `template_id`、`sha256` 和 `scenes`，把 `get_template` 返回的场景 `id` 写作 `scene_id`，另填经确认的平台 `slot`。提交前登记本批已审轮播版本及每个审核图位对应的 `scene_id`、`slot` 与目标工作簿实际图片字段。列按机器属性和重复字段序号识别，保留对应坐标。图序有改动就同步同一份映射，不分别按文件名、图组顺序或列位置猜测。`artworks` 每项包含 `path`、`sha256`、业务 `sku` 和 `template_id`。同一原图在同一模板用于不同实际 SKU 时，传入各自字节一致的 SKU 命名副本，并保留共同原图来源。`export` 提供 `mode`、本地 `output`、`format` 和实际验收过的工作台 `settings`。提交前确认 `output` 为本批 `套图交付/成品图/` 的绝对路径。Photoshop 母版的 `canvas`、`alpha` 归一化策略单独保存。套图使用工作台支持并已实测的 `fit`、`orientation` 等参数；有差异的印花按适配结果分批或用已经验证的专用源。
3. 新建完整上架批次默认写入 `export.mode = cloud`、`export.format = jpg`，无需单独询问交付模式。导出时必须在 `export.settings` 显式写入 `width: 1000`、`height: 1000`、`quality: 80`、`ppi: 72`，与本批已验收的适配和方向设置合并。工作台配置中的其他尺寸或质量默认值不能覆盖这些字段。每个 SKU 提供主图图位 1，其他图位按类目样板和工作台范围核对。工作台保存 JPG 后自动上传云图。提交前核对配置和云图可用性，已提交的批次按原 ID 跟踪和恢复。`local` 仅用于明确限定本地出图的任务或恢复已有本地任务。云图不可用时记录缺项、恢复现有上传任务并继续可填字段，禁止自动改用 `local`。
4. `plan_batch` 接收 `manifest_path`。核对预计图片数、预检示例及 1000 × 1000、JPG 质量 80、72 PPI 的导出设置。通过后，cloud 批按[逐图清单与备用云图接管](yuntu-handoff.md)先持久保存完整计划明细。用 `submit_batch` 传 `plan_id` 及本次登记的 UUID `request_id`，同一提交的技术重试沿用该 ID。收到 `batch_id` 即绑定清单和原云图任务号。`control_batch` 处理该批恢复或用户控制，后续查询原 `batch_id`。
5. 轮询 `get_batch(summary_only=true)` 读取进度、`ready_to_fill`、上传状态及已确认数量。在新增出图或确认、重连、异常和定期观察时读一次实际结果并归集。明细查询有 `manifest_path` 时读取全量文件，缺全量文件时按 `offset`、`limit` 逐页保存。给上架的最终 URL 数据存到 `套图交付/`，按 `sku` 和 `slot` 回填。仅本地模式的 `ready_to_fill` 表示成图就绪，仍需实际 URL 才可写入图片链接。用原类目工作簿规则核对行角色、必填、公式和宏。严格下拉校验限定为 Codex 补填的位置。MCP 故障时按备份清单及原任务状态恢复，继续完成其他已就绪阶段。
