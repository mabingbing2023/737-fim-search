from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
PROJECT_DIR = APP_DIR.parent
MANUALS_DIR = PROJECT_DIR / "客户化手册"  # legacy test-manual location (read-only)
DATA_DIR = APP_DIR / "data"
USER_DATA_DIR = PROJECT_DIR / "用户数据"  # git-versioned accumulation: feedback, glossary, proofread titles
