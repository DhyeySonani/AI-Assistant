import sys
import os
sys.path.insert(0, os.path.abspath('src'))
from asr import WhisperEngine

print("Testing WhisperEngine instance caching...")
w1 = WhisperEngine(model_size="small", device="auto")
w2 = WhisperEngine(model_size="small", device="auto")

assert w1 is w2, "WhisperEngine failed to return cached singleton instance!"
print("WhisperEngine singleton caching PASSED (w1 is w2)")

# Test prompt IDs cache
assert hasattr(w1, "_prompt_ids_cache"), "WhisperEngine missing _prompt_ids_cache attribute"
print("WhisperEngine prompt IDs cache attribute exists PASSED")
