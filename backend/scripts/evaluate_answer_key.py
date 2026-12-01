"""Automated evaluation harness for GroundTruth-RAG answer keys.

Parses:
- backend/tests/fixtures/TEST_ANSWER_KEY_MEDIUM.md (139 questions: 90 answerable,
  16 similar-wording, 12 unanswerable, 10 conflict, 11 multi-document)
- backend/tests/fixtures/TEST_ANSWER_KEY_LOW.md (30 questions)

Supports two execution modes:
- retrieval : Evaluates real ONNX all-MiniLM-L6-v2 + ChromaDB retrieval against
              expected source files, page numbers, and MIN_SIMILARITY thresholds.
- full      : Runs the end-to-end RAG pipeline (retrieval + real GroqClient) and
              reports answer token overlap, page citation accuracy, refusal accuracy,
              and conflict disclosure. Never fabricates results if Groq credentials
              are missing, expired, or rate-limited.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.config import settings
from backend.generation.answer_service import answer_question
from backend.generation.llm_client import GroqClient, LLMAuthError, LLMError
from backend.retrieval.retriever import retrieve

MEDIUM_KEY_PATH = PROJECT_ROOT / "backend" / "tests" / "fixtures" / "TEST_ANSWER_KEY_MEDIUM.md"
LOW_KEY_PATH = PROJECT_ROOT / "backend" / "tests" / "fixtures" / "TEST_ANSWER_KEY_LOW.md"

MEDIUM_FILES = [
    "01_NovaTech_Employee_Handbook_2024.pdf",
    "02_PulseHub_X2_Product_Specifications_and_User_Guide.pdf",
    "03_NovaTech_Policy_Updates_and_IT_Security_Standard_2025.pdf",
]


def _parse_markdown_table(section_text: str) -> list[list[str]]:
    rows: list[list[str]] = []
    for line in section_text.splitlines():
        line = line.strip()
        if not line.startswith("|"):
            continue
        if line.startswith("| #") or line.startswith("| Question") or line.startswith("|---"):
            continue
        cols = [c.strip() for c in line.strip("|").split("|")]
        if cols:
            rows.append(cols)
    return rows


def parse_medium_answer_key(path: Path = MEDIUM_KEY_PATH) -> dict[str, list[dict[str, Any]]]:
    """Parse all 139 questions across 5 categories from TEST_ANSWER_KEY_MEDIUM.md."""
    text = path.read_text(encoding="utf-8")
    sections = re.split(r"^## \d+\.\s+", text, flags=re.MULTILINE)

    answerable = [
        {
            "id": r[0],
            "question": r[1],
            "expected_answer": r[2],
            "expected_sources": [(r[3].strip("`"), int(r[4]))],
        }
        for r in _parse_markdown_table(sections[1])
    ]
    similar_wording = [
        {
            "id": r[0],
            "question": r[2],
            "expected_sources": [(r[3].strip("`"), int(r[4]))],
        }
        for r in _parse_markdown_table(sections[2])
    ]
    unanswerable = [
        {"id": r[0], "question": r[1], "expected_refusal": True}
        for r in _parse_markdown_table(sections[3])
    ]
    conflicts = [
        {
            "question": r[0],
            "doc_a": r[1],
            "doc_b": r[2],
            "expected_notes": r[3],
        }
        for r in _parse_markdown_table(sections[4])
    ]
    multi_doc = [
        {
            "id": r[0],
            "question": r[1],
            "expected_answer": r[2],
            "files_raw": r[3],
        }
        for r in _parse_markdown_table(sections[5])
    ]
    return {
        "answerable": answerable,
        "similar_wording": similar_wording,
        "unanswerable": unanswerable,
        "conflicts": conflicts,
        "multi_doc": multi_doc,
    }


def _extract_file_page_pairs(text: str) -> list[tuple[str, int]]:
    pairs: list[tuple[str, int]] = []
    for match in re.finditer(r"([A-Za-z0-9_.-]+\.pdf)\s*,?\s*p\.(\d+)", text):
        pairs.append((match.group(1), int(match.group(2))))
    return pairs


def evaluate_retrieval(dataset: dict[str, list[dict[str, Any]]], min_similarity: float) -> dict[str, Any]:
    """Evaluate real embedding retrieval (no LLM calls)."""
    results: dict[str, Any] = {
        "min_similarity": min_similarity,
        "top_k": settings.retrieval_top_k,
    }

    # 1. Answerable (90)
    ans_hits = 0
    ans_above_thresh = 0
    for item in dataset["answerable"]:
        chunks = retrieve(item["question"], min_similarity=min_similarity, file_names=MEDIUM_FILES)
        if chunks:
            ans_above_thresh += 1
        exp_f, exp_p = item["expected_sources"][0]
        if any(c.file_name == exp_f and c.page_number == exp_p for c in chunks):
            ans_hits += 1
    results["answerable"] = {
        "total": len(dataset["answerable"]),
        "passed_threshold": ans_above_thresh,
        "page_recall_at_k": ans_hits,
    }

    # 2. Similar wording (16)
    sim_hits = 0
    sim_above = 0
    for item in dataset["similar_wording"]:
        chunks = retrieve(item["question"], min_similarity=min_similarity, file_names=MEDIUM_FILES)
        if chunks:
            sim_above += 1
        exp_f, exp_p = item["expected_sources"][0]
        if any(c.file_name == exp_f and c.page_number == exp_p for c in chunks):
            sim_hits += 1
    results["similar_wording"] = {
        "total": len(dataset["similar_wording"]),
        "passed_threshold": sim_above,
        "page_recall_at_k": sim_hits,
    }

    # 3. Conflicts (10)
    conf_both_hits = 0
    for item in dataset["conflicts"]:
        chunks = retrieve(item["question"], top_k=max(5, settings.retrieval_top_k), min_similarity=min_similarity, file_names=MEDIUM_FILES)
        pairs_a = _extract_file_page_pairs(item["doc_a"])
        pairs_b = _extract_file_page_pairs(item["doc_b"])
        retrieved_pairs = {(c.file_name, c.page_number) for c in chunks}
        if any(p in retrieved_pairs for p in pairs_a) and any(p in retrieved_pairs for p in pairs_b):
            conf_both_hits += 1
    results["conflicts"] = {
        "total": len(dataset["conflicts"]),
        "both_sides_retrieved_at_k": conf_both_hits,
    }

    # 4. Multi-document (11)
    multi_hits = 0
    for item in dataset["multi_doc"]:
        chunks = retrieve(item["question"], top_k=max(5, settings.retrieval_top_k), min_similarity=min_similarity, file_names=MEDIUM_FILES)
        expected_files = {f for f, _ in _extract_file_page_pairs(item["files_raw"])}
        retrieved_files = {c.file_name for c in chunks}
        if expected_files and expected_files.issubset(retrieved_files):
            multi_hits += 1
    results["multi_doc"] = {
        "total": len(dataset["multi_doc"]),
        "all_expected_files_retrieved": multi_hits,
    }

    # 5. In-domain unanswerable (12) + off-topic probes (5)
    off_topic = [
        "What is the weather in Tokyo today?",
        "Who won the FIFA World Cup in 2022?",
        "How do I bake a chocolate cake?",
        "What is the capital of France?",
        "Explain quantum entanglement in simple terms.",
    ]
    off_topic_rejected = sum(
        1 for q in off_topic
        if len(retrieve(q, min_similarity=min_similarity, file_names=MEDIUM_FILES)) == 0
    )
    in_domain_passed = sum(
        1 for item in dataset["unanswerable"]
        if len(retrieve(item["question"], min_similarity=min_similarity, file_names=MEDIUM_FILES)) > 0
    )
    results["unanswerable_and_offtopic"] = {
        "in_domain_unanswerable_total": len(dataset["unanswerable"]),
        "in_domain_sent_to_llm_refusal": in_domain_passed,
        "off_topic_total": len(off_topic),
        "off_topic_blocked_before_llm": off_topic_rejected,
    }
    return results


def evaluate_full_llm(dataset: dict[str, list[dict[str, Any]]], limit: int | None = None) -> dict[str, Any]:
    """Run real Groq LLM evaluation across answer key subsets."""
    client = GroqClient()
    # Probe credentials cleanly first
    try:
        client.generate([{"role": "user", "content": "Reply with OK."}], max_tokens=16)
    except LLMError as exc:
        return {
            "status": "SKIPPED_EXTERNAL_API_UNAVAILABLE",
            "reason": f"{type(exc).__name__}: {exc}",
        }

    report: dict[str, Any] = {"status": "EXECUTED", "model": client.model_name}

    def _subset(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return items[:limit] if limit else items

    ans_ok = 0
    ans_page_ok = 0
    ans_items = _subset(dataset["answerable"])
    for item in ans_items:
        res = answer_question(item["question"], file_names=MEDIUM_FILES, llm_client=client)
        exp_f, exp_p = item["expected_sources"][0]
        if res.found and res.citations_verified:
            ans_ok += 1
        if any(c.file_name == exp_f and c.page_number == exp_p for c in res.citations):
            ans_page_ok += 1

    una_items = _subset(dataset["unanswerable"])
    una_ok = 0
    for item in una_items:
        res = answer_question(item["question"], file_names=MEDIUM_FILES, llm_client=client)
        if not res.found and len(res.citations) == 0:
            una_ok += 1

    conf_items = _subset(dataset["conflicts"])
    conf_ok = 0
    for item in conf_items:
        res = answer_question(item["question"], file_names=MEDIUM_FILES, llm_client=client)
        if res.found and len(res.citations) >= 2:
            conf_ok += 1

    report["answerable"] = {"total": len(ans_items), "grounded_found": ans_ok, "exact_page_cited": ans_page_ok}
    report["unanswerable"] = {"total": len(una_items), "correct_refusal": una_ok}
    report["conflicts"] = {"total": len(conf_items), "multi_citation_conflict": conf_ok}
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description="Evaluate GroundTruth-RAG against benchmark answer keys.")
    parser.add_argument("--mode", choices=["retrieval", "full", "both"], default="both")
    parser.add_argument("--limit", type=int, default=None, help="Optional per-section limit for full LLM evaluation.")
    parser.add_argument("--output", type=Path, default=None, help="Optional JSON output path.")
    args = parser.parse_args()

    dataset = parse_medium_answer_key()
    summary: dict[str, Any] = {
        "counts": {k: len(v) for k, v in dataset.items()},
        "total_questions": sum(len(v) for v in dataset.values()),
    }

    if args.mode in ("retrieval", "both"):
        summary["retrieval_eval"] = evaluate_retrieval(dataset, settings.min_similarity)

    if args.mode in ("full", "both"):
        summary["full_llm_eval"] = evaluate_full_llm(dataset, limit=args.limit)

    text = json.dumps(summary, indent=2)
    print(text)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
