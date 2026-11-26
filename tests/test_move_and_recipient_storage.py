import os
import sys
import shutil
import tempfile
from pathlib import Path

# Add project root to path
sys.path.insert(0, r"d:\AI asssistant\Text to speech\src")

from commands import parse_send_file_command
from file_transfer.web_share_page import render_web_share_html
from file_transfer.tcp_adapter import TCPTransportAdapter
from file_transfer.bluetooth_adapter import BluetoothTransportAdapter

def test_parsing():
    print("Testing parse_send_file_command...")
    
    # 1. Standard copy
    res1 = parse_send_file_command("send file prompt.txt to redmi 13c 5g")
    assert res1 is not None, "Failed res1"
    assert res1["filename"] == "prompt.txt", f"res1 filename: {res1['filename']}"
    assert res1["is_move"] is False, f"res1 is_move should be False, got {res1['is_move']}"
    assert "redmi" in res1["device_name"].lower(), f"res1 device: {res1['device_name']}"
    print("  [PASS] Standard copy: prompt.txt -> is_move=False")

    # 2. Move command
    res2 = parse_send_file_command("move file prompt.txt to redmi 13c 5g")
    assert res2 is not None, "Failed res2"
    assert res2["filename"] == "prompt.txt", f"res2 filename: {res2['filename']}"
    assert res2["is_move"] is True, f"res2 is_move should be True, got {res2['is_move']}"
    print("  [PASS] Move command: prompt.txt -> is_move=True")

    # 3. Cut command on folder
    res3 = parse_send_file_command("cut folder my_data to redmi 13c 5g")
    assert res3 is not None, "Failed res3"
    assert res3["filename"] == "my_data", f"res3 filename: {res3['filename']}"
    assert res3["is_move"] is True, f"res3 is_move should be True, got {res3['is_move']}"
    print("  [PASS] Cut folder command: my_data -> is_move=True")

    # 4. Trailing 'and delete'
    res4 = parse_send_file_command("send file prompt.txt to redmi and delete")
    assert res4 is not None, "Failed res4"
    assert res4["filename"] == "prompt.txt", f"res4 filename: {res4['filename']}"
    assert res4["is_move"] is True, f"res4 is_move should be True, got {res4['is_move']}"
    print("  [PASS] 'and delete' trigger: prompt.txt -> is_move=True")

    # 5. Trailing 'and remove'
    res5 = parse_send_file_command("transfer folder docs to redmi and remove")
    assert res5 is not None, "Failed res5"
    assert res5["filename"] == "docs", f"res5 filename: {res5['filename']}"
    assert res5["is_move"] is True, f"res5 is_move should be True, got {res5['is_move']}"
    print("  [PASS] 'and remove' trigger: docs -> is_move=True")

    # 6. Wifi folder transfer
    res6 = parse_send_file_command("transfer folder my_project by wifi to redmi 13c 5g")
    assert res6 is not None, "Failed res6"
    assert res6["filename"] == "my_project", f"res6 filename: {res6['filename']}"
    assert res6["transport"] == "wifi", f"res6 transport: {res6['transport']}"
    assert res6["is_move"] is False, f"res6 is_move should be False, got {res6['is_move']}"
    print("  [PASS] Wifi folder transfer: my_project -> transport=wifi, is_move=False")

def test_web_page_recipient_storage():
    print("\nTesting recipient web page rendering...")
    test_dummy = Path(__file__)
    html = render_web_share_html(
        file_path=test_dummy,
        host_ip="192.168.1.10",
        port=12345,
        is_directory=False
    )
    # Check that it exposes native cross-platform OS storage & upload APIs
    assert "showSaveFilePicker" in html, "Missing showSaveFilePicker"
    assert "showDirectoryPicker" in html, "Missing showDirectoryPicker"
    assert "navigator.share" in html, "Missing navigator.share"
    assert "webkitdirectory" in html, "Missing folder upload support"
    print("  [PASS] Web share HTML exposes native cross-platform OS save/upload pickers.")

def test_qr_and_folder_packaging():
    print("\nTesting QR generation and folder archiving...")
    import qrcode
    qr = qrcode.QRCode(box_size=4, border=2)
    qr.add_data("http://192.168.1.10:12345/")
    qr.make(fit=True)
    temp_dir = tempfile.mkdtemp()
    try:
        qr_file = Path(temp_dir) / "test_qr.png"
        img = qr.make_image(fill_color="black", back_color="white")
        img.save(str(qr_file))
        assert qr_file.exists() and qr_file.stat().st_size > 0
        print(f"  [PASS] QR code generated successfully ({qr_file.stat().st_size} bytes)")

        # Folder archiving test
        dummy_folder = Path(temp_dir) / "sample_folder"
        dummy_folder.mkdir()
        (dummy_folder / "file1.txt").write_text("Hello 1")
        (dummy_folder / "sub").mkdir()
        (dummy_folder / "sub" / "file2.txt").write_text("Hello 2")

        zip_archive = shutil.make_archive(str(dummy_folder), "zip", root_dir=dummy_folder)
        assert os.path.exists(zip_archive)
        print(f"  [PASS] Folder zip archive created ({os.path.getsize(zip_archive)} bytes)")
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)

if __name__ == "__main__":
    test_parsing()
    test_web_page_recipient_storage()
    test_qr_and_folder_packaging()
    print("\nALL VERIFICATIONS PASSED SUCCESSFULLY!")
