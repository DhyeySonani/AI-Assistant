param(
    [Parameter(Mandatory=$true)]
    [string]$FilePath,
    [Parameter(Mandatory=$true)][AllowEmptyString()]
    [string]$DeviceName,
    [Parameter(Mandatory=$false)][AllowEmptyString()]
    [string]$StorageName = "",
    [Parameter(Mandatory=$false)][AllowEmptyString()]
    [string]$FolderPath = ""
)

# 1. Resolve full absolute path and verify source exists (file OR directory)
if (-not (Test-Path -LiteralPath $FilePath)) {
    Write-Error "SOURCE_PATH_NOT_FOUND: $FilePath"
    exit 1
}

$FilePath = (Resolve-Path -LiteralPath $FilePath).Path
$isFolder = (Test-Path -LiteralPath $FilePath -PathType Container)
$fileName = [System.IO.Path]::GetFileName($FilePath)

# 2. Access Windows Shell ssfDRIVES namespace (17)
$shell = New-Object -ComObject Shell.Application
$myComp = $shell.NameSpace(17)
if (-not $myComp) {
    Write-Error "DRIVES_NAMESPACE_UNAVAILABLE"
    exit 1
}

# 3. Locate target device item
$target = $null
$connectedPortableDevices = @()

foreach ($item in $myComp.Items()) {
    $path = $item.Path
    $isDrive = ($path -match '^[a-zA-Z]:\\?$') -or ($path -match '^[a-zA-Z]:\\Users\\')
    if (-not $isDrive) {
        $connectedPortableDevices += $item
    }
}

if ($DeviceName) {
    $devLower = $DeviceName.ToLower()
    $devTokens = $devLower -split '\s+'
    foreach ($item in $connectedPortableDevices) {
        $itemLower = $item.Name.ToLower()
        if ($itemLower -like "*$devLower*" -or $devLower -like "*$itemLower*") {
            $target = $item
            break
        }
        foreach ($token in $devTokens) {
            if ($token.Length -ge 3 -and $itemLower -match [regex]::Escape($token)) {
                $target = $item
                break
            }
        }
        if ($target) { break }
    }
}

if (-not $target -and $connectedPortableDevices.Count -eq 1) {
    $target = $connectedPortableDevices[0]
}

if (-not $target) {
    Write-Error "TARGET_DEVICE_NOT_FOUND: $DeviceName"
    exit 1
}

# 4. Check whether device has accessible storage (NOT charging-only mode or screen locked)
$storage = $target.GetFolder
if (-not $storage) {
    Write-Error "TARGET_DEVICE_NO_FOLDER"
    exit 1
}

$storageItems = $storage.Items()
if (-not $storageItems -or $storageItems.Count -eq 0) {
    # Android phone connected in "Charging Only" mode exposes 0 storage items!
    Write-Error "DEVICE_IN_CHARGING_MODE_OR_LOCKED: No accessible storage found on $($target.Name)"
    exit 1
}

# 5. Resolve destination folder (custom user choice or auto-detection)
$dest = $null

# If custom storage or folder path is specified:
if ($StorageName -or $FolderPath) {
    $chosenStorage = $null
    if ($StorageName) {
        foreach ($sub in $storageItems) {
            if ($sub.Name -eq $StorageName -or $sub.Name -like "*$StorageName*") {
                $chosenStorage = $sub
                break
            }
        }
    }
    if (-not $chosenStorage) {
        $chosenStorage = $storageItems.Item(0)
    }

    if ($chosenStorage) {
        $curr = $chosenStorage.GetFolder
        if ($FolderPath) {
            $parts = $FolderPath -split "[\\/]"
            foreach ($p in $parts) {
                $pClean = $p.Trim()
                if (-not $pClean) { continue }
                $found = $null
                foreach ($child in $curr.Items()) {
                    if ($child.Name -eq $pClean) {
                        $childF = $child.GetFolder
                        if ($childF) { $found = $childF; break }
                    }
                }
                if ($found) { $curr = $found } else { break }
            }
        }
        $dest = $curr
    }
}

# Auto-detect default writable folder if no custom destination was specified
if (-not $dest) {
    foreach ($sub in $storageItems) {
        if ($sub.Name -match "Internal|Storage|Phone|Shared|SD") {
            $subF = $sub.GetFolder
            if ($subF) {
                foreach ($f in $subF.Items()) {
                    if ($f.Name -match "^(Download|Documents)") {
                        $dest = $f.GetFolder
                        break
                    }
                }
                if (-not $dest) {
                    $dest = $subF
                }
            }
            if ($dest) { break }
        } elseif ($sub.Name -match "^(Download|Documents)") {
            $dest = $sub.GetFolder
            break
        }
    }
}

if (-not $dest -or $dest -eq $storage) {
    Write-Error "NO_VALID_STORAGE_DESTINATION: Cannot write to root device without storage container."
    exit 1
}

# 6. Copy file or folder recursively with progress reporting
function Find-MtpChild($folder, [string]$itemName) {
    if (-not $folder -or [string]::IsNullOrWhiteSpace($itemName)) { return $null }
    try {
        $p = $folder.ParseName($itemName)
        if ($p) { return $p }
    } catch {}
    try {
        foreach ($it in @($folder.Items())) {
            if ($it.Name -eq $itemName) { return $it }
        }
    } catch {}
    return $null
}

function Ensure-MtpSubfolder($parentFolder, [string]$subName) {
    $existing = Find-MtpChild $parentFolder $subName
    if ($existing -and $existing.IsFolder) {
        $f = $existing.GetFolder
        if ($f) { return $f }
    }

    # Try native Shell NewFolder first
    try {
        $parentFolder.NewFolder($subName)
    } catch {}

    for ($i = 0; $i -lt 10; $i++) {
        Start-Sleep -Milliseconds 250
        $created = Find-MtpChild $parentFolder $subName
        if ($created -and $created.IsFolder) {
            $f = $created.GetFolder
            if ($f) { return $f }
        }
    }

    # Fallback: CopyHere an empty local directory (supported by all Android WPD drivers)
    $tmpRoot = Join-Path $env:TEMP ("mtp_mkdir_" + [Guid]::NewGuid().ToString("N").Substring(0, 8))
    $tmpDir = Join-Path $tmpRoot $subName
    try {
        New-Item -ItemType Directory -Path $tmpDir -Force | Out-Null
        $parentFolder.CopyHere($tmpDir, 20)
        for ($i = 0; $i -lt 24; $i++) {
            Start-Sleep -Milliseconds 250
            $created = Find-MtpChild $parentFolder $subName
            if ($created -and $created.IsFolder) {
                $f = $created.GetFolder
                if ($f) { return $f }
            }
        }
    } catch {} finally {
        Remove-Item -LiteralPath $tmpRoot -Recurse -Force -ErrorAction SilentlyContinue
    }
    return $null
}

function Copy-LocalFileToMtp($localFilePath, $localSize, $destMtpFolder) {
    $name = [System.IO.Path]::GetFileName($localFilePath)
    try {
        $destMtpFolder.CopyHere($localFilePath, 20)
    } catch {
        return $false
    }

    $loops = [Math]::Max(24, [int]($localSize / 524288) + 24)
    for ($i = 0; $i -lt $loops; $i++) {
        Start-Sleep -Milliseconds 250
        $found = Find-MtpChild $destMtpFolder $name
        if ($found) {
            if ($localSize -le 0) { return $true }
            $sz = 0
            try { $sz = [int64]$found.Size } catch {}
            if ($sz -gt 0 -or $i -ge 4) { return $true }
        }
    }
    return $false
}

function Copy-LocalDirToMtp($localDirPath, $destMtpParent, $state) {
    $dirName = [System.IO.Path]::GetFileName($localDirPath)
    $targetSub = Ensure-MtpSubfolder $destMtpParent $dirName
    if (-not $targetSub) {
        throw "FAILED_TO_CREATE_MTP_FOLDER: $dirName"
    }

    $directFiles = @(Get-ChildItem -LiteralPath $localDirPath -File)
    foreach ($f in $directFiles) {
        $ok = Copy-LocalFileToMtp $f.FullName $f.Length $targetSub
        if (-not $ok) {
            throw "FAILED_TO_COPY_MTP_FILE: $($f.FullName)"
        }
        $state.done++
        $pct = [int]([Math]::Min(99, ($state.done / [Math]::Max(1, $state.total)) * 100))
        Write-Output "PROGRESS: $pct|Copied $($f.Name)"
    }

    $directDirs = @(Get-ChildItem -LiteralPath $localDirPath -Directory)
    foreach ($sub in $directDirs) {
        Copy-LocalDirToMtp $sub.FullName $targetSub $state
        $state.done++
        $pct = [int]([Math]::Min(99, ($state.done / [Math]::Max(1, $state.total)) * 100))
        Write-Output "PROGRESS: $pct|Copied folder $($sub.Name)"
    }
}

if ($isFolder) {
    $srcFiles = @(Get-ChildItem -LiteralPath $FilePath -Recurse -File)
    $srcDirs = @(Get-ChildItem -LiteralPath $FilePath -Recurse -Directory)
    $totalUnits = $srcFiles.Count + $srcDirs.Count
    $state = @{ done = 0; total = [Math]::Max(1, $totalUnits) }
    Write-Output "PROGRESS: 2|Starting folder transfer: $fileName"
    try {
        Copy-LocalDirToMtp $FilePath $dest $state
        Write-Output "PROGRESS: 100|Completed $fileName"
        Write-Output "STATUS: SUCCESS"
        exit 0
    } catch {
        Write-Error "MTP_FOLDER_TRANSFER_FAILED: $_"
        exit 1
    }
} else {
    $localSize = (Get-Item -LiteralPath $FilePath).Length
    Write-Output "PROGRESS: 10|Copying $fileName"
    $ok = Copy-LocalFileToMtp $FilePath $localSize $dest
    if ($ok) {
        Write-Output "PROGRESS: 100|Completed $fileName"
        Write-Output "STATUS: SUCCESS"
        exit 0
    } else {
        Write-Error "MTP_FILE_TRANSFER_FAILED: $fileName"
        exit 1
    }
}
