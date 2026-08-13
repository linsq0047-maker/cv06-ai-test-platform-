$ErrorActionPreference = "Stop"
$runtime = "C:\Users\linnea.lin\.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe"
$python = if (Test-Path -LiteralPath $runtime) { $runtime } else { (Get-Command py -ErrorAction Stop).Source }
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location -LiteralPath $root
if ($python.EndsWith("py.exe")) {
    & $python -3 server.py
} else {
    & $python server.py
}

