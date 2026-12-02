---
name: pod-psd-authoring
description: Build, repair, and visually verify editable Photoshop PSD mockups that replace POD artwork using finished gallery images, clean bases, or existing PSDs. Handles planar and folded print areas, print masks, occlusion, true Photoshop replacement tests, and Codex visual QA.
---

# 通用 POD PSD 制作

用于从已有成品图和产品资料制作可换印花的 Photoshop 母版，或诊断已有母版。按图位和可见印花实例处理。视觉复核由 Codex 实际打开图片完成，交付通过需同时有原生 Photoshop 的实换记录。

1. 检查输入范围、分辨率和独立印区证据。有 PSD 时先判可复用的图位和现存变形。只收到成品图时，旧印花外沿只作视觉参考。保留原图，不猜被完全遮挡的结构。
2. 按 [工具操作](references/operations.md) 创建工程。逐图声明轮廓、可印面、遮挡、底图和映射。可用原尺寸灰度蒙版，或先由 Codex 按原图点出候选路径。需精修时在 Photoshop 处理后回存；无印花底图应优先采用可靠来源。只有重建底图时按实证评定为估计。
3. 运行准备步骤。**写 PSD 前，Codex 必须打开每张原图、底图和蒙版叠图。** 以原图尺寸查看易错局部并记录图号、实例、坐标、观察和结论。修正合理可解决的问题后重建准备目录，仍缺证据的局部记待确认。折面的共边要沿整条边匹配，平面与垂面均使用同一个印花源。
4. 在 Windows 桌面 Photoshop 中制作、单独复制 PSD 后重开，并实换高反差满版、编号斜线网格和透明印花。现有自包含、同结构 PSD 可接入实换。复杂网格、曲面及布料形变可在原生 Photoshop 制作；保留原生变形并对每个可见实例实测。首版脚本自动写平面和共边折面。
5. **实换后，Codex 必须打开 Photoshop 原生导出图。** 用满版检查漏边和越界，用编号网格检查接缝、跳位、重影与镜像，用透明印花检查旧花、遮挡和质感。任何视觉返修都需要新版 PSD 的证据。结构检查通过与视觉通过分开记录；未通过或证据不够时保留候选状态。

记录每个要换图的实例，固定图仍核对是否保持。完整生产轮播仍按项目适用的真实印花和迁移要求验收。诊断色块和网格用于定位问题。

复杂图位逐对象分离遮挡，保留道具之间露出的可印面；不透明物、透明物和阴影各有自己的处理依据。对细碎遮挡用确认遮挡、确认背景、待推断三类像素做原图引导修边。沿原图核对凸边、卷边和背面是否确实可见，分别按前后关系登记。查看自动生成的每个遮挡物和折面原尺寸局部，对照印花方向和缩放变化。曲率较缓的圆角可用窄过渡面近似，实套仍有明显折角或缩放突变时在 Photoshop 中调整网格并复测。
