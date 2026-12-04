"""Entry point for Streamlit Community Cloud (set "Main file path" to streamlit_app.py).

Community Cloud runs the app from the repository root and does not pip-install this project, so `src/` is added to
the import path here and the real dashboard script is then run. Locally you can use either of:
    streamlit run streamlit_app.py
    python -m voiceguard dashboard
"""
import runpy
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "src"))                         # makes `import voiceguard` work without installation
runpy.run_path(str(ROOT / "src" / "voiceguard" / "dashboard.py"), run_name="__main__")
