# This project has been upgraded. Use the new entry point:
#
#   python interactive_speech_assistant.py
#
# Install:  pip install -r requirements.txt
# Setup:    python setup_models.py

import sys
import traceback

from interactive_speech_assistant import main

if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(0)
    except Exception as e:
        sys.stderr.write("\n[CRITICAL ERROR] Speech Assistant crashed during startup:\n")
        traceback.print_exc(file=sys.stderr)
        sys.exit(1)



