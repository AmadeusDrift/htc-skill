# 备用云图接管

图像对话持有本批上传权，维护 `套图交付/云图接管清单.json`。调度方在 `批次记录.json` 保存当前上传方及关联任务号，上架对话读取图像对话发布的最终清单。完整上架从工作台 `cloud` 边套边传启动。仅本地出图任务沿用本地模式。

## 预检及首次提交

1. 同批原 `taotu.get_capabilities({})`、`taotu.plan_batch({manifest_path})` 返回后，将两个工具的实际 JSON 对象保存在本批 `套图交付/`。同时先自检备用 `yuntu.get_capabilities({})`。备用服务未连接时继续原套图和上传，在批次记录保留具体状态。
2. 图像对话使用本 Skill 的 [yuntu_handoff.py](../scripts/yuntu_handoff.py)。下列 PowerShell 变量代入已登记的批次根目录、当前 Skill、原工作台 MCP 脚本目录及实际响应路径。`--cloud-config` 指原工作台的公开服务配置。只保存这些 JSON 的业务字段，勿记录令牌、设备凭据或签名上传地址。

   ```powershell
   $helper = Join-Path $podSkill 'scripts/yuntu_handoff.py'
   $config = Join-Path $taotuScriptDir 'cloud-runtime/server.json'
   python -X utf8 -B $helper $batchDir prepare --capabilities $taotuCapabilities --preflight $taotuPlan --cloud-config $config --request-id $taotuRequestId
   ```

   `prepare` 按原实例 `data_root/automation-plans/<plan_id>.json` 的全量显式映射写入 SKU、平台图位、场景、模板和 `expected_relative_path`。预检的 `examples` 只覆盖前几项。一个 SKU 的图位可以是 1、4、7。脚本同时生成并持久保存独立的备用 UUID `request_id`。预检时 `batch_id` 为空，状态为 `observing`。若仅备用工具或计划明细读取暂不可用，先保存已核对的原提交清单、预检回执、SKU 与图位映射；正常提交后立即用全量或分页结果留存带批次号的原始明细，再补建接管清单。目录、图数或图位实际冲突时先修正本批映射。
3. 按原提交号调用 `taotu.submit_batch({plan_id,request_id})`，收到原 `batch_id` 后立即绑定。响应遗失时先按原提交号找回同一批再绑定。

   ```powershell
   python -X utf8 -B $helper $batchDir bind --batch-id $taotuBatchId
   python -X utf8 -B $helper $batchDir refresh
   ```

   `bind` 检查工作台队列持久化的计划、提交号、输出目录和云图账号，保存实际的原上传 `source_export_id`。图像对话将清单路径与两个任务号报告调度方。旧批可按原 `plan_id`、`request_id`、`batch_id` 和预检结果补建，再读取同批明细。原计划格式不可读时，保留已知图位映射及带批次号的明细，继续原任务，待取得可核实的完整清单后补建。

## 部分出图就保存回执

观察由 `taotu.get_batch({batch_id,summary_only:true})` 驱动。绑定时、首次出图、渲染数或确认数增加、错误或暂停、重连以及渲染完成时执行 `refresh`。持续有进展的大批量可合并相邻观察，每 30–60 秒至少归集一次。排队期间按已有有界间隔观察。当前对话退出前保存已有进度。

`refresh` 连接已核实的原本机实例，使用与 MCP 相同的只读 `get_batch` 入口，按每页 200 项拉取明细。原实例返回同批全量文件时优先读全量。脚本按 SKU 和真实平台图位核对预检，再原子保存每页的 `local_path`、成品 SHA-256 和该哈希已获确认的云图 URL。实际 `relative_path` 相对本批 `成品图/`，可含工作台新建的模板和运行目录。早期资料中的 `null` 允许重放，保留先前已确认的进展。

能用 MCP、无法连接本机查询入口时，保存 `get_batch({batch_id,summary_only:false,offset,limit:200})` 的各页实际 JSON，对每页执行 `python -X utf8 -B $helper $batchDir merge --page $pagePath`。使用返回的 `offset` 加本页实得行数继续到 `total`，下次从第 0 页重读能取得先前行的新进度。若有 `manifest_path`，也可对该批完整结果执行一次 `merge`。保存带 `batch_id` 和 `image_count` 的结果对象。摘要中的已确认数量仅用于提示继续取数。

## 识别故障及转交上传权

- 排队、渲染、正常上传、重试定时器等待及制作链接表期间，原工作台继续持有上传权。任一方收到用户暂停或停止的要求时，保存本批暂停状态。接管前执行 `python -X utf8 -B $helper $batchDir pause`，按用户要求暂停原任务。明确继续后执行 `resume` 并恢复原任务。来源不明的暂停同样保留。
- 上传报错时先查询原 `batch_id` 和 `source_export_id`。在既有权限内使用 `taotu.control_batch({batch_id,action:"retry"})` 或原工作台适用的同批恢复入口，跟到实际结果。原响应遗失时先核实原任务状态。MCP 断联先重连原实例或核实其退出。保留同批恢复动作、实际错误，以及用户暂停记录和本批云图授权的来源。
- 确认原上传恢复失败后，在 `套图交付/` 落一份恢复结果。JSON 包含 `batch_id`、`export_id`、`action`（`retry` 或 `reconnect`）、`outcome`（`failed` 或 `unavailable`）、`detail`（注明实际恢复动作、错误或原回执路径）、`user_paused` 和 `cloud_authorized`。后两个值按本批已登记的指令与实际授权填写。另存**本次** `yuntu.get_capabilities({})` 实际响应，核对服务可达、允许上传、账号 `mockup-psd` 和组 `mockup-carousel`。

   ```powershell
   python -X utf8 -B $helper $batchDir release --recovery $recoveryRecord --yuntu-capabilities $yuntuCapabilities
   ```

   在线时，脚本校验同批原任务渲染完毕、持久上传状态已终止且无重试定时器，并从原实例实时核对该批已离开活动及等待队列。原实例已离线时，在上述命令末尾加 `--offline`。脚本核对同批持久终止记录，并在原 Windows 机器核实原实例 PID 和本批上传子进程已退出。磁盘仍显示 `waiting/running/retrying/assembling` 时，工作台重启可能重新入队，先恢复原实例处置同批任务。孤立的断线错误、窗口关闭或某次查询超时都不构成停传凭据。

   脚本将原成品台账与上传检查点或最终回执对齐，补回上次轮询之后已确认的 URL。若本批已保存全部逐图结果，也能使用这些数据核对成品。逐张检查目录、数量、映射和实际文件的 SHA-256，复核已确认的总数与原任务的最后状态。核验通过才原子发布 `render:"done"`、实际终止状态或 `upload:"offline_confirmed"`、`handoff_state:"released"`。核验失败时保留已归集数据和对应原因，让当前角色继续其他工作。

## 提交、断线恢复与上架交接

1. `release` 返回成功后，图像对话把固定的备用 `request_id`、绝对 `manifest_path` 和转交状态登记给调度，再调用 `yuntu.submit_upload({manifest_path,request_id})`。已有 `upload_id` 时优先查询。提交回执丢失时先用 `yuntu.get_upload({request_id})` 找回已受理任务，确认尚未受理才用同一冻结清单及同一备用号重试。此后本批上传归云图工作台，原套图工作台只读。正常排队或已确认行沿用各自现有进度。
2. 调度方在原 `批次记录.json` 关联 `taotu.batch_id`、`source_export_id`、备用 `request_id` 与 `yuntu.upload_id`。图像对话以 `yuntu.get_upload({upload_id})` 有界观察，短时网络故障继续该任务。新收到的暂停要求在批次记录置为用户暂停，已取得备用上传号时调用 `yuntu.control_upload({upload_id,action:"pause"})` 并核实实际状态。用户明确继续时对同号发 `action:"resume"`。已释放上传权但尚未提交时保留冻结清单并等待用户继续。
3. 云图完成时读 `get_upload` 返回的 **`manifest_path` 和 `workbook_path`**。核对返回结果归属本批及该上传号，所有预期 SKU、具体图位和已确认 URL 齐全，链接工作簿能打开。按图像角色写入规则将两份实际产物发布到 `套图交付/`，保留两条最终路径、哈希和任务号。此处的工作簿是图片链接表。图像对话用原交接编号和版本通知配对上架对话，上架方按既有映射回填正式上架模板、核对并回执。完成这轮交接后按[完工整理与清理](production-cleanup.md)收口。
