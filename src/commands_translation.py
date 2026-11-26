import re
import sys
import time
from typing import Optional

from config import ROOT, LANGUAGE_NAMES, LANGUAGE_LABELS
from audio import play_beep
from asr import detect_language_hybrid, preprocess_audio

def log_conversation(src_lang: str, src_text: str, tgt_lang: str, tgt_text: str) -> None:
    import json
    from database import log_to_db
    history_file = ROOT / "conversation_history.jsonl"
    entry = {
        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
        "original_language": LANGUAGE_LABELS.get(src_lang, src_lang),
        "original_text": src_text,
        "output_language": LANGUAGE_LABELS.get(tgt_lang, tgt_lang),
        "translated_text": tgt_text,
    }
    try:
        with open(history_file, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception as e:
        print(f"Failed to log history: {e}", file=sys.stderr)
    
    # Log to SQLite database
    log_to_db(
        input_text=src_text,
        detected_lang=src_lang,
        confidence=1.0,
        intent="translation",
        output_text=tgt_text,
        status="success"
    )

def parse_translation_query(text: str) -> tuple[Optional[str], str]:
    normalized = text.lower().strip()
    target_lang = None
    sentence = text
    
    sorted_lang_names = sorted(LANGUAGE_NAMES.keys(), key=len, reverse=True)
    found_pattern = False
    for prep in ["to ", "into ", "in "]:
        for lang_name in sorted_lang_names:
            pattern = prep + lang_name
            if pattern in normalized:
                target_lang = LANGUAGE_NAMES[lang_name]
                idx = normalized.find(pattern)
                part1 = text[:idx]
                part2 = text[idx + len(pattern):]
                sentence = part1 + " " + part2
                found_pattern = True
                break
        if found_pattern:
            break
            
    if not target_lang:
        clean_prefix = normalized
        translate_syns = ["translate", "ranslate", "translat", "convert", "conver", "अनुवाद", "ભાષાંતર"]
        prefixes = []
        for syn in translate_syns:
            prefixes.extend([
                f"can you {syn} to ",
                f"can you {syn} into ",
                f"please {syn} to ",
                f"please {syn} into ",
                f"can you {syn} ",
                f"please {syn} ",
                f"{syn} to ",
                f"{syn} into ",
                f"{syn} "
            ])
        for pref in prefixes:
            if clean_prefix.startswith(pref):
                clean_prefix = clean_prefix[len(pref):].strip()
                break
                
        for lang_name in sorted_lang_names:
            if clean_prefix.startswith(lang_name):
                target_lang = LANGUAGE_NAMES[lang_name]
                sentence = clean_prefix[len(lang_name):].strip()
                found_pattern = True
                break
                
    if not target_lang:
        for lang_name in sorted_lang_names:
            pattern = r'\b' + re.escape(lang_name) + r'\b'
            if re.search(pattern, normalized):
                target_lang = LANGUAGE_NAMES[lang_name]
                sentence = re.sub(pattern, "", text, flags=re.IGNORECASE)
                break

    sentence_clean = sentence.strip()
    
    # Strip leading/trailing non-word characters (like punctuation, spaces) before checking keywords
    sentence_clean = re.sub(r"^[^\w]+|[^\w]+$", "", sentence_clean).strip()
    
    cleanup_keywords = [
        "can you translate this", "please translate this", "translate this",
        "can you translate these", "please translate these", "translate these",
        "can you translate", "please translate", "translate",
        "can you ranslate this", "please ranslate this", "ranslate this",
        "can you ranslate these", "please ranslate these", "ranslate these",
        "can you ranslate", "please ranslate", "ranslate",
        "can you translat this", "please translat this", "translat this",
        "can you translat these", "please translat these", "translat these",
        "can you translat", "please translat", "translat",
        "can you convert this", "please convert this", "convert this",
        "can you convert these", "please convert these", "convert these",
        "can you convert", "please convert", "convert",
        "can you converted this", "please converted this", "converted this",
        "can you converted these", "please converted these", "converted these",
        "can you converted", "please converted", "converted",
        "can you converting this", "please converting this", "converting this",
        "can you converting these", "please converting these", "converting these",
        "can you converting", "please converting", "converting",
        "can you translated this", "please translated this", "translated this",
        "can you translated these", "please translated these", "translated these",
        "can you translated", "please translated", "translated",
        "can you conver this", "please conver this", "conver this",
        "can you conver these", "please conver these", "conver these",
        "can you conver", "please conver", "conver",
        "can you अनुवाद", "please अनुवाद", "अनुवाद",
        "can you ભાષાંતર", "please ભાષાંતર", "ભાષાંતર",
        "can you", "please", "to", "into"
    ]
    while True:
        low = sentence_clean.lower()
        changed = False
        for pref in cleanup_keywords:
            if low.startswith(pref):
                next_idx = len(pref)
                if next_idx >= len(low) or not low[next_idx].isalnum():
                    sentence_clean = sentence_clean[next_idx:].strip()
                    sentence_clean = re.sub(r"^[^\w]+|[^\w]+$", "", sentence_clean).strip()
                    changed = True
                    break
        if not changed:
            break
            
    while True:
        # Strip trailing/leading non-word characters before checking suffixes to avoid punctuation blockage
        sentence_clean = re.sub(r"^[^\w]+|[^\w]+$", "", sentence_clean).strip()
        low = sentence_clean.lower()
        changed = False
        for suff in ["translate", "ranslate", "translat", "convert", "conver", "converted", "converting", "translation", "translating", "translated", "अनुवाद", "ભાષાંતર"]:
            if low.endswith(" " + suff):
                sentence_clean = sentence_clean[:-len(suff)-1].strip()
                changed = True
                break
            elif low == suff:
                sentence_clean = ""
                changed = True
                break
        if not changed:
            break
 
    sentence_clean = re.sub(r"^[^\w]+|[^\w]+$", "", sentence_clean).strip()
    return target_lang, sentence_clean

def handle_translation_request(raw_text: str, detected_lang: str, assistant) -> None:
    target_lang, sentence = parse_translation_query(raw_text)
    
    if not sentence.strip():
        question = "What would you like me to translate?"
        assistant.speaker.speak(question, "en", on_start_playing=lambda: print(f"System: {question}"))
        play_beep()
        print("Listening for text...")
        sentence_audio = assistant.capture_utterance()
        sentence_audio = preprocess_audio(sentence_audio)
        sentence, sentence_whisper_lang, sentence_whisper_prob = assistant.whisper.transcribe(sentence_audio)
        sentence = sentence.strip()
        if not sentence:
            print("No text detected. Cancelling translation.\n")
            return
        detected_lang, _ = detect_language_hybrid(sentence, sentence_whisper_lang, sentence_whisper_prob)

    if not target_lang:
        question = "Which language should I translate it to?"
        assistant.speaker.speak(question, "en", on_start_playing=lambda: print(f"System: {question}"))
        
        play_beep()
        print("Listening for language choice...")
        choice_audio = assistant.capture_utterance()
        choice_audio = preprocess_audio(choice_audio)
        choice_text, choice_whisper, choice_prob = assistant.whisper.transcribe(choice_audio)
        
        if not choice_text.strip():
            print("Did not recognize language choice. Cancelling translation.\n")
            return
            
        choice_lang, _ = detect_language_hybrid(choice_text, choice_whisper, choice_prob)
        from commands import parse_language_choice
        target_lang = parse_language_choice(choice_text, choice_lang)
        
        if target_lang == "exit":
            msg = "Exiting. Goodbye!"
            assistant.speaker.speak(msg, "en", on_start_playing=lambda: print(msg))
            sys.exit(0)
            
        if not target_lang:
            print(f"Unsupported language choice: '{choice_text}'. Cancelling translation.\n")
            return

    target_label = LANGUAGE_LABELS.get(target_lang, target_lang)
    translated_text = assistant.get_translation(sentence, detected_lang, target_lang)
    
    log_conversation(detected_lang, sentence, target_lang, translated_text)
    
    def print_translation():
        assistant.display_output(f"Translated Text: {translated_text}\n")
        
    assistant.speaker.speak(translated_text, target_lang, on_start_playing=print_translation)
