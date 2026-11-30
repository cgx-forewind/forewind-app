# Thin wrapper: .\scripts\forewind.ps1 <command>   (see scripts/forewind.py for the command list)
python "$PSScriptRoot\forewind.py" @args
exit $LASTEXITCODE
