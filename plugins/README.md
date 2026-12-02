# HTC POD 生产插件 0.1.2

[下载 Windows 本机 Codex 安装包](downloads/HTC-POD-Production-0.1.2.zip) · [查看插件源码](htc-pod-production)

SHA-256 `E356C9BB9046E64CC15C6EF555B6ED51AB9091BD2316E09F8C25D8856F6D3EA3`

## 安装

1. 下载并解压 ZIP 到当前 Windows 用户的固定目录。目录根层应包含 `.agents/plugins/marketplace.json` 和 `plugins/htc-pod-production`。
2. 在本机 Codex 的 PowerShell 终端运行以下命令。把变量值换成实际解压目录。

   ```powershell
   $htcMarketplacePath = 'C:/path/to/htc-marketplace'
   codex plugin marketplace add $htcMarketplacePath
   codex plugin add htc-pod-production@htc-local
   ```

3. 核对已安装的插件版本为 `0.1.2`，在 Codex Hook 审查中信任本版 Stop Hook。CLI 入口为 `/hooks`。安装后刷新或重启 Codex，在新对话确认已加载插件。
4. 检查本机可执行的 Codex CLI、Python 3.11+、Photoshop 和套图工作台。PSD 组件使用 Pillow 和 NumPy。已有 `taotu` MCP 注册就复用。缺少注册时按[本机连接说明](htc-pod-production/skills/htc-pod-production/references/production-folder.md#首次注册与连接自检)确认兼容安装再注册，实际调用 `get_capabilities` 核对连通。

已有旧版时更新同一个 HTC 插件和对应的本地市场来源，保持其他市场及插件配置。

## 使用

把产品资料、上架表模板和印花放在同一商品目录。以该目录为工作目录开启本机 Codex 对话并输入：

```text
$htc-production 开始完整生产
```

每款包含图像和上架两个角色。图像角色审核首套后接续 PSD、试套和批量，上架角色并行完成命名和预填，云图到齐后回填和出正式表。人工只审核完整首套轮播和实套效果。

本版已跑 31 项自动测试，并验证 Windows 解压后可被 Codex 识别。真实商品双对话全流程和多商品连续生产仍在联调。
