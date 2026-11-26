import os
import sys
import time
import re
import subprocess
import webbrowser
from typing import Optional
from pathlib import Path

from config import ROOT
from audio import play_beep
from asr import preprocess_audio
from database import log_to_db

# Import commands dynamically to route through unittest mock namespace
import commands

def find_matches_system_wide(target_name: str) -> list[Path]:
    target_clean = re.sub(r"^(?:file|folder|dir|directory)\s+", "", target_name.lower().strip())
    target_clean = re.sub(r"\s+(?:file|folder|dir|directory|app|application|program)$", "", target_clean).strip()
    if not target_clean:
        return []
        
    from platform_utils import get_system_search_roots
    exact_matches = []
    fuzzy_matches = [] # list of (score, Path)

    # Skip list for directories to keep search fast and prevent permission errors
    skip_dirs = {
        "windows", "program files", "program files (x86)", "programdata", "appdata",
        "node_modules", "$recycle.bin", "system volume information", "$winreagent",
        "recovery", "msocache", "__pycache__", ".git", ".idea", ".vscode", "bin", "obj",
        "temp", "tmp", "cache", ".cache", "site-packages", "venv", ".venv",
    }

    user_home = Path(os.path.expanduser("~"))
    search_roots = get_system_search_roots(user_home=user_home, project_root=ROOT)
    overall_start = time.time()

    for root in search_roots:
        if not root.exists():
            continue
        if exact_matches and (time.time() - overall_start) > 1.5:
            break
        if (time.time() - overall_start) > 8.0:
            break
        stack = [(root, 0)]  # (directory_path, depth)
        start_time = time.time()
        
        while stack:
            # Control search execution time per root directory to prevent locking
            if time.time() - start_time > 1.5:
                break
                
            curr_dir, depth = stack.pop()
            if depth > 5:  # Limit recursion depth to keep it fast
                continue
                
            try:
                for entry in curr_dir.iterdir():
                    try:
                        # Skip hidden files
                        if entry.name.startswith("."):
                            continue
                        name_low = entry.name.lower()
                        if entry.is_dir():
                            if name_low in skip_dirs:
                                continue
                            if name_low == target_clean:
                                exact_matches.append(entry)
                            else:
                                t = re.sub(r"[^\w]", "", target_clean.lower())
                                c = re.sub(r"[^\w]", "", name_low)
                                if t and c:
                                    if t == c:
                                        exact_matches.append(entry)
                                    elif t in c:
                                        score = 80 if len(t) >= 3 else 0
                                    elif c in t and len(c) >= max(3, int(0.7 * len(t))):
                                        score = 80
                                    else:
                                        import difflib
                                        ratio = difflib.SequenceMatcher(None, t, c).ratio()
                                        score = int(ratio * 100) if ratio >= 0.75 else 0
                                else:
                                    score = 0
                                if score >= 75:
                                    fuzzy_matches.append((score, entry))
                            stack.append((entry, depth + 1))
                        else:
                            # Match file stem or full name
                            stem_low = entry.stem.lower()
                            if stem_low == target_clean or name_low == target_clean:
                                exact_matches.append(entry)
                            # Also match when speech transcription omitted the dot (e.g. 'tts py' -> 'tts.py')
                            elif target_clean.replace(" ", ".") == name_low or target_clean.replace(" ", "") == stem_low:
                                exact_matches.append(entry)
                            else:
                                # Strict fuzzy match using difflib sequence matching
                                t = re.sub(r"[^\w]", "", target_clean.lower())
                                c = re.sub(r"[^\w]", "", stem_low)
                                if t and c:
                                    if t == c:
                                        score = 100
                                    elif t in c:
                                        score = 80 if len(t) >= 3 else 0
                                    elif c in t and len(c) >= max(3, int(0.7 * len(t))):
                                        score = 80
                                    else:
                                        import difflib
                                        ratio = difflib.SequenceMatcher(None, t, c).ratio()
                                        score = int(ratio * 100) if ratio >= 0.75 else 0
                                else:
                                    score = 0
                                if score >= 75:
                                    fuzzy_matches.append((score, entry))
                    except Exception:
                        pass
            except Exception:
                pass
                
    # Deduplicate matches
    seen = set()
    unique_exact = []
    for m in exact_matches:
        abs_path = str(m.resolve())
        if abs_path not in seen:
            seen.add(abs_path)
            unique_exact.append(m)
            
    if unique_exact:
        return unique_exact
        
    # If no exact match, return fuzzy matches sorted by score
    unique_fuzzy = []
    fuzzy_matches.sort(key=lambda x: x[0], reverse=True)
    for score, m in fuzzy_matches:
        abs_path = str(m.resolve())
        if abs_path not in seen:
            seen.add(abs_path)
            unique_fuzzy.append(m)
            
    return unique_fuzzy

def format_path_for_speaker(path: Path) -> str:
    parent_name = path.parent.name
    if parent_name == os.path.basename(os.path.expanduser("~")):
        parent_name = "User folder"
    elif parent_name == "":
        parent_name = "Root"
        
    type_str = "folder" if path.is_dir() else "file"
    return f"{path.name} {type_str} in {parent_name}"

def is_name_match(target: str, name: str) -> bool:
    target = target.lower().strip()
    name = name.lower().strip()
    if target == name:
        return True
    if re.search(r"\b" + re.escape(target) + r"\b", name):
        return True
    if len(target) >= 3 and target in name:
        return True
    return False

def find_apps_in_os(target_name: str) -> list[Path]:
    target_clean = re.sub(r"\s+(file|folder|app|application|program)$", "", target_name.lower().strip())
    if not target_clean:
        return []
        
    from platform_utils import get_os_profile
    prof = get_os_profile()
    search_dirs = []
    desktop_dirs = []

    if prof == "windows":
        program_data = os.environ.get("ProgramData")
        if program_data:
            search_dirs.append(Path(program_data) / "Microsoft" / "Windows" / "Start Menu" / "Programs")
        app_data = os.environ.get("AppData")
        if app_data:
            search_dirs.append(Path(app_data) / "Microsoft" / "Windows" / "Start Menu" / "Programs")
        user_profile = os.environ.get("UserProfile")
        if user_profile:
            desktop_dirs.append(Path(user_profile) / "Desktop")
        public_desktop = os.environ.get("Public")
        if public_desktop:
            desktop_dirs.append(Path(public_desktop) / "Desktop")
    elif prof in ("macos", "ios"):
        search_dirs.append(Path("/Applications"))
        search_dirs.append(Path(os.path.expanduser("~/Applications")))
    elif prof == "android":
        search_dirs.append(Path("/data/data/com.termux/files/usr/bin"))
        search_dirs.append(Path(os.path.expanduser("~/.local/share/applications")))
    else:
        search_dirs.append(Path("/usr/share/applications"))
        search_dirs.append(Path(os.path.expanduser("~/.local/share/applications")))
        if prof == "chromeos":
            search_dirs.append(Path("/var/lib/flatpak/exports/share/applications"))

    matches = []
    seen_paths = set()
    seen_stems = set()
    valid_extensions = {".lnk", ".url", ".exe", ".app", ".desktop"}
    
    # 1. Search Start Menu / application folders recursively
    for sdir in search_dirs:
        if not sdir.exists():
            continue
        try:
            for path in sdir.rglob("*"):
                try:
                    if not path.is_file():
                        continue
                    if path.suffix.lower() not in valid_extensions:
                        continue
                    if "uninstall" in path.name.lower():
                        continue
                    stem_low = path.stem.lower()
                    if is_name_match(target_clean, stem_low):
                        resolved = path.resolve()
                        if resolved not in seen_paths and stem_low not in seen_stems:
                            seen_paths.add(resolved)
                            seen_stems.add(stem_low)
                            matches.append(path)
                except Exception:
                    pass
        except Exception:
            pass
            
    # 2. Search Desktop folders using shallow search (glob) to avoid traversing project subfolders
    for ddir in desktop_dirs:
        if not ddir.exists():
            continue
        try:
            for path in ddir.glob("*"):
                try:
                    if not path.is_file():
                        continue
                    if path.suffix.lower() not in valid_extensions:
                        continue
                    if "uninstall" in path.name.lower():
                        continue
                    stem_low = path.stem.lower()
                    if is_name_match(target_clean, stem_low):
                        resolved = path.resolve()
                        if resolved not in seen_paths and stem_low not in seen_stems:
                            seen_paths.add(resolved)
                            seen_stems.add(stem_low)
                            matches.append(path)
                except Exception:
                    pass
        except Exception:
            pass
            
    # Prioritize: exact matches first, then word boundaries, then shortcuts over binaries
    def match_sort_key(p: Path) -> tuple[int, int, int]:
        stem = p.stem.lower()
        exact = 0 if stem == target_clean else 1
        word_match = 0 if re.search(r"\b" + re.escape(target_clean) + r"\b", stem) else 1
        shortcut = 0 if p.suffix.lower() in [".lnk", ".url"] else 1
        return (exact, word_match, shortcut)
        
    matches.sort(key=match_sort_key)
    return matches

def open_general_settings(assistant) -> bool:
    msg = "Opening Settings"
    assistant.speaker.speak(msg, "en", on_start_playing=lambda: print(f"System: {msg}\n"))
    from platform_utils import open_settings_pane
    ok = open_settings_pane("general")
    if not ok:
        print("Failed to open settings: no settings handler available.", file=sys.stderr)
    return ok

def parse_website_search(text: str, websites: dict) -> tuple[Optional[str], Optional[str]]:
    """Parse user command for website search query like 'open youtube and search js mastery'."""
    search_keywords = ["search for", "search", "find info on", "find", "look up for", "look up", "query"]
    
    # 1. Try pattern: open/go to <website> [and/to/then/for] search [for] <query>
    # E.g. "open stackoverflow to search how to use map in python"
    for kw in search_keywords:
        pattern2 = rf"\b(?:open|go\s+to|launch|start|run)\s+(\w+)\s+(?:and|to|then|for)?\s*{re.escape(kw)}\s+(.+)$"
        m = re.search(pattern2, text)
        if m:
            return m.group(1).strip(), m.group(2).strip()

    # 2. Try pattern: <website> search [for] <query>
    # E.g. "youtube search js mastery"
    for kw in search_keywords:
        pattern3 = rf"\b(\w+)\s+{re.escape(kw)}\s+(.+)$"
        m = re.search(pattern3, text)
        if m:
            web = m.group(1).strip()
            query = m.group(2).strip()
            if web not in ("please", "can", "you", "will", "would", "should", "could", "to", "and", "then") and web not in search_keywords:
                return web, query

    # 3. Try pattern: search [for] <query> on/in <website>
    # E.g. "search for clean code on medium"
    for kw in search_keywords:
        pattern1 = rf"\b{re.escape(kw)}\s+(.+?)\s+(?:on|in)\s+(\w+)\b"
        m = re.search(pattern1, text)
        if m:
            web = m.group(2).strip()
            query = m.group(1).strip()
            if web not in ("local", "files", "folders", "computer", "system", "disk", "drive", "my"):
                return web, query

    return None, None


def handle_app_or_website_command(text: str, assistant, detected_lang: str = "en") -> bool:
    from commands import map_phonetic_text
    mapped = map_phonetic_text(text)
    normalized = re.sub(r"[?,!:;\"'()\-।]", "", mapped.lower().strip())
    normalized = re.sub(r"\.+$", "", normalized).strip()
    
    # Intercept Bluetooth and Settings intents immediately
    bluetooth_keywords = {"bluetooth", "blue tooth", "bluttoth"}
    bluetooth_intents = {"connect", "pair", "turn on", "enable", "open", "start", "settings", "chalu", "kholo", "config", "setup"}
    bluetooth_list_intents = {"list", "show", "display", "status", "paired", "devices", "dikhaye", "dikhayo", "dikhado"}
    
    has_bluetooth = any(kw in normalized for kw in bluetooth_keywords)
    has_bt_intent = any(intent in normalized for intent in bluetooth_intents)
    has_bt_list = any(intent in normalized for intent in bluetooth_list_intents)
    
    if has_bluetooth:
        # 1. Disconnect
        disconnect_keywords = {"disconnect", "unpair", "link down", "drop", "hataye", "hatado", "disconnecting"}
        if any(kw in normalized for kw in disconnect_keywords):
            return commands.disconnect_bluetooth_action(assistant)
            
        # 2. Turn Off / Disable
        off_keywords = {"turn off", "turnoff", "switch off", "switchoff", "shutdown", "shut down", "disable", "off", "band"}
        if any(kw in normalized for kw in off_keywords):
            return commands.disable_bluetooth(assistant)
            
        # 3. Turn On / Enable (specifically without a device name)
        on_keywords = {"turn on", "turnon", "switch on", "switchon", "enable", "chalu", "on"}
        device = commands.extract_bluetooth_device_name(normalized)
        if not device and any(kw in normalized for kw in on_keywords):
            return commands.enable_bluetooth(assistant)
            
        if has_bt_list:
            return commands.show_bluetooth_devices(assistant)
        if has_bt_intent or normalized.strip() in bluetooth_keywords:
            if device:
                return commands.connect_bluetooth_device_by_name(device, assistant)
            return commands.open_bluetooth_settings(assistant)
            
    # If "bluetooth" keyword is not present, check for implicit connection intents
    if not has_bluetooth and any(verb in normalized for verb in ["connect", "pair", "link"]):
        device = commands.extract_bluetooth_device_name(normalized)
        if device:
            devices = commands.get_paired_bluetooth_devices()
            if devices is None:
                fail_msg = "Bluetooth is turned off. Please turn on Bluetooth in your system settings."
                assistant.speaker.speak(fail_msg, "en", on_start_playing=lambda: print(f"System: {fail_msg}\n"))
                log_to_db(f"connect to {device} by bluetooth", "en", 1.0, "connect_bluetooth", fail_msg, "failed")
                return True
            if devices:
                best_score = 0
                for d in devices:
                    name = d.get("Name") or ""
                    if name:
                        score = commands.get_match_score(device, name)
                        if score > best_score:
                            best_score = score
                if best_score >= 40:
                    return commands.connect_bluetooth_device_by_name(device, assistant)
        
    settings_keywords = {"settings", "control panel", "system settings", "setting"}
    settings_intents = {"open", "start", "launch", "kholo", "chalu", "show", "go to"}
    
    has_settings = any(kw in normalized for kw in settings_keywords)
    has_settings_intent = any(intent in normalized for intent in settings_intents)
    
    if has_settings and (has_settings_intent or normalized.strip() in settings_keywords):
        return commands.open_general_settings(assistant)

    websites = {
        "google": "https://www.google.com",
        "youtube": "https://www.youtube.com",
        "github": "https://www.github.com",
        "wikipedia": "https://www.wikipedia.org",
        "facebook": "https://www.facebook.com",
        "reddit": "https://www.reddit.com",
        "gmail": "https://mail.google.com",
        "chatgpt": "https://chatgpt.com",
        "openai": "https://openai.com",
    }
    
    # 1. First, check if this is a search inside a website/app command
    web_name_match, query_match = parse_website_search(normalized, websites)
    if web_name_match and query_match:
        from commands_wifi import ensure_internet_connection
        ensure_internet_connection(assistant, detected_lang)
        
        from urllib.parse import quote_plus
        search_urls = {
            "google": "https://www.google.com/search?q={query}",
            "youtube": "https://www.youtube.com/results?search_query={query}",
            "github": "https://github.com/search?q={query}",
            "wikipedia": "https://en.wikipedia.org/wiki/Special:Search?search={query}",
            "facebook": "https://www.facebook.com/search/top/?q={query}",
            "reddit": "https://www.reddit.com/search/?q={query}",
            "gmail": "https://mail.google.com/mail/u/0/#search/{query}",
            "stackoverflow": "https://stackoverflow.com/search?q={query}",
            "linkedin": "https://www.linkedin.com/search/results/all/?keywords={query}",
            "twitter": "https://twitter.com/search?q={query}",
            "x": "https://x.com/search?q={query}",
            "amazon": "https://www.amazon.com/s?k={query}",
            "bing": "https://www.bing.com/search?q={query}",
            "yahoo": "https://search.yahoo.com/search?p={query}",
            "duckduckgo": "https://duckduckgo.com/?q={query}",
            "pinterest": "https://www.pinterest.com/search/pins/?q={query}",
            "quora": "https://www.quora.com/search?q={query}",
            "netflix": "https://www.netflix.com/search?q={query}",
            "spotify": "https://open.spotify.com/search/{query}",
            "ebay": "https://www.ebay.com/sch/i.html?_nkw={query}",
            "medium": "https://medium.com/search?q={query}",
            "instagram": "https://www.instagram.com/explore/tags/{query}",
        }
        
        if web_name_match in search_urls:
            target_url = search_urls[web_name_match].format(query=quote_plus(query_match))
        else:
            # Fallback to standard guessed URL structure: https://www.website.com/search?q=query
            target_url = f"https://www.{web_name_match}.com/search?q={quote_plus(query_match)}"
            
        msg = f"Searching for {query_match} on {web_name_match.title()}"
        speak_text = msg
        if detected_lang != "en" and getattr(assistant, "translator", None) is not None:
            try:
                speak_text = assistant.get_translation(msg, "en", detected_lang)
            except Exception:
                pass
                
        assistant.speaker.speak(speak_text, detected_lang, on_start_playing=lambda: print(f"System: {speak_text}\n"))
        webbrowser.open(target_url)
        return True

    cmd_keywords = [
        "open", "launch", "start", "go to",
        "kholo", "kholen", "khol", "khulun", "khola",
        "chalu", "start", "run", "launch"
    ]
    has_cmd_keyword = any(kw in normalized for kw in cmd_keywords)
    
    is_direct_url = False
    target_url = None
    for token in normalized.split():
        if token.endswith((".com", ".org", ".net", ".in", ".edu", ".gov")) or token.startswith("www."):
            is_direct_url = True
            target_url = token if token.startswith("http") else f"https://{token}"
            break
            
    if is_direct_url and target_url:
        from commands_wifi import ensure_internet_connection
        ensure_internet_connection(assistant, detected_lang)
        
        msg = f"Opening {target_url}"
        speak_text = msg
        if detected_lang != "en" and getattr(assistant, "translator", None) is not None:
            try:
                speak_text = assistant.get_translation(msg, "en", detected_lang)
            except Exception:
                pass
        assistant.speaker.speak(speak_text, detected_lang, on_start_playing=lambda: print(f"System: {speak_text}\n"))
        webbrowser.open(target_url)
        return True

    for web_name, url in websites.items():
        if web_name in normalized and (has_cmd_keyword or "open" in normalized or "go to" in normalized or normalized == web_name or normalized.startswith(web_name + " ") or normalized.endswith(" " + web_name)):
            from commands_wifi import ensure_internet_connection
            ensure_internet_connection(assistant, detected_lang)
            
            msg = f"Opening {web_name}"
            speak_text = msg
            if detected_lang != "en" and getattr(assistant, "translator", None) is not None:
                try:
                    speak_text = assistant.get_translation(msg, "en", detected_lang)
                except Exception:
                    pass
            assistant.speaker.speak(speak_text, detected_lang, on_start_playing=lambda: print(f"System: {speak_text}\n"))
            webbrowser.open(url)
            return True


    target = None
    for kw in ["open ", "launch ", "start ", "go to ", "kholo ", "chalu ", "run "]:
        if kw in normalized:
            idx = normalized.find(kw)
            target = normalized[idx + len(kw):].strip()
            break
            
    if not target and has_cmd_keyword:
        for kw in [" kholo", " chalu", " run", " launch", " start", " open"]:
            if kw in normalized:
                idx = normalized.find(kw)
                target = normalized[:idx].strip()
                break
                
    if not target:
        if not has_cmd_keyword:
            return False
        target = normalized
        
    if target:
        # 1. Search for installed apps/shortcuts first
        app_matches = find_apps_in_os(target)
        if app_matches:
            resolved_path = app_matches[0]
            msg = f"Opening {resolved_path.stem}"
            assistant.speaker.speak(msg, "en", on_start_playing=lambda: print(f"System: {msg}\n"))
            from platform_utils import open_path_in_os
            if not open_path_in_os(resolved_path):
                print(f"Failed to open {resolved_path}", file=sys.stderr)
            return True
            
        # 2. Fallback to searching files and folders system-wide
        file_matches = find_matches_system_wide(target)
        if len(file_matches) == 1:
            resolved_path = file_matches[0]
            msg = f"Opening {resolved_path.name}"
            assistant.speaker.speak(msg, "en", on_start_playing=lambda: print(f"System: {msg}\n"))
            from platform_utils import open_path_in_os
            if not open_path_in_os(resolved_path):
                print(f"Failed to open {resolved_path}", file=sys.stderr)
            return True
            
        elif len(file_matches) > 1:
            from collections import Counter
            filename_counts = Counter(m.name.lower() for m in file_matches[:5])
            
            option_sentences = []
            display_names = []
            for i, m in enumerate(file_matches[:5]):
                is_duplicate = filename_counts[m.name.lower()] > 1
                if is_duplicate:
                    option_sentences.append(f"Option {i + 1}: {format_path_for_speaker(m)}")
                    display_names.append(str(m))
                else:
                    option_sentences.append(f"Option {i + 1}: {m.name}")
                    display_names.append(m.name)
                    
            matches_list_str = f"System: I found {len(file_matches)} matches:\n" + "\n".join(f"  [{idx + 1}] {display_name}" for idx, display_name in enumerate(display_names))
            assistant.display_output(matches_list_str)
                
            msg = f"I found {len(file_matches)} matches. " + ". ".join(option_sentences) + ". Which option should I open?"
            assistant.speaker.speak(msg, "en", allow_barge_in=True)
            
            play_beep()
            print("Listening for choice...")
            choice_audio = assistant.capture_utterance()
            choice_audio = preprocess_audio(choice_audio)
            choice_text, choice_lang, choice_prob = assistant.whisper.transcribe(choice_audio)
            choice_text = choice_text.lower().strip()
            print(f"User chose: '{choice_text}'")
            
            if "all" in choice_text or "both" in choice_text:
                msg = "Opening all matches."
                assistant.speaker.speak(msg, "en", on_start_playing=lambda: print(f"System: {msg}\n"))
                from platform_utils import open_path_in_os
                for m in file_matches[:5]:
                    open_path_in_os(m)
                return True
            elif "cancel" in choice_text or "none" in choice_text or "exit" in choice_text:
                msg = "Cancelled opening."
                assistant.speaker.speak(msg, "en", on_start_playing=lambda: print(f"System: {msg}\n"))
                return True
                
            number_map = {
                "one": 1, "first": 1, "1": 1,
                "two": 2, "second": 2, "2": 2,
                "three": 3, "third": 3, "3": 3,
                "four": 4, "fourth": 4, "4": 4,
                "five": 5, "fifth": 5, "5": 5
            }
            
            selected_idx = None
            for word, val in number_map.items():
                if word in choice_text:
                    selected_idx = val - 1
                    break
                    
            # 2. Try matching by filename/path combination scoring if number not matched
            if selected_idx is None:
                cleaned_choice = re.sub(r"\b(choose|select|open|option|file|number)\b", "", choice_text).strip()
                cleaned_choice = re.sub(r"[?,!:;\"'()\-।\.]", "", cleaned_choice).strip()
                
                if cleaned_choice:
                    best_match_idx = None
                    best_match_score = -9999
                    for idx, candidate_path in enumerate(file_matches[:5]):
                        stem_clean = candidate_path.stem.lower()
                        name_clean = candidate_path.name.lower()
                        
                        # Filename match score (0 to 100)
                        name_score = 0
                        if cleaned_choice == stem_clean or cleaned_choice == name_clean:
                            name_score = 100
                        else:
                            try:
                                from commands_bluetooth import get_match_score
                                name_score = get_match_score(cleaned_choice, stem_clean)
                            except Exception:
                                t = re.sub(r"[^\w]", "", cleaned_choice)
                                c = re.sub(r"[^\w]", "", stem_clean)
                                name_score = 100 if (t and c and (t in c or c in t)) else 0
                                
                        # Path component/drive match score
                        from file_transfer import get_path_match_score
                        path_score = get_path_match_score(choice_text, candidate_path)
                        
                        combined_score = name_score + path_score
                        if combined_score > best_match_score:
                            best_match_score = combined_score
                            best_match_idx = idx
                            
                    if best_match_idx is not None and best_match_score >= 40:
                        selected_idx = best_match_idx
                        
            if selected_idx is not None and 0 <= selected_idx < len(file_matches):
                chosen = file_matches[selected_idx]
                msg = f"Opening option {selected_idx + 1}"
                assistant.speaker.speak(msg, "en", on_start_playing=lambda: print(f"System: {msg}\n"))
                from platform_utils import open_path_in_os
                open_path_in_os(chosen)
                return True
            else:
                msg = "Choice not recognized. Cancelling."
                assistant.speaker.speak(msg, "en", on_start_playing=lambda: print(f"System: {msg}\n"))
                return True
                
        msg = f"I could not find any application or file named {target} on your system."
        assistant.speaker.speak(msg, "en", on_start_playing=lambda: print(f"System: {msg}\n"))
        return True

    return False

# App closing definitions
close_prefixes = ["close", "closed", "exit", "terminate", "stop", "stopping", "kill", "shut down", "shut", "shutting down", "shutting"]
close_suffixes = [
    "band karo", "band kar", "bandh karo", "bandh kar", 
    "ban karo", "ban kar", "close karo", "close kar",
    "stop karo", "stop kar", "terminate karo", "terminate kar",
    "khatam karo", "khatam kar",
    "बंद करो", "बंद कर", "बंद कीजिये", "बंद कीजिए", "खत्म करो", "खत्म कर",
    "બંધ કરો", "બંધ કર"
]

APP_PROCESS_MAP = {
    "chrome": ["chrome.exe", "chrome", "com.android.chrome", "Google Chrome"],
    "google chrome": ["chrome.exe", "chrome", "com.android.chrome", "Google Chrome"],
    "firefox": ["firefox.exe", "firefox", "org.mozilla.firefox"],
    "edge": ["msedge.exe", "msedge", "com.microsoft.emmx"],
    "microsoft edge": ["msedge.exe", "msedge", "com.microsoft.emmx"],
    "opera": ["opera.exe", "opera", "com.opera.browser"],
    "safari": ["safari.exe", "safari", "Safari"],
    "file explorer": ["explorer.exe", "Finder", "nautilus", "dolphin", "thunar", "nemo", "pcmanfm", "caja", "com.android.documentsui", "com.google.android.documentsui", "com.apple.DocumentsApp"],
    "explorer": ["explorer.exe", "Finder", "nautilus", "dolphin", "thunar", "nemo", "pcmanfm", "caja", "com.android.documentsui", "com.google.android.documentsui", "com.apple.DocumentsApp"],
    "file manager": ["explorer.exe", "Finder", "nautilus", "dolphin", "thunar", "nemo", "pcmanfm", "caja", "com.android.documentsui", "com.google.android.documentsui", "com.google.android.apps.nbu.files", "com.sec.android.app.myfiles", "com.apple.DocumentsApp"],
    "vscode": ["code.exe", "code"],
    "visual studio code": ["code.exe", "code"],
    "visual studio": ["devenv.exe"],
    "notepad": ["notepad.exe", "gedit", "kate", "leafpad", "mousepad"],
    "calculator": ["calculator.exe", "CalculatorApp.exe", "gnome-calculator", "kcalc", "com.sec.android.app.popupcalculator", "com.google.android.calculator"],
    "paint": ["mspaint.exe", "gimp", "kolourpaint", "mypaint", "drawing"],
    "excel": ["excel.exe", "localc"],
    "word": ["winword.exe", "lowriter"],
    "powerpoint": ["powerpnt.exe", "loimpress"],
    "outlook": ["outlook.exe"],
    "teams": ["teams.exe", "teams"],
    "discord": ["discord.exe", "discord", "com.discord"],
    "spotify": ["spotify.exe", "spotify", "com.spotify.music"],
    "slack": ["slack.exe", "slack", "com.slack"],
    "zoom": ["zoom.exe", "zoom", "us.zoom.videomeetings"],
    "whatsapp": ["whatsapp.exe", "WhatsApp.Root.exe", "WhatsApp.exe", "whatsapp", "com.whatsapp"],
    "task manager": ["taskmgr.exe", "gnome-system-monitor", "ksysguard", "htop"],
    "cmd": ["cmd.exe", "bash", "sh"],
    "command prompt": ["cmd.exe"],
    "powershell": ["powershell.exe", "pwsh.exe", "pwsh"],
    "settings": ["SystemSettings.exe", "control.exe", "gnome-control-center", "systemsettings", "com.android.settings"],
    "control panel": ["control.exe", "SystemSettings.exe"],
    "bluetooth settings": ["SystemSettings.exe", "control.exe"],
    "youtube settings": ["SystemSettings.exe", "control.exe"],
}

SYSTEM_EXCLUSIONS = {
    # Windows
    "svchost.exe", "csrss.exe", "winlogon.exe", "wininit.exe", "services.exe",
    "lsass.exe", "dwm.exe", "system", "registry", "smss.exe", "spoolsv.exe",
    "taskhostw.exe", "fontdrvhost.exe", "dllhost.exe", "conhost.exe", "ctfmon.exe",
    "searchindexer.exe", "audiodg.exe", "lsaiso.exe", "python.exe", "node.exe",
    "cmd.exe", "powershell.exe", "tasklist.exe", "taskkill.exe", "sihost.exe",
    "antigravity ide.exe",
    
    # macOS
    "WindowServer", "SystemUIServer", "Dock", "LaunchServices", "loginwindow",
    "kernel_task", "launchd",
    
    # iOS
    "SpringBoard", "backboardd", "UserEventAgent", "sharingd", "mobileassetd", 
    "wifid", "commcenter", "com.apple.springboard",
    
    # Linux
    "gnome-shell", "plasmashell", "xfce4-panel", "xfwm4", "kwin", "systemd",
    "init", "xorg", "wayland", "dbus-daemon", "pulseaudio", "pipewire",
    
    # Android launchers / home screens / System UI
    "com.android.systemui", "com.android.launcher", "com.android.launcher3",
    "com.google.android.apps.nexuslauncher", "com.sec.android.app.launcher",
    "com.huawei.android.launcher", "com.miui.home", "com.oppo.launcher",
    "com.coloros.launcher", "com.htc.launcher", "com.sonyericsson.home",
    "com.lge.launcher", "ch.deletescape.lawnchair", "com.teslacoilsw.launcher"
}

def parse_close_command(text: str) -> Optional[str]:
    normalized = text.lower().strip()
    normalized = re.sub(r"[?,!:;\"'()\-।]", "", normalized).strip()
    normalized = re.sub(r"\.+$", "", normalized).strip()
    
    # 1. Check suffixes first (longest first to avoid partial matches)
    sorted_suffixes = sorted(close_suffixes, key=len, reverse=True)
    for suff in sorted_suffixes:
        if normalized.endswith(" " + suff):
            app_name = normalized[:-len(suff)].strip()
            if app_name:
                return app_name
                
    # 2. Check prefixes
    sorted_prefixes = sorted(close_prefixes, key=len, reverse=True)
    for pref in sorted_prefixes:
        if normalized.startswith(pref + " "):
            app_name = normalized[len(pref):].strip()
            if app_name:
                return app_name
                
    return None

def get_running_processes() -> list[str]:
    if sys.platform == "win32":
        import csv
        import io
        try:
            output = subprocess.check_output(["tasklist", "/FO", "CSV"], text=True, encoding="oem")
            reader = csv.reader(io.StringIO(output.strip()))
            processes = []
            next(reader)  # skip header
            for row in reader:
                if len(row) > 0:
                    processes.append(row[0])
            return list(set(processes))
        except Exception as e:
            print(f"Error listing processes on Windows: {e}", file=sys.stderr)
            return []
    else:
        # macOS, Linux, Android, iOS (if jailbroken/terminal)
        try:
            output = subprocess.check_output(["ps", "-A", "-o", "comm="], text=True)
            processes = [line.strip() for line in output.splitlines() if line.strip()]
            return list(set(processes))
        except Exception as e:
            # Fallback for environments where ps command is limited or missing (e.g. some Linux/Android structures)
            try:
                import os
                processes = []
                for pid in os.listdir('/proc'):
                    if pid.isdigit():
                        try:
                            with open(os.path.join('/proc', pid, 'comm'), 'r') as f:
                                comm = f.read().strip()
                                if comm:
                                    processes.append(comm)
                        except Exception:
                            pass
                if processes:
                    return list(set(processes))
            except Exception:
                pass
            print(f"Error listing processes on non-Windows: {e}", file=sys.stderr)
            return []

def find_running_process_candidates(app_name: str) -> list[str]:
    app_clean = re.sub(r"\s+(file|folder|app|application|program)$", "", app_name.lower().strip())
    if not app_clean:
        return []

    # 1. Check direct map alias
    candidates = []
    if app_clean in APP_PROCESS_MAP:
        candidates.extend(APP_PROCESS_MAP[app_clean])

    # 2. Get running processes
    running = get_running_processes()

    # Filter running by exclusions
    running_filtered = [p for p in running if p.lower() not in SYSTEM_EXCLUSIONS]

    matched_processes = []
    
    # If we have direct candidates from the map, check if they are running
    for cand in candidates:
        for r in running_filtered:
            if r.lower() == cand.lower():
                matched_processes.append(r)

    if matched_processes:
        return list(set(matched_processes))

    # 3. Fallback: fuzzy/flexible match on running processes
    for r in running_filtered:
        stem = r.lower()
        if stem.endswith(".exe"):
            stem = stem[:-4]
        stem_norm = stem.replace("_", " ").replace("-", " ").replace(".", " ").strip()
        
        # Match options
        if stem_norm == app_clean:
            matched_processes.append(r)
        elif re.search(r"\b" + re.escape(app_clean) + r"\b", stem_norm):
            matched_processes.append(r)
        elif len(app_clean) >= 3 and app_clean in stem_norm:
            matched_processes.append(r)

    return list(set(matched_processes))

def close_app_by_name(app_name: str, assistant) -> bool:
    # Check if app_name contains multiple app targets separated by 'and', 'or', or commas
    parts = re.split(r",\s*and\s+|,?\s+and\s+|,?\s+or\s+|,and\s*|,\s*", app_name.lower().strip())
    if len(parts) > 1:
        any_matched = False
        for part in parts:
            part_clean = part.strip()
            if part_clean:
                res = close_app_by_name(part_clean, assistant)
                if res:
                    any_matched = True
        return any_matched

    candidates = find_running_process_candidates(app_name)
    display_name = app_name.title()
    
    # Standardize common names for prettier confirmation output
    if app_name.lower() in ["chrome", "google chrome"]:
        display_name = "Chrome"
    elif app_name.lower() in ["file explorer", "explorer", "file manager"]:
        display_name = "File Explorer"
    elif app_name.lower() in ["vscode", "visual studio code"]:
        display_name = "VS Code"

    if not candidates:
        msg = f"I could not find any running application named {display_name}."
        assistant.speaker.speak(msg, "en", on_start_playing=lambda: print(f"System: {msg}\n"))
        # Log to SQLite database
        log_to_db(
            input_text=f"close {app_name}",
            detected_lang="en",
            confidence=1.0,
            intent="close_app",
            output_text=msg,
            status="failed"
        )
        return True

    msg = f"Closing {display_name}"
    assistant.speaker.speak(msg, "en", on_start_playing=lambda: print(f"System: {msg}\n"))

    # Special case: explorer.exe (File Explorer / folder windows on Windows)
    # We must close folder windows gracefully using PowerShell COM Shell.Application
    # to avoid force-killing explorer.exe, which turns the screen black by killing the desktop shell.
    if sys.platform == "win32" and any(c.lower() == "explorer.exe" for c in candidates):
        ps_code = """
        $app = New-Object -ComObject Shell.Application
        $windows = $app.Windows()
        if ($windows) {
            for ($i = 0; $i -lt $windows.Count; $i++) {
                $w = $windows.Item($i)
                if ($w -and $w.Name -eq 'File Explorer') {
                    $w.Quit()
                }
            }
        }
        """
        try:
            subprocess.run(["powershell", "-Command", ps_code], capture_output=True, text=True)
            success = True
        except Exception as e:
            print(f"Failed to close File Explorer windows via COM: {e}", file=sys.stderr)
            success = False
            
        log_to_db(
            input_text=f"close {app_name}",
            detected_lang="en",
            confidence=1.0,
            intent="close_app",
            output_text="Closed File Explorer windows via Shell.Application COM object" if success else "Failed to close File Explorer windows",
            status="success" if success else "failed"
        )
        return True

    # Special case: Finder on macOS
    if sys.platform == "darwin" and any(c.lower() == "finder" for c in candidates):
        try:
            subprocess.run(["osascript", "-e", 'tell application "Finder" to close every window'], capture_output=True)
            success = True
        except Exception as e:
            print(f"Failed to close Finder windows: {e}", file=sys.stderr)
            success = False
            
        log_to_db(
            input_text=f"close {app_name}",
            detected_lang="en",
            confidence=1.0,
            intent="close_app",
            output_text="Closed Finder windows via AppleScript" if success else "Failed to close Finder windows",
            status="success" if success else "failed"
        )
        return True

    success = False
    for proc in candidates:
        try:
            if sys.platform == "win32":
                subprocess.run(["taskkill", "/F", "/IM", proc], check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                success = True
            elif "." in proc and ("com." in proc or "android" in proc):
                # Android package termination
                try:
                    subprocess.run(["am", "force-stop", proc], check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                    success = True
                except Exception:
                    try:
                        subprocess.run(["pkill", "-f", proc], check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                        success = True
                    except Exception:
                        pass
            else:
                # Regular Unix / macOS / iOS termination
                subprocess.run(["pkill", "-f", proc], check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                success = True
        except subprocess.CalledProcessError as e:
            print(f"Failed to kill {proc}: {e.stderr.decode().strip() if e.stderr else str(e)}", file=sys.stderr)
            
    # Log to SQLite database
    log_to_db(
        input_text=f"close {app_name}",
        detected_lang="en",
        confidence=1.0,
        intent="close_app",
        output_text=f"Closed process(es): {', '.join(candidates)}" if success else f"Failed to close: {', '.join(candidates)}",
        status="success" if success else "failed"
    )
    return True
