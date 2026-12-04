import os
import shutil
from pathlib import Path
import re
import sys
import threading
import time
import webbrowser
from typing import Optional

from config import ROOT, LANGUAGE_LABELS, LANGUAGE_NAMES, PHONETIC_PHRASES, PHONETIC_WORDS
from audio import play_beep
from asr import detect_language_hybrid, preprocess_audio

# Explicitly import all functions from our sub-modules to maintain 100% backward compatibility
from commands_bluetooth import *
from commands_apps import *
from commands_translation import *
from commands_wifi import is_wifi_connect_command, execute_wifi_connect_command, is_connected_to_internet, ensure_internet_connection

def safe_display(assistant, text: str) -> None:
    if hasattr(assistant, "display_output") and callable(assistant.display_output):
        assistant.display_output(text)
    else:
        print(text)

def is_exit_command(text: str) -> bool:
    normalized = re.sub(r"[^\w\s]", "", text.lower().strip())
    return normalized in {"stop", "exit", "quit", "terminate", "thats it", "that is it"}

def parse_language_choice(transcription: str, detected_lang: str) -> Optional[str]:
    text = transcription.lower().strip()
    if is_exit_command(text):
        return "exit"
    for name, code in LANGUAGE_NAMES.items():
        if name in text:
            return code
    if detected_lang in LANGUAGE_LABELS:
        return detected_lang
    return None

def log_conversation(src_lang: str, src_text: str, tgt_lang: str, tgt_text: str) -> None:
    """Disabled by user privacy configuration. Strictly no conversations are logged."""
    pass

def map_phonetic_text(text: str) -> str:
    normalized = text.lower().strip()
    for phrase, eng in PHONETIC_PHRASES.items():
        normalized = re.sub(rf"\b{re.escape(phrase)}\b", eng, normalized)
    for word, eng in PHONETIC_WORDS.items():
        normalized = re.sub(rf"\b{re.escape(word)}\b", eng, normalized)
    return normalized

def parse_send_file_command(text: str) -> Optional[dict]:
    normalized = text.lower().strip()
    
    # 1. Detect transport
    transport = None
    if any(w in normalized for w in ["usb", "cable", "usb cable", "direct usb"]):
        transport = "usb"
    elif any(w in normalized for w in ["wifi", "wi-fi", "wi fi", "wlan", "hotspot", "lan", "network"]):
        transport = "wifi"
    elif any(w in normalized for w in ["bluetooth", "blue tooth", "bluttoth", "bt"]):
        transport = "bluetooth"
    elif any(w in normalized for w in ["all transport", "all transports", "all link", "any transport", "any way", "auto"]):
        transport = "all"
        
    send_verbs = [
        "send", "sent", "sand", "cent", "saint", "forward", "transfer", "share",
        "push", "deliver", "transmit", "dispatch", "bhej", "bhejo", "moklo",
        "move", "cut", "remove"
    ]
    is_send = any(re.search(rf"\b{re.escape(verb)}\b", normalized) for verb in send_verbs)
    is_file = any(re.search(rf"\b{re.escape(word)}\b", normalized) for word in [
        "file", "fille", "fyle", "phile", "document", "photo", "image", "doc", "video", "audio", "script",
        "folder", "directory", "dir"
    ])
    is_folder = any(re.search(rf"\b{re.escape(word)}\b", normalized) for word in [
        "folder", "directory", "dir"
    ])
    
    # Detect if user requested move / cut / delete / remove after transfer (cut-paste vs copy-paste)
    is_move = any(
        re.search(rf"\b{re.escape(trigger)}\b", normalized)
        for trigger in [
            "move", "cut", "delete", "remove", "cut paste",
            "delete after", "remove after", "and delete", "and remove"
        ]
    )
    
    # Implied send: if a filename with a known extension (.py, .txt, .pdf, etc.) or a file/folder keyword
    # is present along with a destination ("to <target>") or transport ("by bluetooth"),
    # treat is_send = True even if the verb was misheard or dropped by speech recognition.
    has_target = any(k in normalized for k in [" to ", " into ", " for ", " towards "])
    has_ext = bool(re.search(r"\b[a-zA-Z0-9_\-]+\.[a-zA-Z0-9]{1,5}\b", normalized))
    if (has_ext or is_file) and (has_target or transport is not None):
        is_send = True
        
    if not is_send:
        return None
        
    # Clean the string by stripping transport specifiers
    clean_text = normalized
    clean_text = re.sub(
        r"\b(?:by|via|on|through|over|using|with)\s+(?:usb(?:\s+cable)?|cable|wifi|wi-fi|wi\s+fi|wlan|hotspot|lan|bluetooth|blue\s+tooth|bluttoth|bt|all\s+transports?|any\s+transports?|auto)\b",
        "",
        clean_text
    )
    clean_text = re.sub(
        r"\b(?:usb|cable|wifi|wi-fi|wi\s+fi|wlan|hotspot|lan|bluetooth|blue\s+tooth|bluttoth|bt|all\s+transports?|any\s+transports?|auto)\b",
        "",
        clean_text
    )
    clean_text = re.sub(r"\s+", " ", clean_text).strip()
    
    # Normalize speech-to-text "dot" spoken words (e.g. "tts dot py" -> "tts.py", "script dot py" -> "script.py")
    clean_text = re.sub(r"\b([a-zA-Z0-9_\-]+)\s+dot\s+([a-zA-Z0-9]{1,5})\b", r"\1.\2", clean_text)
    # Normalize speech-to-text space before/after dot without merging sentence end before prepositions
    clean_text = re.sub(r"\b([a-zA-Z0-9_\-]+)\s*\.\s*(?!(?:to|into|for|towards|on|at|in|by|via|from|and)\b)([a-zA-Z0-9]{1,5})\b", r"\1.\2", clean_text)
    
    # Collapse spaced or dotted single-letter acronyms (e.g. 'v n s g u' -> 'vnsgu', 'v.n.s.g.u' -> 'vnsgu', 'a i m l' -> 'aiml')
    clean_text = re.sub(r'(?<=\b[a-zA-Z])[\s\.](?=[a-zA-Z]\b)', '', clean_text)
    clean_text = re.sub(r'\b([a-zA-Z]{2,})\.+(?=\s|$)', r'\1', clean_text)

    # Normalize speech-to-text "to" variations (e.g. '.py2' -> '.py to ', ' 2 ' -> ' to ', ' too ' -> ' to ', ' two ' -> ' to ')
    clean_text = re.sub(r"(\.[a-zA-Z]{1,5})2(?=\s|$|[a-zA-Z])", r"\1 to ", clean_text)
    clean_text = re.sub(r"\s+2\s+", " to ", clean_text)
    clean_text = re.sub(r"\s+too\s+", " to ", clean_text)
    clean_text = re.sub(r"\s+two\s+", " to ", clean_text)
    clean_text = re.sub(r"\s+towards\s+", " to ", clean_text)
    clean_text = re.sub(r"\s+2([a-zA-Z]{2,})\b", r" to \1", clean_text)

    # If no explicit preposition ('to'/'into'/'for'/'towards') was parsed, split glued '2' acting as 'to'
    # e.g. "vngsugo2remi 13c 5g" -> "vngsugo to remi 13c 5g", "vnsgu2 remi" -> "vnsgu to remi"
    if not re.search(r"\b(?:to|into|for|towards)\b", clean_text):
        clean_text = re.sub(r"\b([a-zA-Z]{2,})2([a-zA-Z]{2,})\b", r"\1 to \2", clean_text)
        clean_text = re.sub(r"\b([a-zA-Z]{3,})2(?=\s+[a-zA-Z0-9])", r"\1 to", clean_text)

    # Phonetic substitutions for generic word mishearings
    clean_text = re.sub(r"\b(fille|fyle|phile)\b", "file", clean_text)

    # Check if a filename with a known extension is present in the utterance
    ext_match = re.search(r"\b([a-zA-Z0-9_\-]+\.[a-zA-Z0-9]{1,5})\b", clean_text)

    device = None
    file_info = ""
    dev_match = re.search(r"\b(?:to|into|for|towards)\s+(.+)$", clean_text)
    if dev_match:
        device = dev_match.group(1).strip()
        device = re.sub(r"\b(my|the|a|an|device|file|folder)\b", "", device).strip()
        before_to = clean_text[:dev_match.start()].strip()
        file_info = re.sub(
            r"^(?:(?:jarvis|send|sent|sand|cent|forward|transfer|share|push|deliver|transmit|dispatch|bhej|bhejo|moklo|move|cut|remove|file|fille|fyle|document|photo|image|doc|video|audio|script|folder|directory|dir|the|a|an|of|named|called)\b\s*)+",
            "",
            before_to
        ).strip()
    else:
        file_match = re.search(r"\b(?:file|fille|fyle|document|photo|image|doc|folder|directory|dir)\s+(.+)$", clean_text)
        if file_match:
            file_info = file_match.group(1).strip()
        else:
            file_match2 = re.search(r"\b(?:jarvis|send|sent|sand|cent|forward|transfer|share|push|bhej|bhejo|move|cut|remove)\s+(.+)$", clean_text)
            if file_match2:
                file_info = file_match2.group(1).strip()
            elif ext_match:
                file_info = ext_match.group(1).strip()
                
    filename = ""
    filepath = ""
    
    if ext_match and not is_folder and (not dev_match or ext_match.start() < dev_match.start()):
        filename = ext_match.group(1).strip()
    elif file_info:
        path_match = re.search(r"\b(at|in|on|from)\s+(.+)$", file_info)
        if path_match:
            filepath = path_match.group(2).strip()
            filename = file_info[:path_match.start()].strip()
        else:
            filename = file_info
            
        filename = re.sub(r"\b(my|the|a|an|of|named|called|file|document|folder|directory|dir)\b", "", filename, flags=re.IGNORECASE).strip()
        filename = re.sub(r"\.+$", "", filename).strip()
        filename = re.sub(r"\s+", " ", filename).strip()
        # Strip any cut/move/delete words that might cling to filename (e.g. "prompt.txt and delete" or "prompt.txt delete")
        filename = re.sub(r"\b(?:and\s+delete|and\s+remove|delete\s+after|remove\s+after|delete|remove|cut|move)\b", "", filename).strip()
    if device:
        device = re.sub(r"^(?:to|into|for|towards|and)\s+", "", device).strip()
        device = re.sub(r"\b(my|the|a|an|device|file|folder)\b", "", device).strip()
        device = re.sub(r"\b(?:and\s+delete|and\s+remove|delete\s+after|remove\s+after|delete|remove|cut|move)\b", "", device).strip()
        device = re.sub(r"[\.,;:!?]+$", "", device).strip()
        device = re.sub(r"\s+", " ", device).strip()
    
    return {
        "filename": filename,
        "filepath": filepath,
        "device_name": device,
        "transport": transport,
        "is_move": is_move,
        "is_folder": is_folder
    }

def get_transport_hierarchy(user_commanded_transport: Optional[str]) -> list[str]:
    """
    Implements the user's exact transport hierarchy and fallback matrix:
    - User does not specify transport (or 'all' / default): USB -> Wi-Fi -> Bluetooth
    - User says USB: USB -> Wi-Fi -> Bluetooth (if USB fails, fallback is Wi-Fi -> Bluetooth)
    - User says Bluetooth: Bluetooth -> USB -> Wi-Fi (if Bluetooth fails, fallback is USB -> Wi-Fi)
    - User says Wi-Fi: Wi-Fi -> USB -> Bluetooth (if Wi-Fi fails, fallback is USB -> Bluetooth)
    """
    cmd = (user_commanded_transport or "").lower().strip()
    if cmd in ("bluetooth", "bt", "blue tooth"):
        return ["bluetooth", "usb", "wifi"]
    elif cmd in ("wifi", "wi-fi", "wi fi", "wlan", "hotspot", "lan", "network"):
        return ["wifi", "usb", "bluetooth"]
    elif cmd in ("usb", "cable", "usb cable", "direct usb"):
        return ["usb", "wifi", "bluetooth"]
    else:
        # Default / unspecified / all
        return ["usb", "wifi", "bluetooth"]

def parse_option_choice(choice_text: str, candidate_matches: list[Path]) -> Optional[int]:
    """
    Robust multi-lingual, multi-format option parser.
    Recognizes:
    - Ordinals and numbers: 'option 1', 'option one', '1st option', '1st one', 'first option', 'first one', '1', 'one', 'choice 1', 'number 1', 'pehla', 'पहला', 'ek', 'एक'
    - Compound phrases: 'option 1 tts.py', '1 tts.py', 'send option 1'
    - Direct filenames/stems: 'tts.py', 'tts', 'send tts.py', 'tts dot py'
    """
    raw = (choice_text or "").lower().strip()
    if not raw:
        return None

    # Normalize dot spoken words e.g. "tts dot py" -> "tts.py"
    raw = re.sub(r"\b([a-zA-Z0-9_\-]+)\s+dot\s+([a-zA-Z0-9]{1,5})\b", r"\1.\2", raw)
    raw = re.sub(r"\b([a-zA-Z0-9_\-]+)\s*\.\s*([a-zA-Z0-9]{1,5})\b", r"\1.\2", raw)

    # 1. Number / Ordinal Patterns for 1..5
    ordinal_patterns = [
        # Option 1
        (0, [
            r"\boption\s*(?:no\.?|number)?\s*1\b", r"\boption\s*(?:no\.?|number)?\s*one\b",
            r"\b(?:1st|first)\s+(?:option|one|choice|file|number)\b",
            r"\boption\s+(?:1st|first)\b",
            r"\b(?:send|choose|select|take)\s+(?:option\s+)?1\b",
            r"\b(?:send|choose|select|take)\s+(?:option\s+)?one\b",
            r"\b(?:send|choose|select|take)\s+(?:the\s+)?(?:1st|first)\b",
            r"\b(?:number|no\.?)\s*1\b", r"\b(?:number|no\.?)\s*one\b",
            r"\b(?:pehla|pehli|पहला|पहली)\b",
            r"\b1st\b", r"\bfirst\b", r"\bone\b", r"\b1\b", r"\bek\b", r"\bएक\b"
        ]),
        # Option 2
        (1, [
            r"\boption\s*(?:no\.?|number)?\s*2\b", r"\boption\s*(?:no\.?|number)?\s*two\b",
            r"\b(?:2nd|second)\s+(?:option|one|choice|file|number)\b",
            r"\boption\s+(?:2nd|second)\b",
            r"\b(?:send|choose|select|take)\s+(?:option\s+)?2\b",
            r"\b(?:send|choose|select|take)\s+(?:option\s+)?two\b",
            r"\b(?:send|choose|select|take)\s+(?:the\s+)?(?:2nd|second)\b",
            r"\b(?:number|no\.?)\s*2\b", r"\b(?:number|no\.?)\s*two\b",
            r"\b(?:doosra|doosri|दूसरा|दूसरी)\b",
            r"\b2nd\b", r"\bsecond\b", r"\btwo\b", r"\b2\b", r"\bdo\b", r"\bदो\b"
        ]),
        # Option 3
        (2, [
            r"\boption\s*(?:no\.?|number)?\s*3\b", r"\boption\s*(?:no\.?|number)?\s*three\b",
            r"\b(?:3rd|third)\s+(?:option|one|choice|file|number)\b",
            r"\boption\s+(?:3rd|third)\b",
            r"\b(?:send|choose|select|take)\s+(?:option\s+)?3\b",
            r"\b(?:send|choose|select|take)\s+(?:option\s+)?three\b",
            r"\b(?:send|choose|select|take)\s+(?:the\s+)?(?:3rd|third)\b",
            r"\b(?:number|no\.?)\s*3\b", r"\b(?:number|no\.?)\s*three\b",
            r"\b(?:teesra|teesri|तीसरा|तीसरी)\b",
            r"\b3rd\b", r"\bthird\b", r"\bthree\b", r"\b3\b", r"\bteen\b", r"\bतीन\b"
        ]),
        # Option 4
        (3, [
            r"\boption\s*(?:no\.?|number)?\s*4\b", r"\boption\s*(?:no\.?|number)?\s*four\b",
            r"\b(?:4th|fourth)\s+(?:option|one|choice|file|number)\b",
            r"\boption\s+(?:4th|fourth)\b",
            r"\b(?:send|choose|select|take)\s+(?:option\s+)?4\b",
            r"\b(?:send|choose|select|take)\s+(?:option\s+)?four\b",
            r"\b(?:send|choose|select|take)\s+(?:the\s+)?(?:4th|fourth)\b",
            r"\b(?:number|no\.?)\s*4\b", r"\b(?:number|no\.?)\s*four\b",
            r"\b(?:chautha|chauthi|चौथा|चौथी)\b",
            r"\b4th\b", r"\bfourth\b", r"\bfour\b", r"\b4\b", r"\bchar\b", r"\bचार\b"
        ]),
        # Option 5
        (4, [
            r"\boption\s*(?:no\.?|number)?\s*5\b", r"\boption\s*(?:no\.?|number)?\s*five\b",
            r"\b(?:5th|fifth)\s+(?:option|one|choice|file|number)\b",
            r"\boption\s+(?:5th|fifth)\b",
            r"\b(?:send|choose|select|take)\s+(?:option\s+)?5\b",
            r"\b(?:send|choose|select|take)\s+(?:option\s+)?five\b",
            r"\b(?:send|choose|select|take)\s+(?:the\s+)?(?:5th|fifth)\b",
            r"\b(?:number|no\.?)\s*5\b", r"\b(?:number|no\.?)\s*five\b",
            r"\b(?:paanchwa|paanchwi|पांचवा|पांचवी)\b",
            r"\b5th\b", r"\bfifth\b", r"\bfive\b", r"\b5\b", r"\bpanch\b", r"\bपांच\b"
        ]),
    ]

    # Check more specific patterns first (e.g. "option 1", "1st option", "1st one")
    for idx, patterns in ordinal_patterns:
        if idx < len(candidate_matches):
            for pat in patterns[:9]:  # specific phrase patterns
                if re.search(pat, raw, re.IGNORECASE):
                    return idx

    # 2. Check direct filename / stem matches against candidate_matches
    cleaned_name = re.sub(r"\b(?:send|choose|select|take|want|option|file|the|a|an|please)\b", "", raw).strip()
    cleaned_name = re.sub(r"\s+", " ", cleaned_name).strip()

    if cleaned_name:
        for idx, cand in enumerate(candidate_matches):
            cand_name = cand.name.lower()
            cand_stem = cand.stem.lower()
            if cleaned_name == cand_name or cleaned_name == cand_stem:
                return idx
            if cand_name in cleaned_name or (len(cand_stem) >= 3 and cand_stem in cleaned_name):
                return idx

        best_idx = None
        best_score = 0
        import difflib
        for idx, cand in enumerate(candidate_matches):
            cand_name = cand.name.lower()
            cand_stem = cand.stem.lower()
            r1 = difflib.SequenceMatcher(None, cleaned_name, cand_name).ratio()
            r2 = difflib.SequenceMatcher(None, cleaned_name, cand_stem).ratio()
            score = max(r1, r2)
            if score > best_score:
                best_score = score
                best_idx = idx
        if best_idx is not None and best_score >= 0.70:
            return best_idx

    # 3. Fallback: single word / number matching (e.g. user just said "1" or "first" or "one")
    for idx, patterns in ordinal_patterns:
        if idx < len(candidate_matches):
            for pat in patterns[9:]:  # single-word patterns
                if re.search(pat, raw, re.IGNORECASE):
                    return idx

    return None

def _fuzzy_name_score(query: str, candidate: str) -> float:
    """Compute generic fuzzy + phonetic similarity in [0.0, 1.0] for local file/folder matching."""
    import difflib
    q = re.sub(r"[^\w]", "", (query or "").lower())
    c = re.sub(r"[^\w]", "", (candidate or "").lower())
    if not q or not c:
        return 0.0
    if q == c:
        return 1.0
    raw_ratio = difflib.SequenceMatcher(None, q, c).ratio()
    phon_map = str.maketrans({
        "m": "n", "b": "p", "v": "b", "w": "b",
        "z": "s", "k": "c", "q": "c",
        "e": "i", "u": "o",
    })
    pq = q.translate(phon_map)
    pc = c.translate(phon_map)
    if pq == pc:
        return 0.96
    phon_ratio = difflib.SequenceMatcher(None, pq, pc).ratio() * 0.95
    return max(raw_ratio, phon_ratio)


def _find_in_fast_dirs(target_name: str, is_folder_intent: bool, allow_fuzzy: bool = True) -> Optional[Path]:
    """Resolve an item in standard user/workspace directories using exact, normalized, and fuzzy matching."""
    if not target_name:
        return None
    fast_dirs = [
        Path.home() / "Desktop",
        Path.home() / "Documents",
        Path.home() / "Downloads",
        Path.cwd(),
        ROOT,
        ROOT / "src",
        Path(__file__).resolve().parent,
        Path(__file__).resolve().parent.parent,
        Path.home(),
    ]
    # 1. Exact path check
    for fd in fast_dirs:
        try:
            fc = fd / target_name
            if fc.exists():
                if is_folder_intent and not fc.is_dir():
                    continue
                return fc
        except Exception:
            pass

    # 2. Exact normalized match across direct children (ignores case/spaces/punctuation)
    norm_target = re.sub(r"[^\w]", "", target_name.lower())
    if not norm_target:
        return None

    for fd in fast_dirs:
        try:
            if not fd.exists() or not fd.is_dir():
                continue
            for child in fd.iterdir():
                if is_folder_intent and not child.is_dir():
                    continue
                if re.sub(r"[^\w]", "", child.name.lower()) == norm_target:
                    return child
        except Exception:
            pass

    # 3. Phonetic & fuzzy match across direct children in standard user directories
    if allow_fuzzy and len(norm_target) >= 3:
        best_match = None
        best_score = 0.0
        for fd in fast_dirs:
            try:
                if not fd.exists() or not fd.is_dir():
                    continue
                for child in fd.iterdir():
                    if is_folder_intent and not child.is_dir():
                        continue
                    cand_norm = re.sub(r"[^\w]", "", child.name.lower())
                    if len(cand_norm) < 2:
                        continue
                    score = _fuzzy_name_score(norm_target, cand_norm)
                    if score >= 0.72 and score > best_score:
                        best_score = score
                        best_match = child
            except Exception:
                pass
        if best_match is not None:
            return best_match

    return None


def _split_dropped_to_target(combined_text: str, is_folder_intent: bool) -> tuple[Optional[Path], Optional[str]]:
    """
    Recover (path, device_name) when speech recognition dropped the 'to' separator
    between folder/file name and destination device (e.g. 'vngsugo remi 13c 5g').
    """
    tokens = (combined_text or "").strip().split()
    if len(tokens) < 2:
        return None, None

    # Gather known/connected/paired device names passively + via quick USB/BT check if needed
    known_dev_names = []
    try:
        from file_transfer.discovery import get_known_mobile_devices
        known_dev_names.extend(get_known_mobile_devices() or [])
    except Exception:
        pass
    try:
        from mtp_gui import MTPBackend
        for ud in MTPBackend.get_connected_devices() or []:
            if ud not in known_dev_names:
                known_dev_names.append(ud)
    except Exception:
        pass

    from commands_bluetooth import get_match_score
    for k in range(1, len(tokens)):
        prefix = " ".join(tokens[:k]).strip()
        suffix = " ".join(tokens[k:]).strip()
        if len(suffix) < 2:
            continue
        matched_path = _find_in_fast_dirs(prefix, is_folder_intent, allow_fuzzy=True)
        if matched_path is None:
            continue
        # Verify suffix against known/USB devices first, then BT/LAN only if still unmatched
        candidates = list(known_dev_names)
        if not any(get_match_score(suffix, dn) >= 55 for dn in candidates):
            try:
                from commands_bluetooth import get_paired_bluetooth_devices
                for bd in (get_paired_bluetooth_devices() or []):
                    bname = bd.get("Name", "")
                    if bname and bname not in candidates:
                        candidates.append(bname)
            except Exception:
                pass
        if any(get_match_score(suffix, dn) >= 55 for dn in candidates):
            return matched_path, suffix

    return None, None


def _cleanup_moved_source(file_path_obj: Path, is_move: bool) -> None:
    """Remove source file or directory after a move/cut transfer."""
    if not is_move or not file_path_obj.exists():
        return
    item_type = "folder" if file_path_obj.is_dir() else "file"
    try:
        if file_path_obj.is_dir():
            shutil.rmtree(file_path_obj)
        else:
            file_path_obj.unlink()
        print(f"[Cut/Paste] Removed source {item_type} after move: {file_path_obj}")
    except Exception as err:
        print(f"[Cut/Paste] Warning: Failed to remove source {item_type}: {err}")


def _credible_device_match_score(target: str, candidate: str) -> int:
    """
    Token-aware device matcher that supports phonetic slips ('remi' ~ 'redmi') while
    preventing unrelated devices ('DESKTOP-JPSODBM', 'LAPTOP-33GG6HK4') from matching via weak noise.
    """
    from commands_bluetooth import get_match_score
    import difflib
    t_raw = (target or "").lower().strip()
    c_raw = (candidate or "").lower().strip()
    if not t_raw or not c_raw:
        return 0
    t_norm = re.sub(r"[^\w]", "", t_raw)
    c_norm = re.sub(r"[^\w]", "", c_raw)
    if not t_norm or not c_norm:
        return 0
    if t_norm == c_norm:
        return 100
    if (len(t_norm) >= 3 and t_norm in c_norm) or (len(c_norm) >= 3 and c_norm in t_norm):
        return 100

    t_tokens = [tok for tok in re.findall(r"[a-z0-9]+", t_raw) if tok not in {"device", "phone", "the", "my"}]
    c_tokens = [tok for tok in re.findall(r"[a-z0-9]+", c_raw) if tok not in {"device", "phone", "the", "my"}]
    best_tok_ratio = 0.0
    matched_tokens = 0
    for tt in t_tokens:
        tok_best = 0.0
        for ct in c_tokens:
            if tt == ct:
                tok_best = 1.0
                break
            if len(tt) >= 3 and (tt in ct or ct in tt):
                tok_best = max(tok_best, 0.92)
            elif len(tt) >= 3 and len(ct) >= 3 and not tt.isdigit() and not ct.isdigit():
                tok_best = max(tok_best, difflib.SequenceMatcher(None, tt, ct).ratio())
        if tok_best >= 0.72:
            matched_tokens += 1
        best_tok_ratio = max(best_tok_ratio, tok_best)

    seq_score = get_match_score(t_raw, c_raw)
    if matched_tokens > 0 and best_tok_ratio >= 0.72:
        return max(seq_score, min(95, int(65 + matched_tokens * 12 + best_tok_ratio * 10)))
    return seq_score if seq_score >= 68 else 0


def _match_lan_device(device_name: str, lan_devs: list[dict]) -> Optional[dict]:
    """Find best-matching peer device discovered on Wi-Fi LAN."""
    if not device_name or not lan_devs:
        return None

    vendor_aliases = {
        "xiaomi": ("xiaomi", "redmi", "poco", "mi "),
        "samsung": ("samsung", "galaxy"),
        "apple": ("apple", "iphone", "ipad", "macbook", "imac"),
        "oneplus": ("oneplus",),
        "oppo": ("oppo",),
        "realme": ("realme",),
        "vivo": ("vivo", "iqoo"),
        "google": ("google", "pixel"),
        "motorola": ("motorola", "moto"),
        "huawei": ("huawei", "honor"),
    }

    target_low = device_name.lower().strip()
    best_dev = None
    best_score = -1

    for ld in lan_devs:
        cand_name = (ld.get("Name") or "").replace(" (LAN Assistant)", "").strip()
        score = _credible_device_match_score(target_low, cand_name)
        if score < 55:
            cand_low = cand_name.lower()
            for vendor_key, aliases in vendor_aliases.items():
                if f"{vendor_key} phone" in cand_low and any(a in target_low for a in aliases):
                    score = 75
                    break
        if score >= 55 and score > best_score:
            best_score = score
            best_dev = ld

    # If still unmatched, allow a directly tethered personal hotspot peer (192.168.137.x / 192.168.43.x / 172.20.10.x)
    if best_dev is None:
        hotspot_peers = [ld for ld in lan_devs if ld.get("is_hotspot_peer")]
        if len(hotspot_peers) == 1:
            return hotspot_peers[0]

    return best_dev


def _resolve_usb_target(device_name: Optional[str], assistant) -> Optional[dict]:
    """Discover an accessible USB target device without touching Wi-Fi or Bluetooth."""
    accessible = []
    try:
        from mtp_gui import MTPBackend
        usb_devs = MTPBackend.get_connected_devices()
        for ud in usb_devs:
            storages = MTPBackend.get_storages(ud)
            if storages:
                accessible.append({
                    "Name": ud,
                    "Id": ud,
                    "Type": "USB",
                    "ConnectionStatus": "Connected",
                    "has_mtp_storage": True,
                })
    except Exception:
        pass

    # Fallback check for authorized ADB-only devices when MTP storage isn't exposed
    if not accessible:
        try:
            import subprocess
            from device_manager.transports.usb_transport import UsbTransport
            adb_bin = UsbTransport()._find_adb_path()
            res = subprocess.run([adb_bin, "devices", "-l"], capture_output=True, text=True, timeout=2.0)
            for line in res.stdout.splitlines()[1:]:
                parts = line.strip().split()
                if len(parts) >= 2 and parts[1] == "device":
                    serial = parts[0]
                    model_match = re.search(r"model:(\S+)", line)
                    adb_name = model_match.group(1).replace("_", " ") if model_match else (device_name or serial)
                    accessible.append({
                        "Name": adb_name,
                        "Id": serial,
                        "Type": "USB",
                        "ConnectionStatus": "Connected",
                        "has_mtp_storage": False,
                    })
        except Exception:
            pass

    if not accessible:
        return None

    chosen = None
    if device_name:
        from commands_bluetooth import get_match_score
        best_score = -1
        for d in accessible:
            score = get_match_score(device_name, d.get("Name", ""))
            if score >= 40 and score > best_score:
                best_score = score
                chosen = d
        # Generic single-device fallback only if reported name itself is generic
        if chosen is None and len(accessible) == 1:
            generic_names = {"android", "mtp", "mtp usb device", "portable device"}
            if (accessible[0].get("Name") or "").lower().strip() in generic_names:
                chosen = accessible[0]
    elif len(accessible) == 1:
        chosen = accessible[0]
    else:
        chosen = choose_device_flow(accessible, assistant)

    if chosen:
        try:
            from file_transfer.discovery import remember_known_device_name
            remember_known_device_name(chosen.get("Name", ""))
        except Exception:
            pass
    return chosen


def _resolve_wifi_target(device_name: Optional[str], explicit_wifi: bool) -> Optional[dict]:
    """
    Discover peer device on Wi-Fi LAN without scanning Bluetooth or listing all devices.
    If a peer device is found on Wi-Fi (or user explicitly forced Wi-Fi), returns a target dict
    configured for direct TCP (if Assistant PC) or direct QR Web Share (otherwise).
    """
    from file_transfer.discovery import (
        get_discovery_service, get_local_ip, is_self_device, is_likely_router_ip,
        remember_known_device_name, get_connected_wifi_ssid_and_gateway
    )

    local_ip = get_local_ip()
    if not local_ip or local_ip == "127.0.0.1":
        return None

    # Fast check 0: if PC is tethered directly to the target device's phone Wi-Fi Hotspot (matched by SSID)
    if device_name:
        wifi_ssid, gw_ip = get_connected_wifi_ssid_and_gateway()
        if wifi_ssid and _credible_device_match_score(device_name, wifi_ssid) >= 55:
            remember_known_device_name(wifi_ssid)
            return {
                "Name": wifi_ssid,
                "Id": gw_ip or "",
                "Type": "LAN",
                "assistant_installed": False,
                "is_hotspot_peer": True,
                "force_qr": True,
            }

    svc = get_discovery_service()

    # Fast check 1: live UDP-advertised LAN Assistants before doing a subnet ping
    if svc and device_name:
        from commands_bluetooth import get_match_score
        now = time.time()
        with svc.lock:
            for ip, info in svc.devices.items():
                if now - info.get("last_seen", 0) <= 15.0:
                    dname = info.get("name", "")
                    if is_self_device(ip, dname) or is_likely_router_ip(ip, dname, assistant_installed=True):
                        continue
                    if get_match_score(device_name, dname) >= 40:
                        remember_known_device_name(dname)
                        return {
                            "Name": dname,
                            "Id": ip,
                            "Type": "LAN",
                            "assistant_installed": True,
                        }

    lan_devs = svc.get_discovered_lan_devices() if svc else []

    if device_name:
        matched = _match_lan_device(device_name, lan_devs)
        if matched:
            remember_known_device_name(matched.get("Name", ""))
            res = dict(matched)
            if not res.get("assistant_installed", False):
                res["force_qr"] = True
            return res
        fallback_qr = {
            "Name": device_name.strip(),
            "Id": "",
            "Type": "LAN",
            "assistant_installed": False,
            "force_qr": True,
            "wifi_device_not_found": True,
        }
        if explicit_wifi:
            fallback_qr["explicit_user_wifi"] = True
        return fallback_qr

    # No device name specified: if Wi-Fi peer found, go directly to transfer/QR without listing devices
    if lan_devs:
        if len(lan_devs) == 1 and lan_devs[0].get("assistant_installed"):
            return dict(lan_devs[0])
        first = lan_devs[0]
        return {
            "Name": first.get("Name") or "Wi-Fi Device",
            "Id": first.get("Id") or "",
            "Type": "LAN",
            "assistant_installed": False,
            "force_qr": True,
        }

    fallback_qr = {
        "Name": "Wi-Fi Device",
        "Id": "",
        "Type": "LAN",
        "assistant_installed": False,
        "force_qr": True,
        "wifi_device_not_found": True,
    }
    if explicit_wifi:
        fallback_qr["explicit_user_wifi"] = True
    return fallback_qr


def _resolve_bluetooth_target(device_name: Optional[str]) -> Optional[dict]:
    """
    Resolve a paired Bluetooth device directly without showing a multi-device list.
    Prefers Classic RFCOMM devices over LE-only accessories.
    """
    from commands_bluetooth import get_paired_bluetooth_devices, get_match_score
    from file_transfer.bluetooth_adapter import clean_mac_address
    from file_transfer.discovery import remember_known_device_name

    bt_devs = get_paired_bluetooth_devices()
    if not bt_devs:
        return None

    # Deduplicate by clean MAC address, preferring Classic and Connected entries
    by_mac = {}
    no_mac = []
    for d in bt_devs:
        mac = clean_mac_address(d.get("Id") or "")
        entry = dict(d)
        if ":" in mac:
            prev = by_mac.get(mac)
            if prev is None:
                by_mac[mac] = entry
            else:
                prev_rank = (1 if prev.get("Type") == "Classic" else 0, 1 if prev.get("ConnectionStatus") == "Connected" else 0)
                cur_rank = (1 if entry.get("Type") == "Classic" else 0, 1 if entry.get("ConnectionStatus") == "Connected" else 0)
                if cur_rank > prev_rank:
                    by_mac[mac] = entry
        else:
            no_mac.append(entry)

    unique_devs = list(by_mac.values()) + no_mac

    if device_name:
        scored = []
        for d in unique_devs:
            dname = d.get("Name") or ""
            score = _credible_device_match_score(device_name, dname)
            if score >= 55:
                rank = (score, 1 if d.get("Type") == "Classic" else 0, 1 if d.get("ConnectionStatus") == "Connected" else 0)
                scored.append((rank, d))
        if not scored:
            return None
        scored.sort(key=lambda x: x[0], reverse=True)
        chosen = dict(scored[0][1])
        remember_known_device_name(chosen.get("Name", ""))
        return chosen

    # No device name given: filter out LE-only & audio/HID peripherals and select directly
    audio_skip = ("jackpods", "earbuds", "airpods", "headset", "headphone", "speaker", "watch", "band", "mouse", "keyboard", "bluetooth device")
    candidates = [
        d for d in unique_devs
        if d.get("Type", "Classic") == "Classic"
        and not any(ak in (d.get("Name") or "").lower() for ak in audio_skip)
    ]
    if not candidates:
        candidates = [d for d in unique_devs if d.get("Type", "Classic") == "Classic"] or unique_devs

    connected = [d for d in candidates if d.get("ConnectionStatus") == "Connected"]
    if connected:
        chosen = dict(connected[0])
    else:
        non_pc = [d for d in candidates if not (d.get("Name") or "").upper().startswith(("DESKTOP-", "LAPTOP-", "WIN-"))]
        chosen = dict(non_pc[0] if non_pc else candidates[0])

    remember_known_device_name(chosen.get("Name", ""))
    return chosen


def execute_send_file_command(send_info: dict, assistant) -> bool:
    filename = send_info["filename"]
    filepath = send_info["filepath"]
    device_name = send_info["device_name"]
    is_folder_intent = send_info.get("is_folder", False)
    item_type_label = "folder" if is_folder_intent else "file"
    file_path_obj = None
    
    # 1. Check filename
    if not filename:
        # Check if GUI is available to open native OS file or folder dialog box
        if hasattr(assistant, "signals") and hasattr(assistant.signals, "pick_files_for_send_requested"):
            is_headless = type(assistant.signals.pick_files_for_send_requested).__name__ == "HeadlessSignal"
            if not is_headless:
                pick_done_event = threading.Event()
                pick_res = {"path": None}
                def on_pick_done(p):
                    pick_res["path"] = p
                    pick_done_event.set()
                assistant.signals.pick_files_for_send_requested.emit(is_folder_intent, on_pick_done)
                pick_done_event.wait(timeout=60.0)
                if pick_res["path"]:
                    file_path_obj = Path(pick_res["path"])
                    filename = file_path_obj.name
                    filepath = str(file_path_obj)
                    send_info["filename"] = filename
                    send_info["filepath"] = filepath
                    send_info["is_folder"] = file_path_obj.is_dir()
                    is_folder_intent = file_path_obj.is_dir()
                    item_type_label = "folder" if is_folder_intent else "file"

    if not filename and file_path_obj is None:
        question = f"What is the name of the {item_type_label} you want to send?"
        assistant.speaker.speak(question, "en", on_start_playing=lambda: print(f"System: {question}"))
        play_beep()
        print(f"Listening for {item_type_label} name...")
        audio = assistant.capture_utterance()
        audio = preprocess_audio(audio)
        filename, _, _ = assistant.whisper.transcribe(audio)
        filename = filename.strip()
        
        if not filename or any(kw in filename.lower() for kw in ["cancel", "stop", "never mind", "no"]):
            print(f"[Info] {item_type_label.capitalize()} name not provided. Cancelling send operation quietly.\n")
            return True

    # Normalize spaces around extensions e.g. "prompt .txt" -> "prompt.txt"
    if filename:
        filename = re.sub(r"\s*\.\s*", ".", filename.strip())

    # 2. Check filepath
    if file_path_obj is None and filepath:
        file_path_obj = Path(filepath)
        if not file_path_obj.exists():
            file_path_obj = None

    if file_path_obj is None and filename:
        file_path_obj = _find_in_fast_dirs(filename, is_folder_intent, allow_fuzzy=True)

        # If speech recognition dropped 'to'/'2' entirely and merged folder + device name
        if file_path_obj is None and not device_name and " " in filename:
            split_path, split_dev = _split_dropped_to_target(filename, is_folder_intent)
            if split_path is not None and split_dev:
                file_path_obj = split_path
                filename = split_path.name
                device_name = split_dev
                send_info["filename"] = filename
                send_info["device_name"] = device_name

    if file_path_obj is None:
        print(f"Searching system-wide for {item_type_label}: {filename}")
        from commands_apps import find_matches_system_wide
        matches = find_matches_system_wide(filename)
        
        if is_folder_intent:
            folder_matches = [m for m in matches if m.is_dir()]
            matches = folder_matches
                
        if not matches:
            msg = f"I could not find the {item_type_label} {filename} anywhere on your system. Operation cancelled."
            assistant.speaker.speak(msg, "en", on_start_playing=lambda: print(f"System: {msg}\n"))
            return True
        exact_matches = [m for m in matches if m.name.lower() == filename.lower()]
        if len(exact_matches) == 1:
            file_path_obj = exact_matches[0]
        elif len(matches) == 1:
            file_path_obj = matches[0]
        else:
            from collections import Counter
            filename_counts = Counter(m.name.lower() for m in matches[:5])
            
            option_sentences = []
            display_names = []
            for i, m in enumerate(matches[:5]):
                is_duplicate = filename_counts[m.name.lower()] > 1
                if is_duplicate:
                    from commands_apps import format_path_for_speaker
                    option_sentences.append(f"Option {i + 1}: {format_path_for_speaker(m)}")
                    display_names.append(str(m))
                else:
                    option_sentences.append(f"Option {i + 1}: {m.name}")
                    display_names.append(m.name)
                
            file_list_str = f"System: I found multiple {item_type_label}s matching {filename}:\n" + "\n".join(f"  [{idx + 1}] {display_name}" for idx, display_name in enumerate(display_names))
            safe_display(assistant, file_list_str)
                
            msg = f"I found multiple matching {item_type_label}s. " + ". ".join(option_sentences) + ". Which option should I send?"
            assistant.speaker.speak(msg, "en", allow_barge_in=True)
            
            REMIND_INTERVAL = 90.0  # 1.5 minutes
            last_remind_time = time.time()
            selected_idx = None
            prompt_options_text = "Option 1, Option 2, Option 3, Option 4, Option 5, first, second, third, " + ", ".join(m.name for m in matches[:5]) + ", cancel"

            while True:
                # Clear stale audio from playback
                if hasattr(assistant, "audio_q"):
                    while not assistant.audio_q.empty():
                        try:
                            assistant.audio_q.get_nowait()
                        except Exception:
                            break

                play_beep()
                print("Listening for choice...")

                time_since_remind = time.time() - last_remind_time
                time_to_remind = max(2.0, REMIND_INTERVAL - time_since_remind)

                try:
                    choice_audio = assistant.capture_utterance(timeout=min(12.0, time_to_remind))
                except TimeoutError:
                    choice_audio = None

                now = time.time()
                if now - last_remind_time >= REMIND_INTERVAL:
                    remind_msg = "Which option should I choose?"
                    assistant.speaker.speak(remind_msg, "en", allow_barge_in=True)
                    safe_display(assistant, f"System: {remind_msg}")
                    last_remind_time = time.time()
                    continue

                if choice_audio is None or len(choice_audio) == 0 or np.max(np.abs(choice_audio)) < 1e-4:
                    continue

                choice_audio = preprocess_audio(choice_audio)
                choice_text, choice_lang, _ = assistant.whisper.transcribe(choice_audio, prompt_text=prompt_options_text)
                choice_clean = (choice_text or "").lower().strip()
                if not choice_clean:
                    continue

                print(f"User choice input: '{choice_clean}'")

                # 1. Check for cancel / stop
                cancel_words = ["cancel", "cancle", "stop", "abort", "exit", "quit", "never mind", "nevermind", "no", "band karo", "nahi"]
                if any(re.search(rf"\b{re.escape(w)}\b", choice_clean) for w in cancel_words):
                    msg = "Cancelled sending."
                    assistant.speaker.speak(msg, "en", on_start_playing=lambda: print(f"System: {msg}\n"))
                    safe_display(assistant, f"System: {msg}")
                    return True

                # 2. Check for option selection
                matched_idx = parse_option_choice(choice_clean, matches[:5])
                if matched_idx is not None and 0 <= matched_idx < len(matches[:5]):
                    selected_idx = matched_idx
                    file_path_obj = matches[selected_idx]
                    chosen_name = matches[selected_idx].name
                    conf_msg = f"Selected {chosen_name}."
                    assistant.speaker.speak(conf_msg, "en")
                    safe_display(assistant, f"System: {conf_msg}")
                    break

                # 3. Check if user gave another command
                is_other_cmd = (
                    any(k in choice_clean for k in ["open ", "launch ", "start ", "search ", "what is ", "what's ", "time", "date", "lock ", "unlock ", "translate ", "send file "])
                    or is_exit_command(choice_clean)
                )
                if is_other_cmd:
                    msg = "Cancelled file selection to handle your new command."
                    assistant.speaker.speak(msg, "en")
                    safe_display(assistant, f"System: {msg}")
                    handle_command(choice_text, assistant, detected_lang=choice_lang or "en")
                    return True

                # 4. If unrecognized and not another command, prompt user again without cancelling
                not_rec_msg = "Choice not recognized. Please say an option number like Option 1, or say cancel."
                assistant.speaker.speak(not_rec_msg, "en", allow_barge_in=True)
                safe_display(assistant, f"System: {not_rec_msg}")
                last_remind_time = time.time()

    # 3 & 4. Lazy per-transport discovery & transfer following Transport Hierarchy:
    # - Unspecified / USB: USB -> Wi-Fi -> Bluetooth
    # - Wi-Fi: Wi-Fi -> USB -> Bluetooth
    # - Bluetooth: Bluetooth -> USB -> Wi-Fi
    # Never scan the next transport unless the current transport fails to find/send to the device.
    user_transport = send_info.get("transport")
    hierarchy = get_transport_hierarchy(user_transport)
    print(f"[Transport Hierarchy] Order: {' -> '.join(t.upper() for t in hierarchy)}")

    from file_transfer import transfer_file
    from file_transfer.tcp_adapter import BluetoothFallbackRequestedError, WebShareDismissedError
    last_target_label = (device_name or "target device").strip()
    is_move = send_info.get("is_move", False)
    is_folder = file_path_obj.is_dir()
    item_type = "folder" if is_folder else "file"

    while True:
        pending_transports = list(hierarchy)
        attempt_idx = 0
        while attempt_idx < len(pending_transports):
            current_transport = pending_transports[attempt_idx]
            next_transport = pending_transports[attempt_idx + 1] if attempt_idx + 1 < len(pending_transports) else None
            print(f"\n[Transport Attempt {attempt_idx + 1}/{len(pending_transports)}] Checking '{current_transport.upper()}' for {last_target_label}...")

            try:
                attempt_device = None
                if current_transport == "usb":
                    attempt_device = _resolve_usb_target(device_name, assistant)
                    if not attempt_device:
                        raise ConnectionError(f"No accessible USB device found for {last_target_label}.")
                elif current_transport == "wifi":
                    attempt_device = _resolve_wifi_target(device_name, explicit_wifi=(user_transport == "wifi"))
                    if not attempt_device:
                        raise ConnectionError(f"Device {last_target_label} was not found on Wi-Fi.")
                elif current_transport == "bluetooth":
                    attempt_device = _resolve_bluetooth_target(device_name)
                    if not attempt_device:
                        raise ConnectionError(f"No matching paired Bluetooth device found for {last_target_label}.")

                last_target_label = attempt_device.get("Name") or last_target_label
                attempt_device["transport"] = current_transport

                # Interactive USB Storage & Folder Browser GUI when USB MTP storage is ready
                if (
                    current_transport == "usb"
                    and attempt_device.get("has_mtp_storage", True)
                    and hasattr(assistant, "signals")
                    and hasattr(assistant.signals, "mtp_browser_requested")
                ):
                    is_headless = type(assistant.signals.mtp_browser_requested).__name__ == "HeadlessSignal"
                    if not is_headless:
                        gui_done_event = threading.Event()
                        gui_res = {"success": False, "transferred": False, "storage": None, "folder": None}

                        def on_mtp_gui_done(result_dict):
                            if isinstance(result_dict, dict):
                                gui_res.update(result_dict)
                            gui_done_event.set()

                        print(f"[USB] Launching MTP Storage Browser GUI for {last_target_label}...")
                        assistant.signals.mtp_browser_requested.emit(
                            last_target_label,
                            file_path_obj,
                            on_mtp_gui_done
                        )
                        gui_wait = gui_done_event.wait(timeout=120.0)
                        if gui_wait and gui_res.get("success"):
                            chosen_dest = gui_res.get("folder") or "Download"
                            storage_name = gui_res.get("storage") or "Internal Storage"
                            _cleanup_moved_source(file_path_obj, is_move)
                            action_verb = "moved" if is_move else "sent"
                            success_msg = f"Successfully {action_verb} {item_type} {file_path_obj.name} to {last_target_label} via USB ({storage_name} / {chosen_dest})."
                            print(f"System: {success_msg}\n")
                            safe_display(assistant, f"System: {success_msg}")
                            assistant.speaker.speak(success_msg, "en")
                            return True
                        elif gui_wait and not gui_res.get("success"):
                            cancel_msg = "Cancelled sending."
                            print("[USB GUI] User closed storage browser dialog without sending.")
                            safe_display(assistant, f"System: {cancel_msg}")
                            assistant.speaker.speak(cancel_msg, "en")
                            return True

                if current_transport == "bluetooth":
                    conn_msg = f"Connecting to {last_target_label} via Bluetooth and sending {item_type} {file_path_obj.name}."
                    print(f"System: {conn_msg}")
                    safe_display(assistant, f"System: {conn_msg}")

                success = transfer_file(file_path_obj, attempt_device, assistant)
                if success:
                    _cleanup_moved_source(file_path_obj, is_move)
                    action_verb = "moved" if is_move else "sent"
                    success_msg = f"Successfully {action_verb} {item_type} {file_path_obj.name} to {last_target_label} via {current_transport.upper()}."
                    print(f"System: {success_msg}\n")
                    safe_display(assistant, f"System: {success_msg}")
                    assistant.speaker.speak(success_msg, "en")
                    return True
                else:
                    raise ConnectionError(f"Transfer via {current_transport.upper()} failed.")

            except WebShareDismissedError:
                cancel_msg = "Cancelled file transfer."
                print(f"System: {cancel_msg}\n")
                safe_display(assistant, f"System: {cancel_msg}")
                assistant.speaker.speak(cancel_msg, "en")
                return True
            except BluetoothFallbackRequestedError:
                bt_switch_msg = "Switching to Bluetooth transfer..."
                print(f"System: {bt_switch_msg}\n")
                safe_display(assistant, f"System: {bt_switch_msg}")
                assistant.speaker.speak(bt_switch_msg, "en")
                pending_transports = ["bluetooth"]
                attempt_idx = 0
                continue
            except Exception as e:
                print(f"[Transport Attempt Failed] {current_transport.upper()}: {e}")
                if next_transport:
                    fallback_msg = f"Connection via {current_transport.upper()} failed. Falling back to {next_transport.upper()}..."
                    print(f"System: {fallback_msg}\n")
                    safe_display(assistant, f"System: {fallback_msg}")
                    assistant.speaker.speak(fallback_msg, "en")
                    time.sleep(0.5)
            attempt_idx += 1

        fail_msg = f"Failed to send {file_path_obj.name} to {last_target_label} across all available connections ({', '.join(t.upper() for t in hierarchy)})."
        print(f"System: {fail_msg}\n")
        safe_display(assistant, f"System: {fail_msg}")
        assistant.speaker.speak(fail_msg, "en")

        if hasattr(assistant, "capture_utterance") and hasattr(assistant, "whisper"):
            retry_question = "Would you like to retry?"
            print(f"System: {retry_question}\n")
            safe_display(assistant, f"System: {retry_question}")
            assistant.speaker.speak(retry_question, "en", allow_barge_in=True)

            play_beep()
            print("Listening for retry response...")
            retry_audio = assistant.capture_utterance()
            retry_audio = preprocess_audio(retry_audio)
            retry_text, _, _ = assistant.whisper.transcribe(retry_audio)
            retry_text = retry_text.lower().strip()
            print(f"User response: '{retry_text}'")

            affirmative_keywords = ["yes", "yeah", "yep", "proceed", "ok", "okay", "continue", "retry", "try again", "sure", "please", "go ahead"]
            should_retry = any(re.search(rf"\b{re.escape(w)}\b", retry_text) for w in affirmative_keywords)

            if should_retry:
                retry_ack = "Retrying connection..."
                print(f"System: {retry_ack}\n")
                safe_display(assistant, f"System: {retry_ack}")
                assistant.speaker.speak(retry_ack, "en")
                continue
            else:
                cancel_msg = "Cancelled file transfer."
                print(f"System: {cancel_msg}\n")
                safe_display(assistant, f"System: {cancel_msg}")
                assistant.speaker.speak(cancel_msg, "en")
                return True
        else:
            return True

def choose_device_flow(devices, assistant) -> Optional[dict]:
    # format option sentences
    option_sentences = []
    display_names = []
    for i, d in enumerate(devices[:5]):
        name = d.get("Name") or "Unknown"
        clean_name = name.replace(" (LAN Assistant)", "")
        if clean_name.startswith("Device (") and d.get("Type") == "LAN":
            try:
                from file_transfer.discovery import resolve_lan_device_name
                resolved = resolve_lan_device_name(d.get("Id", ""))
                if resolved and not resolved.startswith("Device ("):
                    clean_name = resolved
                    d["Name"] = resolved
            except Exception:
                pass
        raw_type = (d.get("Type") or "").upper()
        if raw_type == "USB":
            dtype = "USB"
        elif raw_type == "LAN":
            dtype = "Wi-Fi"
        else:
            dtype = "Bluetooth"
        option_sentences.append(f"Option {i + 1}: {clean_name} via {dtype}")
        display_names.append(f"{clean_name} ({dtype})")
        
    device_list_str = "System: Discovered devices:\n" + "\n".join(f"  [{idx + 1}] {display_name}" for idx, display_name in enumerate(display_names))
    safe_display(assistant, device_list_str)
        
    msg = "I found the following devices. " + ". ".join(option_sentences) + ". Which one should I send it to?"
    assistant.speaker.speak(msg, "en", allow_barge_in=True)
    
    play_beep()
    print("Listening for device choice...")
    choice_audio = assistant.capture_utterance()
    choice_audio = preprocess_audio(choice_audio)
    choice_text, _, _ = assistant.whisper.transcribe(choice_audio)
    choice_text = choice_text.lower().strip()
    print(f"User chose device: '{choice_text}'")
    
    if "cancel" in choice_text or "none" in choice_text or "exit" in choice_text:
        return None
        
    # Clean transport qualifiers
    clean_choice = choice_text
    clean_choice = re.sub(r"\b(?:by|via|on|through|over)?\s*(?:wifi|wi-fi|wi\s+fi|wlan|bluetooth|blue\s+tooth|bluttoth)\b", "", clean_choice)
    clean_choice = re.sub(r"\s+", " ", clean_choice).strip()
    
    number_map = {
        "one": 1, "first": 1, "1": 1,
        "two": 2, "second": 2, "2": 2,
        "three": 3, "third": 3, "3": 3,
        "four": 4, "fourth": 4, "4": 4,
        "five": 5, "fifth": 5, "5": 5
    }
    selected_idx = None
    for word, val in number_map.items():
        if word in clean_choice:
            selected_idx = val - 1
            break
            
    if selected_idx is not None and 0 <= selected_idx < len(devices[:5]):
        return devices[selected_idx]
        
    cleaned_choice_name = re.sub(r"\b(choose|select|send|option|device|number|to)\b", "", clean_choice).strip()
    cleaned_choice_name = re.sub(r"[?,!:;\"'()\-।\.]", "", cleaned_choice_name).strip()
    
    if cleaned_choice_name:
        best_match_idx = None
        best_match_score = -9999
        from commands_bluetooth import get_match_score
        for idx, d in enumerate(devices[:5]):
            name = (d.get("Name") or "").lower().replace(" (lan assistant)", "").strip()
            score = get_match_score(cleaned_choice_name, name)
            if score > best_match_score:
                best_match_score = score
                best_match_idx = idx
        if best_match_idx is not None and best_match_score >= 40:
            return devices[best_match_idx]
            
    return None

def execute_list_devices_command(assistant) -> bool:
    msg_scan = "Scanning for connected cross-platform devices across USB, Wi-Fi, and Bluetooth, please wait."
    assistant.speaker.speak(msg_scan, "en", on_start_playing=lambda: print(f"System: {msg_scan}"))
    
    from device_manager import get_device_manager
    dm = get_device_manager()
    devices = dm.discover_all_devices()
    
    if not devices:
        msg = "I could not find any active devices connected via USB, Wi-Fi, or Bluetooth."
        assistant.speaker.speak(msg, "en", on_start_playing=lambda: print(f"System: {msg}\n"))
        return True
        
    option_sentences = []
    display_names = []
    for i, dev in enumerate(devices[:6]):
        t_names = [t.value.replace("bluetooth_", "bt-") for t in dev.available_transports]
        transports_str = "/".join(t_names) if t_names else "network"
        auth_tag = " [Enrolled]" if dev.authorized and dev.has_stored_credentials else ""
        option_sentences.append(f"{dev.name} on {dev.platform.value} via {transports_str}")
        display_names.append(f"{dev.name} ({dev.platform.value.upper()}) [{transports_str}]{auth_tag}")
        
    device_list_str = "System: Cross-Platform Discovered Devices:\n" + "\n".join(f"  [{idx + 1}] {display_name}" for idx, display_name in enumerate(display_names))
    safe_display(assistant, device_list_str)
        
    msg_devices = "I found the following devices: " + ", ".join(option_sentences) + "."
    assistant.speaker.speak(msg_devices, "en")
    return True

def execute_open_mtp_browser_command(command_text: str, assistant) -> bool:
    """Open the interactive USB File Sharing Storage Browser GUI."""
    dev_name = ""
    dev_match = re.search(r"\b(?:browse|show|view|open)\s+([a-zA-Z0-9_\-\s]+?)\s+(?:storage|files?|folders?)\b", command_text, re.IGNORECASE)
    if dev_match:
        extracted = dev_match.group(1).strip()
        if extracted.lower() not in ["phone", "usb", "my", "the", "a", "an"]:
            dev_name = extracted

    from mtp_gui import MTPBackend
    storages = MTPBackend.get_storages(dev_name)
    display_dev = dev_name if dev_name else "USB Device"
    if not storages:
        msg = f"No accessible USB storage detected for {display_dev}. Please connect your device with a USB cable and select File Transfer mode."
        print(f"System: {msg}\n")
        safe_display(assistant, f"System: {msg}")
        assistant.speaker.speak(msg, "en")
        return True

    msg = f"Opening USB file sharing storage browser for {display_dev}."
    safe_display(assistant, f"System: {msg}")
    assistant.speaker.speak(msg, "en")

    if hasattr(assistant, "signals") and hasattr(assistant.signals, "mtp_browser_requested"):
        try:
            assistant.signals.mtp_browser_requested.emit(dev_name or "Connected Device", None)
            return True
        except Exception:
            pass

    try:
        from mtp_gui import open_mtp_browser_dialog
        open_mtp_browser_dialog(dev_name, None)
    except Exception as e:
        print(f"[MTP GUI] Error opening dialog: {e}")

    return True

def execute_receive_file_command(assistant) -> bool:
    try:
        from file_transfer import is_custom_bluetooth_receiver_active, set_custom_bluetooth_receiver_active
        if is_custom_bluetooth_receiver_active():
            set_custom_bluetooth_receiver_active(True)
            msg = "Assistant is active and handling Bluetooth and Wi-Fi file receiving directly. Please send the file from your device now."
            safe_display(assistant, f"System: {msg}")
            assistant.speaker.speak(msg, "en", on_start_playing=lambda: print(f"System: {msg}\n"))
            return True
    except Exception:
        pass

    from platform_utils import get_os_profile
    prof = get_os_profile()

    if prof == "windows":
        msg = "Assistant Bluetooth receiver is inactive. Falling back to the Windows Bluetooth File Transfer Wizard."
        assistant.speaker.speak(msg, "en", on_start_playing=lambda: print(f"System: {msg}\n"))
        
        # Stop the stream during file transfer to release microphone and prevent driver collision
        if getattr(assistant, "input_stream", None) is not None:
            try:
                assistant.input_stream.stop()
            except Exception as e:
                print(f"[Warning] Failed to stop input stream: {e}")
                
        try:
            import subprocess
            # Start fsquirt.exe in receive mode
            process = subprocess.Popen(["fsquirt.exe", "-recv"])
            
            # Wait for fsquirt to start and exit
            from file_transfer.bluetooth_adapter import is_fsquirt_running
            # Wait a moment for process to spawn
            time.sleep(0.5)
            while is_fsquirt_running() or process.poll() is None:
                time.sleep(0.5)
        except Exception as e:
            print(f"[Error] Failed to run Bluetooth wizard: {e}")
        finally:
            if getattr(assistant, "input_stream", None) is not None:
                try:
                    assistant.input_stream.start()
                except Exception as e:
                    print(f"[Warning] Failed to restart input stream: {e}")
                    
        msg_done = "Bluetooth File Transfer Wizard closed."
        assistant.speaker.speak(msg_done, "en", on_start_playing=lambda: print(f"System: {msg_done}\n"))
        return True
    elif prof == "macos":
        msg = "Opening macOS Bluetooth File Exchange to receive files. Please send the file from your device now."
        assistant.speaker.speak(msg, "en", on_start_playing=lambda: print(f"System: {msg}\n"))
        try:
            subprocess.Popen(["open", "-a", "Bluetooth File Exchange"])
        except Exception as e:
            print(f"[Error] Failed to open Bluetooth File Exchange: {e}")
        return True
    elif prof in ("linux", "chromeos"):
        import shutil
        for app in ["blueman-manager", "blueman-sendto", "bluetooth-sendto"]:
            if shutil.which(app):
                try:
                    subprocess.Popen([app])
                    msg = f"Opening {app} to receive files. Please send the file from your device now."
                    assistant.speaker.speak(msg, "en", on_start_playing=lambda: print(f"System: {msg}\n"))
                    return True
                except Exception:
                    pass
        msg = "Ready to receive files over Bluetooth or local Wi-Fi Web Share."
        assistant.speaker.speak(msg, "en", on_start_playing=lambda: print(f"System: {msg}\n"))
        return True
    elif prof == "android":
        msg = "Ready to receive files via local Wi-Fi Web Share or Android Nearby Share."
        assistant.speaker.speak(msg, "en", on_start_playing=lambda: print(f"System: {msg}\n"))
        return True
    elif prof == "ios":
        msg = "Ready to receive files via local Wi-Fi Web Share or AirDrop."
        assistant.speaker.speak(msg, "en", on_start_playing=lambda: print(f"System: {msg}\n"))
        return True
    else:
        msg = "Ready to receive files. Please send the file to this device over Bluetooth or local Wi-Fi."
        assistant.speaker.speak(msg, "en", on_start_playing=lambda: print(f"System: {msg}\n"))
        return True

def clean_search_query(query: str) -> str:
    cleaned = query.lower().strip()
    # Strip common question prefix patterns
    patterns = [
        r"^who\s+(?:is|was|were|are)\s+(?:the\s+|a\s+)?",
        r"^what\s+(?:is|was|were|are|does|did)\s+(?:the\s+|a\s+)?",
        r"^where\s+(?:is|was|were|are)\s+(?:the\s+|a\s+)?",
        r"^when\s+(?:was|were|did)\s+(?:the\s+|a\s+)?",
        r"^how\s+(?:many|much|is|are|does|did)\s+(?:the\s+|a\s+)?",
        r"^tell\s+me\s+about\s+(?:the\s+|a\s+)?",
        r"^show\s+me\s+about\s+(?:the\s+|a\s+)?",
        r"^search\s+(?:for\s+)?",
        r"^explain\s+(?:the\s+|a\s+)?",
        r"^who\s+invented\s+(?:the\s+|a\s+)?",
        r"^who\s+discovered\s+(?:the\s+|a\s+)?",
        r"^write\s+code\s+for\s+(?:the\s+|a\s+)?",
        r"^write\s+(?:a\s+)?code\s+for\s+(?:the\s+|a\s+)?",
    ]
    for pattern in patterns:
        cleaned = re.sub(pattern, "", cleaned)
    cleaned = re.sub(r"[?,.:;!]", "", cleaned).strip()
    return cleaned

def is_local_or_silly_question(text: str) -> tuple[bool, str]:
    normalized = text.lower().strip()
    normalized = re.sub(r"[?,.:;!]", "", normalized).strip()
    
    # 1. Greetings
    greetings = ["hello", "hi", "hey", "good morning", "good afternoon", "good evening", "greetings", "नमस्ते", "हैलो", "हाय", "નમસ્તે", "હેલો"]
    if normalized in greetings:
        return True, "Hello! How can I help you today?"
        
    # 2. Time
    time_patterns = [
        r"\btime\b.*\b(now|please|is it|tell|current)\b",
        r"\b(what is|what's|tell me|current)\b.*\btime\b",
        r"समय क्या हुआ", r"क्या समय हुआ", r"कितने बजे", r"समय बताओ",
        r"સમય શું છે", r"કેટલા વાગ્યા", r"સમય કહો"
    ]
    if any(re.search(pat, normalized) for pat in time_patterns) or normalized == "time":
        current_time = time.strftime("%I:%M %p")
        return True, f"The current time is {current_time}."
        
    # 3. Date
    date_patterns = [
        r"\bdate\b.*\b(today|now|please|is it|tell)\b",
        r"\b(what is|what's|tell me|today's|todays)\b.*\bdate\b",
        r"\bwhat\b.*\bday is it\b", r"\bwhat\b.*\bday is today\b",
        r"आज क्या तारीख है", r"आज क्या दिन है", r"तारीख बताओ", r"तारीख क्या है",
        r"આજે કઈ તારીખ છે", r"આજે કયો દિવસ છે", r"તારીખ શું છે"
    ]
    if any(re.search(pat, normalized) for pat in date_patterns) or normalized in ["date", "today"]:
        current_date = time.strftime("%A, %B %d, %Y")
        return True, f"Today is {current_date}."
        
    # 4. Identity
    identity_patterns = [
        r"\bwhat is your name\b", r"\bwho are you\b", r"\bintroduce yourself\b", 
        r"\btell me about yourself\b", r"\byour name\b",
        r"तुम्हारा नाम क्या है", r"तुम कौन हो", r"अपना परिचय दो",
        r"તમારું નામ શું છે", r"તમે કોણ છો"
    ]
    if any(re.search(pat, normalized) for pat in identity_patterns):
        return True, "I am Jarvis, your voice assistant. I can search the web, manage local files, connect to Wi-Fi, control Bluetooth, and translate languages."
        
    # 5. How are you
    how_patterns = [
        r"\bhow are you\b", r"\bhow's it going\b", r"\bhow is it going\b", 
        r"\bhow are you doing\b", r"\bhow do you do\b",
        r"आप कैसे हैं", r"क्या हाल है", r"कैसे हो",
        r"કેમ છો", r"તમે કેમ છો"
    ]
    if any(re.search(pat, normalized) for pat in how_patterns):
        return True, "I am doing great, thank you! I am ready to assist you. What can I do for you?"
        
    # 6. Jokes / Silly small talk
    joke_patterns = [
        r"\btell\b.*\bjoke\b", r"\bdo you eat\b", r"\bare you human\b", r"\bare you alive\b",
        r"एक चुटकुला सुनाओ", r"कोई चुटकुला सुनाओ", r"एक जोक सुनाओ", r"એક જોક કહો"
    ]
    if any(re.search(pat, normalized) for pat in joke_patterns):
        return True, "Why don't scientists trust atoms? Because they make up everything! I am an AI, so I don't eat or sleep, but I'm always alive and ready to help."
        
    return False, ""

# Programming templates removed as requested (handled dynamically by coding assistant in chat)

def handle_dynamic_code_generation(query: str, assistant, detected_lang: str) -> bool:
    # Check if the query has programming intent
    programming_keywords = {
        "code", "program", "script", "website", "webpage", "web page", "game", "calculator", "to-do list", "todo list",
        "write a python", "write a function", "write a program", "write a script", "write an app", "write code", "make a website",
        "make an app", "make a game", "create a website", "create an app", "create a game", "build a website", "build an app", "build a game",
        "html", "css", "javascript", "python function", "binary search", "bubble sort", "quicksort", "quick sort"
    }
    
    normalized = query.lower().strip()
    # Check if the query contains code/programming request indicators
    is_programming = any(kw in normalized for kw in programming_keywords)
    
    if not is_programming:
        return False
        
    # Check for internet and connect automatically
    if not ensure_internet_connection(assistant, detected_lang):
        err_msg = "Cannot generate code because there is no internet connection."
        if detected_lang != "en" and assistant.translator is not None:
            try:
                err_msg = assistant.get_translation(err_msg, "en", detected_lang)
            except Exception:
                pass
        assistant.speaker.speak(err_msg, detected_lang, on_start_playing=lambda: print(f"System: {err_msg}\n"))
        safe_display(assistant, err_msg)
        return True

    print(f"Dynamically generating code for: {query}")
    
    # Update status to thinking
    try:
        from web_ui import broadcast_event
        broadcast_event("status", {"status": "thinking"})
    except Exception:
        pass
        
    # Translate query to English if needed
    eng_query = query
    if detected_lang != "en" and assistant.translator is not None:
        try:
            eng_query = assistant.translator.translate(query, detected_lang, "en")
        except Exception:
            pass
            
    # Query Pollinations AI
    import requests
    import json
    import re
    from urllib.parse import quote
    
    url = "https://text.pollinations.ai/"
    payload = {
        "messages": [
            {
                "role": "system", 
                "content": (
                    "You are a professional coding assistant. Generate clean, well-structured, modern, "
                    "and responsive code based on the user's request. Always wrap code blocks inside "
                    "markdown code blocks (e.g. ```html ... ``` or ```python ... ```). "
                    "For web pages or games, write complete single-file HTML files containing CSS and JS so the user can run them directly. "
                    "Write a brief explanation of the code before the code block."
                )
            },
            {"role": "user", "content": eng_query}
        ],
        "model": "openai"
    }
    
    response_text = ""
    try:
        r = requests.post(url, json=payload, timeout=25)
        if r.status_code == 200:
            response_text = r.text
    except Exception as e:
        print(f"[Warning] Pollinations AI request failed: {e}")
        
    if not response_text:
        err_msg = "I encountered a network timeout while trying to generate the code dynamically. Please check your internet connection."
        if detected_lang != "en" and assistant.translator is not None:
            try:
                err_msg = assistant.get_translation(err_msg, "en", detected_lang)
            except Exception:
                pass
        assistant.speaker.speak(err_msg, detected_lang, on_start_playing=lambda: print(f"System: {err_msg}\n"))
        safe_display(assistant, err_msg)
        return True
        
    # Parse code block out of response_text
    code_content = ""
    code_lang = "html"
    
    # Match ```lang ... ``` pattern
    code_match = re.search(r"```(\w*)\n(.*?)```", response_text, re.DOTALL)
    if code_match:
        code_lang = code_match.group(1).lower() or "html"
        code_content = code_match.group(2)
        # Extract explanation text (everything before the code block)
        explanation = response_text[:code_match.start()].strip()
        # Clean up explanation text from markdown formatting
        explanation = re.sub(r"[#*_`\-]", "", explanation).strip()
    else:
        explanation = response_text
        
    if not explanation:
        explanation = f"Here is the generated code for '{query}':"
        
    # Get first 2 sentences for TTS speech feedback
    sentences = re.split(r'(?<=[.!?])\s+', explanation)
    speech_text = " ".join(sentences[:2])
    
    # Broadcast search_result to Web GUI
    youtube_url = ""
    try:
        yt_search_url = f"https://www.youtube.com/results?search_query={quote(eng_query + ' tutorial')}"
        yt_headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
        }
        r_yt = requests.get(yt_search_url, headers=yt_headers, timeout=6)
        if r_yt.status_code == 200:
            html = r_yt.text
            vid_match = re.search(r"/watch\?v=([a-zA-Z0-9_\-]{11})", html)
            if vid_match:
                youtube_url = f"https://www.youtube.com/embed/{vid_match.group(1)}"
    except Exception:
        pass
        
    # Translate speech feedback back to user language if needed
    voice_feedback = speech_text
    translated_explanation = explanation
    if detected_lang != "en" and assistant.translator is not None:
        try:
            voice_feedback = assistant.get_translation(speech_text, "en", detected_lang)
            translated_explanation = assistant.get_translation(explanation, "en", detected_lang)
        except Exception:
            pass
            
    def start_playing_callback():
        if hasattr(assistant, "signals"):
            assistant.signals.search_result_received.emit({
                "title": f"Dynamic Code Generation ({code_lang.upper()})",
                "summary": translated_explanation,
                "image_url": "https://images.unsplash.com/photo-1542831371-29b0f74f9713?w=500&auto=format&fit=crop",
                "video_url": youtube_url
            })
        try:
            from web_ui import broadcast_event
            broadcast_event("search_result", {
                "query": query,
                "title": f"Dynamic Code Generation ({code_lang.upper()})",
                "summary": translated_explanation,
                "image_url": "https://images.unsplash.com/photo-1542831371-29b0f74f9713?w=500&auto=format&fit=crop",
                "video_url": youtube_url,
                "source_url": "",
                "code": code_content if code_content else response_text,
                "code_lang": code_lang
            })
        except Exception:
            pass

    assistant.speaker.speak(voice_feedback, detected_lang, on_start_playing=start_playing_callback)
        
    return True


def execute_internet_search(query: str, assistant, detected_lang: str) -> bool:
    import requests
    from urllib.parse import quote
    
    # Check for internet and connect automatically
    if not ensure_internet_connection(assistant, detected_lang):
        err_msg = "I need an active internet connection to perform search. Please check your network and try again."
        if detected_lang != "en" and assistant.translator is not None:
            try:
                err_msg = assistant.get_translation(err_msg, "en", detected_lang)
            except Exception:
                pass
        assistant.speaker.speak(err_msg, detected_lang, on_start_playing=lambda: print(f"System: {err_msg}\n"))
        safe_display(assistant, err_msg)
        return True

    print(f"Scanning the internet for: {query}")
    
    try:
        from web_ui import broadcast_event
        broadcast_event("status", {"status": "thinking"})
    except Exception:
        pass
        
    cleaned_query = clean_search_query(query)
    
    summary = ""
    title = ""
    image_url = ""
    source_url = ""
    
    # 1. Search Wikipedia
    search_url = f"https://en.wikipedia.org/w/api.php?action=query&list=search&srsearch={quote(cleaned_query)}&utf8=&format=json"
    headers = {"User-Agent": "JarvisSpeechAssistant/2.0"}
    
    try:
        r = requests.get(search_url, headers=headers, timeout=6)
        if r.status_code == 200:
            data = r.json()
            search_results = data.get("query", {}).get("search", [])
            if search_results:
                title = search_results[0]["title"]
                
                info_url = f"https://en.wikipedia.org/w/api.php?action=query&prop=extracts|pageimages&piprop=original&exintro=1&explaintext=1&titles={quote(title)}&redirects=1&format=json"
                r_info = requests.get(info_url, headers=headers, timeout=6)
                if r_info.status_code == 200:
                    data_info = r_info.json()
                    pages = data_info.get("query", {}).get("pages", {})
                    for page_id, page_data in pages.items():
                        if page_id != "-1":
                            summary = page_data.get("extract", "")
                            image_url = page_data.get("original", {}).get("source", "")
                            source_url = f"https://en.wikipedia.org/wiki/{quote(title.replace(' ', '_'))}"
                            break
    except Exception as e:
        print(f"[Warning] Wikipedia search failed: {e}")

    # Fallback to DuckDuckGo Instant Answer API
    if not summary:
        try:
            ddg_url = f"https://api.duckduckgo.com/?q={quote(cleaned_query)}&format=json&no_html=1"
            r_ddg = requests.get(ddg_url, headers=headers, timeout=6)
            if r_ddg.status_code == 200:
                data_ddg = r_ddg.json()
                summary = data_ddg.get("AbstractText", "")
                title = data_ddg.get("Heading", query)
                image_url = data_ddg.get("Image", "")
                if image_url and not image_url.startswith("http"):
                    image_url = "https://duckduckgo.com" + image_url
                source_url = data_ddg.get("AbstractURL", "")
        except Exception as e:
            print(f"[Warning] DuckDuckGo API failed: {e}")

    # 2. Search YouTube
    video_url = ""
    try:
        yt_url = f"https://www.youtube.com/results?search_query={quote(query)}"
        yt_headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/115.0.0.0 Safari/537.36"
        }
        r_yt = requests.get(yt_url, headers=yt_headers, timeout=6)
        if r_yt.status_code == 200:
            video_ids = re.findall(r"watch\?v=([a-zA-Z0-9_-]{11})", r_yt.text)
            if video_ids:
                seen = set()
                uniq_ids = [x for x in video_ids if not (x in seen or seen.add(x))]
                video_url = f"https://www.youtube.com/embed/{uniq_ids[0]}"
    except Exception as e:
        print(f"[Warning] YouTube search failed: {e}")

    if summary:
        speak_text = summary
            
        display_title = title
        display_summary = summary
        display_speak_text = speak_text
        
        if detected_lang != "en" and assistant.translator is not None:
            try:
                display_title = assistant.get_translation(title, "en", detected_lang)
                display_summary = assistant.get_translation(summary, "en", detected_lang)
                display_speak_text = assistant.get_translation(speak_text, "en", detected_lang)
            except Exception:
                pass

        def start_playing_callback():
            if hasattr(assistant, "signals"):
                assistant.signals.search_result_received.emit({
                    "title": display_title,
                    "summary": display_summary,
                    "image_url": image_url,
                    "video_url": video_url
                })
            try:
                from web_ui import broadcast_event
                broadcast_event("search_result", {
                    "query": query,
                    "title": display_title,
                    "summary": display_summary,
                    "image_url": image_url,
                    "video_url": video_url,
                    "source_url": source_url
                })
            except Exception:
                pass

        assistant.speaker.speak(display_speak_text, detected_lang, on_start_playing=start_playing_callback)
        return True
    else:
        fallback_msg = f"I searched the internet for '{query}' but couldn't find a direct answer. Please try rephrasing."
        if detected_lang != "en" and assistant.translator is not None:
            try:
                fallback_msg = assistant.get_translation(fallback_msg, "en", detected_lang)
            except Exception:
                pass
        assistant.speaker.speak(fallback_msg, detected_lang, on_start_playing=lambda: print(f"System: {fallback_msg}\n"))
        return True

def handle_command(text: str, assistant, detected_lang: str = "en") -> bool:
    # 1. Apply phonetic mapping
    mapped_text = map_phonetic_text(text)
    
    # 2. Translate commands to English for unified parsing & cross-lingual compatibility
    eng_text = mapped_text
    if detected_lang != "en" and assistant.translator is not None:
        try:
            eng_text = assistant.translator.translate(mapped_text, detected_lang, "en")
            print(f"[Info] Neural translated command: '{mapped_text}' ({detected_lang}) -> '{eng_text}' (en)\n")
        except Exception as e:
            print(f"Automatic command translation failed: {e}", file=sys.stderr)
            
    normalized_eng = eng_text.lower().strip()
    clean_eng = re.sub(r"[\-]+", " ", normalized_eng)
    # Strip punctuation but preserve file extension dots (e.g. tts.py, doc.pdf)
    clean_eng = re.sub(r"[?,!:;\"'()।]", "", clean_eng)
    clean_eng = re.sub(r"\.+$", "", clean_eng).strip()
    clean_eng = re.sub(r"\s+", " ", clean_eng).strip()
    
    # Strip leading wake words and polite conversational prefixes for unified intent matching
    clean_eng = re.sub(
        r"^(?:(?:hey|hi|hello|ok|okay)\s+)?(?:jarvis|assistant|computer)\b\s*",
        "",
        clean_eng,
        flags=re.IGNORECASE
    ).strip()
    clean_eng = re.sub(
        r"^(?:please\s+|can\s+you\s+|could\s+you\s+|would\s+you\s+|will\s+you\s+|kindly\s+|help\s+me\s+|i\s+want\s+(?:you\s+)?to\s+|just\s+|now\s+)+",
        "",
        clean_eng,
        flags=re.IGNORECASE
    ).strip()
    
    # 3. Filter out ignored conversational fillers / noise / short expressions without command intent
    ignored_fillers = {
        "thank you", "thanks", "wow", "ok", "okay", "yes", "no", "ah", "oh", "yeah", 
        "please", "thank you very much", "well", "um", "uh", "sure", "fine", "cool", 
        "perfect", "awesome", "great", "good", "bye", "bop bop bop bop", "bop bop bop"
    }
    if clean_eng in ignored_fillers or not clean_eng:
        print(f"[Info] Ignored conversational filler/noise: '{text}'\n")
        return True

    # 4. Check for local / silly questions (time, date, greetings, identity, joke)
    is_silly, response_text = is_local_or_silly_question(clean_eng)
    if is_silly:
        if detected_lang != "en" and assistant.translator is not None:
            try:
                response_text = assistant.get_translation(response_text, "en", detected_lang)
            except Exception:
                pass
        safe_display(assistant, response_text)
        assistant.speaker.speak(response_text, detected_lang, on_start_playing=lambda: print(f"System: {response_text}\n"))
        return True
    # 5. Check for dynamic code generation commands (Snake, Calculator, E-commerce, website, python code, etc.)
    if handle_dynamic_code_generation(clean_eng, assistant, detected_lang):
        return True

    # 6. Check for local/system commands
    
    # Check for Wi-Fi connect command
    if is_wifi_connect_command(clean_eng):
        return execute_wifi_connect_command(assistant, command_text=clean_eng)

    # Check for enroll / pair device command
    if is_enroll_device_command(clean_eng):
        return execute_enroll_device_command(clean_eng, assistant)

    # Check for lock command
    if is_lock_device_command(clean_eng):
        return execute_lock_device_command(clean_eng, assistant)

    # Check for unlock command
    if is_unlock_command(clean_eng):
        return execute_unlock_command(clean_eng, assistant)

    # Check for list devices command (e.g. "list all bluetooth devices", "show bluetooth devices", "list devices")
    has_list_intent = any(kw in clean_eng for kw in ["list", "show", "find", "search", "scan", "discover"])
    is_bt_list = "bluetooth" in clean_eng or "blue tooth" in clean_eng
    has_devices_keyword = "device" in clean_eng or "devices" in clean_eng or "paired" in clean_eng
    if has_list_intent and (is_bt_list or has_devices_keyword):
        if is_bt_list:
            from commands_bluetooth import show_bluetooth_devices
            return show_bluetooth_devices(assistant)
        return execute_list_devices_command(assistant)

    # --- Bluetooth enable / disable / connect / disconnect commands ---
    # These must be routed BEFORE the generic device_intent guard below.
    _bt_on_kws = [
        "turn on bluetooth", "enable bluetooth", "activate bluetooth",
        "switch on bluetooth", "start bluetooth", "bluetooth on",
        "turn bluetooth on", "enable bt", "switch on bt",
    ]
    _bt_off_kws = [
        "turn off bluetooth", "disable bluetooth", "deactivate bluetooth",
        "switch off bluetooth", "stop bluetooth", "bluetooth off",
        "turn bluetooth off", "disable bt",
    ]
    _bt_connect_kws = ["connect", "pair", "link"]
    _bt_disconnect_kws = [
        "disconnect bluetooth", "disconnect from bluetooth",
        "disconnect all bluetooth", "disconnect paired",
    ]

    if any(kw in clean_eng for kw in _bt_on_kws):
        from commands_bluetooth import enable_bluetooth
        return enable_bluetooth(assistant)

    if any(kw in clean_eng for kw in _bt_off_kws):
        from commands_bluetooth import disable_bluetooth
        return disable_bluetooth(assistant)

    if any(kw in clean_eng for kw in _bt_disconnect_kws):
        from commands_bluetooth import disconnect_bluetooth_action
        return disconnect_bluetooth_action(assistant)

    # "connect to <device>", "connect <device>", "pair with <device>", "connect to bluetooth", etc.
    if any(clean_eng.startswith(kw) or f" {kw} " in clean_eng for kw in _bt_connect_kws) and not is_wifi_connect_command(clean_eng):
        from commands_bluetooth import extract_bluetooth_device_name, connect_bluetooth_device_by_name, show_bluetooth_devices
        bt_target = extract_bluetooth_device_name(clean_eng)
        if bt_target:
            return connect_bluetooth_device_by_name(bt_target, assistant)
        elif "bluetooth" in clean_eng or "blue tooth" in clean_eng or clean_eng in ["connect", "pair", "connect device", "connect devices"]:
            return show_bluetooth_devices(assistant)

    # Check for USB file sharing / browse phone storage GUI
    browser_keywords = [
        "usb file sharing", "file sharing", "usb storage", "browse phone",
        "browse phone storage", "phone storage", "phone files", "browse device",
        "browse device storage", "show phone files", "show device files",
        "open usb files", "open phone storage", "open phone files", "browse sd card",
        "view phone files", "view device files", "phone folders"
    ]
    if any(kw in clean_eng for kw in browser_keywords) and not parse_send_file_command(clean_eng):
        return execute_open_mtp_browser_command(clean_eng, assistant)

    # Check for send file command
    send_info = parse_send_file_command(clean_eng)
    if send_info:
        return execute_send_file_command(send_info, assistant)

    # Allow switching between Assistant custom Bluetooth receiver and OS mechanism
    bt_os_fallback_phrases = [
        "use windows bluetooth", "use os bluetooth", "fallback to os bluetooth",
        "deactivate assistant bluetooth", "disable assistant bluetooth",
    ]
    if any(kw in clean_eng for kw in bt_os_fallback_phrases):
        try:
            from file_transfer import set_custom_bluetooth_receiver_active
            set_custom_bluetooth_receiver_active(False)
        except Exception:
            pass
        msg = "Assistant Bluetooth receiver deactivated. Falling back to the OS Bluetooth receiving mechanism."
        safe_display(assistant, f"System: {msg}")
        assistant.speaker.speak(msg, detected_lang)
        return True

    bt_custom_activate_phrases = [
        "use assistant bluetooth", "activate assistant bluetooth", "enable assistant bluetooth",
    ]
    if any(kw in clean_eng for kw in bt_custom_activate_phrases):
        try:
            from file_transfer import set_custom_bluetooth_receiver_active
            set_custom_bluetooth_receiver_active(True)
        except Exception:
            pass
        msg = "Assistant custom Bluetooth file receiving mechanism is now active."
        safe_display(assistant, f"System: {msg}")
        assistant.speaker.speak(msg, detected_lang)
        return True

    # Stop active incoming transfer if requested by voice
    stop_tx_phrases = ["stop transfer", "cancel transfer", "abort transfer", "stop receiving", "stop bluetooth"]
    if any(kw in clean_eng for kw in stop_tx_phrases):
        try:
            from file_transfer import cancel_active_incoming_transfers
            stopped = cancel_active_incoming_transfers()
        except Exception:
            stopped = 0
        msg = "Stopped the active incoming transfer." if stopped else "No active incoming transfer is running right now."
        safe_display(assistant, f"System: {msg}")
        assistant.speaker.speak(msg, detected_lang)
        return True

    # Check for receive file command
    receive_keywords = ["receive file", "receive files", "accept transfer", "accept bluetooth", "receive bluetooth", "accept file", "receive a file", "bluetooth receive"]
    if any(kw in clean_eng for kw in receive_keywords):
        return execute_receive_file_command(assistant)

    # Check for application closing command
    app_to_close = parse_close_command(clean_eng)
    if app_to_close:
        return close_app_by_name(app_to_close, assistant)

    # Check if the query is a question/search phrase to bypass local app launcher
    question_prefixes = ("who", "what", "where", "when", "why", "how", "tell", "explain", "search", "show", "is", "are", "do", "does", "did", "can", "could", "would", "should", "will")
    is_question = clean_eng.startswith(question_prefixes) or any(clean_eng.startswith(kw) for kw in ["search for", "google", "look up", "find", "search"])

    # If the query had clear device/system command intent that failed to execute, do NOT search the internet or launch random apps
    device_intents = {"unlock", "unblock", "lock", "device", "devices", "usb", "bluetooth", "phone", "mobile", "hotspot"}
    has_device_intent = any(kw in clean_eng for kw in device_intents)
    if has_device_intent:
        err_msg = "I could not complete that device operation. Please check device connection or state and try again."
        safe_display(assistant, f"System: {err_msg}")
        assistant.speaker.speak(err_msg, detected_lang)
        return True
    
    if not is_question:
        # Check for app/website launching
        if handle_app_or_website_command(eng_text, assistant, detected_lang):
            return True

    if is_question:
        # 7. Fallback to general internet search (Wikipedia and YouTube APIs) ONLY for questions/search queries
        return execute_internet_search(clean_eng, assistant, detected_lang)

    # For general unrecognized queries without search intent, do not do random internet searches
    unrec_msg = "Sorry, I didn't recognize that command. Could you please rephrase?"
    safe_display(assistant, f"System: {unrec_msg}")
    assistant.speaker.speak(unrec_msg, detected_lang)
    return True


def is_enroll_device_command(text: str) -> bool:
    """Check if the user is asking to enroll, register, or pair a device with credentials."""
    normalized = text.lower().strip()
    return any(normalized.startswith(kw) for kw in ["enroll device", "enroll my", "register device", "pair device", "enroll"])


def execute_enroll_device_command(command_text: str, assistant) -> bool:
    """Enroll a device with owner authorization and store PIN/password in DPAPI vault."""
    import re
    from device_manager import get_device_manager, Platform, LockSecurityType

    normalized = command_text.lower().strip()
    dm = get_device_manager()

    # Extract target name and credentials
    # Patterns: "enroll device iphone with pin 1234", "enroll my phone pin 5678", "pair device mac"
    pin_match = re.search(r"(?:pin|passcode|password)\s+([a-zA-Z0-9!@#$%^&*]+)", normalized)
    secret = pin_match.group(1) if pin_match else None
    cred_type = "pin" if (secret and secret.isdigit()) else ("password" if secret else "none")

    # Clean target name
    clean_target = normalized
    for prefix in ["enroll device", "enroll my", "register device", "pair device", "enroll"]:
        if clean_target.startswith(prefix):
            clean_target = clean_target[len(prefix):].strip()
            break

    if pin_match:
        clean_target = clean_target[:pin_match.start()].strip()

    for filler in ["with", "the", "my"]:
        if clean_target.startswith(filler + " "):
            clean_target = clean_target[len(filler) + 1:].strip()

    if not clean_target:
        clean_target = "phone"

    # Find matching discovered device or synthesize
    matched = dm.find_target_devices(clean_target)
    if matched:
        target_dev = matched[0]
        dev_id = target_dev.device_id
        dev_name = target_dev.name
        plat = target_dev.platform
    else:
        plat = Platform.from_string(clean_target)
        dev_id = f"custom_{clean_target.replace(' ', '_')}"
        dev_name = clean_target.title()

    lock_type = LockSecurityType.PIN if cred_type == "pin" else (LockSecurityType.PASSWORD if cred_type == "password" else LockSecurityType.NONE)

    enrolled = dm.enroll_device(
        device_id=dev_id,
        name=dev_name,
        platform=plat,
        lock_type=lock_type,
        secret=secret,
        cred_type=cred_type
    )

    sec_status = f"with secure {cred_type.upper()} vaulted in DPAPI" if secret else "for zero-credential unlock"
    msg = f"Device '{enrolled.name}' on {enrolled.platform.value} has been enrolled successfully {sec_status}."
    print(f"System: {msg}")
    safe_display(assistant, f"System: [Enrollment] {msg}")
    assistant.speaker.speak(msg, "en")
    return True


def is_lock_device_command(text: str) -> bool:
    """Check if the user wants to remotely lock a device or PC."""
    normalized = text.lower().strip()
    clean = re.sub(r"^(?:(?:hey|hi|hello|ok|okay)\s+)?(?:jarvis|assistant|computer)\b\s*", "", normalized, flags=re.IGNORECASE).strip()
    clean = re.sub(r"^(?:please\s+|can\s+you\s+|could\s+you\s+|would\s+you\s+|will\s+you\s+|kindly\s+|help\s+me\s+|just\s+|now\s+)+", "", clean, flags=re.IGNORECASE).strip()
    clean = re.sub(r"[\-]+", " ", clean)
    return any(clean.startswith(kw) for kw in ["lock device", "lock my", "lock the", "lock all"]) or clean == "lock" or clean.startswith("lock ")


def execute_lock_device_command(command_text: str, assistant) -> bool:
    """Remotely lock target or all connected devices."""
    from device_manager import get_device_manager

    normalized = command_text.lower().strip()
    clean = re.sub(r"^(?:(?:hey|hi|hello|ok|okay)\s+)?(?:jarvis|assistant|computer)\b\s*", "", normalized, flags=re.IGNORECASE).strip()
    clean = re.sub(r"^(?:please\s+|can\s+you\s+|could\s+you\s+|would\s+you\s+|will\s+you\s+|kindly\s+|help\s+me\s+|just\s+|now\s+)+", "", clean, flags=re.IGNORECASE).strip()
    clean = re.sub(r"[\-]+", " ", clean)
    target = "all"
    for kw in ["lock all devices", "lock all", "lock device", "lock my", "lock the", "lock"]:
        if clean.startswith(kw):
            target = clean[len(kw):].strip()
            break

    if target in ("", "device", "devices", "phone", "pc", "laptop", "all"):
        target = "all"

    dm = get_device_manager()
    results = dm.lock_device(target)
    success_count = sum(1 for r in results if r)

    if success_count > 0:
        msg = f"Successfully locked {success_count} device(s)."
    else:
        msg = f"Could not lock target '{target}'. Ensure device connection is active."

    print(f"System: {msg}")
    safe_display(assistant, f"System: [Lock] {msg}")
    assistant.speaker.speak(msg, "en")
    return True


def is_unlock_command(text: str) -> bool:
    """Check if the query matches a request to unlock connected devices."""
    mapped = map_phonetic_text(text)
    normalized = mapped.lower().strip()
    clean = re.sub(r"^(?:(?:hey|hi|hello|ok|okay)\s+)?(?:jarvis|assistant|computer)\b\s*", "", normalized, flags=re.IGNORECASE).strip()
    clean = re.sub(r"^(?:please\s+|can\s+you\s+|could\s+you\s+|would\s+you\s+|will\s+you\s+|kindly\s+|help\s+me\s+|just\s+|now\s+)+", "", clean, flags=re.IGNORECASE).strip()
    clean = re.sub(r"[\-]+", " ", clean)
    return clean.startswith("unlock") or "unlock " in clean or clean == "unlock" or " unlock" in clean


# Maps spoken transport phrases → DeviceManager transport filter keywords
_TRANSPORT_TARGET_ALIASES: dict[str, str] = {
    "usb connected devices": "usb",
    "usb connected device": "usb",
    "usb devices": "usb",
    "usb device": "usb",
    "usb": "usb",
    "bluetooth connected devices": "bluetooth",
    "bluetooth connected device": "bluetooth",
    "bluetooth devices": "bluetooth",
    "bluetooth device": "bluetooth",
    "bluetooth": "bluetooth",
    "wifi connected devices": "wifi",
    "wifi connected device": "wifi",
    "wifi devices": "wifi",
    "wi-fi devices": "wifi",
    "wi-fi connected devices": "wifi",
    "devices connected on same wifi": "wifi",
    "devices on same wifi": "wifi",
    "devices connected on wifi": "wifi",
    "devices on wifi": "wifi",
    "same wifi": "wifi",
    "same wi-fi": "wifi",
    "devices connected on hotspot": "wifi",
    "devices on hotspot": "wifi",
    "hotspot devices": "wifi",
    "hotspot connected devices": "wifi",
    "hotspot": "wifi",
    "lan devices": "wifi",
    "network devices": "wifi",
}

# Maps spoken host aliases
_HOST_TARGET_ALIASES = {
    "host", "host device", "this device", "this pc", "this computer", "local machine",
    "my pc", "my laptop", "my computer", "local", "win_local", "host_local", "local host", "the host",
    "this mac", "this macbook", "my mac", "my macbook", "this chromebook", "my chromebook",
    "this linux", "this linux machine", "my linux", "this phone", "my phone host"
}

# Maps spoken generic aliases → DeviceManager universal "all" target
_GENERIC_ALL_ALIASES = {
    "device", "devices", "all", "all devices", "all the devices", "everything", "",
    "connected", "connected device", "connected devices",
    "all connected", "all connected device", "all connected devices",
    "all the connected devices", "the connected devices", "the connected device",
    "my connected devices", "my connected device", "my devices", "my device",
    "any connected devices", "every connected device", "every device",
    "all my devices", "all my connected devices", "all available devices", "available devices",
    "phone", "my phone", "the phone", "mobile", "my mobile", "the mobile",
    "android", "my android", "the android", "smart phone", "my smart phone",
    "iphone", "my iphone", "the iphone", "ipad", "my ipad", "the ipad", "ios", "apple device",
    "chromebook", "my chromebook", "the chromebook", "chromeos", "chrome os", "cros",
    "mac", "my mac", "the mac", "macbook", "my macbook", "the macbook", "apple computer",
    "windows", "my windows", "windows pc", "pc", "laptop", "my laptop", "computer",
    "linux", "my linux", "the linux", "ubuntu", "raspberry pi"
}


def _parse_unlock_target(normalized: str) -> tuple[str, str | None]:
    """
    Parse unlock command text into (target, transport_filter).

    Returns:
        target: device selector passed to DeviceManager.find_target_devices()
        transport_filter: "usb" | "bluetooth" | "wifi" | None (None = all transports)
    """
    mapped = map_phonetic_text(normalized)
    clean = mapped.lower().strip()
    clean = re.sub(r"[\-]+", " ", clean)
    clean = re.sub(r"[?,!:;\"'()।\.]", "", clean).strip()

    # Strip leading wake words and polite conversational prefixes
    clean = re.sub(
        r"^(?:(?:hey|hi|hello|ok|okay)\s+)?(?:jarvis|assistant|computer)\b\s*",
        "",
        clean,
        flags=re.IGNORECASE
    ).strip()
    clean = re.sub(
        r"^(?:please\s+|can\s+you\s+|could\s+you\s+|would\s+you\s+|will\s+you\s+|kindly\s+|help\s+me\s+|i\s+want\s+(?:you\s+)?to\s+|just\s+|now\s+)+",
        "",
        clean,
        flags=re.IGNORECASE
    ).strip()

    # 1. Detect transport filter from anywhere in the command
    transport_filter: str | None = None
    if any(k in clean for k in ["usb", "cable", "wired"]):
        transport_filter = "usb"
    elif any(k in clean for k in ["bluetooth", "blue tooth", "bt"]):
        transport_filter = "bluetooth"
    elif any(k in clean for k in ["same wifi", "same wi fi", "hotspot", "wifi", "wi fi", "wlan", "lan", "network"]):
        transport_filter = "wifi"

    # 2. Check for explicit host unlock intent
    for host_alias in _HOST_TARGET_ALIASES:
        if f"unlock {host_alias}" in clean or clean == f"unlock {host_alias}" or clean == host_alias:
            return "host", None

    # 3. Strip the unlock verb and trailing punctuation
    target_str = clean
    target_str = re.sub(r"^unlock\s*", "", target_str).strip()

    # Strip transport phrases from target string
    target_str = re.sub(
        r"\b(?:connected\s+)?(?:via|over|through|by|on|with|to)\s+(?:same\s+)?(?:usb|cable|wired|bluetooth|blue\s*tooth|wifi|wi\s*fi|hotspot|wlan|lan|network)(?:\s+(?:cable|network|connection))?\b",
        "",
        target_str,
        flags=re.IGNORECASE
    ).strip()
    target_str = re.sub(
        r"\b(?:via|over|through|by|on|with|to)\s+(?:same\s+)?(?:usb|cable|wired|bluetooth|blue\s*tooth|wifi|wi\s*fi|hotspot|wlan|lan|network)(?:\s+(?:cable|network|connection))?\b",
        "",
        target_str,
        flags=re.IGNORECASE
    ).strip()
    target_str = re.sub(
        r"\b(?:usb|cable|wired|bluetooth|blue\s*tooth|wifi|wi\s*fi|hotspot)\b",
        "",
        target_str,
        flags=re.IGNORECASE
    ).strip()
    target_str = re.sub(r"\b(?:connected|attached)\b$", "", target_str, flags=re.IGNORECASE).strip()
    target_str = re.sub(r"\s+", " ", target_str).strip()

    # Check if remainder is host alias
    if target_str in _HOST_TARGET_ALIASES:
        return "host", None

    # Check if target is a generic 'all' target
    if target_str in _GENERIC_ALL_ALIASES or target_str == "":
        return "all", transport_filter

    # Check if the target is a transport-specific alias
    for alias, transport in _TRANSPORT_TARGET_ALIASES.items():
        if target_str == alias or target_str.startswith(alias):
            transport_filter = transport
            return "all", transport_filter

    # Check for platform-specific aliases
    if target_str in ["phone", "my phone", "the phone", "mobile", "my mobile", "the mobile", "smart phone", "smartphone", "my smart phone"]:
        return "phone", transport_filter
    if target_str in ["android", "my android", "the android"]:
        return "android", transport_filter
    if target_str in ["iphone", "my iphone", "the iphone", "ipad", "my ipad", "the ipad", "ios", "apple device"]:
        return "iphone", transport_filter
    if target_str in ["windows", "my windows", "windows pc", "pc", "laptop", "my laptop", "computer"]:
        return "windows", transport_filter
    if target_str in ["mac", "my mac", "the mac", "macbook", "my macbook", "apple computer"]:
        return "mac", transport_filter
    if target_str in ["chromebook", "my chromebook", "the chromebook", "chromeos", "chrome os", "cros"]:
        return "chromebook", transport_filter
    if target_str in ["linux", "my linux", "the linux", "ubuntu", "raspberry pi"]:
        return "linux", transport_filter

    return target_str, transport_filter


def get_connected_usb_devices() -> list[tuple[str, str]]:
    """Retrieve list of connected ADB device serial numbers and their status (backward compatibility)."""
    import subprocess
    try:
        from device_manager.transports.usb_transport import UsbTransport
        adb_bin = UsbTransport()._find_adb_path()
        res = subprocess.run([adb_bin, "devices"], capture_output=True, text=True, timeout=5)
        if res.returncode != 0:
            return []
        devices = []
        for line in res.stdout.splitlines()[1:]:
            if not line.strip():
                continue
            parts = line.split()
            if len(parts) >= 2:
                devices.append((parts[0], parts[1]))
        return devices
    except Exception:
        return []


def parse_spoken_pin_or_password(text: str) -> Optional[str]:
    """Parse spoken credentials into PIN digits or password string accurately.
    Supports single digits, compound numbers (twenty one -> 21, ten twenty -> 1020),
    Hindi/Gujarati number words, phonetic case modifiers ('capital/big/uppercase d',
    'small/lowercase h', 'all capital', 'all small'), and special characters
    ('underscore', 'space/blank space', 'aterate/at the rate', etc.).
    Gracefully filters spoken meta-instructions and conversational filler ('all small letters and then',
    'and then password is', 'my password is', etc.).
    """
    if not text:
        return None
    raw = text.strip()

    # Pre-check for cancellation
    if any(k in raw.lower() for k in ["cancel", "skip", "stop", "never mind", "device screen", "use device screen"]):
        return None

    # Ignore prompt echoes and system status announcements from speaker
    system_phrases = [
        "please say", "enter your password", "enter your pin", "say or enter",
        "processing", "jarvis is online", "online and listening", "yes?", "listening",
        "unlocking", "unlocked", "failed"
    ]
    if any(phrase in raw.lower() for phrase in system_phrases):
        return None

    # Normalize double/triple
    raw = re.sub(r"\bdouble\s+(\w+)\b", r"\1 \1", raw, flags=re.IGNORECASE)
    raw = re.sub(r"\btriple\s+(\w+)\b", r"\1 \1 \1", raw, flags=re.IGNORECASE)

    # 1. Detect and tag global casing modes:
    pattern_all_small = re.compile(
        r"\b(?:all\s+(?:small|lowercase)(?:\s+(?:letters?|characters?|alphabets?))?)\s*(?:and\s+then\s+|then\s+)?",
        re.IGNORECASE
    )
    pattern_all_caps = re.compile(
        r"\b(?:all\s+(?:capital|uppercase|big)(?:\s+(?:letters?|characters?|alphabets?))?)\s*(?:and\s+then\s+|then\s+)?",
        re.IGNORECASE
    )

    s = pattern_all_small.sub(" __ALL_SMALL__ ", raw)
    s = pattern_all_caps.sub(" __ALL_CAPS__ ", s)

    # 2. Strip conversational / meta password prefixes anywhere in the text
    s = re.sub(r"\b(?:and\s+then\s+|then\s+)?(?:(?:my|the)\s+)?(?:pin|passcode|password|code)\s*(?:is\s*)?", " ", s, flags=re.IGNORECASE)
    s = re.sub(r"\b(?:it\s+is|it\'s)\s+", " ", s, flags=re.IGNORECASE)
    s = re.sub(r"\b(?:and\s+then|and\s+the|then)\b", " ", s, flags=re.IGNORECASE)
    s = re.sub(r"\band\s+(?=(?:capital|uppercase|big|small|lowercase|numbers?|digits?|special|symbol|sign)\b)", " ", s, flags=re.IGNORECASE)

    # Clean filler words 'letter', 'character', 'alphabet', 'symbol', 'digit', 'number'
    s = re.sub(r"\b(?:capital|uppercase|big)\s+(?:letter|character|alphabet)\b", " capital ", s, flags=re.IGNORECASE)
    s = re.sub(r"\b(?:small|lowercase)\s+(?:letter|character|alphabet)\b", " small ", s, flags=re.IGNORECASE)
    s = re.sub(r"\b(?:capital|uppercase|big)\s+(?:as|is)\b", " capital a ", s, flags=re.IGNORECASE)
    s = re.sub(r"\b(?:special\s+character|symbol|sign)\s+", " ", s, flags=re.IGNORECASE)
    s = re.sub(r"\b(?:numbers?|digits?)\s+", " ", s, flags=re.IGNORECASE)
    s = re.sub(r"\b(?:letters?|alphabets?|characters?)\b", " ", s, flags=re.IGNORECASE)
    s = re.sub(r"^[,\.\?!]+|[,\.\?!]+$", "", s.strip()).strip()

    # 3. Map special character phrases to unique placeholders
    specials = [
        (r"\b(?:at\s+the\s+rate|at\s+rate|aterate|at-the-rate|at\s+sign|ampersat)\b", " __SYM_AT__ "),
        (r"\b(?:under\s*score)\b", " __SYM_UNDER__ "),
        (r"\b(?:blank\s*space|blank)\b", " __SYM_SPACE__ "),
        (r"\bspace\b", " __SYM_SPACE__ "),
        (r"\b(?:hashtag|hash|number\s*sign|pound\s*sign|pound)\b", " __SYM_HASH__ "),
        (r"\b(?:dollar\s*sign|dollar)\b", " __SYM_DOLLAR__ "),
        (r"\b(?:percent\s*sign|percentage|percent)\b", " __SYM_PERCENT__ "),
        (r"\b(?:ampersand|and\s*sign)\b", " __SYM_AMP__ "),
        (r"\b(?:asterisk|star)\b", " __SYM_STAR__ "),
        (r"\b(?:plus\s*sign|plus)\b", " __SYM_PLUS__ "),
        (r"\b(?:hyphen|minus|dash)\b", " __SYM_MINUS__ "),
        (r"\b(?:full\s*stop|period|dot|point)\b", " __SYM_DOT__ "),
        (r"\b(?:forward\s*slash|slash)\b", " __SYM_SLASH__ "),
        (r"\b(?:back\s*slash|backslash)\b", " __SYM_BACKSLASH__ "),
        (r"\b(?:exclamation\s*mark|exclamation\s*point|exclamation)\b", " __SYM_EXCLAM__ "),
        (r"\b(?:question\s*mark)\b", " __SYM_QUESTION__ "),
        (r"\bcolon\b", " __SYM_COLON__ "),
        (r"\bsemicolon\b", " __SYM_SEMICOLON__ "),
        (r"\btilde\b", " __SYM_TILDE__ "),
        (r"\b(?:equal\s*sign|equals\s*sign|equals|equal)\b", " __SYM_EQUAL__ "),
        (r"\bcaret\b", " __SYM_CARET__ "),
    ]
    for pat, rep in specials:
        s = re.sub(pat, rep, s, flags=re.IGNORECASE)

    # Convert remaining literal hyphens and commas to spaces (e.g. One-two-three -> One two three)
    s = re.sub(r"[\-,]+", " ", s)

    sym_map = {
        "__SYM_AT__": "@",
        "__SYM_UNDER__": "_",
        "__SYM_SPACE__": " ",
        "__SYM_HASH__": "#",
        "__SYM_DOLLAR__": "$",
        "__SYM_PERCENT__": "%",
        "__SYM_AMP__": "&",
        "__SYM_STAR__": "*",
        "__SYM_PLUS__": "+",
        "__SYM_MINUS__": "-",
        "__SYM_DOT__": ".",
        "__SYM_SLASH__": "/",
        "__SYM_BACKSLASH__": "\\",
        "__SYM_EXCLAM__": "!",
        "__SYM_QUESTION__": "?",
        "__SYM_COLON__": ":",
        "__SYM_SEMICOLON__": ";",
        "__SYM_TILDE__": "~",
        "__SYM_EQUAL__": "=",
        "__SYM_CARET__": "^",
    }

    tens_map = {
        "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50,
        "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90
    }
    ones_map = {
        "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4,
        "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "oh": 0,
        "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14,
        "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19,
        "ek": 1, "do": 2, "teen": 3, "chaar": 4, "char": 4, "paanch": 5,
        "panch": 5, "chhe": 6, "che": 6, "chha": 6, "saat": 7, "sat": 7,
        "aath": 8, "ath": 8, "nau": 9, "nav": 9, "shunya": 0, "sunya": 0,
        "be": 2, "tran": 3
    }

    raw_tokens = [t for t in re.split(r"\s+", s) if t]
    result_chars = []

    mode = "normal"  # "normal", "all_caps", "all_small"
    cap_next = False
    small_next = False

    i = 0
    while i < len(raw_tokens):
        tok = raw_tokens[i]
        tl = tok.lower()

        if tok == "__ALL_CAPS__":
            mode = "all_caps"
            i += 1
            continue
        if tok == "__ALL_SMALL__":
            mode = "all_small"
            i += 1
            continue

        # Filter out stray conversational keywords: 'password', 'pin', 'passcode', 'code'
        if tl in ["password", "pin", "passcode", "code"]:
            i += 1
            continue

        # Check 'all capital' / 'all uppercase' / 'all big'
        if tl == "all" and i + 1 < len(raw_tokens) and raw_tokens[i + 1].lower() in ["capital", "uppercase", "big"]:
            mode = "all_caps"
            i += 2
            continue

        # Check 'all small' / 'all lowercase'
        if tl == "all" and i + 1 < len(raw_tokens) and raw_tokens[i + 1].lower() in ["small", "lowercase"]:
            mode = "all_small"
            i += 2
            continue

        # Check single cap modifier: 'capital', 'uppercase', 'big'
        if tl in ["capital", "uppercase", "big"]:
            cap_next = True
            i += 1
            continue

        # Check single small modifier: 'small', 'lowercase'
        if tl in ["small", "lowercase"]:
            small_next = True
            i += 1
            continue

        # Check symbols
        if tok in sym_map:
            result_chars.append(sym_map[tok])
            i += 1
            continue

        # Check compound numbers: "twenty one" -> 21
        if tl in tens_map:
            base_val = tens_map[tl]
            if i + 1 < len(raw_tokens) and raw_tokens[i + 1].lower() in ones_map and ones_map[raw_tokens[i + 1].lower()] < 10:
                compound = str(base_val + ones_map[raw_tokens[i + 1].lower()])
                result_chars.append(compound)
                i += 2
                continue
            else:
                result_chars.append(str(base_val))
                i += 1
                continue

        # Check single/teen numbers
        if tl in ones_map:
            result_chars.append(str(ones_map[tl]))
            i += 1
            continue

        # Normal text / characters
        val = tok
        if cap_next:
            if len(val) == 1:
                val = val.upper()
            else:
                val = val.capitalize()
            cap_next = False
        elif small_next:
            val = val.lower()
            small_next = False
        elif mode == "all_caps":
            val = val.upper()
        elif mode == "all_small":
            val = val.lower()

        result_chars.append(val)
        i += 1

    explicit_space_spoken = "__SYM_SPACE__" in s
    final_str = "".join(result_chars)
    if not explicit_space_spoken:
        final_str = final_str.strip()
    else:
        final_str = final_str.strip("\r\n\t")
    # Reject empty or prompt/system words
    if not final_str:
        return None
    if final_str.lower() in ["processing", "process", "cancel", "stop", "skip", "password", "pin", "passcode", "code"]:
        return None
    return final_str


def execute_unlock_command(command_text: str, assistant) -> bool:
    """
    Unified Cross-Platform Agentless Unlock.
    Unlocks Android, iOS, Windows, macOS, and Linux devices across USB, LAN, and Bluetooth
    WITHOUT requiring custom assistant software installed on the remote device.
    Understands natural-language transport qualifiers:
      "unlock all USB connected devices"  → unlock only USB-discovered devices
      "unlock all bluetooth devices"      → unlock only BT-paired devices
      "unlock my phone"                   → unlock matching Android/iOS devices
    """
    from device_manager import get_device_manager
    from device_manager.models import TransportType

    normalized = command_text.lower().strip()
    target, transport_filter = _parse_unlock_target(normalized)

    dm = get_device_manager()

    # Discover devices if empty or if universal scan requested
    if not dm.discovered_devices or target == "all":
        if transport_filter == "usb":
            usb_transport = dm.transports.get("usb")
            if usb_transport:
                for dev in usb_transport.scan_devices():
                    dm.discovered_devices[dev.device_id] = dev
        else:
            dm.discover_all_devices()

    def prompt_user_for_credentials(device, prompt_type="pin_password"):
        if hasattr(assistant, "request_credential"):
            return assistant.request_credential(device.device_id, device.name)
        return None

    results = dm.unlock_device(
        target=target,
        allow_hid=True,
        transport_filter=transport_filter,
        interactive_prompt=prompt_user_for_credentials,
    )

    unlocked_names = []
    display_lines = ["[Unlock] Results:"]

    for r in results:
        status_icon = "[OK]" if r.success else "[FAILED]"
        if r.success:
            unlocked_names.append(r.device_name)
            display_lines.append(f"  {status_icon} {r.device_name} ({r.platform.value.upper()}): Unlocked successfully")
        else:
            msg_lower = r.message.lower()
            if "unauthorized" in msg_lower and "usb debugging" in msg_lower:
                clean_fail = "Please connect via consumer USB Tethering, Wi-Fi, Hotspot, or Bluetooth"
            elif "does not have a live" in msg_lower or "biometric" in msg_lower or "fingerprint reader" in msg_lower or "camera" in msg_lower:
                clean_fail = r.message
            elif "awake at lockscreen" in msg_lower or "enter your pin" in msg_lower:
                clean_fail = "Please unlock directly on device screen"
            elif r.message:
                clean_fail = r.message
            else:
                clean_fail = "Unable to unlock"
            display_lines.append(f"  {status_icon} {r.device_name} ({r.platform.value.upper()}): {clean_fail}")

    safe_display(assistant, "\n".join(display_lines))

    speech_parts = []
    if unlocked_names:
        speech_parts.append(f"Successfully unlocked {', '.join(unlocked_names)}.")

    for r in results:
        if not r.success:
            msg_lower = r.message.lower()
            if "does not have a live" in msg_lower or "fingerprint reader" in msg_lower or "camera" in msg_lower:
                speech_parts.append(r.message)
            elif "awake at lockscreen" in msg_lower or "enter your pin" in msg_lower:
                speech_parts.append(f"{r.device_name} is awake at the lock screen. Please unlock it directly on the device.")
            elif "no matching devices" in msg_lower or "no usb" in msg_lower or "no connected" in msg_lower:
                speech_parts.append(r.message)
            else:
                speech_parts.append(r.message or f"Unable to unlock {r.device_name}.")

    if not results:
        speech_parts.append("No connected devices were found.")

    final_speech = " ".join(speech_parts)
    assistant.speaker.speak(final_speech, "en")
    return True


def adb_zero_credential_unlock(serial: str) -> tuple[bool, str]:
    """Execute the zero-credential Android lockscreen bypass sequence (backward compatibility)."""
    import subprocess
    import time
    try:
        from device_manager.transports.usb_transport import UsbTransport
        adb_bin = UsbTransport()._find_adb_path()
        subprocess.run([adb_bin, "-s", serial, "shell", "input", "keyevent", "KEYCODE_WAKEUP"], capture_output=True, timeout=5)
        time.sleep(0.3)
        subprocess.run([adb_bin, "-s", serial, "shell", "wm", "dismiss-keyguard"], capture_output=True, timeout=5)
        subprocess.run([adb_bin, "-s", serial, "shell", "input", "keyevent", "82"], capture_output=True, timeout=5)
        subprocess.run([adb_bin, "-s", serial, "shell", "input", "swipe", "500", "1500", "500", "500", "200"], capture_output=True, timeout=5)
        subprocess.run([adb_bin, "-s", serial, "shell", "input", "keyevent", "3"], capture_output=True, timeout=5)

        status_res = subprocess.run([adb_bin, "-s", serial, "shell", "dumpsys", "keyguard"], capture_output=True, text=True, timeout=5)
        status_out = status_res.stdout.lower()
        is_showing = "showing=true" in status_out or "mshowing=true" in status_out
        if not is_showing:
            return True, "unlocked successfully without passwords"
        return False, "secured lockscreen active; credentials required"
    except Exception as e:
        return False, f"error: {e}"

