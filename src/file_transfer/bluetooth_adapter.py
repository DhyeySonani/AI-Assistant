import sys
import socket
import subprocess
import time
import re
from pathlib import Path
from file_transfer.base import BaseTransportAdapter

def clean_mac_address(device_id: str) -> str:
    if not device_id:
        return ""
    # Handle Windows PnP IDs like "Bluetooth#Bluetoothe4:70:b8:4c:0f:e4-0c:ed:c8:40:5b:5d"
    # A valid MAC uses consistent separators (all ':' or all '-'), never mixed across octets.
    matches = re.findall(r"(?<![0-9a-fA-F])(?:(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}|(?:[0-9a-fA-F]{2}-){5}[0-9a-fA-F]{2})(?![0-9a-fA-F])", device_id)
    if matches:
        return matches[-1].replace("-", ":").upper()
        
    # Find raw 12-digit hex sequence
    matches_raw = re.findall(r"\b[0-9a-fA-F]{12}\b", device_id)
    if matches_raw:
        raw_mac = matches_raw[-1].upper()
        return ":".join(raw_mac[i:i+2] for i in range(0, 12, 2))
        
    return device_id.strip()

def is_fsquirt_running() -> bool:
    if sys.platform != "win32":
        return False
    try:
        startupinfo = None
        if hasattr(subprocess, 'STARTUPINFO'):
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            startupinfo.wShowWindow = subprocess.SW_HIDE
        output = subprocess.check_output(
            ["tasklist", "/FI", "IMAGENAME eq fsquirt.exe"],
            text=True,
            startupinfo=startupinfo
        )
        return "fsquirt.exe" in output
    except Exception:
        return False

def obex_push_file(target_mac: str, file_path: Path, progress_cb=None) -> bool:
    import struct
    import socket

    target_mac = clean_mac_address(target_mac)
    filename = file_path.name
    try:
        with open(file_path, "rb") as f:
            file_data = f.read()
    except Exception as e:
        print(f"[OBEX] Failed to read file: {e}")
        return False

    if progress_cb:
        try:
            progress_cb(0, f"Connecting via Bluetooth OBEX to {target_mac}...")
        except Exception:
            pass

    connect_packet = struct.pack(">B H B B H", 0x80, 7, 0x10, 0x00, 0x2000)
    sock = None
    max_packet_size = 2048

    # Prioritize standard OBEX OPP channels first (12, 1, 2, 4, 9, 10, 19, 20, etc.)
    priority_channels = [12, 1, 2, 4, 9, 10, 19, 20, 3, 5, 6, 7, 8, 11, 13, 14, 15, 16, 17, 18]
    for idx, ch in enumerate(priority_channels):
        try:
            s = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_STREAM, socket.BTPROTO_RFCOMM)
            # Allow extra wakeup time on primary channel 12 for ACL paging
            s.settimeout(2.5 if idx == 0 else 0.8)
            s.connect((target_mac, ch))
            s.settimeout(5.0)
            s.sendall(connect_packet)
            resp = s.recv(1024)
            if resp and resp[0] == 0xA0:
                sock = s
                # Allow sufficient time on active OBEX socket for phone user to tap "Accept"
                sock.settimeout(45.0)
                print(f"[OBEX] Connected to OBEX OPP service on channel {ch}")
                if len(resp) >= 7:
                    max_packet_size = struct.unpack(">H", resp[5:7])[0]
                    max_packet_size = min(max_packet_size, 8192)
                if progress_cb:
                    try:
                        progress_cb(5, f"Connected (ch {ch}). Sending {filename}...")
                    except Exception:
                        pass
                break
            else:
                s.close()
        except Exception:
            continue

    if sock is None:
        print(f"[OBEX] Could not find or connect to OBEX OPP service on target device {target_mac}.")
        return False

    try:
        name_encoded = filename.encode('utf-16be') + b'\x00\x00'
        name_header = struct.pack(">B H", 0x01, len(name_encoded) + 3) + name_encoded
        total_len = len(file_data)
        length_header = struct.pack(">B I", 0xC3, total_len)

        headers_overhead = len(name_header) + len(length_header) + 3 + 3
        chunk_size = max_packet_size - headers_overhead
        if chunk_size < 256:
            chunk_size = 256

        if total_len == 0:
            body_header = struct.pack(">B H", 0x49, 3)
            payload = name_header + length_header + body_header
            put_packet = struct.pack(">B H", 0x82, len(payload) + 3) + payload
            sock.sendall(put_packet)
            resp = sock.recv(1024)
            if not resp or resp[0] not in (0xA0, 0x90):
                print(f"[OBEX] PUT failed. Response code: {resp[0] if resp else 'None'}")
                return False
            if progress_cb:
                try:
                    progress_cb(99, f"Sent {filename} (100%)")
                except Exception:
                    pass
        else:
            offset = 0
            while offset < total_len:
                chunk = file_data[offset : offset + chunk_size]
                is_final = (offset + len(chunk)) >= total_len

                body_header_type = 0x49 if is_final else 0x48
                body_header = struct.pack(">B H", body_header_type, len(chunk) + 3) + chunk

                put_opcode = 0x82 if is_final else 0x02

                if offset == 0:
                    payload = name_header + length_header + body_header
                else:
                    payload = body_header

                put_packet = struct.pack(">B H", put_opcode, len(payload) + 3) + payload

                sock.sendall(put_packet)
                resp = sock.recv(1024)

                expected_resp = 0xA0 if is_final else 0x90
                if not resp or (resp[0] != expected_resp and resp[0] != 0xA0 and resp[0] != 0x90):
                    print(f"[OBEX] PUT failed. Response code: {resp[0] if resp else 'None'}")
                    return False

                offset += len(chunk)
                pct = int(5 + (offset / total_len) * 94)
                if progress_cb:
                    try:
                        progress_cb(min(99, pct), f"Sending {filename} ({pct}%)")
                    except Exception:
                        pass

        disconnect_packet = struct.pack(">B H", 0x81, 3)
        sock.sendall(disconnect_packet)
        try:
            sock.recv(1024)
        except Exception:
            pass

        if progress_cb:
            try:
                progress_cb(100, f"Sent {filename} via Bluetooth.")
            except Exception:
                pass
        print("[OBEX] File sent successfully via direct OBEX connection.")
        return True
    except Exception as e:
        print(f"[OBEX] Error during file transfer: {e}")
        return False
    finally:
        sock.close()

class BluetoothTransportAdapter(BaseTransportAdapter):
    def can_handle(self, target_device: dict) -> bool:
        transport = (target_device.get("transport") or "").lower()
        if transport == "bluetooth":
            return True
        dtype = target_device.get("Type")
        device_id = target_device.get("Id", "")
        return dtype == "Classic" or ":" in device_id

    def transfer_file(self, file_path: Path, target_device: dict, assistant, assistant_available: bool) -> bool:
        tgt_name = target_device.get("Name") or "device"
        temp_zip = None
        temp_zip_dir = None
        is_dir = file_path.is_dir()
        if is_dir:
            import shutil
            from file_transfer.base import make_staging_dir
            temp_zip_dir = make_staging_dir("bt_zip_")
            base_archive = temp_zip_dir / file_path.name
            temp_zip = Path(shutil.make_archive(str(base_archive), 'zip', root_dir=file_path.parent, base_dir=file_path.name))
            effective_file_path = temp_zip
            print(f"[Bluetooth] Compressed folder '{file_path.name}' to archive '{temp_zip.name}' for Bluetooth transfer.")
        else:
            effective_file_path = file_path

        filename_clean = effective_file_path.name
        filesize = effective_file_path.stat().st_size
        
        try:
            return self._execute_transfer(effective_file_path, filename_clean, filesize, target_device, tgt_name, assistant, assistant_available)
        finally:
            if temp_zip and temp_zip.exists():
                try:
                    temp_zip.unlink(missing_ok=True)
                except Exception:
                    pass
            if temp_zip_dir is not None:
                shutil.rmtree(temp_zip_dir, ignore_errors=True)

    def _execute_transfer(self, file_path: Path, filename_clean: str, filesize: int, target_device: dict, tgt_name: str, assistant, assistant_available: bool) -> bool:
        signals = getattr(assistant, "signals", None) if assistant else None
        last_printed_pct = [-1]

        def emit_start(title: str, status: str):
            if signals and hasattr(signals, "transfer_progress_started"):
                try:
                    signals.transfer_progress_started.emit(title, status)
                except Exception:
                    pass

        def emit_progress(pct: int, status: str):
            pct_i = max(0, min(100, int(pct)))
            if pct_i != last_printed_pct[0]:
                last_printed_pct[0] = pct_i
                filled = int(20 * pct_i / 100)
                print(f"\r[Bluetooth] [{'#' * filled}{'-' * (20 - filled)}] {pct_i}% {status}", end="", flush=True)
            if signals and hasattr(signals, "transfer_progress_updated"):
                try:
                    signals.transfer_progress_updated.emit(pct_i, status)
                except Exception:
                    pass

        def emit_done(ok: bool, status: str):
            if last_printed_pct[0] >= 0:
                print()
            if signals and hasattr(signals, "transfer_progress_finished"):
                try:
                    signals.transfer_progress_finished.emit(bool(ok), status)
                except Exception:
                    pass

        # --- 1. If Assistant is Available (Assistant-Aware Flow) ---
        if assistant_available:
            sock = None
            target_mac = clean_mac_address(target_device.get("Id") or "")
            
            if hasattr(socket, 'AF_BLUETOOTH') and hasattr(socket, 'BTPROTO_RFCOMM'):
                for ch in range(1, 31):
                    try:
                        sock = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_STREAM, socket.BTPROTO_RFCOMM)
                        sock.settimeout(3.0)
                        sock.connect((target_mac, ch))
                        break
                    except Exception:
                        sock = None
            
            if sock is None:
                try:
                    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                    sock.settimeout(3.0)
                    sock.connect(("localhost", 12345))
                except Exception:
                    sock = None
                    
            if sock is None:
                print("System: Transfer failed")
                raise TimeoutError("TIMEOUT")
                
            try:
                import platform
                computer_name = platform.node()
                header = f"SEND_FILE|{filename_clean}|{filesize}|{computer_name}"
                sock.sendall(header.encode('utf-8'))
                
                response = sock.recv(1024).decode('utf-8', errors='ignore').strip()
                if response == "ACCEPT":
                    msg = f"File transfer accepted by {tgt_name}. Sending {filename_clean}..."
                    assistant.speaker.speak(msg, "en", on_start_playing=lambda: print(f"System: {msg}\n"))
                    emit_start(f"Bluetooth Send -> {tgt_name}", f"Sending {filename_clean}...")
                    sent_bytes = 0
                    total_bytes = max(1, int(filesize or file_path.stat().st_size or 1))
                    with open(file_path, "rb") as f:
                        while True:
                            chunk = f.read(16384)
                            if not chunk:
                                break
                            sock.sendall(chunk)
                            sent_bytes += len(chunk)
                            pct = min(99, int((sent_bytes / total_bytes) * 100))
                            emit_progress(pct, f"Sending {filename_clean} ({pct}%)")
                    emit_progress(100, f"Sent {filename_clean}")
                    emit_done(True, f"Successfully sent {filename_clean} to {tgt_name}.")

                    msg_done = f"Successfully sent {filename_clean} to {tgt_name}."
                    assistant.speaker.speak(msg_done, "en", on_start_playing=lambda: print(f"System: {msg_done}\n"))
                    sock.close()
                    return True
                elif response == "REJECT":
                    emit_done(False, f"Transfer rejected by {tgt_name}.")
                    print("System: Transfer failed")
                    sock.close()
                    raise ConnectionRefusedError("REJECT")
                else:
                    emit_done(False, f"Transfer timed out waiting for {tgt_name}.")
                    print("System: Transfer failed")
                    sock.close()
                    raise TimeoutError("TIMEOUT")
            except (ConnectionRefusedError, TimeoutError):
                raise
            except Exception as e:
                emit_done(False, f"Bluetooth send failed: {e}")
                print("System: Transfer failed")
                if sock:
                    sock.close()
                raise TimeoutError("TIMEOUT")
                
        # --- 2. If Assistant is NOT Available (No-Assistant Flow) ---
        else:
            def report(status_text):
                print(f"System: {status_text}")
                assistant.speaker.speak(status_text, "en")
                time.sleep(0.3)

            target_mac = clean_mac_address(target_device.get("Id") or "")
            if not target_mac or ":" not in target_mac:
                # Look up paired device MAC by name without importing top-level commands circularly
                try:
                    from commands_bluetooth import get_paired_bluetooth_devices, get_match_score
                    paired = get_paired_bluetooth_devices() or []
                    for d in paired:
                        name = d.get("Name", "")
                        if tgt_name:
                            matched = False
                            if get_match_score(tgt_name, name) >= 40:
                                matched = True
                            elif name.lower() in tgt_name.lower() or tgt_name.lower() in name.lower():
                                matched = True
                            if matched:
                                target_mac = clean_mac_address(d.get("Id") or "")
                                if target_mac:
                                    break
                except Exception:
                    pass

            if not target_mac:
                raise ConnectionError(f"No valid Bluetooth address found for {tgt_name}.")

            filename_clean = file_path.name
            report("Preparing transfer...")
            emit_start(f"Bluetooth Transfer -> {tgt_name}", f"Preparing {filename_clean}...")
            report("Connecting...")
            
            from platform_utils import get_os_profile
            prof = get_os_profile()
            if prof == "windows":
                report("Transfer started...")
                print(f"[OBEX] Attempting programmatic OBEX transfer of {filename_clean} to {tgt_name} ({target_mac})...")
                obex_success = obex_push_file(target_mac, file_path, progress_cb=emit_progress)
                if obex_success:
                    emit_done(True, f"Sent {filename_clean} to {tgt_name}.")
                    report("Transfer completed...")
                    return True
                else:
                    emit_done(False, f"Bluetooth OBEX transfer to {tgt_name} failed or was rejected.")
                    print(f"[OBEX] Direct OBEX push to {tgt_name} failed or was rejected.")
                    raise ConnectionError(f"Bluetooth OBEX connection to {tgt_name} failed or was rejected.")
            elif prof == "macos":
                report("Transfer started...")
                try:
                    process = subprocess.Popen(["open", "-W", "-a", "Bluetooth File Exchange", str(file_path)])
                    rc = process.wait()
                    if rc != 0:
                        raise ConnectionError(f"Bluetooth File Exchange exited with code {rc}")
                    emit_done(True, f"Sent {filename_clean} to {tgt_name}.")
                    report("Transfer completed...")
                    return True
                except Exception as e:
                    raise ConnectionError(f"macOS Bluetooth transfer failed: {e}")
            elif prof in ("linux", "chromeos"):
                import shutil
                report("Transfer started...")
                cmds = []
                if shutil.which("bluetooth-sendto"):
                    cmds.append(["bluetooth-sendto", f"--device={target_mac}", str(file_path)])
                if shutil.which("blueman-sendto"):
                    cmds.append(["blueman-sendto", "--device", target_mac, str(file_path)])
                if shutil.which("bt-obex"):
                    cmds.append(["bt-obex", "-p", target_mac, str(file_path)])
                if shutil.which("obexftp"):
                    cmds.append(["obexftp", "--nopath", "--noconn", "--uuid", "none", "--bluetooth", target_mac, "-p", str(file_path)])
                last_err = None
                for cmd in cmds:
                    try:
                        process = subprocess.Popen(cmd)
                        if process.wait() == 0:
                            emit_done(True, f"Sent {filename_clean} to {tgt_name}.")
                            report("Transfer completed...")
                            return True
                    except Exception as e:
                        last_err = e
                raise ConnectionError(f"Linux/ChromeOS Bluetooth OBEX transfer failed (install bluez-obexd/blueman/obexftp): {last_err}")
            else:
                raise ConnectionError(f"Raw Bluetooth OBEX is sandbox-restricted on {prof}; please use Wi-Fi Web Share / QR.")
