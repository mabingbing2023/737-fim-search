"""Download the bge-m3 ONNX embedding model (one time, ~2.1 GB):
    uv run python -m fim_search.download_model

Source: the official BAAI/bge-m3 HuggingFace repository (MIT license), onnx/ folder.
After download the app runs fully offline.
"""
from huggingface_hub import snapshot_download

from .config import APP_DIR

REPO = "BAAI/bge-m3"
TARGET = APP_DIR / "models" / "bge-m3"


def main() -> None:
    if (TARGET / "onnx" / "model.onnx").exists():
        print(f"模型已存在：{TARGET}，无需下载。")
        return
    print(f"正在从 HuggingFace 下载 {REPO} 的 onnx/ 目录（约 2.1 GB，只需下载一次）……")
    snapshot_download(REPO, allow_patterns=["onnx/*"], local_dir=str(TARGET))
    print(f"完成：{TARGET}")


if __name__ == "__main__":
    main()
