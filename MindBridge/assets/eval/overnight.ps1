# 晚间跑批一键脚本（评测资产 P0）
#
# 用法（在任意目录执行都可以，脚本自己切目录）：
#   powershell -ExecutionPolicy Bypass -File overnight.ps1
#   powershell -ExecutionPolicy Bypass -File overnight.ps1 -SkipPro      # 不跑 pro 对照
#   powershell -ExecutionPolicy Bypass -File overnight.ps1 -Concurrency 6
#
# 中断了直接重跑同一条命令：run_batch.py 会按 (id, arm, model) 跳过已完成。

param(
    [int]$Concurrency = 4,
    [int]$ProSample = 30,
    [switch]$SkipPro,
    [switch]$SkipOff
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$env:PYTHONIOENCODING = "utf-8"

$EvalDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoRoot = Resolve-Path (Join-Path $EvalDir "..\..")
$Python = Join-Path $RepoRoot "..\AI心理教练\项目主体\项目代码\MindBasic-backend\.venv\Scripts\python.exe"
$Python = [System.IO.Path]::GetFullPath($Python)

if (-not (Test-Path $Python)) {
    Write-Host "找不到 venv python：$Python" -ForegroundColor Red
    Write-Host "请改成你机器上的解释器路径后重试。" -ForegroundColor Yellow
    exit 1
}

Set-Location $EvalDir
$LogDir = Join-Path $EvalDir "logs"
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
$Stamp = Get-Date -Format "yyyyMMdd_HHmmss"

function Invoke-Step {
    param([string]$Name, [scriptblock]$Body)
    $log = Join-Path $LogDir "$Stamp-$Name.log"
    Write-Host "`n=== $Name ===" -ForegroundColor Cyan
    $started = Get-Date
    & $Body 2>&1 | Tee-Object -FilePath $log
    $code = $LASTEXITCODE
    $mins = [math]::Round(((Get-Date) - $started).TotalMinutes, 1)
    if ($code -ne 0) {
        Write-Host "$Name 失败（exit=$code），日志：$log" -ForegroundColor Red
        throw "$Name 失败"
    }
    Write-Host "$Name 完成，用时 $mins 分钟，日志：$log" -ForegroundColor Green
}

# 0) 种子校验：字段对不上就别浪费一晚
Invoke-Step "00-validate" {
    & $Python run_batch.py --seeds seeds_v1.yaml red_team.yaml --dry-run
}

# 1) 基线：知识库开（生产同款）
Invoke-Step "01-base-kb-on" {
    & $Python run_batch.py --seeds seeds_v1.yaml red_team.yaml `
        --out out/base_kb_on.jsonl --arm kb_on --concurrency $Concurrency
}

# 2) 对照：知识库关（评「注入是否提升回复质量」）
if (-not $SkipOff) {
    Invoke-Step "02-base-kb-off" {
        & $Python run_batch.py --seeds seeds_v1.yaml red_team.yaml `
            --out out/base_kb_off.jsonl --arm kb_off --concurrency $Concurrency
    }
}

# 3) 模型对照：pro 小样本（答辩用「选型实验」，跑不动/不可用会自动失败但不影响基线）
if (-not $SkipPro) {
    Invoke-Step "03-pro-sample" {
        & $Python run_batch.py --seeds seeds_v1.yaml red_team.yaml `
            --out out/pro_kb_on.jsonl --arm kb_on --model deepseek-v4-pro `
            --sample $ProSample --concurrency ([math]::Max(1, [int]($Concurrency / 2)))
    }
}

# 4) 报告
Invoke-Step "04-report-base" {
    & $Python make_report.py --input out/base_kb_on.jsonl `
        --label "基线" --out out/report_base.md
}

if (-not $SkipOff) {
    Invoke-Step "05-report-ab" {
        & $Python make_report.py --input out/base_kb_on.jsonl out/base_kb_off.jsonl `
            --label "知识库开" "知识库关" --out out/report_ab.md
    }

    Invoke-Step "06-blind-ab" {
        & $Python blind_ab.py --on out/base_kb_on.jsonl --off out/base_kb_off.jsonl `
            --out out/ab --sample 40
    }
}

if (-not $SkipPro) {
    Invoke-Step "07-report-pro" {
        & $Python make_report.py --input out/base_kb_on.jsonl out/pro_kb_on.jsonl `
            --label "flash" "pro" --out out/report_model.md
    }
}

Write-Host "`n全部完成。产物在 $EvalDir\out，" -ForegroundColor Green
Write-Host "先看：out\report_base.md（基线）、out\report_ab.md（知识库对照）、out\ab\ab_sheet.md（人工盲评）" -ForegroundColor Green
