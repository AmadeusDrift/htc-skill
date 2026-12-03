# Windows 工具操作

需要本机 Photoshop、PowerShell 和 Python。Python 依赖列于根目录的 requirements.txt。以下命令从 Skill 根目录执行，工程与输出可以放在可写目录。

## 工程字段

- 根字段为 id、document（场景像素尺寸）、canvas（印花母稿像素尺寸）、ppi、scenes。
- 场景有 label、original、base、base_status 和 instances。输入路径相对于工程 JSON。base_status 为 verified 或 estimated，固定图 instances 留空。
- 实例有 id、basis、product、printable、protected 和 faces。basis 为 verified 或 estimated。三种蒙版可用原尺寸灰度 PNG（白为有效），也可用画布像素多边形数组。
- 每个 face 的 target 为按左上、右上、右下、左下周界排列的四个目标点。source 使用同样顺序，母稿坐标以 0 到 1 表示，默认是整张。可附 face.mask 限定子面。按需要选 normal 或 multiply；适用效果应在原生导出检查。
- 复杂遮挡可在实例里使用 occluders。每个对象分别填写 id、kind、mask 和 basis，kind 可为 opaque、translucent 或 structure，遮挡蒙版只作用于其与布面重叠的位置。透明物只有合成图时采用 preserve，保留玻璃重叠区并标待确认。有可独立验证的透射蒙版时可用 matte，并以配套的干净底图和实换检查透射效果。
- 不透明细边可另给原尺寸灰度 trimap，白色是确认遮挡、黑色是确认可见背景、灰色是需沿原图边缘推断的像素。工具保留两类确认区域，用原图局部颜色细化灰区。保持底图修复蒙版与最终遮挡一致。低反差、阴影、旧印花和真实装饰同色的地方用原尺寸输出检查。
- face 可标 part（如 top、front、back、rounded-edge）、depth（数值越大越靠前）与 artwork（replace 或 preserve）。可见背面需要保留时可用 preserve 加独立蒙版，工具以其深度遮住较后的印花面。背面若与正面使用独立印花源，应另建对应通道，当前模板使用一个共享母稿。
- 黄线是相邻映射的共边。橙色区域是候选印区内无面覆盖的像素，需要回查凸边、厚度、孔洞和该区是否本来不可印。物体阴影和布料压纹需要有依据的光影层，可以在原生 PSD 中精修并重新实换。
- folds 声明 faces 两个从零开始的面序号以及两点组成的母稿共边 edge。第一个面用作共边参考。匹配会报告校正前后误差和角点偏差；偏差超出该图位可接受的 max_corner_drift 时回修映射。共边到端点仍须看实际网格。
- 折边报告还提供 max_angle_change_deg 和 max_scale_ratio，分别描述源坐标下网格沿垂直于共边的方向变化和尺度突变。根据实物判断是自然硬折还是应平顺的曲面。曲面在数值偏大或网格上出现折线时增加过渡区或改用 Photoshop 原生网格。不以共边位置误差替代曲率检查。已有可靠母稿坐标时应保持其印花布局。
- examples/table_runner_case.py 用于复测桌旗。它手工标出候选路径，并以采样色和诊断纹理重建底图，是可重跑的样本。通用入口接受任何同结构的工程 JSON 和实际素材。

## PSD 图层结构

- 每个顶层数字场景组底部放一层 `FIXED_SCENE`。将干净底图以 Photoshop「置入嵌入对象」置入，原生尺寸和画布对齐，使用正常混合。底图内容保留该场景的固定文字、环境、材质及光影。
- 根级保留一个隐藏的嵌入式「母稿」。每个换图实例由母稿普通复制，使用 `PRINT_` 前缀及各自的透视、印区蒙版和遮挡。固定图位只保留 `FIXED_SCENE` 和该图固定内容。底图与母稿使用各自的智能对象源，整份 PSD 可独立打开。

## 制作和复核

    python scripts/pod_author.py prepare <新输出目录> <工程JSON>
    # 打开 evidence 下的原图、底图和叠图，记录第一轮视觉复核
    python scripts/pod_author.py pre-review <输出目录> <制作前结论JSON>
    ./scripts/run-mockup.ps1 -Mode Build -ConfigPath <输出目录>/build.json
    python scripts/pod_author.py isolate <输出目录>
    ./scripts/run-mockup.ps1 -Mode Export -ConfigPath <输出目录>/export.json
    python scripts/pod_author.py evidence <输出目录>
    # 打开 review-*.jpg 和自动生成的 detail-*.jpg，并回查原尺寸导出后填写结论
    python scripts/pod_author.py record <输出目录> <视觉结论JSON>

可另用 Inspect 读取同结构 PSD，输入 JSON 包含 template 路径，可选 mother（默认母稿）和 report（报告路径）。要验证已有或手工修订的 PSD，可从 prepare 输出开始，把它作为同结构的 candidate.psd，走 isolate、Export 和复核。

折面角点排查时，用 Inspect 打开当前 candidate.psd，并将 report 对应到输出目录的 native-geometry.json。再运行 `python scripts/pod_author.py audit-native <输出目录> <原工程JSON>`，从 Photoshop 保存的透视角点重新计算接缝误差。结果仅衡量透视映射，栅格化或导出差异仍以实际网格图为准。

制作前结论 JSON 包含 results。每条 result 包含 scene（从 1 开始）、instance、prebuild 和非空的 observations。最终结论再加入 actual_export 和根级 psd_sha256（来自 evidence-index.json）。状态用 pass、revise 或 unverified。observations 建议用对象记录 stage、区域坐标 xyxy、文件、观察和下一步。工具校验 PSD、图像哈希和实例覆盖，Codex 根据实际图像写结论。底图或印区依据仍为 estimated 时，结果保留 candidate。色块覆盖统计用于诊断纯色正常模式，混合模式或原图同色区域仍需视觉核验。

首版通过精确路径或人工修订生成蒙版。原生 Photoshop 实换由本地应用执行。必要时请按 Photoshop 的实际能力直接调整复杂网格，再重新审核。

实例可声明 `features`，每项填写唯一的 ASCII `id`、自定义名称 `name`、原图区域 `box`（四个整数，顺序为左、上、右、下）和 `treatment`。默认 `overlay` 表示用独立线迹、纹理或光影呈现，`protect` 表示按可印边界保护结构，`approved_change` 表示按批准样机修改外观，此时须给出 `basis`。登记用于生成证据和校验，需要应用的图层和蒙版另外制作。

新工程会输出四边采样、上下沿连续对照，以及登记结构的 `detail-*-feature-*-pre.jpg` 和 `detail-*-feature-*-post.jpg`。阶段结论为 `pass` 时，写入 `fine_structure.prebuild` 或 `fine_structure.actual_export` 的 `status`（`preserved` 或 `not_applicable`）和非空 `note`。有登记结构时，同一项下的 `features` 按每个结构 ID 填 `status` 和 `note`，状态用 `preserved`，已批准变更用 `matches_approved_change`。出现缺失、误盖或证据不足时，阶段用 `revise` 或 `unverified`，并给坐标和依据。
