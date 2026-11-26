import sys
import os
from pathlib import Path

# Add src to path
sys.path.insert(0, os.path.abspath('src'))
from commands import parse_option_choice

candidates = [
    Path('d:/AI asssistant/Text to speech/tts.py'),
    Path('C:/Users/Dhyey/Documents/notes.pdf'),
    Path('C:/Users/Dhyey/Desktop/project_data.zip'),
    Path('C:/Users/Dhyey/Downloads/image.png'),
    Path('C:/Users/Dhyey/Downloads/report.docx'),
]

test_cases = [
    ('option 1 tts.py', 0),
    ('tts.py', 0),
    ('1st option', 0),
    ('1st one', 0),
    ('first option', 0),
    ('first one', 0),
    ('1', 0),
    ('one', 0),
    ('option 1', 0),
    ('choose tts.py', 0),
    ('send tts.py', 0),
    ('tts', 0),
    ('option 2', 1),
    ('2nd option', 1),
    ('second one', 1),
    ('notes.pdf', 1),
    ('option 3', 2),
    ('3rd one', 2),
    ('third option', 2),
    ('project_data.zip', 2),
    ('option 4', 3),
    ('4th option', 3),
    ('image.png', 3),
    ('option 5', 4),
    ('5th one', 4),
    ('fifth option', 4),
    ('report.docx', 4),
    ('invalid random gibberish', None),
]

failed = 0
for text, expected in test_cases:
    res = parse_option_choice(text, candidates)
    status = 'PASS' if res == expected else 'FAIL'
    if res != expected:
        failed += 1
        print(f'[{status}] Input: "{text}" -> Got: {res}, Expected: {expected}')
    else:
        print(f'[{status}] Input: "{text}" -> {res}')

# Test set 2 with arbitrary file names (demonstrating completely generic behavior)
candidates2 = [
    Path('E:/Work/finance_2026.xlsx'),
    Path('C:/Presentations/q4_results.pptx'),
    Path('D:/Videos/demo_walkthrough.mp4'),
    Path('F:/Projects/engine/main.cpp'),
    Path('C:/Users/Dhyey/Desktop/contract.pdf'),
]

test_cases2 = [
    ('option 1 finance_2026.xlsx', 0),
    ('finance_2026.xlsx', 0),
    ('finance_2026', 0),
    ('1st option', 0),
    ('1st one', 0),
    ('q4_results.pptx', 1),
    ('q4_results', 1),
    ('second option', 1),
    ('option 2', 1),
    ('demo_walkthrough.mp4', 2),
    ('3rd one', 2),
    ('main.cpp', 3),
    ('fourth option', 3),
    ('contract.pdf', 4),
    ('5th option', 4),
]

for text, expected in test_cases2:
    res = parse_option_choice(text, candidates2)
    status = 'PASS' if res == expected else 'FAIL'
    if res != expected:
        failed += 1
        print(f'[{status}] Input: "{text}" -> Got: {res}, Expected: {expected}')
    else:
        print(f'[{status}] Input: "{text}" -> {res}')

print(f'\nTotal: {len(test_cases) + len(test_cases2)}, Failed: {failed}')
if failed > 0:
    sys.exit(1)
print('ALL OPTION PARSING TESTS PASSED PERFECTLY!')
