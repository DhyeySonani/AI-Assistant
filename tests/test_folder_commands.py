import sys
import os
from pathlib import Path

sys.path.insert(0, os.path.abspath("src"))

from commands import parse_send_file_command

def test_repeated_folder_speech():
    print("--- Testing Repeated Folder Words ---")
    c1 = parse_send_file_command("jarvis send folder folder vnsgu to redmi 13C 5G")
    assert c1["filename"] == "vnsgu", f"Expected 'vnsgu', got '{c1['filename']}'"
    assert c1["is_folder"] is True, "Expected is_folder=True"
    print("PASS: 'jarvis send folder folder vnsgu to redmi 13C 5G'")

    c2 = parse_send_file_command("send folder folder my_project to laptop")
    assert c2["filename"] == "my_project", f"Expected 'my_project', got '{c2['filename']}'"
    assert c2["is_folder"] is True, "Expected is_folder=True"
    print("PASS: 'send folder folder my_project to laptop'")

    c3 = parse_send_file_command("jarvis send directory directory deep_data to phone")
    assert c3["filename"] == "deep_data", f"Expected 'deep_data', got '{c3['filename']}'"
    assert c3["is_folder"] is True, "Expected is_folder=True"
    print("PASS: 'jarvis send directory directory deep_data to phone'")

    c4 = parse_send_file_command("send the folder folder vnsgu into redmi 13c 5g")
    assert c4["filename"] == "vnsgu", f"Expected 'vnsgu', got '{c4['filename']}'"
    assert c4["is_folder"] is True, "Expected is_folder=True"
    print("PASS: 'send the folder folder vnsgu into redmi 13c 5g'")

if __name__ == "__main__":
    test_repeated_folder_speech()
    print("\nALL SPEECH REPEATED FOLDER PARSE TESTS PASSED!")
