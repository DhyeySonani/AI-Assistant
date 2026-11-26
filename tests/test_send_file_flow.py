import sys
import os
from pathlib import Path

sys.path.insert(0, os.path.abspath('src'))
from commands import parse_send_file_command

# Test parse_send_file_command
res = parse_send_file_command("send file tts.py to redmi 13C 5G")
assert res is not None
assert res["filename"] == "tts.py"
assert res["device_name"] == "redmi 13c 5g"
print("Command parse test PASSED")

# Test cancellation detection
cancel_words = ["cancel", "cancle", "stop", "abort", "exit", "quit", "never mind", "nevermind", "no", "band karo", "nahi"]
for w in ["cancel", "please cancle", "abort this", "stop", "never mind", "exit now"]:
    is_canc = any(w_word in w for w_word in cancel_words)
    assert is_canc, f"Failed to detect cancel in {w}"
print("Cancel words test PASSED")

# Test another command detection
for cmd in ["open youtube", "launch chrome", "what is the time", "search python", "lock my pc"]:
    is_other = any(k in cmd for k in ["open ", "launch ", "start ", "search ", "what is ", "what's ", "time", "date", "lock ", "unlock ", "translate "])
    assert is_other, f"Failed to detect other command in {cmd}"
print("Other command detection test PASSED")
