# 轮播策划和成图自查

先读取 HTC 通用 POD 的图位、变体、实物保真和印花审核规则。按同款实拍、上架表和已核实的资料找出买家会在意的真实差异。优先从结构、材质、实际动作、可装物品或适用范围、尺寸比例、细节、印花表现中选本商品有依据且确实影响购买的内容。按资料取舍，避免虚构性能、配件、承重、容量、使用方式或材质。

## 生图前

每张图回答一个独立问题，并给出看得见的证据。先确定该图具体要展示的动作、部件、数量、比例或纹理，再选用合适的场景和镜头。完整新轮播至少规划三个真实不同的场景。产品位置、角度、景别、前后景、视觉重心和布光随图位目的调整。说明图、细节图或平台要求的特定画面仍按本商品要求执行。目标渠道或用户要求的白底图可以作为该图位，场景数量从其他实际使用场景计算。

例如，化妆袋如果五张图都在展示「能装小东西」，换梳妆台、健身包和行李箱还会重复。资料能支持时，可以分别展示单手拉开拉链的动作、打开包后实际放得下的物品、侧光下的加固走线、与手掌的尺寸关系、出门携带时的产品大小。用手部近景、俯拍开口、微距和有尺度参照的镜头，让每张图各有作用。这个例子按实际商品取舍。

先在批次内保存策划 JSON，再用 `record_batch_event` 登记 `gallery_plan`，传图像对话 ID、`version` 和 `plan`。完整首套使用 `scope: full`，按实际可售规格分别列出 1–7 图位。平台、用户或已批准方案明确规定其他范围时，使用 `scope: specified`，填写 `scope_basis` 和 `scope_reference`。后者含 `kind`、依据 JSON 的 `path` 和 `sha256`。依据文件保存相同的 `kind`、原文 `basis` 和各规格实际图位数组 `slots`。用户原请求使用 `user_request`，从本批图像对话核对原话。渠道要求使用 `channel_template`，已批准版本使用 `approved_revision`，两者附原始资料引用 `source: {path,sha256}` 和实际字段、页码或版本位置 `location`。

当选定范围含三个以上图位时，继续使用至少三个实际使用场景。原渠道或用户明确规定较少实景时，在同一份依据 JSON 的 `context_minimum` 按规格记录所要求的数量及其出处。

以下仅展示一个图位的记录字段，完整策划按顺序列足适用图位。

```json
{
  "version": 1,
  "scope": "full",
  "suites": [{
    "variant": "实际规格名称",
    "slots": [{
      "slot": 1,
      "scene": "实际地点及使用情境",
      "is_context_scene": true,
      "composition": "镜头、景别和主体位置",
      "lighting": "光线及主要色调",
      "buyer_question": "此图解决的购买疑问",
      "selling_point": "此图提供的具体购买理由",
      "planned_evidence": "画面里要表现的部位、动作或对照",
      "fact_source": "实拍文件、模板位置或已核实资料"
    }]
  }]
}
```

## 发审前

直接打开每张导出的实际图片，再把整套缩到手机尺寸并排看。对照策划逐张回答「遮住标题后还能看出什么」和「删掉这张会损失什么信息」。近义标题、换道具后继续重复同一动作、近似机位或产品始终摆在同一位置时，改对应的画面再重查。场景须衬托商品，图上的结构、物品、文字、颜色和印花须与真实商品一致。变体分别核对，已批准不变的图按现有审核依据复用。

用实际文件记录 `review` JSON，根字段为 `version`、`plan_sha256`、`checks` 和 `suites`。六项 `checks` 为 `scenes`、`composition`、`selling_points`、`visual_proof`、`product_fidelity`、`mobile_readable`。每套记录相同 `variant` 和完整 `slots`。每张填 `slot`、实际成图相对报告路径 `image`、`sha256`、可见印花实例数 `print_instances`、实际画面中的 `observed_evidence` 和 `verdict`。固定图填 0；主图须展示实际可替换印花。Codex 打开原图检查场景、构图、卖点、用色、产品结构、遮挡及手机下的可读性，修好对应图后标 `pass`。

### 四类实套及发审文件

每个规格在同一套底图上使用候选 PSD 或临时印花映射，实际换入透明纯文字 `text`、透明镂空图案 `cutout`、图文结合 `text_graphic`、满版印花 `full_bleed`。四种各导出全部适用图位，固定图应一致。用实际原稿和每次真实导出的文件填写该套的 `print_proof`。

- `template: {path, sha256}` 指向本批候选 PSD 或实际使用的临时映射 JSON。其他文件引用也使用这两个字段。相对路径从审核报告所在目录计算。
- `classes` 以四种印花名称为键。每种填 `artwork` 原稿引用及 `slots`。图位用字符串编号作为键，值为该级实套输出的文件引用。透明两类须保留实际透明通道。完整成图及四格统一隐藏审核灰层，通过后填 `gray_layers_hidden: true`。
- `render_receipt` 指向本次实际渲染的归档 JSON。记录 `engine`（`photoshop`、`taotu` 或 `mapped_preview`）、本次运行的 `operation_id`、`status: complete`、`template_sha256`、`prints`。其中每种印花的 `artwork_sha256` 和 `slots`（图位 → 输出 SHA-256）来自真实运行生成的输出。图像变化后重跑该项、更新回执。
- `contact_sheet: {"path":"审核图/本版四类实套.png"}` 预留本规格 2×2 四宫格文件名。在各目标目录已建好后，从插件根目录运行下面的命令。它从各套实际成图和四类实套主图生成总览与四宫格，并写回当前图哈希及拼版坐标。可重试同一版本；变更内容使用新的文件名。

```powershell
python -B -X utf8 server/gallery_quality.py <批次绝对路径> <审核报告相对批次路径> <总览相对报告路径>
```

沿用现成的排版时，报告的 `overview_panels` 按规格顺序和图位升序列出每张完整画面的像素框 `[左,上,右,下]`，`overview_sha256` 填实际总览摘要。四宫格的 `contact_sheet` 同时填写 `sha256` 和四个 `panels`，按 A/B/C/D 从左上到右下。程序解码原图、实际换印花图和拼版，检查框内像素对应当前原件。

登记 `gallery` 后逐行以图片格式嵌入返回的 `gallery.review.display_paths`。在图像对话实际发出当前整套无灰层轮播与每款实套总览后登记 `gallery_review_sent`。后续 PSD 实换、工作台试导和表格均由相应对话自查推进。

### PSD、试导与冻结图位

1. 每个模板族在 `pod_author.py prepare` 的工程 JSON 中增加 `review_artworks`，以四种印花名称映射到已审的原稿路径。脚本把这些原稿与满版、网格、透明三种技术样稿一起送进 Photoshop 的隔离换图。实换后保留 `prebuild-review.json`、`review-plan.json`、`export.json`、原生 `exports/export-report.json`、原稿、逐场景蒙版与导出图片、`evidence-index.json` 和 `visual-review.json`。在每个实例复核结果的 `checks` 中记录 `print_region_shape`、`perspective` 和 `occlusion`，均需针对该实例的实际导出核实，并写入具体 `observations`。
2. 正式 PSD 导入工作台取得真实 `template_id` 后，调用 `capture_workbench_trial(batch_dir,template_id,source)`，`source` 使用本规格一款已审印花原稿的路径。此工具用生产尺寸进行本地完整质量试导。遇 `pending`、正在执行或 `retryable` 时按原参续查。收到 `done` 后用 `receipt` 指向的实际场景图完成逐图检查。
3. 试导复核 JSON 顶层登记 `template_id`、`psd_sha256`、`gallery_review_sha256`、`native_receipt`（上一步返回的文件引用）、`gray_layers_hidden: true` 和 `slots`。每个图位填 `scene`（PSD 内的场景编号）、`scene_id`（工作台真实 ID）、`scene_key`（前期使用的稳定名）、`gallery_slot_sha256`（本版该规格的轮播成图摘要）、试导实际文件的 `path` 与 `sha256`、`status: pass`、具体 `observations`。
4. 使用 `psd_verified` 一次登记本版所有模板。传 `version` 和 `templates` 数组，逐项包含 `template_key`、实际 `template_id`、适用的 `variants`、`psd`、`review`、`workbench_trial` 文件路径。若几个规格实套画面不同，分别登记各自的母版及证据。
5. 上架方可在 PSD 导入前冻结源文件和逻辑图位。映射 JSON 的每条 `items` 记录 `sku, slot, variant, template_key, scene_key, source_path, source_sha256, sheet, cell`。已知原生 ID 时可使用 `template_id, scene_id` 代替相应逻辑键。`source_path` 相对映射 JSON 或使用本商品内的绝对路径。`sheet,cell` 是实际工作表及大写 A1 单元格。一个 SKU 绑定同一规格、模板和实际印花，并包含全部应交图位。试导后将逻辑名连接到工作的原生 ID，再按同批登记的原稿、哈希、场景和图位生成工作台清单。
