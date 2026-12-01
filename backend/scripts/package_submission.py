"""Package final supervisor-ready submission ZIP for GroundTruth-RAG and verify integrity.

Includes all backend/frontend source code, sample PDFs, answer keys, documentation,
screenshots, tests, and evaluation scripts.
Excludes .git, .venv, node_modules, dist, .env secrets, runtime chroma/uploads/db,
and temporary caches.
Verifies ZIP integrity with testzip(), secret-exclusion checks, and isolated extraction.
"""

from __future__ import annotations

import shutil
import sys
import tempfile
import zipfile
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
OUTPUT_DIR = PROJECT_ROOT / "delivery"
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
ZIP_PATH = OUTPUT_DIR / "GroundTruth-RAG_Final_Submission.zip"

EXCLUDE_DIRS = {
    ".git",
    ".venv",
    "venv",
    "env",
    ".pytest_cache",
    "__pycache__",
    "node_modules",
    "dist",
    "delivery",
    "archive",
    ".mypy_cache",
    ".ruff_cache",
}

EXCLUDE_FILES = {
    ".DS_Store",
    "Thumbs.db",
    ".env",
    "conversations.db",
    "conversations.db-wal",
    "conversations.db-shm",
    "chroma.sqlite3",
}

EXCLUDE_EXTENSIONS = {".pyc", ".pyo", ".tmp", ".log"}


EXCLUDE_REL_PREFIXES = (
    ("docs", "reference", "compliance"),
)


def should_exclude(rel_path: Path) -> bool:
    parts = rel_path.parts
    if any(part in EXCLUDE_DIRS for part in parts):
        return True
    if any(parts[:len(pref)] == pref for pref in EXCLUDE_REL_PREFIXES):
        return True
    name = rel_path.name
    if name in EXCLUDE_FILES or rel_path.suffix in EXCLUDE_EXTENSIONS:
        return True
    if name.startswith(".env.") and name != ".env.example":
        return True
    # Exclude runtime contents in backend/data/uploads and backend/data/chroma (keep .gitkeep)
    if len(parts) >= 3 and parts[0] == "backend" and parts[1] == "data":
        if parts[2] in {"uploads", "chroma"} and name != ".gitkeep":
            return True
    return False


def main() -> None:
    print("=" * 70)
    print(f"PACKAGING FINAL SUBMISSION: {ZIP_PATH.name}")
    print("=" * 70)

    included_count = 0
    total_bytes = 0

    with zipfile.ZipFile(ZIP_PATH, "w", zipfile.ZIP_DEFLATED) as zf:
        for path in sorted(PROJECT_ROOT.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(PROJECT_ROOT)
            if should_exclude(rel):
                continue
            zf.write(path, arcname=str(rel))
            included_count += 1
            total_bytes += path.stat().st_size

    compressed_mb = ZIP_PATH.stat().st_size / (1024 * 1024)
    print(f"Packaged {included_count} files ({total_bytes / (1024 * 1024):.2f} MB uncompressed).")
    print(f"Final compressed size: {compressed_mb:.2f} MB -> {ZIP_PATH}")

    print("\n1. VERIFYING ZIP INTEGRITY & SECRET EXCLUSION:")
    with zipfile.ZipFile(ZIP_PATH, "r") as zf:
        bad = zf.testzip()
        if bad:
            raise RuntimeError(f"Corrupt file in ZIP: {bad}")
        names = zf.namelist()
        secret_hits = [
            n for n in names
            if (n.endswith(".env") or ".env." in Path(n).name) and not n.endswith(".env.example")
        ]
        if secret_hits:
            raise RuntimeError(f"Secret .env file leaked into ZIP: {secret_hits}")
        print("   [PASS] testzip() passed with 0 corrupt files and 0 secret .env files.")

    print("\n2. CLEAN EXTRACTION VERIFICATION TEST:")
    temp_dir = Path(tempfile.mkdtemp(prefix="groundtruth_pkg_test_"))
    try:
        with zipfile.ZipFile(ZIP_PATH, "r") as zf:
            zf.extractall(temp_dir)

        required = [
            "README.md",
            "docs/RAG_PIPELINE.md",
            "docs/reference/AI_ML_Intern_RAG_Project_Brief.pdf",
            "docs/screenshots/01_grounded_qa_chat_and_citations.png",
            "docs/screenshots/06_unanswerable_question_refusal.png",
            "backend/.env.example",
            "backend/requirements.txt",
            "backend/config.py",
            "backend/main.py",
            "backend/retrieval/retriever.py",
            "backend/generation/citations.py",
            "backend/generation/llm_client.py",
            "backend/scripts/evaluate_answer_key.py",
            "backend/tests/fixtures/TEST_ANSWER_KEY_LOW.md",
            "backend/tests/fixtures/TEST_ANSWER_KEY_MEDIUM.md",
            "backend/data/sample_pdfs/Medium/01_NovaTech_Employee_Handbook_2024.pdf",
            "frontend/package.json",
            "frontend/src/components/MessageItem.tsx",
        ]
        for rel_p in required:
            assert (temp_dir / rel_p).exists(), f"Missing required file in extracted package: {rel_p}"
        print(f"   [PASS] All {len(required)} required artifacts verified in extracted package.")

        # Verify isolated Settings load with defaults (no .env)
        sys.path.insert(0, str(temp_dir))
        from backend.config import Settings
        s = Settings(_env_file=None)
        assert (s.chunk_size, s.chunk_overlap, s.token_aware_chunking) == (300, 50, True)
        assert s.min_similarity == 0.35
        print(
            f"   [PASS] Isolated Settings verified: chunk=({s.chunk_size}/{s.chunk_overlap}), "
            f"token_aware={s.token_aware_chunking}, min_similarity={s.min_similarity}."
        )
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)
        print("   [PASS] Temporary extraction directory cleaned up.")

    print("\n" + "=" * 70)
    print("GROUNDTRUTH-RAG SUBMISSION PACKAGE IS 100% VERIFIED.")
    print("=" * 70)


if __name__ == "__main__":
    main()
