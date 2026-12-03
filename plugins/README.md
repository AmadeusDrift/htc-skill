# HTC POD 生产插件 0.1.6

- [HTC POD 生产插件 0.1.6](https://raw.githubusercontent.com/AmadeusDrift/htc-skill/main/plugins/downloads/HTC-POD-Production-0.1.6.zip)，SHA-256 为 `f255b59be1b2b55fa8d416fdc2cb7e6a530965d62a7d3285cad0360a9607b992`。
- [独立第一工作流 0.1.5](https://raw.githubusercontent.com/AmadeusDrift/htc-skill/main/plugins/downloads/HTC-First-Workflow-0.1.5.zip)，SHA-256 为 `f2202bcca7a8cb70e3f4ccace78bd9a8ebdb2976513030d5491cf59f1b63ae66`。
- [独立 HTC 上架工作流 0.1.5](https://raw.githubusercontent.com/AmadeusDrift/htc-skill/main/plugins/downloads/HTC-Listing-Workflow-0.1.5.zip)，SHA-256 为 `30bbc6c94713595979e9a18724d32a9fe43e82ed67df04e99ee6bcccaaf92a6d`。

三个入口在关键词图片写盘前核对词库。遇到 Jeep 要按图重新命名并复扫。独立 Skill 解压后将同名目录放入当前用户 Codex 的 skills 目录；已有同名版本先备份，再原位更新。

## 复制给运营的提示词

在 Windows 的 Codex 中粘贴这一段即可。

```text
请帮我更新这台 Windows 电脑上的两个工具。先确认套图工作台没有运行中的批次，关闭工作台，从 https://github.com/AmadeusDrift/yuntu-mockup-workbench/releases/tag/v1.1.4 下载 Windows x64 安装包，核对发布页的 SHA-256 后安装 1.1.4。再从 https://github.com/AmadeusDrift/htc-skill/blob/main/plugins/README.md 下载 HTC POD 生产插件 0.1.6，核对 SHA-256，解压到本机固定目录后运行 Install-HtcProduction.ps1。同时从本页下载独立第一工作流和 HTC 上架工作流 0.1.5，核对摘要，备份并原位更新同名 Skill。保留我的模板、批次记录和云图配置。更新后请用套图 MCP 查询工作台版本，确认是 1.1.4，再确认插件是 0.1.6、能用 $htc-production、Stop Hook 已启用并受信任。如果有批次正在跑，请等它完成；如果需要我点安装确认、信任 Hook 或重新打开 Codex，请告诉我具体操作。此次只更新和自检。
```

## 手动安装或升级

1. 下载并解压到当前用户的固定目录，例如 `%LOCALAPPDATA%\HTC\POD-Production\0.1.6`。Codex 的本地市场会引用这个目录。
2. 在解压目录打开 PowerShell，运行 `.\Install-HtcProduction.ps1`。首次安装和从旧版更新都用这个脚本。
3. 在 Codex 的 Hooks 设置中审查并信任 HTC 的 Stop Hook。CLI 可输入 `/hooks`。需要刷新工具时，在 Codex 新开对话，核对版本为 0.1.6。
4. 本机需要 Codex CLI 和 Python 3.11 或更高版本。正式图像生产还使用 Pillow、NumPy、Photoshop 和套图工作台。已有的套图、云图注册可沿用。[工作台连接说明](htc-pod-production/skills/htc-pod-production/references/production-folder.md#首次注册与连接自检)

如果安装器提示已有个人同名 `htc-production`，保留该 Skill，在 Codex 的插件页启用本包后，从技能选择器使用 `$htc-pod-production:htc-production`。

## 正式开工

准备好商品目录后，在以该目录为工作目录的 Codex 对话里发送以下指令。

```text
请用 $htc-production 启动这一批，创建或复用上架对话，并在两个对话之间自动交接直到正式表交付。
```

图像和上架两个对话配对推进。上架对话建好后，商品目录会显示「待接手」，收到开工回执后自动撤下。缺少权限时，提示会说明目标对话、谁能处理和接手方法。运营审核完整首套轮播与实际套印效果后，系统按原批次继续。

各批正式上架表和库存补充 CSV 统一在商品目录的 `01_上架表`。库存补充表每个可售子 SKU 或独立 SKU 各写一行，仓位填 `Default`，数量填 `5`，状态填 `GOOD`，有效期和生产日期留空。其他成果按日期批次分为第一工作流成果、SKU 命名、产品命名、图片命名和其他相关资料。正式表的售卖行包装长度统一为 **0.01 英寸**。

## POD PSD 制作插件 0.1.3

- [下载 0.1.3 安装包](https://raw.githubusercontent.com/AmadeusDrift/htc-skill/main/plugins/downloads/POD-PSD-Codex-Plugin-0.1.3.zip)。SHA-256 为 `245b2e12f488d0ffd5f7b56c35b183524fbed106dda11accf0dc08393a934937`。
- [POD PSD 制作 Skill](pod-psd-studio/skills/pod-psd-studio/SKILL.md)。

新版按军牌模板的结构生成联动 PSD，将每个场景的固定底图 `FIXED_SCENE` 置入为嵌入式智能对象并对齐画布。解压后，在固定目录按包内说明运行 `Install-PodPsdStudio.ps1`。
