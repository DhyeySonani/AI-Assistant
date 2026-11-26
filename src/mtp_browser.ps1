param(
    [Parameter(Mandatory=$false)][AllowEmptyString()]
    [string]$DeviceName = "",
    [Parameter(Mandatory=$false)][AllowEmptyString()]
    [string]$Action = "list_storages",
    [Parameter(Mandatory=$false)][AllowEmptyString()]
    [string]$StorageName = "",
    [Parameter(Mandatory=$false)][AllowEmptyString()]
    [string]$FolderPath = "",
    [Parameter(Mandatory=$false)][AllowEmptyString()]
    [string]$NewFolderName = "",
    [Parameter(Mandatory=$false)][AllowEmptyString()]
    [string]$SourceFilePath = "",
    [Parameter(Mandatory=$false)][AllowEmptyString()]
    [string]$TargetName = "",
    [Parameter(Mandatory=$false)][AllowEmptyString()]
    [string]$DestStorageName = "",
    [Parameter(Mandatory=$false)][AllowEmptyString()]
    [string]$DestFolderPath = "",
    [Parameter(Mandatory=$false)][AllowEmptyString()]
    [string]$LocalDestPath = "",
    [Parameter(Mandatory=$false)]
    [switch]$MoveToPC
)

$shell = New-Object -ComObject Shell.Application
$myComp = $shell.NameSpace(17) # ssfDRIVES
if (-not $myComp) {
    Write-Output "[]"
    exit 1
}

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
    Write-Output '{"error": "TARGET_DEVICE_NOT_FOUND"}'
    exit 1
}

$storageRoot = $target.GetFolder
if (-not $storageRoot) {
    Write-Output '{"error": "TARGET_DEVICE_NO_FOLDER"}'
    exit 1
}

$storageItems = $storageRoot.Items()
if (-not $storageItems -or $storageItems.Count -eq 0) {
    Write-Output '{"error": "DEVICE_IN_CHARGING_MODE_OR_LOCKED"}'
    exit 1
}

# Action 1: List Storage Volumes (Internal shared storage, SD Card, etc.)
if ($Action -eq "list_storages") {
    $storages = @()
    foreach ($sub in $storageItems) {
        $storages += @{
            name = $sub.Name
            is_sd = ($sub.Name -match "SD|Card|External")
        }
    }
    $storages | ConvertTo-Json -Compress
    exit 0
}

# Helper: Resolve a storage volume and subfolder path inside it
function Resolve-MtpFolder($allStorages, [string]$targetStorage, [string]$subPath) {
    $chosenStorage = $null
    if ($targetStorage) {
        foreach ($sub in $allStorages) {
            if ($sub.Name -eq $targetStorage -or $sub.Name -like "*$targetStorage*") {
                $chosenStorage = $sub
                break
            }
        }
    }
    if (-not $chosenStorage) {
        $chosenStorage = $allStorages.Item(0)
    }
    if (-not $chosenStorage) { return $null }

    $folder = $chosenStorage.GetFolder
    if ($subPath) {
        $parts = $subPath -split "[\\/]"
        foreach ($p in $parts) {
            $pClean = $p.Trim()
            if (-not $pClean) { continue }
            $foundChild = $null
            foreach ($child in $folder.Items()) {
                if ($child.Name -eq $pClean) {
                    $childF = $child.GetFolder
                    if ($childF) {
                        $foundChild = $childF
                        break
                    }
                }
            }
            if ($foundChild) {
                $folder = $foundChild
            } else {
                return $null
            }
        }
    }
    return $folder
}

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

function Delete-MtpItemSafe($parentFolder, [string]$itemName) {
    $targetItem = Find-MtpChild $parentFolder $itemName
    if (-not $targetItem) { return $false }

    # Prefer silent IFileOperation via Shell parsing path to avoid confirmation popups
    $deletedSilent = $false
    try {
        if (-not ("WpdSilentOps" -as [type])) {
            $csDef = @'
using System;
using System.Runtime.InteropServices;

[ComImport, Guid("3ad05575-8857-4850-9277-11b85bdb8e09"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
public interface IWpdFileOp {
    uint Advise(IntPtr pfops, out uint pdwCookie);
    uint Unadvise(uint dwCookie);
    uint SetOperationFlags(uint dwOperationFlags);
    uint SetProgressMessage(string pszMessage);
    uint SetProgressDialog(IntPtr popd);
    uint SetProperties(IntPtr pproparray);
    uint SetOwnerWindow(IntPtr hwndOwner);
    uint ApplyPropertiesToItem(IntPtr psiItem);
    uint ApplyPropertiesToItems(IntPtr punkItems);
    uint RenameItem(IntPtr psiItem, string pszNewName, IntPtr pfopsItem);
    uint RenameItems(IntPtr pUnkItems, string pszNewName);
    uint MoveItem(IntPtr psiItem, IntPtr psiDestinationFolder, string pszNewName, IntPtr pfopsItem);
    uint MoveItems(IntPtr punkItems, IntPtr psiDestinationFolder);
    uint CopyItem(IntPtr psiItem, IntPtr psiDestinationFolder, string pszCopyName, IntPtr pfopsItem);
    uint CopyItems(IntPtr punkItems, IntPtr psiDestinationFolder);
    uint DeleteItem(IntPtr psiItem, IntPtr pfopsItem);
    uint DeleteItems(IntPtr punkItems);
    uint NewItem(IntPtr psiDestinationFolder, uint dwFileAttributes, string pszName, string pszTemplateName, IntPtr pfopsItem);
    uint PerformOperations();
    uint GetAnyOperationsAborted(out bool pfAnyOperationsAborted);
}

[ComImport, Guid("43826d1e-e718-42ee-bc55-a1e261c37bfe"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
public interface IWpdShellItem {
    void BindToHandler(IntPtr pbc, ref Guid bhid, ref Guid riid, out IntPtr ppv);
    void GetParent(out IWpdShellItem ppsi);
    void GetDisplayName(uint sigdnName, out IntPtr ppszName);
    void GetAttributes(uint sfgaoMask, out uint psfgaoAttribs);
    void Compare(IWpdShellItem psi, uint hint, out int piOrder);
}

public class WpdSilentOps {
    [DllImport("shell32.dll", CharSet = CharSet.Unicode, PreserveSig = false)]
    public static extern void SHCreateItemFromParsingName(string pszPath, IntPtr pbc, ref Guid riid, [MarshalAs(UnmanagedType.Interface)] out IWpdShellItem ppv);

    public static bool DeleteParsingPath(string parsingPath) {
        if (string.IsNullOrEmpty(parsingPath)) return false;
        Guid shellItemGuid = new Guid("43826d1e-e718-42ee-bc55-a1e261c37bfe");
        IWpdShellItem shellItem;
        SHCreateItemFromParsingName(parsingPath, IntPtr.Zero, ref shellItemGuid, out shellItem);
        if (shellItem == null) return false;
        Type opType = Type.GetTypeFromCLSID(new Guid("3ad05575-8857-4850-9277-11b85bdb8e09"));
        IWpdFileOp op = (IWpdFileOp)Activator.CreateInstance(opType);
        op.SetOperationFlags(0x0414u); // FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI
        IntPtr pItem = Marshal.GetIUnknownForObject(shellItem);
        try {
            op.DeleteItem(pItem, IntPtr.Zero);
            uint hr = op.PerformOperations();
            bool aborted = false;
            op.GetAnyOperationsAborted(out aborted);
            return (hr == 0 && !aborted);
        } finally {
            Marshal.Release(pItem);
        }
    }
}
'@
            Add-Type -TypeDefinition $csDef -ErrorAction Stop
        }
        $deletedSilent = [WpdSilentOps]::DeleteParsingPath($targetItem.Path)
    } catch {
        $deletedSilent = $false
    }

    if (-not $deletedSilent) {
        try { $targetItem.InvokeVerb("delete") } catch {}
    }

    for ($i = 0; $i -lt 16; $i++) {
        Start-Sleep -Milliseconds 250
        $stillThere = Find-MtpChild $parentFolder $itemName
        if (-not $stillThere) { return $true }
    }
    return $deletedSilent
}

function Count-MtpItemsForPull($mtpItem) {
    if (-not $mtpItem) { return 0 }
    if (-not $mtpItem.IsFolder) { return 1 }
    $total = 1
    try {
        $subF = $mtpItem.GetFolder
        if ($subF) {
            foreach ($ch in @($subF.Items())) {
                $total += (Count-MtpItemsForPull $ch)
            }
        }
    } catch {}
    return $total
}

function Copy-MtpItemToLocal($shellApp, $mtpItem, [string]$localParentDir, $state) {
    $name = $mtpItem.Name
    if ([string]::IsNullOrWhiteSpace($name)) { return }
    if (-not (Test-Path -LiteralPath $localParentDir)) {
        New-Item -ItemType Directory -Path $localParentDir -Force | Out-Null
    }

    if ($mtpItem.IsFolder) {
        $destSub = Join-Path $localParentDir $name
        if (-not (Test-Path -LiteralPath $destSub)) {
            New-Item -ItemType Directory -Path $destSub -Force | Out-Null
        }
        $subF = $mtpItem.GetFolder
        if ($subF) {
            foreach ($ch in @($subF.Items())) {
                Copy-MtpItemToLocal $shellApp $ch $destSub $state
            }
        }
        $state.done++
        $pct = [int]([Math]::Min(99, ($state.done / [Math]::Max(1, $state.total)) * 100))
        Write-Output "PROGRESS: $pct|Pulled folder $name"
    } else {
        $localShellDest = $shellApp.NameSpace($localParentDir)
        if (-not $localShellDest) {
            throw "LOCAL_DEST_NAMESPACE_ERROR: $localParentDir"
        }
        $localShellDest.CopyHere($mtpItem, 20)
        $expectedFile = Join-Path $localParentDir $name
        $mtpSize = 0
        try { $mtpSize = [int64]$mtpItem.Size } catch {}
        $loops = [Math]::Max(24, [int]($mtpSize / 524288) + 24)
        $pulled = $false
        for ($i = 0; $i -lt $loops; $i++) {
            Start-Sleep -Milliseconds 250
            if (Test-Path -LiteralPath $expectedFile) {
                $len = (Get-Item -LiteralPath $expectedFile).Length
                if ($mtpSize -le 0 -or $len -ge $mtpSize -or ($len -gt 0 -and $i -ge 6)) {
                    $pulled = $true
                    break
                }
            }
        }
        if (-not $pulled -and -not (Test-Path -LiteralPath $expectedFile)) {
            throw "FAILED_TO_PULL_MTP_FILE: $name"
        }
        $state.done++
        $pct = [int]([Math]::Min(99, ($state.done / [Math]::Max(1, $state.total)) * 100))
        Write-Output "PROGRESS: $pct|Pulled $name"
    }
}

$currFolder = Resolve-MtpFolder $storageItems $StorageName $FolderPath
if (-not $currFolder) {
    Write-Output '{"error": "STORAGE_OR_FOLDER_NOT_FOUND"}'
    exit 1
}

# Action 2: List contents of current folder (subfolders and files)
if ($Action -eq "list_folder") {
    $items = @()
    try {
        foreach ($item in $currFolder.Items()) {
            $itemName = $item.Name
            if ([string]::IsNullOrWhiteSpace($itemName)) { continue }
            $isFolder = $false
            try {
                if ($item.IsFolder -or $item.GetFolder) { $isFolder = $true }
            } catch {}
            
            $size = 0
            if (-not $isFolder) {
                try { $size = $item.Size } catch {}
            }

            $sizeStr = ""
            if ($isFolder) {
                $sizeStr = "Folder"
            } elseif ($size -gt 1048576) {
                $sizeStr = [string]::Format("{0:N1} MB", $size / 1048576.0)
            } elseif ($size -gt 1024) {
                $sizeStr = [string]::Format("{0:N1} KB", $size / 1024.0)
            } elseif ($size -gt 0) {
                $sizeStr = [string]::Format("{0} B", $size)
            } else {
                $sizeStr = "File"
            }

            $items += @{
                name = $itemName
                is_folder = $isFolder
                size = $size
                size_str = $sizeStr
                modify_date = ""
            }
        }
    } catch {}

    # Sort folders first, then files alphabetically
    $sorted = $items | Sort-Object @{Expression={-not $_.is_folder}}, @{Expression={$_.name.ToLower()}}
    if ($sorted.Count -eq 0) {
        Write-Output "[]"
    } else {
        $sorted | ConvertTo-Json -Compress
    }
    exit 0
}

# Action 3: Create New Folder inside current MTP folder
if ($Action -eq "new_folder") {
    if ([string]::IsNullOrWhiteSpace($NewFolderName)) {
        Write-Output '{"error": "MISSING_FOLDER_NAME"}'
        exit 1
    }
    $createdFolder = Ensure-MtpSubfolder $currFolder $NewFolderName.Trim()
    if ($createdFolder) {
        Write-Output ('{"status": "SUCCESS", "folder": "' + $NewFolderName.Trim().Replace('"', '\"') + '"}')
        exit 0
    }
    Write-Output '{"error": "CREATE_FOLDER_FAILED"}'
    exit 1
}

# Action 4: Delete File or Folder from MTP device
if ($Action -eq "delete_item") {
    if ([string]::IsNullOrWhiteSpace($TargetName)) {
        Write-Output '{"error": "MISSING_TARGET_NAME"}'
        exit 1
    }
    $ok = Delete-MtpItemSafe $currFolder $TargetName
    if ($ok) {
        Write-Output ('{"status": "SUCCESS", "deleted": "' + $TargetName.Replace('"', '\"') + '"}')
        exit 0
    }
    Write-Output '{"error": "DELETE_FAILED"}'
    exit 1
}

# Action 5: Move File or Folder to another Storage / Folder on the same MTP device
if ($Action -eq "move_item") {
    if ([string]::IsNullOrWhiteSpace($TargetName)) {
        Write-Output '{"error": "MISSING_TARGET_NAME"}'
        exit 1
    }
    $targetItem = Find-MtpChild $currFolder $TargetName
    if (-not $targetItem) {
        Write-Output '{"error": "TARGET_ITEM_NOT_FOUND"}'
        exit 1
    }
    $destFolderObj = Resolve-MtpFolder $storageItems $DestStorageName $DestFolderPath
    if (-not $destFolderObj) {
        Write-Output '{"error": "DEST_FOLDER_NOT_FOUND"}'
        exit 1
    }

    Write-Output "PROGRESS: 15|Moving $TargetName..."
    $moved = $false
    try {
        $destFolderObj.MoveHere($targetItem, 20)
        for ($i = 0; $i -lt 40; $i++) {
            Start-Sleep -Milliseconds 250
            $arrived = Find-MtpChild $destFolderObj $TargetName
            $stillAtSrc = Find-MtpChild $currFolder $TargetName
            if ($arrived -and -not $stillAtSrc) {
                $moved = $true
                break
            }
            if ($arrived -and $i -ge 8) {
                if (Delete-MtpItemSafe $currFolder $TargetName) {
                    $moved = $true
                }
                break
            }
        }
    } catch {}

    # Cross-storage reliable fallback: pull locally to temp dir -> upload recursively -> delete source
    if (-not $moved) {
        $tmpStage = Join-Path $env:TEMP ("mtp_move_" + [Guid]::NewGuid().ToString("N").Substring(0, 8))
        try {
            New-Item -ItemType Directory -Path $tmpStage -Force | Out-Null
            $totalUnits = [Math]::Max(1, (Count-MtpItemsForPull $targetItem))
            $state = @{ done = 0; total = $totalUnits }
            Copy-MtpItemToLocal $shell $targetItem $tmpStage $state
            $stagedPath = Join-Path $tmpStage $targetItem.Name
            if (Test-Path -LiteralPath $stagedPath -PathType Container) {
                $upFiles = @(Get-ChildItem -LiteralPath $stagedPath -Recurse -File)
                $upDirs = @(Get-ChildItem -LiteralPath $stagedPath -Recurse -Directory)
                $upState = @{ done = 0; total = [Math]::Max(1, $upFiles.Count + $upDirs.Count) }
                Copy-LocalDirToMtp $stagedPath $destFolderObj $upState
            } elseif (Test-Path -LiteralPath $stagedPath) {
                $sz = (Get-Item -LiteralPath $stagedPath).Length
                $ok = Copy-LocalFileToMtp $stagedPath $sz $destFolderObj
                if (-not $ok) { throw "COPY_TO_DEST_FAILED" }
            }
            $moved = Delete-MtpItemSafe $currFolder $TargetName
        } catch {
            $moved = $false
        } finally {
            Remove-Item -LiteralPath $tmpStage -Recurse -Force -ErrorAction SilentlyContinue
        }
    }

    if ($moved) {
        Write-Output "PROGRESS: 100|Moved $TargetName"
        Write-Output ('{"status": "SUCCESS", "moved": "' + $TargetName.Replace('"', '\"') + '"}')
        exit 0
    }
    Write-Output '{"error": "MOVE_FAILED"}'
    exit 1
}

# Action 6: Copy or Move File/Folder from MTP device to Assistant Device (PC)
if ($Action -eq "pull_to_pc") {
    if ([string]::IsNullOrWhiteSpace($TargetName) -or [string]::IsNullOrWhiteSpace($LocalDestPath)) {
        Write-Output '{"error": "MISSING_PULL_ARGS"}'
        exit 1
    }
    $targetItem = Find-MtpChild $currFolder $TargetName
    if (-not $targetItem) {
        Write-Output '{"error": "TARGET_ITEM_NOT_FOUND"}'
        exit 1
    }
    if (-not (Test-Path -LiteralPath $LocalDestPath)) {
        New-Item -ItemType Directory -Path $LocalDestPath -Force | Out-Null
    }
    $LocalDestPath = (Resolve-Path -LiteralPath $LocalDestPath).Path

    $totalUnits = [Math]::Max(1, (Count-MtpItemsForPull $targetItem))
    $state = @{ done = 0; total = $totalUnits }
    Write-Output "PROGRESS: 2|Saving $($targetItem.Name) to PC..."
    try {
        Copy-MtpItemToLocal $shell $targetItem $LocalDestPath $state
        if ($MoveToPC.IsPresent) {
            Write-Output "PROGRESS: 95|Removing source $($targetItem.Name) from device..."
            $null = Delete-MtpItemSafe $currFolder $TargetName
        }
        Write-Output "PROGRESS: 100|Saved $($targetItem.Name) to PC"
        Write-Output ('{"status": "SUCCESS", "filename": "' + $targetItem.Name.Replace('"', '\"') + '"}')
        exit 0
    } catch {
        Write-Output '{"error": "PULL_TO_PC_FAILED"}'
        exit 1
    }
}

# Action 7: Transfer local file or folder recursively into current MTP folder
if ($Action -eq "transfer") {
    if (-not $SourceFilePath -or -not (Test-Path -LiteralPath $SourceFilePath)) {
        Write-Output '{"error": "SOURCE_PATH_NOT_FOUND"}'
        exit 1
    }
    $SourceFilePath = (Resolve-Path -LiteralPath $SourceFilePath).Path
    $srcFileName = [System.IO.Path]::GetFileName($SourceFilePath)
    $isSrcFolder = (Test-Path -LiteralPath $SourceFilePath -PathType Container)

    if ($isSrcFolder) {
        $srcFiles = @(Get-ChildItem -LiteralPath $SourceFilePath -Recurse -File)
        $srcDirs = @(Get-ChildItem -LiteralPath $SourceFilePath -Recurse -Directory)
        $totalUnits = $srcFiles.Count + $srcDirs.Count
        $state = @{ done = 0; total = [Math]::Max(1, $totalUnits) }
        Write-Output "PROGRESS: 2|Starting folder transfer: $srcFileName"
        try {
            Copy-LocalDirToMtp $SourceFilePath $currFolder $state
            Write-Output "PROGRESS: 100|Completed $srcFileName"
            Write-Output ('{"status": "SUCCESS", "filename": "' + $srcFileName.Replace('"', '\"') + '"}')
            exit 0
        } catch {
            Write-Output '{"error": "COPYHERE_FOLDER_FAILED"}'
            exit 1
        }
    } else {
        $localSize = (Get-Item -LiteralPath $SourceFilePath).Length
        Write-Output "PROGRESS: 10|Copying $srcFileName"
        $ok = Copy-LocalFileToMtp $SourceFilePath $localSize $currFolder
        if ($ok) {
            Write-Output "PROGRESS: 100|Completed $srcFileName"
            Write-Output ('{"status": "SUCCESS", "filename": "' + $srcFileName.Replace('"', '\"') + '"}')
            exit 0
        } else {
            Write-Output '{"error": "COPYHERE_FILE_FAILED"}'
            exit 1
        }
    }
}
