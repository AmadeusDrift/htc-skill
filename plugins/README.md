# HTC POD 生产插件 0.1.3

[下载 Windows 安装包](https://raw.githubusercontent.com/AmadeusDrift/htc-skill/main/plugins/downloads/HTC-POD-Production-0.1.3.zip) · [查看插件源码](htc-pod-production)

安装包 SHA-256 为 `e29aed557957738348bda279dee1ddf8f598e1210b6ed5443930dd68e845aee5`。

## 复制给运营的提示词

在 Windows 的 Codex 中粘贴这一段即可。

```text
请帮我在这台 Windows 电脑上安装或更新 HTC POD 生产插件 0.1.3。请从 https://github.com/AmadeusDrift/htc-skill/blob/main/plugins/README.md 下载本版 ZIP，核对页面上的 SHA-256，解压到我用户目录下的固定位置，运行 Install-HtcProduction.ps1。已有旧版就升级，首次使用就安装。保留我的个人 Skill 和现有套图、云图配置。完成后核对插件版本、$htc-production 入口和 Stop Hook 状态。如果需要我亲自信任 Hook，请告诉我在哪里点。本次只做安装和自检。
```

## 手动安装或升级

1. 下载并解压到当前用户的固定目录，例如 `%LOCALAPPDATA%\HTC\POD-Production\0.1.3`。Codex 的本地市场会引用这个目录。
2. 在解压目录打开 PowerShell，运行 `.\Install-HtcProduction.ps1`。首次安装和从 0.1.2 更新都用这个脚本。
3. 在 Codex 的 Hooks 设置中审查并信任 HTC 的 Stop Hook。CLI 可输入 `/hooks`。需要刷新工具时，在 Codex 新开对话，核对版本为 0.1.3。
4. 本机需要 Codex CLI 和 Python 3.11 或更高版本。正式图像生产还使用 Pillow、NumPy、Photoshop 和套图工作台。已有的套图、云图注册可沿用。[工作台连接说明](htc-pod-production/skills/htc-pod-production/references/production-folder.md#首次注册与连接自检)

如果安装器提示已有个人同名 `htc-production`，保留该 Skill，在 Codex 的插件页启用本包后，从技能选择器使用 `$htc-pod-production:htc-production`。

## 正式开工

准备好商品目录后，在以该目录为工作目录的 Codex 对话里发送以下指令。

```text
请用 $htc-production 启动这一批，创建或复用上架对话，并在两个对话之间自动交接直到正式表交付。
```

图像和上架两个对话配对推进。上架对话建好后，商品目录会显示「待接手」，收到开工回执后自动撤下。缺少权限时，提示会说明目标对话、谁能处理和接手方法。运营审核完整首套轮播与实际套印效果后，系统按原批次继续。

各批正式表统一在商品目录的 `01_上架表`。其他成果按日期批次分为第一工作流成果、SKU 命名、产品命名、图片命名和其他相关资料。正式表的售卖行包装长度统一为 **0.01 英寸**。
