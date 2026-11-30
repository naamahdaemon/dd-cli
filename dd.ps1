#!/usr/bin/env pwsh
& py -3 "$PSScriptRoot\dd.py" @args
exit $LASTEXITCODE
