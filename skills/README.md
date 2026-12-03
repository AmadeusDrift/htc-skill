# Listing Skills

第一工作流和 HTC 上架工作流现为 0.1.5，随包提供命名前筛查。[三个同版下载与安装](../plugins/README.md)


## HTC 套图与上架总调度

[htc-pod-production](htc-pod-production/SKILL.md) 从商品目录调度轮播、PSD、套图和上架，包含双对话配对、交接去重和 Photoshop 互斥规则。配套使用 [HTC 通用 POD](htc-general-pod-generator/SKILL.md) 和 [HTC 上架工作流](htc-listing-workflow/SKILL.md)。

```text
使用 $skill-installer 从 GitHub 仓库 AmadeusDrift/htc-skill 的 main 分支安装 skills/htc-pod-production、skills/htc-general-pod-generator 和 skills/htc-listing-workflow。安装前检查同名本机 Skill，已有版本先备份并保留本地改动，只同步必要的更新。
```

在商品目录调用 `$htc-pod-production` 开始后，默认直接执行完整生产。已设自动双对话的用户开工后会直接创建或复用上架对话。首次启用双对话可在同一句启动指令里要求另开上架对话并自动交接。首 SKU 已写在本批上架表时，Codex 直接读取。目录可包含产品资料、已填上架样板及分组印花。上架工作流可在标题定稿前盘点、识图和分配 SKU，有资料不足时只挂起受影响的阶段。正式套图使用已在 Codex 注册的本机套图工作台 MCP，工作台 1.1.0 或兼容后续版本分别安装。完整上架默认边套边传，工作台边保存 1000 × 1000 像素、质量 80、72 PPI 的 JPG 边上传云图。

新增独立入口：[htc-brass-figurine-images](htc-brass-figurine-images/SKILL.md)（黄铜雕像生图），按实际雕像款式制作七张轮播图，交付仅含图片。

新增独立通用入口：[htc-general-pod-generator](htc-general-pod-generator/SKILL.md)（HTC 通用 POD 生成）。按产品形态和用户范围自由规划图文，内置共享 PSD 联动与批量换图工具；与下方四个产品专用 skill 分别安装。 [下载完整安装 ZIP](htc-general-pod-generator.zip)。

四个 skill 同仓库维护、分别安装；每个目录包含完整资源，执行时按相应 `SKILL.md` 使用。根目录的 `pod-haul-listing` 仍是原有独立入口。

## 当前版本

2026-10-27 同步：根目录 `pod-haul-listing` 为 0.8.4，四个产品专用 skill 均为 1.2.0；五份 skill 均包含 1.0.0 共享母版运行工具，各自保留独立产品规则与资源。画芯规格以对应产品档案为准。运行工具接口与范围见各 skill 的 `references/shared-mockup.md`。

## 安装

克隆本私有仓库需要具有读取权限的 GitHub 账号。安装工具如支持 GitHub 子目录，选择 `skills/<skill-name>`；不要把整个 `skills/` 当成一个 skill。

手动安装时，将需要的完整目录复制到自己的 Codex skills 目录，例如：

```text
<Codex skills 目录>/pod-canvas-print-listing/SKILL.md
<Codex skills 目录>/pod-heart-ceramic-listing/SKILL.md
<Codex skills 目录>/pod-pvc-scroll-listing/SKILL.md
<Codex skills 目录>/pod-wood-hanger-listing/SKILL.md
```

已有同名安装时先比较、备份，再有选择地同步，避免直接覆盖本地修改。安装完成后在 Codex 中使用对应 `$skill-name`。本次上传不改动个人已安装副本。

## 资源与来源

每个 skill 的 `assets/references/` 保留其明确引用的产品与尺寸参考图，属于运行所需资源。未包含实际商品成图、生产 PSD、缓存或本机运行环境。脚本来自本地 `pod-haul-listing` 0.9.0 的独立副本，来源与脚本哈希见各自 `references/provenance.json`；上传时仅将其中的个人绝对路径替换为仓库来源地址，其余源文件按哈希核对。

各 skill 的 `LICENSE` 随目录保留；第三方供应商参考图的权利归原权利人，不因代码许可而获得额外转授权。

## 验证边界

可在安装有 Pillow 的 Python 环境中，进入任一 skill 目录执行：

```powershell
python -X utf8 -m unittest discover -s tests -v
python -X utf8 scripts/validate_project.py assets/project-example.json --stage plan
```

单元测试和示例计划只验证程序行为与声明结构，不代表实际商品图片、Photoshop 替换效果或平台上架审核通过。商品执行仍须遵守各 skill 的独立产品规则。

2026-10-26 上传验证：四份 skill 格式检查、四份示例计划及各 21 项交付测试（共 84 项）通过；86 个源文件核对完成，除来源路径匿名化外均与本机安装副本哈希一致，50 个内部相对链接有效，JSON 与 Python 语法检查通过。测试临时目录设在工作区，以避开沙盒系统临时目录的权限限制。未调用图片生成或真实 Photoshop 生产。

## HTC POD T-Shirt

新增独立入口：[htc-pod-tshirt](htc-pod-tshirt/SKILL.md)。用于 HTC T 恤的日常/季节轮播、通用材质与版型细节、尺码单图修订及可替换印花 PSD 样机。规则与原生 PS 参考可独立安装；不包含真实商品图片或 PSD，也不承诺自动运行工具或平台验收。使用 `$htc-pod-tshirt`。


2026-10-28：T恤入口升级为通用（general）／节日（holiday，含圣诞）双线路；主图用途与平台MAIN要求分别记录。新增[路线与圣诞七图](htc-pod-tshirt/references/routes.md)、[动作/景深/白胚验收](htc-pod-tshirt/references/visual-quality.md)和[最终AI人物文件元数据](htc-pod-tshirt/references/ai-person-metadata.md)，保留日常八图与局部修订规则。文档与行为测试不代表已重新生成图片、修复旧换图脚本或完成新商品PSD验收。


## HTC 上架工作流

[htc-listing-workflow](htc-listing-workflow/SKILL.md)（显示名：htc上架工作流），使用 `$htc-listing-workflow`。提供一张合并中文表单、图片目录和本批首SKU；普通单品与父子体共用表单，父子字段选填。支持本地 htcerp 词库、文案扫描修订、图片对照及可选 Amazon XLSX/XLSM 填表，精确匹配下拉允许值，缺项保留原表并标注。

[中文输入模板](../docs/HTC上架工作流_中文输入模板.txt)。默认不要求配置表、不生成 ZIP；不包含真实商品素材、上架资料、账号凭据或本机缓存。词库来源和适配范围见该技能的 `references/dictionary-source.md` 与 `references/screening.md`。

安装完整目录 `skills/htc-listing-workflow`；标准库扫描器可直接运行，上架表读取检查需要 openpyxl。进入该技能目录后可运行 `python -X utf8 -m unittest discover -s tests -v`（47项）。原有技能保持独立。

## HTC 每日订单分拣

[Seller Flex C 组履约](seller-flex-c-group-fulfillment/SKILL.md)（`$seller-flex-c-group-fulfillment`）。接收 ERP 导出的 C 组工作包，生成各工厂备货单、官方标签、Pack 清单、印花及烫画整版，并按已配置的位置交接文件夹。安装完整目录 `skills/seller-flex-c-group-fulfillment`，本机设置见该技能的[操作说明](seller-flex-c-group-fulfillment/references/workflow.md)。
