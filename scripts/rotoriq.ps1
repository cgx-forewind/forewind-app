# Thin wrapper: .\scripts\rotoriq.ps1 <command>   (see scripts/rotoriq.py for the command list)
python "$PSScriptRoot\rotoriq.py" @args
exit $LASTEXITCODE
