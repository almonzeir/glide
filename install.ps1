# Installs or updates Glide for your Windows user. No admin rights and no Python needed.
# Your settings, keys, history and learned skills stay when you update. How to run it: see README.
& {
    param([string]$Dir = "$env:LOCALAPPDATA\Glide", [string]$Zip = '', [switch]$NoShortcuts)
    $ErrorActionPreference = 'Stop'
    $ProgressPreference = 'SilentlyContinue'
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    function Invoke-Step($what, [scriptblock]$do) {
        Write-Host "  $what..." -ForegroundColor DarkYellow
        $global:LASTEXITCODE = 0
        & $do
        if ($LASTEXITCODE) { throw "$what did not work (code $LASTEXITCODE)" }
    }
    $tmp = Join-Path ([IO.Path]::GetTempPath()) ("glide-" + [guid]::NewGuid().ToString('N'))
    try {
        if (-not [Environment]::Is64BitOperatingSystem) { throw 'Glide needs 64-bit Windows' }
        $app = Join-Path $Dir 'app'
        $running = Get-CimInstance Win32_Process -Filter "Name='pythonw.exe'" | Where-Object { "$($_.CommandLine)".Contains("$app\glide.py") }
        if ($running) { throw 'Glide is running. Quit it (icon next to the clock), then try again' }
        New-Item -ItemType Directory -Force $tmp, $Dir | Out-Null
        Write-Host "`n  Glide" -ForegroundColor Yellow

        $file = $Zip
        if (-not $file) {
            $file = "$tmp\glide.zip"
            Invoke-Step 'Downloading Glide' {
                Invoke-WebRequest 'https://github.com/almonzeir/glide/archive/refs/heads/main.zip' -OutFile $file -UseBasicParsing
            }
        }
        Expand-Archive $file "$tmp\src"
        $src = (Get-ChildItem "$tmp\src" -Recurse -Filter glide.py | Select-Object -First 1).DirectoryName
        if (-not $src) { throw 'The download is incomplete' }

        # A Python 3.12 that Windows lets us run, with the window toolkit. No virtual environment: Smart App Control
        # blocks the unsigned launchers it would create.
        function Test-Python($exe) {
            try { "$(& $exe -c 'import sys, tkinter, pip; print(sys.version_info[:2] == (3, 12) and sys.maxsize > 2**32)' 2>$null)" -eq 'True' } catch { $false }
        }
        $found = @("$Dir\python\python.exe")
        try { $found += "$(py -3.12 -c 'import sys; print(sys.executable)' 2>$null)" } catch { }
        $found += "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe", "$env:ProgramFiles\Python312\python.exe"
        $found += (Get-Command python -All -ErrorAction SilentlyContinue).Source
        $found += (Get-Item "$env:APPDATA\uv\python\cpython-3.12*\python.exe" -ErrorAction SilentlyContinue).FullName
        $py = $found | Where-Object { $_ -and (Test-Path $_) -and (Test-Python $_) } | Select-Object -First 1
        if (-not $py) {
            Invoke-Step 'Installing Python 3.12 from python.org' {
                Invoke-WebRequest 'https://www.python.org/ftp/python/3.12.10/python-3.12.10-amd64.exe' -OutFile "$tmp\python.exe" -UseBasicParsing
                $sig = Get-AuthenticodeSignature "$tmp\python.exe"
                if ($sig.Status -ne 'Valid' -or $sig.SignerCertificate.Subject -notlike '*Python Software Foundation*') { throw 'The Python download is not genuine' }
                $p = Start-Process "$tmp\python.exe" "/quiet InstallAllUsers=0 TargetDir=`"$Dir\python`" Include_launcher=0 Include_test=0 Include_doc=0 Shortcuts=0 AssociateFiles=0" -Wait -PassThru
                $global:LASTEXITCODE = $p.ExitCode
            }
            $py = "$Dir\python\python.exe"
            if (-not (Test-Python $py)) { throw 'Python 3.12 does not run on this PC' }
        }
        $pyw = Join-Path (Split-Path $py) 'pythonw.exe'
        Invoke-Step 'Installing packages (about a minute)' {
            & $py -m pip install -q --disable-pip-version-check --only-binary :all: --target "$tmp\lib" -r "$src\requirements.txt"
        }

        # Only program files are replaced: config, logs, skills and memory are not part of the download.
        New-Item -ItemType Directory -Force $app | Out-Null
        Copy-Item "$src\*" $app -Recurse -Force
        if (Test-Path "$app\lib") { Remove-Item "$app\lib" -Recurse -Force }
        Move-Item "$tmp\lib" "$app\lib"
        Push-Location $app
        try {
            Invoke-Step 'Checking' { & $py test_core.py }
            Write-Host '  Getting the "Hey Jarvis" voice files...' -ForegroundColor DarkYellow
            $ErrorActionPreference = 'Continue'      # progress bars on stderr are not errors
            & $py doctor.py --voice-files *> "$Dir\voice.log"
            $voice = $LASTEXITCODE
            $ErrorActionPreference = 'Stop'
            if ($voice) { Write-Host '  They could not be downloaded. Typing still works.' -ForegroundColor Red }
        } finally { Pop-Location }

        if (-not $NoShortcuts) {
            $sh = New-Object -ComObject WScript.Shell
            foreach ($place in 'Desktop', 'Programs') {
                $l = $sh.CreateShortcut((Join-Path ([Environment]::GetFolderPath($place)) 'Glide.lnk'))
                $l.TargetPath = $pyw
                $l.Arguments = "`"$app\glide.py`""
                $l.WorkingDirectory = $app
                $l.IconLocation = "$app\assets\glide.ico"
                $l.Save()
            }
            Start-Process $pyw "`"$app\glide.py`"" -WorkingDirectory $app
        }
        Write-Host "`n  Done. Press Ctrl+Alt+G and tell Glide what to do." -ForegroundColor Green
        Write-Host "  To remove it: quit Glide, then delete $Dir and the two Glide shortcuts.`n"
    } catch {
        Write-Host "`n  Glide was not installed: $($_.Exception.Message)`n" -ForegroundColor Red
        if ($env:GLIDE_CI) { exit 1 }
    } finally {
        Remove-Item $tmp -Recurse -Force -ErrorAction SilentlyContinue
    }
} @args
