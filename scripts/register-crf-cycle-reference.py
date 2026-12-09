"""Publish an excerpt checked against the pinned Luxembourg FIU PDF."""
import argparse
from html import escape
from io import BytesIO
import json
from pathlib import Path
import sys

from pypdf import PdfReader

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "rag-service"))
from corpus import CIRCULAR_SOURCE_ID, digest
from corpus_manager import CorpusManager


PDF_SHA256 = "a68c100ab54903183a69fff33c5e3c80e49d16e45af1b53841015562e3e4bed3"
EXCERPTS = ("ultimately returns to the originating account",
            "closed loop without a legitimate economic purpose")
URL = "https://crf.public.lu/dam-assets/publications/handbook-indicators1.pdf"
HEADING = "Circular transactions"
END = "TraceOn excerpt end"


def register(pdf, index, expected):
    raw = pdf.read_bytes()
    if digest(raw) != PDF_SHA256:
        raise ValueError("The official PDF differs from the verified version 1.2")
    page = " ".join(PdfReader(BytesIO(raw)).pages[9].extract_text().split())
    section = page.split(HEADING, 1)[1].split("Complex ML scheme", 1)[0]
    if not all(excerpt in section for excerpt in EXCERPTS):
        raise ValueError("The quoted text was not found in the PDF circular-transactions section")
    parts = [
        ("h1", HEADING),
        ("p", "룩셈부르크 금융정보분석원 참고 자료. 거래가 여러 계좌를 거쳐 출발 계좌나 같은 실소유자 또는 "
              "관련자가 통제하는 계좌로 돌아오는 순환을 설명한다. 경제적 목적은 거래 및 고객 자료로 검토한다."),
        ("p", "공식 PDF 발췌 · " + " … ".join(EXCERPTS)),
        ("p", "보고 지표 안내서 버전 1.2 · 인쇄 9쪽 · PDF 10번째 페이지 · SHA-256 " + PDF_SHA256),
        ("p", END),
    ]
    snapshot = ("<!doctype html>" + "".join(f"<{tag}>{escape(body)}</{tag}>" for tag, body in parts)).encode()
    source = {
        "documentId": CIRCULAR_SOURCE_ID, "title": "CRF Handbook Indicators v1.2 / Circular transactions",
        "url": URL, "publisher": "Cellule de renseignement financier, Luxembourg",
        "jurisdiction": "LU", "sourceKind": "foreign_typology", "effectiveDate": None,
        "version": "1.2 · PDF page 10", "requiredText": list(EXCERPTS),
        "sections": [{"heading": HEADING, "end": END}],
    }
    manager = CorpusManager(index)
    manager.init()
    candidate = manager.register(source, snapshot)
    return manager.publish(CIRCULAR_SOURCE_ID, candidate["revisionId"], expected)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pdf", type=Path, required=True)
    parser.add_argument("--index", type=Path, required=True)
    parser.add_argument("--expected-corpus-sha256", required=True)
    args = parser.parse_args()
    print(json.dumps(register(args.pdf, args.index, args.expected_corpus_sha256), ensure_ascii=False))
