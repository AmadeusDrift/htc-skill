param()
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object Text.UTF8Encoding($false)
$OutputEncoding = [Console]::OutputEncoding
$manifestPath = Join-Path $PSScriptRoot 'plugins/htc-pod-production/.codex-plugin/plugin.json'
$manifest = Get-Content -Encoding UTF8 -Raw -LiteralPath $manifestPath | ConvertFrom-Json
$codexDir = if ($env:CODEX_HOME) { $env:CODEX_HOME } else { Join-Path ([Environment]::GetFolderPath('UserProfile')) '.codex' }
$aliasDir = Join-Path $codexDir 'skills/htc-production'
$aliasPath = Join-Path $aliasDir 'SKILL.md'
$marker = '<!-- HTC production packaged alias -->'
if ((Test-Path -LiteralPath $aliasPath) -and !(Select-String -LiteralPath $aliasPath -Pattern $marker -SimpleMatch -Quiet)) {
    throw "已有独立同名入口 $aliasPath。请保留它，并使用插件限定入口 htc-pod-production:htc-production。"
}
$markets = & codex plugin marketplace list --json | ConvertFrom-Json
if ($LASTEXITCODE -ne 0) { throw '无法读取 Codex 插件市场列表。' }
$current = $markets.marketplaces | Where-Object { $_.name -eq 'htc-local' } | Select-Object -First 1
$oldSource = $null
if ($current -and [IO.Path]::GetFullPath($current.root) -ne [IO.Path]::GetFullPath($PSScriptRoot)) {
    $catalog = Get-Content -Encoding UTF8 -Raw -LiteralPath (Join-Path $current.root '.agents/plugins/marketplace.json') | ConvertFrom-Json
    if ($catalog.name -ne 'htc-local' -or @($catalog.plugins).Count -ne 1 -or $catalog.plugins[0].name -ne 'htc-pod-production') {
        throw '同名市场还管理其他插件。请由项目管理员核对市场位置并保留现有插件。'
    }
    $readSource = "import tomllib,json,sys; print(json.dumps(tomllib.load(open(sys.argv[1],'rb'))['marketplaces']['htc-local']))"
    $oldSource = & python -X utf8 -c $readSource (Join-Path $codexDir 'config.toml') | ConvertFrom-Json
    if ($LASTEXITCODE -ne 0 -or !$oldSource.source) { throw '无法确认原市场来源，保留已有设置。' }
    & codex plugin marketplace remove 'htc-local'
    if ($LASTEXITCODE -ne 0) { throw '无法切换原 HTC 市场，检查插件管理权限。' }
}
$added = $false
try {
    if (!$current -or $oldSource) {
        & codex plugin marketplace add $PSScriptRoot
        if ($LASTEXITCODE -ne 0) { throw '注册本地发行包失败，检查上方 Codex 信息。' }
        $added = $true
    }
    & codex plugin add 'htc-pod-production@htc-local'
    if ($LASTEXITCODE -ne 0) { throw '启用 HTC 插件失败，检查项目插件权限。' }
} catch {
    if ($oldSource) {
        if ($added) { & codex plugin marketplace remove 'htc-local' }
        $restore = @('plugin','marketplace','add',$oldSource.source)
        if ($oldSource.ref) { $restore += @('--ref',$oldSource.ref) }
        & codex @restore
    }
    throw
}
$entry = Join-Path $codexDir ("plugins/cache/htc-local/htc-pod-production/{0}/skills/htc-production/SKILL.md" -f $manifest.version)
if (!(Test-Path -LiteralPath $entry -PathType Leaf)) { throw "未找到已安装的同版插件入口 $entry" }
[IO.Directory]::CreateDirectory($aliasDir) | Out-Null
$alias = @("---","name: htc-production","description: 从已准备的商品目录启动或恢复 HTC POD 双对话生产。","---",$marker,
    "读取同一安装包内的以下 SKILL.md 并按其中的双对话及权限规则运行。", $entry,
    ('插件版本 ' + $manifest.version + '。若服务器版本不同，请先完成同版启用。')) -join [Environment]::NewLine
[IO.File]::WriteAllText($aliasPath, $alias, (New-Object Text.UTF8Encoding($false)))
Write-Output ('HTC ' + $manifest.version + ' 已安装。请在 Codex 的 /hooks 审查并信任本包的 Stop Hook，随后在商品目录打开对话。')
