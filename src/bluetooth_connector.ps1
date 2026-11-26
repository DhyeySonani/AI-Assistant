param(
    [switch]$ListDevices,
    [string]$ConnectId,
    [string]$Type,
    [switch]$Disconnect,
    [switch]$DisableBluetooth,
    [switch]$EnableBluetooth
)

Add-Type -AssemblyName System.Runtime.WindowsRuntime

# Find the AsTask generic method
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | 
    Where-Object { 
        $_.Name -eq 'AsTask' -and 
        $_.GetParameters().Count -eq 1 -and 
        $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' 
    })[0]

function Await-WinRt {
    param($AsyncOp, $ResultType)
    if ($null -eq $AsyncOp) { return $null }
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($AsyncOp))
    $netTask.Wait(-1) | Out-Null
    return $netTask.Result
}

[void][Windows.Devices.Bluetooth.BluetoothDevice, Windows.Devices.Bluetooth, ContentType=WindowsRuntime]
[void][Windows.Devices.Bluetooth.BluetoothLEDevice, Windows.Devices.Bluetooth, ContentType=WindowsRuntime]
[void][Windows.Devices.Enumeration.DeviceInformation, Windows.Devices.Enumeration, ContentType=WindowsRuntime]
[void][Windows.Devices.Bluetooth.Rfcomm.RfcommDeviceServicesResult, Windows.Devices.Bluetooth, ContentType=WindowsRuntime]
[void][Windows.Devices.Bluetooth.GenericAttributeProfile.GattDeviceServicesResult, Windows.Devices.Bluetooth, ContentType=WindowsRuntime]
[void][Windows.Devices.Radios.Radio, Windows.Devices.Radios, ContentType=WindowsRuntime]
[void][Windows.Devices.Radios.RadioAccessStatus, Windows.Devices.Radios, ContentType=WindowsRuntime]
[void][Windows.Devices.Radios.RadioState, Windows.Devices.Radios, ContentType=WindowsRuntime]

if ($DisableBluetooth) {
    try {
        $adapterOp = [Windows.Devices.Bluetooth.BluetoothAdapter]::GetDefaultAsync()
        $adapter = Await-WinRt $adapterOp ([Windows.Devices.Bluetooth.BluetoothAdapter])
        if ($null -eq $adapter) {
            Write-Host "STATUS: BLUETOOTH_OFF"
            exit 0
        }
        $radioOp = $adapter.GetRadioAsync()
        $radio = Await-WinRt $radioOp ([Windows.Devices.Radios.Radio])
        if ($null -eq $radio) {
            Write-Host "STATUS: BLUETOOTH_OFF"
            exit 0
        }
        if ($radio.State -eq 2) {
            Write-Host "STATUS: DISABLED"
            exit 0
        }
        $stateOp = $radio.SetStateAsync([Windows.Devices.Radios.RadioState]::Off)
        $res = Await-WinRt $stateOp ([Windows.Devices.Radios.RadioAccessStatus])
        # Poll/Wait up to 2 seconds for it to become Off
        for ($k = 0; $k -lt 4; $k++) {
            if ($radio.State -eq 2) {
                break
            }
            Start-Sleep -Milliseconds 500
        }
        if ($radio.State -eq 2) {
            Write-Host "STATUS: DISABLED"
        } else {
            Write-Host "STATUS: FAILED"
        }
    } catch {
        Write-Host "STATUS: FAILED"
    }
    exit 0
}

if ($EnableBluetooth) {
    try {
        $adapterOp = [Windows.Devices.Bluetooth.BluetoothAdapter]::GetDefaultAsync()
        $adapter = Await-WinRt $adapterOp ([Windows.Devices.Bluetooth.BluetoothAdapter])
        if ($null -eq $adapter) {
            Write-Host "STATUS: BLUETOOTH_OFF"
            exit 0
        }
        $radioOp = $adapter.GetRadioAsync()
        $radio = Await-WinRt $radioOp ([Windows.Devices.Radios.Radio])
        if ($null -eq $radio) {
            Write-Host "STATUS: BLUETOOTH_OFF"
            exit 0
        }
        if ($radio.State -eq 1) {
            Write-Host "STATUS: ENABLED"
            exit 0
        }
        $accessOp = [Windows.Devices.Radios.Radio]::RequestAccessAsync()
        $access = Await-WinRt $accessOp ([Windows.Devices.Radios.RadioAccessStatus])
        if ($access -eq "Allowed" -or $access -eq 0) {
            $stateOp = $radio.SetStateAsync([Windows.Devices.Radios.RadioState]::On)
            $res = Await-WinRt $stateOp ([Windows.Devices.Radios.RadioAccessStatus])
            # Poll/Wait up to 3 seconds for it to become On
            for ($k = 0; $k -lt 6; $k++) {
                if ($radio.State -eq 1) {
                    break
                }
                Start-Sleep -Milliseconds 500
            }
        }
        if ($radio.State -eq 1) {
            Write-Host "STATUS: ENABLED"
        } else {
            Write-Host "STATUS: FAILED"
        }
    } catch {
        Write-Host "STATUS: FAILED"
    }
    exit 0
}

if ($Disconnect) {
    try {
        # If a specific device ID was provided, attempt to close its session cleanly without toggling host radio
        if (-not [string]::IsNullOrEmpty($ConnectId)) {
            $isLE = $Type -eq "LE"
            if ($isLE) {
                $BtDeviceOp = [Windows.Devices.Bluetooth.BluetoothLEDevice]::FromIdAsync($ConnectId)
                $BtDevice = Await-WinRt $BtDeviceOp ([Windows.Devices.Bluetooth.BluetoothLEDevice])
                if ($BtDevice) {
                    $BtDevice.Dispose()
                }
            } else {
                $BtDeviceOp = [Windows.Devices.Bluetooth.BluetoothDevice]::FromIdAsync($ConnectId)
                $BtDevice = Await-WinRt $BtDeviceOp ([Windows.Devices.Bluetooth.BluetoothDevice])
                if ($BtDevice) {
                    $BtDevice.Dispose()
                }
            }
        }
        Write-Host "STATUS: DISCONNECTED"
    } catch {
        Write-Host "STATUS: FAILED"
    }
    exit 0
}

# Check Bluetooth radio / adapter status and try to auto-enable if off
try {
    $adapterOp = [Windows.Devices.Bluetooth.BluetoothAdapter]::GetDefaultAsync()
    $adapter = Await-WinRt $adapterOp ([Windows.Devices.Bluetooth.BluetoothAdapter])
    if ($null -eq $adapter) {
        Write-Host "STATUS: BLUETOOTH_OFF"
        exit 0
    }
    $radioOp = $adapter.GetRadioAsync()
    $radio = Await-WinRt $radioOp ([Windows.Devices.Radios.Radio])
    if ($null -eq $radio) {
        Write-Host "STATUS: BLUETOOTH_OFF"
        exit 0
    }
    if ($radio.State -ne 1) {
        # Bluetooth is off/disabled. Attempt to turn it on automatically.
        $accessOp = [Windows.Devices.Radios.Radio]::RequestAccessAsync()
        $access = Await-WinRt $accessOp ([Windows.Devices.Radios.RadioAccessStatus])
        if ($access -eq "Allowed" -or $access -eq 0) {
            $stateOp = $radio.SetStateAsync([Windows.Devices.Radios.RadioState]::On)
            $result = Await-WinRt $stateOp ([Windows.Devices.Radios.RadioAccessStatus])
            if ($result -eq "Allowed" -or $result -eq 0) {
                # Poll/Wait up to 3 seconds for it to become On
                for ($k = 0; $k -lt 6; $k++) {
                    if ($radio.State -eq 1) {
                        break
                    }
                    Start-Sleep -Milliseconds 500
                }
            }
        }
        # Final check: if it failed to turn on, report off and exit
        if ($radio.State -ne 1) {
            Write-Host "STATUS: BLUETOOTH_OFF"
            exit 0
        }
    }
} catch {
    # Proceed anyway in case WinRT adapter lookup fails on non-standard Windows versions
}

if ($ListDevices) {
    $Selector = [Windows.Devices.Bluetooth.BluetoothDevice]::GetDeviceSelectorFromPairingState($true)
    $DevicesOp = [Windows.Devices.Enumeration.DeviceInformation]::FindAllAsync($Selector)
    $Devices = Await-WinRt $DevicesOp ([Windows.Devices.Enumeration.DeviceInformationCollection])

    $BleSelector = [Windows.Devices.Bluetooth.BluetoothLEDevice]::GetDeviceSelectorFromPairingState($true)
    $BleDevicesOp = [Windows.Devices.Enumeration.DeviceInformation]::FindAllAsync($BleSelector)
    $BleDevices = Await-WinRt $BleDevicesOp ([Windows.Devices.Enumeration.DeviceInformationCollection])

    $AllDevices = @()
    if ($Devices) {
        foreach ($d in $Devices) {
            $BtDeviceOp = [Windows.Devices.Bluetooth.BluetoothDevice]::FromIdAsync($d.Id)
            $BtDevice = Await-WinRt $BtDeviceOp ([Windows.Devices.Bluetooth.BluetoothDevice])
            $status = "Disconnected"
            if ($BtDevice -and ($BtDevice.ConnectionStatus -eq "Connected" -or $BtDevice.ConnectionStatus -eq 1)) {
                $status = "Connected"
            }
            $AllDevices += [PSCustomObject]@{ Name = $d.Name; Id = $d.Id; Type = "Classic"; ConnectionStatus = $status }
        }
    }
    if ($BleDevices) {
        foreach ($d in $BleDevices) {
            $BtDeviceOp = [Windows.Devices.Bluetooth.BluetoothLEDevice]::FromIdAsync($d.Id)
            $BtDevice = Await-WinRt $BtDeviceOp ([Windows.Devices.Bluetooth.BluetoothLEDevice])
            $status = "Disconnected"
            if ($BtDevice -and ($BtDevice.ConnectionStatus -eq "Connected" -or $BtDevice.ConnectionStatus -eq 1)) {
                $status = "Connected"
            }
            $AllDevices += [PSCustomObject]@{ Name = $d.Name; Id = $d.Id; Type = "LE"; ConnectionStatus = $status }
        }
    }

    $UniqueDevices = $AllDevices | Group-Object Id | ForEach-Object { $_.Group[0] }
    
    if ($UniqueDevices) {
        $UniqueDevices | ConvertTo-Json -Compress
    } else {
        "[]"
    }
    exit 0
}

if ([string]::IsNullOrEmpty($ConnectId)) {
    Write-Host "STATUS: INVALID_ARGS"
    exit 0
}

$isLE = $Type -eq "LE"

if ($isLE) {
    $BtDeviceOp = [Windows.Devices.Bluetooth.BluetoothLEDevice]::FromIdAsync($ConnectId)
    $BtDevice = Await-WinRt $BtDeviceOp ([Windows.Devices.Bluetooth.BluetoothLEDevice])
    if ($BtDevice) {
        $initialStatus = $BtDevice.ConnectionStatus
        if ($initialStatus -eq "Connected" -or $initialStatus -eq 1) {
            Write-Host "STATUS: ALREADY_CONNECTED"
            exit 0
        }
        # Query GATT services to force connection
        $GattOp = $BtDevice.GetGattServicesAsync()
        $GattResult = Await-WinRt $GattOp ([Windows.Devices.Bluetooth.GenericAttributeProfile.GattDeviceServicesResult])
        
        # Poll connection status for 45 seconds
        for ($i = 0; $i -lt 90; $i++) {
            if ($BtDevice.ConnectionStatus -eq "Connected" -or $BtDevice.ConnectionStatus -eq 1) {
                Write-Host "STATUS: CONNECTED"
                exit 0
            }
            Start-Sleep -Milliseconds 500
        }
        Write-Host "STATUS: TIMEOUT"
    } else {
        Write-Host "STATUS: FAILED_TO_OPEN_DEVICE"
    }
} else {
    $BtDeviceOp = [Windows.Devices.Bluetooth.BluetoothDevice]::FromIdAsync($ConnectId)
    $BtDevice = Await-WinRt $BtDeviceOp ([Windows.Devices.Bluetooth.BluetoothDevice])
    if ($BtDevice) {
        $initialStatus = $BtDevice.ConnectionStatus
        if ($initialStatus -eq "Connected" -or $initialStatus -eq 1) {
            Write-Host "STATUS: ALREADY_CONNECTED"
            exit 0
        }
        # Query RFCOMM services to force connection
        $RfcommOp = $BtDevice.GetRfcommServicesAsync()
        $RfcommResult = Await-WinRt $RfcommOp ([Windows.Devices.Bluetooth.Rfcomm.RfcommDeviceServicesResult])
        
        # Poll connection status for 45 seconds
        for ($i = 0; $i -lt 90; $i++) {
            if ($BtDevice.ConnectionStatus -eq "Connected" -or $BtDevice.ConnectionStatus -eq 1) {
                Write-Host "STATUS: CONNECTED"
                exit 0
            }
            Start-Sleep -Milliseconds 500
        }
        # Final connection check
        if ($BtDevice.ConnectionStatus -eq "Connected" -or $BtDevice.ConnectionStatus -eq 1) {
            Write-Host "STATUS: CONNECTED"
            exit 0
        }
        Write-Host "STATUS: TIMEOUT"
    } else {
        Write-Host "STATUS: FAILED_TO_OPEN_DEVICE"
    }
}
