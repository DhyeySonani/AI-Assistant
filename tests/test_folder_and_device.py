import sys
import os
import shutil
from pathlib import Path

sys.path.insert(0, os.path.abspath("src"))

from commands import parse_send_file_command, choose_device_flow
from commands_apps import find_matches_system_wide
from file_transfer.discovery import resolve_lan_device_name

def test_parse_commands():
    print("--- [1] Testing Command Parsing ---")
    c1 = parse_send_file_command("jarvis send folder vnsgu to redmi 13C 5G")
    assert c1["filename"] == "vnsgu", f"Expected 'vnsgu', got {c1['filename']}"
    assert "redmi 13c" in c1["device_name"].lower(), f"Expected 'redmi 13c 5g', got {c1['device_name']}"
    assert c1["is_folder"] is True, f"Expected is_folder=True, got {c1['is_folder']}"
    print("PASS: c1 parse_send_file_command('jarvis send folder vnsgu to redmi 13C 5G')")

    c2 = parse_send_file_command("send directory project_docs to samsung galaxy s24")
    assert c2["filename"] == "project_docs", f"Expected 'project_docs', got {c2['filename']}"
    assert "samsung" in c2["device_name"].lower(), f"Expected 'samsung galaxy s24', got {c2['device_name']}"
    assert c2["is_folder"] is True, f"Expected is_folder=True, got {c2['is_folder']}"
    print("PASS: c2 arbitrary folder/device parse")

    c3 = parse_send_file_command("jarvis send file notes.txt to iphone 15")
    assert c3["filename"] == "notes.txt"
    assert c3["is_folder"] is False
    print("PASS: c3 normal file parse")

def test_folder_discovery():
    print("--- [2] Testing Folder Discovery ---")
    test_folder = Path.cwd() / "test_dummy_vnsgu_folder"
    test_folder.mkdir(exist_ok=True)
    try:
        # Test find_matches_system_wide
        matches1 = find_matches_system_wide("test_dummy_vnsgu_folder")
        assert any(m.name == "test_dummy_vnsgu_folder" and m.is_dir() for m in matches1), f"Folder not matched in matches1: {matches1}"
        print("PASS: find_matches_system_wide with exact name found folder")

        matches2 = find_matches_system_wide("folder test_dummy_vnsgu_folder")
        assert any(m.name == "test_dummy_vnsgu_folder" and m.is_dir() for m in matches2), f"Folder not matched in matches2: {matches2}"
        print("PASS: find_matches_system_wide with 'folder ...' prefix found folder")

        # Fuzzy match test
        matches3 = find_matches_system_wide("test dummy vnsgu folder")
        assert any(m.name == "test_dummy_vnsgu_folder" and m.is_dir() for m in matches3), f"Folder not matched in matches3: {matches3}"
        print("PASS: find_matches_system_wide with fuzzy spacing found folder")
    finally:
        if test_folder.exists():
            test_folder.rmdir()

def test_device_name_resolution():
    print("--- [3] Testing Device Name Resolution ---")
    import tempfile
    from unittest.mock import patch
    import file_transfer.discovery as disc

    with tempfile.TemporaryDirectory() as tmp:
        orig_file = disc._DEVICE_CACHE_FILE
        orig_cache = dict(disc._DEVICE_NAME_CACHE)
        try:
            disc._DEVICE_CACHE_FILE = Path(tmp) / "cache.json"
            disc._DEVICE_NAME_CACHE.clear()
            disc._CACHE_LOADED_STATE["path"] = None
            disc._CACHE_LOADED_STATE["mtime"] = None

            # Genuine non-randomized Xiaomi OUI resolves paired Redmi device accurately
            with patch.object(disc, "get_arp_mac", return_value="0c:ed:c8:11:22:33"), \
                 patch.object(disc, "get_known_mobile_devices", return_value=["Redmi 13C 5G"]), \
                 patch("socket.gethostbyaddr", side_effect=OSError("no rdns")):
                name = resolve_lan_device_name("192.168.29.86")
                print(f"Resolved '192.168.29.86' (Xiaomi OUI) to: '{name}'")
                assert name == "Redmi 13C 5G", f"Expected 'Redmi 13C 5G', got '{name}'"

            # Unknown randomized-MAC device on LAN must NOT be mislabeled as paired Redmi device
            with patch.object(disc, "get_arp_mac", return_value="96:c2:63:ab:a6:db"), \
                 patch.object(disc, "get_known_mobile_devices", return_value=["Redmi 13C 5G"]), \
                 patch("socket.gethostbyaddr", side_effect=OSError("no rdns")):
                unknown_name = resolve_lan_device_name("192.168.29.87")
                assert unknown_name == "Device (192.168.29.87)", f"Expected generic IP label, got '{unknown_name}'"
        finally:
            disc._DEVICE_CACHE_FILE = orig_file
            disc._DEVICE_NAME_CACHE.clear()
            disc._DEVICE_NAME_CACHE.update(orig_cache)
            disc._CACHE_LOADED_STATE["path"] = None
            disc._CACHE_LOADED_STATE["mtime"] = None
    print("PASS: resolve_lan_device_name resolves authentic OUI accurately and rejects random-MAC false positives")

def test_choose_device_flow_formatting():
    print("--- [4] Testing Device Display Formatting in choose_device_flow ---")
    import tempfile
    from unittest.mock import patch
    import file_transfer.discovery as disc
    devices = [
        {"Name": "DESKTOP-GI5SAIR", "Id": "192.168.29.30", "Type": "LAN"},
        {"Name": "reliance.reliance", "Id": "192.168.29.1", "Type": "LAN"},
        {"Name": "Device (192.168.29.86)", "Id": "192.168.29.86", "Type": "LAN"}
    ]
    
    # Mock assistant with headless or capture
    import numpy as np
    class DummySpeaker:
        def speak(self, *args, **kwargs): pass
    class DummyAssistant:
        speaker = DummySpeaker()
        def capture_utterance(self): return np.zeros(1600, dtype=np.float32)
        class dummy_whisper:
            def transcribe(self, audio): return "cancel", "", ""
        whisper = dummy_whisper()
    
    with tempfile.TemporaryDirectory() as tmp:
        orig_file = disc._DEVICE_CACHE_FILE
        orig_cache = dict(disc._DEVICE_NAME_CACHE)
        try:
            disc._DEVICE_CACHE_FILE = Path(tmp) / "cache.json"
            disc._DEVICE_NAME_CACHE.clear()
            disc._CACHE_LOADED_STATE["path"] = None
            disc._CACHE_LOADED_STATE["mtime"] = None
            with patch.object(disc, "get_arp_mac", return_value="0c:ed:c8:11:22:33"), \
                 patch.object(disc, "get_known_mobile_devices", return_value=["Redmi 13C 5G"]), \
                 patch("socket.gethostbyaddr", side_effect=OSError("no rdns")):
                choose_device_flow(devices, DummyAssistant())
        finally:
            disc._DEVICE_CACHE_FILE = orig_file
            disc._DEVICE_NAME_CACHE.clear()
            disc._DEVICE_NAME_CACHE.update(orig_cache)
            disc._CACHE_LOADED_STATE["path"] = None
            disc._CACHE_LOADED_STATE["mtime"] = None
    
    # Verify that Device (192.168.29.86) was resolved in the list
    assert devices[2]["Name"] == "Redmi 13C 5G", f"Expected 'Redmi 13C 5G', got '{devices[2]['Name']}'"
    print(f"PASS: Device list item 3 updated from 'Device (192.168.29.86)' to '{devices[2]['Name']}'")

if __name__ == "__main__":
    test_parse_commands()
    test_folder_discovery()
    test_device_name_resolution()
    test_choose_device_flow_formatting()
    print("\nALL TESTS PASSED SUCCESSFULLY!")
