# Windows 工具操作

需要本机 Photoshop、PowerShell 和 Python。Python 依赖列于根目录的 requirements.txt。以下命令从 Skill 根目录执行，工程与输出可以放在可写目录。

## 工程字段

- 根字段为 id、document（场景像素尺寸）、canvas（印花母稿像素尺寸）、ppi、scenes。
- 场景有 label、original、base、base_status 和 instances。输入路径相对于工程 JSON。base_status 为 verified 或 estimated，固定图 instances 留空。
- 实例有 id、basis、product、printable、protected 和 faces。basis 为 verified 或 estimated。三种蒙版可用原尺寸灰度 PNG（白为有效），也可用画布像素多边形数组。
- 每个 face 的 target 为按左上、右上、右下、左下周界排列的四个目标点。source 使用同样顺序，母稿坐标以 0 到 1 表示，默认是整张。可附 face.mask 限定子面。印花层统一使用正常模式，并在 Photoshop 原生导出和工作台试导中核对印花颜色。
- 复杂遮挡可在实例里使用 occluders。每个对象分别填写 id、kind、mask 和 basis，kind 可为 opaque、translucent 或 structure，遮挡蒙版只作用于其与布面重叠的位置。透明物只有合成图时采用 preserve，保留玻璃重叠区并标待确认。有可独立验证的透射蒙版时可用 matte，并以配套的干净底图和实换检查透射效果。
- 不透明细边可另给原尺寸灰度 trimap，白色是确认遮挡、黑色是确认可见背景、灰色是需沿原图边缘推断的像素。工具保留两类确认区域，用原图局部颜色细化灰区。保持底图修复蒙版与最终遮挡一致。低反差、阴影、旧印花和真实装饰同色的地方用原尺寸输出检查。
- face 可标 part（如 top、front、back、rounded-edge）、depth（数值越大越靠前）与 artwork（replace 或 preserve）。可见背面需要保留时可用 preserve 加独立蒙版，工具以其深度遮住较后的印花面。背面若与正面使用独立印花源，应另建对应通道，当前模板使用一个共享母稿。
- 黄线是相邻映射的共边。橙色区域是候选印区内无面覆盖的像素，需要回查凸边、厚度、孔洞和该区是否本来不可印。物体阴影和布料压纹需要有依据的光影层，可以在原生 PSD 中精修并重新实换。
- folds 声明 faces 两个从零开始的面序号以及两点组成的母稿共边 edge。第一个面用作共边参考。匹配会报告校正前后误差和角点偏差；偏差超出该图位可接受的 max_corner_drift 时回修映射。共边到端点仍须看实际网格。
- 折边报告还提供 max_angle_change_deg 和 max_scale_ratio，分别描述源坐标下网格沿垂直于共边的方向变化和尺度突变。根据实物判断是自然硬折还是应平顺的曲面。曲面在数值偏大或网格上出现折线时增加过渡区或改用 Photoshop 原生网格。不以共边位置误差替代曲率检查。已有可靠母稿坐标时应保持其印花布局。
- examples/table_runner_case.py 用于复测桌旗。它手工标出候选路径，并以采样色和诊断纹理重建底图，是可重跑的样本。通用入口接受任何同结构的工程 JSON 和实际素材。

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
