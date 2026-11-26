import os
import sys
import socket
from pathlib import Path
from unittest.mock import patch, MagicMock

sys.path.insert(0, os.path.abspath("src"))

import commands
import file_transfer
import file_transfer.discovery as discovery
from file_transfer.tcp_adapter import TCPTransportAdapter


class DummySpeaker:
    def __init__(self):
        self.spoken = []
    def speak(self, text, lang="en", **kwargs):
        self.spoken.append(text)
        cb = kwargs.get("on_start_playing")
        if cb:
            cb()


class DummyAssistant:
    def __init__(self):
        self.speaker = DummySpeaker()
        self.displayed = []
    def display_output(self, text):
        self.displayed.append(text)


def test_parse_whisper_to_variants():
    print("--- [1] Testing Speech Command Parsing Variants ---")
    cases = [
        ("jarvis send folder vnsgu to redmi 13C 5G", "vnsgu", "redmi 13c 5g", True),
        ("jarvis send folder vnsgu two galaxy s24", "vnsgu", "galaxy s24", True),
        ("jarvis send folder docs. To Pixel 8.", "docs", "pixel 8", True),
        ("send file report.pdf towards iphone 15", "report.pdf", "iphone 15", False),
        ("jarvis send folder vngsugo2remi 13C 5g", "vngsugo", "remi 13c 5g", True),
        ("jarvis send folder projeckt2galaxy s24", "projeckt", "galaxy s24", True),
    ]
    for phrase, exp_file, exp_dev, exp_folder in cases:
        res = commands.parse_send_file_command(phrase)
        assert res["filename"] == exp_file, f"{phrase}: expected file '{exp_file}', got '{res['filename']}'"
        assert res["device_name"] == exp_dev, f"{phrase}: expected dev '{exp_dev}', got '{res['device_name']}'"
        assert res["is_folder"] is exp_folder, f"{phrase}: expected is_folder={exp_folder}"
    print("PASS: parse_send_file_command handles 'to', 'two', 'towards', and sentence dots cleanly.")


def test_self_and_router_filtering():
    print("--- [2] Testing Self PC and Router Gateway Filtering ---")
    my_host = socket.gethostname()
    local_ip = discovery.get_local_ip()
    assert discovery.is_self_device(local_ip, my_host) is True
    assert discovery.is_self_device("192.168.99.99", my_host) is True
    assert discovery.is_self_device("192.168.29.86", "Pixel 8") is False

    # Non-hotspot gateway IPs / router names filtered out; phone hotspots kept
    with patch.object(discovery, "get_arp_mac", return_value="aa:bb:cc:11:22:33"):
        assert discovery.is_likely_router_ip("192.168.29.1", "Device (192.168.29.1)") is True
        assert discovery.is_likely_router_ip("192.168.29.1", "reliance.reliance") is True
        assert discovery.is_likely_router_ip("192.168.43.1", "Device (192.168.43.1)") is False
    print("PASS: Self PC and ISP router gateways are filtered out while phone hotspots remain valid.")


def test_usb_found_skips_wifi_and_bluetooth():
    print("--- [3] Testing USB Found -> Do NOT Search Wi-Fi or Bluetooth ---")
    tmp_folder = Path.cwd() / "_tmp_test_send_folder"
    tmp_folder.mkdir(exist_ok=True)
    try:
        assistant = DummyAssistant()
        send_info = {
            "filename": tmp_folder.name,
            "filepath": str(tmp_folder),
            "device_name": "Galaxy S24",
            "transport": None,
            "is_move": False,
            "is_folder": True,
        }
        wifi_called = False
        bt_called = False

        def fail_if_wifi(*args, **kwargs):
            nonlocal wifi_called
            wifi_called = True
            raise AssertionError("Wi-Fi discovery must NOT be called when USB succeeds!")

        def fail_if_bt(*args, **kwargs):
            nonlocal bt_called
            bt_called = True
            raise AssertionError("Bluetooth discovery must NOT be called when USB succeeds!")

        with patch("mtp_gui.MTPBackend.get_connected_devices", return_value=["Galaxy S24"]), \
             patch("mtp_gui.MTPBackend.get_storages", return_value=[{"name": "Internal storage", "is_sd": False}]), \
             patch.object(discovery, "get_discovery_service", side_effect=fail_if_wifi), \
             patch("commands_bluetooth.get_paired_bluetooth_devices", side_effect=fail_if_bt), \
             patch("file_transfer.transfer_file", return_value=True) as mock_transfer:
            ok = commands.execute_send_file_command(send_info, assistant)
            assert ok is True
            assert not wifi_called
            assert not bt_called
            mock_transfer.assert_called_once()
            passed_dev = mock_transfer.call_args[0][1]
            assert passed_dev["transport"] == "usb"
            assert passed_dev["Name"] == "Galaxy S24"
    finally:
        if tmp_folder.exists():
            tmp_folder.rmdir()
    print("PASS: USB hit stops immediately without searching Wi-Fi or Bluetooth.")


def test_wifi_found_creates_qr_without_list_or_bluetooth():
    print("--- [4] Testing USB Missing + Wi-Fi Found -> Direct QR & Do NOT Scan Bluetooth or Show List ---")
    tmp_folder = Path.cwd() / "_tmp_test_send_folder_wifi"
    tmp_folder.mkdir(exist_ok=True)
    try:
        assistant = DummyAssistant()
        send_info = {
            "filename": tmp_folder.name,
            "filepath": str(tmp_folder),
            "device_name": "OnePlus 12",
            "transport": None,
            "is_move": False,
            "is_folder": True,
        }

        class FakeDiscoverySvc:
            def __init__(self):
                self.lock = MagicMock()
                self.lock.__enter__ = lambda s: None
                self.lock.__exit__ = lambda s, *a: None
                self.devices = {}
            def get_discovered_lan_devices(self):
                return [
                    {"Name": "OnePlus 12", "Id": "192.168.1.55", "Type": "LAN", "assistant_installed": False},
                    {"Name": "Other Phone", "Id": "192.168.1.56", "Type": "LAN", "assistant_installed": False},
                ]

        with patch("mtp_gui.MTPBackend.get_connected_devices", return_value=[]), \
             patch("mtp_gui.MTPBackend.get_storages", return_value=[]), \
             patch.object(discovery, "get_local_ip", return_value="192.168.1.10"), \
             patch.object(discovery, "get_discovery_service", return_value=FakeDiscoverySvc()), \
             patch("commands_bluetooth.get_paired_bluetooth_devices", side_effect=AssertionError("Must NOT scan Bluetooth when found on Wi-Fi!")), \
             patch.object(commands, "choose_device_flow", side_effect=AssertionError("Must NOT show Discovered devices list!")), \
             patch.object(TCPTransportAdapter, "_start_web_share", return_value=True) as mock_qr, \
             patch.object(TCPTransportAdapter, "_transfer_assistant", side_effect=AssertionError("Should go directly to QR when assistant_installed=False")):
            ok = commands.execute_send_file_command(send_info, assistant)
            assert ok is True
            mock_qr.assert_called_once()
            assert not any("Discovered devices:" in d for d in assistant.displayed)
    finally:
        if tmp_folder.exists():
            tmp_folder.rmdir()
    print("PASS: Wi-Fi match goes directly to QR Web Share without listing devices or scanning Bluetooth.")


def test_wifi_found_unnamed_device_creates_qr_without_list():
    print("--- [5] Testing USB Missing + Wi-Fi Peer Found (No Device Name) -> Direct QR, No List, No BT ---")
    tmp_folder = Path.cwd() / "_tmp_test_send_folder_wifi_noname"
    tmp_folder.mkdir(exist_ok=True)
    try:
        assistant = DummyAssistant()
        send_info = {
            "filename": tmp_folder.name,
            "filepath": str(tmp_folder),
            "device_name": None,
            "transport": None,
            "is_move": False,
            "is_folder": True,
        }

        class FakeDiscoverySvc:
            def __init__(self):
                self.lock = MagicMock()
                self.lock.__enter__ = lambda s: None
                self.lock.__exit__ = lambda s, *a: None
                self.devices = {}
            def get_discovered_lan_devices(self):
                return [{"Name": "Pixel 8", "Id": "192.168.1.70", "Type": "LAN", "assistant_installed": False}]

        with patch("mtp_gui.MTPBackend.get_connected_devices", return_value=[]), \
             patch.object(discovery, "get_local_ip", return_value="192.168.1.10"), \
             patch.object(discovery, "get_discovery_service", return_value=FakeDiscoverySvc()), \
             patch("commands_bluetooth.get_paired_bluetooth_devices", side_effect=AssertionError("Must NOT scan Bluetooth!")), \
             patch.object(commands, "choose_device_flow", side_effect=AssertionError("Must NOT show device list!")), \
             patch.object(TCPTransportAdapter, "_start_web_share", return_value=True) as mock_qr:
            ok = commands.execute_send_file_command(send_info, assistant)
            assert ok is True
            mock_qr.assert_called_once()
    finally:
        if tmp_folder.exists():
            tmp_folder.rmdir()
    print("PASS: Unnamed Wi-Fi send creates QR directly without showing device list or scanning Bluetooth.")


def test_bluetooth_direct_connect_when_usb_and_wifi_not_found():
    print("--- [6] Testing USB Missing + Wi-Fi Device Not Found -> QR + GUI Bluetooth Transfer Button ---")
    from file_transfer.tcp_adapter import BluetoothFallbackRequestedError
    tmp_folder = Path.cwd() / "_tmp_test_send_folder_bt"
    tmp_folder.mkdir(exist_ok=True)
    (tmp_folder / "sub").mkdir(exist_ok=True)
    (tmp_folder / "sub" / "hello.txt").write_text("hi")
    try:
        assistant = DummyAssistant()
        send_info = {
            "filename": tmp_folder.name,
            "filepath": str(tmp_folder),
            "device_name": "Redmi 13C 5G",
            "transport": None,
            "is_move": False,
            "is_folder": True,
        }

        class EmptyDiscoverySvc:
            def __init__(self):
                self.lock = MagicMock()
                self.lock.__enter__ = lambda s: None
                self.lock.__exit__ = lambda s, *a: None
                self.devices = {}
            def get_discovered_lan_devices(self):
                return []

        bt_devices = [
            {"Name": "Redmi 13C 5G", "Id": "Bluetooth#Bluetoothe4:70:b8:4c:0f:e4-0c:ed:c8:40:5b:5d", "Type": "Classic", "ConnectionStatus": "Disconnected"},
            {"Name": "KDM-Z4 JackPods", "Id": "Bluetooth#Bluetooth00:11:22:33:44:55-11:22:33:44:55:66", "Type": "Classic", "ConnectionStatus": "Disconnected"},
        ]

        # 1. When PC is on Wi-Fi but target device wasn't discovered: generate QR and offer BT button
        with patch("mtp_gui.MTPBackend.get_connected_devices", return_value=[]), \
             patch.object(discovery, "get_local_ip", return_value="192.168.1.10"), \
             patch.object(discovery, "get_connected_wifi_ssid_and_gateway", return_value=("HomeFiber", "192.168.1.1")), \
             patch.object(discovery, "get_discovery_service", return_value=EmptyDiscoverySvc()), \
             patch("commands_bluetooth.get_paired_bluetooth_devices", side_effect=AssertionError("Must show QR first instead of auto-scanning BT while on Wi-Fi")), \
             patch.object(TCPTransportAdapter, "_start_web_share", return_value=True) as mock_qr:
            ok = commands.execute_send_file_command(send_info, assistant)
            assert ok is True
            mock_qr.assert_called_once()
            assert mock_qr.call_args.kwargs.get("wifi_device_not_found") is True

        # 2. Clicking GUI 'Transfer via Bluetooth' button switches directly to Bluetooth OBEX push
        with patch("mtp_gui.MTPBackend.get_connected_devices", return_value=[]), \
             patch.object(discovery, "get_local_ip", return_value="192.168.1.10"), \
             patch.object(discovery, "get_connected_wifi_ssid_and_gateway", return_value=("HomeFiber", "192.168.1.1")), \
             patch.object(discovery, "get_discovery_service", return_value=EmptyDiscoverySvc()), \
             patch("commands_bluetooth.get_paired_bluetooth_devices", return_value=bt_devices), \
             patch.object(commands, "choose_device_flow", side_effect=AssertionError("Must NOT show device list for Bluetooth!")), \
             patch("file_transfer.discovery.is_receiver_assistant_available", return_value=False), \
             patch.object(TCPTransportAdapter, "_start_web_share", side_effect=BluetoothFallbackRequestedError("BT btn clicked")) as mock_qr_btn, \
             patch("file_transfer.bluetooth_adapter.obex_push_file", return_value=True) as mock_obex:
            ok = commands.execute_send_file_command(send_info, assistant)
            assert ok is True
            mock_qr_btn.assert_called_once()
            mock_obex.assert_called_once()
            mac_arg, sent_path = mock_obex.call_args[0]
            assert mac_arg == "0C:ED:C8:40:5B:5D"
            assert str(sent_path).endswith(".zip")
            assert not any("Discovered devices:" in d for d in assistant.displayed)

        # 3. When PC is completely offline from Wi-Fi (127.0.0.1), falls back directly to Bluetooth
        with patch("mtp_gui.MTPBackend.get_connected_devices", return_value=[]), \
             patch.object(discovery, "get_local_ip", return_value="127.0.0.1"), \
             patch("commands_bluetooth.get_paired_bluetooth_devices", return_value=bt_devices), \
             patch("file_transfer.discovery.is_receiver_assistant_available", return_value=False), \
             patch("file_transfer.bluetooth_adapter.obex_push_file", return_value=True) as mock_obex_off:
            ok = commands.execute_send_file_command(send_info, assistant)
            assert ok is True
            mock_obex_off.assert_called_once()
    finally:
        import shutil
        if tmp_folder.exists():
            shutil.rmtree(tmp_folder)
    print("PASS: Wi-Fi not-found generates QR with GUI Bluetooth switch button, and offline falls back to Bluetooth.")


def test_explicit_transport_hierarchy_overrides():
    print("--- [7] Testing Explicit Transport Priority Overrides ('by wifi', 'by bluetooth') ---")
    tmp_file = Path.cwd() / "_tmp_test_explicit.txt"
    tmp_file.write_text("test data")
    try:
        # 1. Explicit Wi-Fi skips USB & Bluetooth and directly creates QR even if device didn't answer ping
        assistant = DummyAssistant()
        send_wifi = {
            "filename": tmp_file.name,
            "filepath": str(tmp_file),
            "device_name": "Pixel 8",
            "transport": "wifi",
            "is_move": False,
            "is_folder": False,
        }
        class EmptyDiscoverySvc:
            def __init__(self):
                self.lock = MagicMock()
                self.lock.__enter__ = lambda s: None
                self.lock.__exit__ = lambda s, *a: None
                self.devices = {}
            def get_discovered_lan_devices(self):
                return []

        with patch("mtp_gui.MTPBackend.get_connected_devices", side_effect=AssertionError("Explicit Wi-Fi must NOT scan USB first!")), \
             patch("commands_bluetooth.get_paired_bluetooth_devices", side_effect=AssertionError("Explicit Wi-Fi must NOT scan Bluetooth!")), \
             patch.object(discovery, "get_local_ip", return_value="192.168.1.10"), \
             patch.object(discovery, "get_discovery_service", return_value=EmptyDiscoverySvc()), \
             patch.object(TCPTransportAdapter, "_start_web_share", return_value=True) as mock_qr:
            assert commands.execute_send_file_command(send_wifi, assistant) is True
            mock_qr.assert_called_once()

        # 2. Explicit Bluetooth skips USB & Wi-Fi and directly connects over Bluetooth
        send_bt = {
            "filename": tmp_file.name,
            "filepath": str(tmp_file),
            "device_name": "Galaxy S24",
            "transport": "bluetooth",
            "is_move": False,
            "is_folder": False,
        }
        bt_devs = [{"Name": "Galaxy S24", "Id": "Bluetooth#Bluetooth00:00:00:00:00:00-aa:bb:cc:dd:ee:ff", "Type": "Classic", "ConnectionStatus": "Disconnected"}]
        with patch("mtp_gui.MTPBackend.get_connected_devices", side_effect=AssertionError("Explicit BT must NOT scan USB first!")), \
             patch.object(discovery, "get_discovery_service", side_effect=AssertionError("Explicit BT must NOT scan Wi-Fi first!")), \
             patch("commands_bluetooth.get_paired_bluetooth_devices", return_value=bt_devs), \
             patch("file_transfer.discovery.is_receiver_assistant_available", return_value=False), \
             patch("file_transfer.bluetooth_adapter.obex_push_file", return_value=True) as mock_obex:
            assert commands.execute_send_file_command(send_bt, assistant) is True
            mock_obex.assert_called_once()
            assert mock_obex.call_args[0][0] == "AA:BB:CC:DD:EE:FF"
    finally:
        if tmp_file.exists():
            tmp_file.unlink()
    print("PASS: Explicit Wi-Fi and Bluetooth transports follow their own strict priority without scanning lower layers.")


def test_fuzzy_folder_and_glued_to_resolution():
    print("--- [8] Testing Glued '2', Fuzzy Folder Typo & End-to-End Resolution ---")
    desktop = Path.home() / "Desktop"
    vnsgu_dir = desktop / "VNSGU"
    if vnsgu_dir.exists():
        # Exact ASR error strings reported
        parsed1 = commands.parse_send_file_command("jarvis send folder vngsugo2remi 13C 5g")
        assert parsed1["filename"] == "vngsugo"
        assert parsed1["device_name"] == "remi 13c 5g"
        found1 = commands._find_in_fast_dirs(parsed1["filename"], True, allow_fuzzy=True)
        assert found1 is not None and found1.name.lower() == "vnsgu", f"Expected VNSGU, got {found1}"

        parsed2 = commands.parse_send_file_command("Jarvis send folder vmsgu to redmi 13C 5G")
        found2 = commands._find_in_fast_dirs(parsed2["filename"], True, allow_fuzzy=True)
        assert found2 is not None and found2.name.lower() == "vnsgu", f"Expected VNSGU for vmsgu, got {found2}"

        # Dropped 'to' separator completely
        assistant = DummyAssistant()
        send_dropped = commands.parse_send_file_command("Jarvis send folder vmsgu redmi 13C 5G")
        assert send_dropped["device_name"] is None
        with patch("mtp_gui.MTPBackend.get_connected_devices", return_value=["Redmi 13C 5G"]), \
             patch("mtp_gui.MTPBackend.get_storages", return_value=[{"name": "Internal shared storage", "is_sd": False}]), \
             patch("file_transfer.transfer_file", return_value=True) as mock_tx:
            assert commands.execute_send_file_command(send_dropped, assistant) is True
            mock_tx.assert_called_once()
            assert mock_tx.call_args[0][0].name.lower() == "vnsgu"
            assert mock_tx.call_args[0][1]["Name"] == "Redmi 13C 5G"

    # Generic non-hardcoded folder typo test
    tmp_proj = Path.cwd() / "ProjectDocs"
    tmp_proj.mkdir(exist_ok=True)
    try:
        resolved = commands._find_in_fast_dirs("projecktdocs", True, allow_fuzzy=True)
        assert resolved is not None and resolved.name == "ProjectDocs", f"Expected ProjectDocs, got {resolved}"
    finally:
        if tmp_proj.exists():
            tmp_proj.rmdir()
    print("PASS: Glued '2', phonetic/fuzzy folder resolution, and dropped-'to' splitting verified.")


def test_usb_gui_multi_storage_scan_and_wifi_native_wizard():
    print("--- [9] Testing USB Multi-Storage GUI Scan & Wi-Fi Native Wizard Web Server ---")
    import json
    import urllib.request
    import threading
    from http.server import HTTPServer
    from PySide6.QtWidgets import QApplication
    from PySide6.QtCore import Qt
    from mtp_gui import MTPStorageBrowserDialog, MTPBackend
    from file_transfer.tcp_adapter import WebShareHandler

    app = QApplication.instance() or QApplication(sys.argv)
    tmp_dir = Path.cwd() / "_tmp_wizard_folder"
    sub_dir = tmp_dir / "nested"
    sub_dir.mkdir(parents=True, exist_ok=True)
    (sub_dir / "sample.txt").write_text("native wizard payload")

    try:
        fake_storages = [
            {"name": "Internal shared storage", "is_sd": False},
            {"name": "SD card", "is_sd": True},
        ]
        fake_items_map = {
            "Internal shared storage": [
                {"name": "Download", "is_folder": True, "size": 0, "size_str": "Folder"},
                {"name": "Documents", "is_folder": True, "size": 0, "size_str": "Folder"},
            ],
            "SD card": [
                {"name": "Backup", "is_folder": True, "size": 0, "size_str": "Folder"},
            ],
        }

        with patch.object(MTPBackend, "list_folder", side_effect=lambda dev, st, fp="", proc_holder=None: fake_items_map.get(st, [])):
            dlg = MTPStorageBrowserDialog(
                device_name="Galaxy Test",
                file_to_send=tmp_dir,
                storages=fake_storages,
            )
            # Let AllStorageScanWorker finish scanning both storages
            import time
            deadline = time.time() + 3.0
            while dlg.scan_worker and dlg.scan_worker.isRunning() and time.time() < deadline:
                app.processEvents()
                time.sleep(0.02)
            app.processEvents()

            assert dlg.storage_combo.count() == 2
            assert dlg.storage_tree.topLevelItemCount() == 2
            # Verify destination selection on single-click of folder row
            dlg._on_tree_item_clicked(dlg.storage_tree.topLevelItem(1), 0)
            assert dlg.current_storage == "SD card"
            dlg.table.selectRow(0)
            app.processEvents()
            assert dlg._effective_destination_folder() == "Backup"
            dlg.close()

        # Verify Wi-Fi Native Wizard HTML & Folder Manifest Endpoints
        server = HTTPServer(("127.0.0.1", 0), WebShareHandler)
        port = server.server_port
        server.file_path = tmp_dir
        server.source_path = tmp_dir
        server.is_directory = True
        server.host_ip = "127.0.0.1"
        server.port = port
        server.request_device_name = "TestHost"
        server.done_event = threading.Event()
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=3) as r:
                html = r.read().decode("utf-8")
                assert "showDirectoryPicker" in html
                assert "showSaveFilePicker" in html
                assert "navigator.share" in html
                assert "Chrome SD Card" not in html
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/folder-manifest", timeout=3) as r:
                manifest = json.loads(r.read().decode("utf-8"))
                assert manifest["folder"] == tmp_dir.name
                assert any(f["rel_path"] == "nested/sample.txt" for f in manifest["files"])
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/folder-file?path=nested/sample.txt", timeout=3) as r:
                assert r.read().decode("utf-8") == "native wizard payload"
        finally:
            server.shutdown()
            server.server_close()
    finally:
        import shutil
        if tmp_dir.exists():
            shutil.rmtree(tmp_dir)
    print("PASS: USB multi-storage scanner GUI & Wi-Fi native OS wizard endpoints verified.")


if __name__ == "__main__":
    test_parse_whisper_to_variants()
    test_self_and_router_filtering()
    test_usb_found_skips_wifi_and_bluetooth()
    test_wifi_found_creates_qr_without_list_or_bluetooth()
    test_wifi_found_unnamed_device_creates_qr_without_list()
    test_bluetooth_direct_connect_when_usb_and_wifi_not_found()
    test_explicit_transport_hierarchy_overrides()
    test_fuzzy_folder_and_glued_to_resolution()
    test_usb_gui_multi_storage_scan_and_wifi_native_wizard()
    print("\nALL LAZY HIERARCHY & TRANSFER TESTS PASSED!")
