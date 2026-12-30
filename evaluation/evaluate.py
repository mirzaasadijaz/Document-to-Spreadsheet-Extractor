"""Measure extraction and checking against the reference data.

    python evaluation/evaluate.py                 # demo engine, no AI
    python evaluation/evaluate.py --engine live   # configured AI provider; costs money

Results are written to evaluation/results/<engine>.json and .md. Nothing in
those files is typed in by hand.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import platform
import statistics
import sys
import time
from decimal import Decimal, InvalidOperation
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from docextract import evidence, pdf  # noqa: E402
from docextract.config import Settings  # noqa: E402
from docextract.extraction import ExtractionError, build_engine  # noqa: E402
from docextract.models import HEADER_FIELDS, LINE_FIELDS, Invoice  # noqa: E402
from docextract.normalize import normalize  # noqa: E402
from docextract.validation import Known, all_issues, key  # noqa: E402

FIXED_TODAY = dt.date(2026, 12, 31)  # so that "date in the future" never depends on the clock
FIELDS = [f for f in HEADER_FIELDS if f != "tax_inclusive"]
TEXT_FIELDS = {"supplier_name", "supplier_address", "customer_name", "description"}


def same(field: str, want, got) -> bool:
    """Numbers compare by value; names and addresses ignore case, spacing and punctuation."""
    if want is None or got is None:
        return want is None and got is None
    if field in TEXT_FIELDS:
        return key(str(want)) == key(str(got))
    try:
        return Decimal(str(want)) == Decimal(str(got))
    except InvalidOperation:
        return str(want) == str(got)


def ratio(part: int, whole: int) -> float | None:
    return round(part / whole, 4) if whole else None


def evaluate_set(name: str, settings: Settings, engine, runs: int) -> dict:
    fields = {f: [0, 0] for f in [*FIELDS, "tax_inclusive", *(f"line_items.{f}" for f in LINE_FIELDS)]}
    missing = {"absent_in_document": 0, "reported_missing": 0, "correctly_missing": 0}
    checks = {"expected": 0, "raised": 0, "correct": 0}
    dup = {"expected": 0, "raised": 0, "correct": 0}
    read_ms, extract_ms, check_ms, documents, earlier = [], [], [], [], []

    for path in sorted((ROOT / "samples" / name).glob("*.pdf")):
        reference = json.loads((ROOT / "samples/reference" / f"{path.stem}.json").read_text(encoding="utf-8"))
        want = reference["invoice"]
        errors: list[str] = []
        for run in range(runs):
            t0 = time.perf_counter()
            parsed = pdf.parse(path, settings)
            t1 = time.perf_counter()
            try:
                raw = engine.extract(parsed)
            except ExtractionError as error:
                errors.append(error.code)
                raw = None
                break
            t2 = time.perf_counter()
            invoice, issues = normalize(raw)
            _, unprinted = evidence.collect(raw, parsed)
            issues += unprinted + evidence.document_issues(parsed)
            found = all_issues(invoice, invoice, issues, path.stem, earlier, FIXED_TODAY)
            t3 = time.perf_counter()
            read_ms.append((t1 - t0) * 1000)
            extract_ms.append((t2 - t1) * 1000)
            check_ms.append((t3 - t2) * 1000)
            if run == 0:
                first = (invoice, found)
        if errors:  # a failed extraction counts as every field wrong
            first = (Invoice(), [])
        invoice, found = first
        earlier.append(Known(path.stem, path.name, path.stem, invoice))
        got = invoice.model_dump(mode="json")

        wrong = []
        for field in [*FIELDS, "tax_inclusive"]:
            ok = same(field, want[field], got[field])
            fields[field][0] += ok
            fields[field][1] += 1
            if not ok:
                wrong.append({"field": field, "expected": want[field], "extracted": got[field]})
            if field != "tax_inclusive":
                missing["absent_in_document"] += want[field] is None
                missing["reported_missing"] += got[field] is None
                missing["correctly_missing"] += want[field] is None and got[field] is None
        for n in range(max(len(want["line_items"]), len(got["line_items"]))):
            a = want["line_items"][n] if n < len(want["line_items"]) else None
            b = got["line_items"][n] if n < len(got["line_items"]) else None
            for field in LINE_FIELDS:
                ok = a is not None and b is not None and same(field, a[field], b[field])
                fields[f"line_items.{field}"][0] += ok
                fields[f"line_items.{field}"][1] += 1
                if not ok:
                    wrong.append({"field": f"line_items.{n}.{field}", "expected": a and a[field], "extracted": b and b[field]})

        expected = set(reference["expected_issues"])
        raised = {i.code for i in found if i.severity != "info"}
        for bucket, codes in ((checks, lambda c: "DUPLICATE" not in c), (dup, lambda c: "DUPLICATE" in c)):
            e, r = {c for c in expected if codes(c)}, {c for c in raised if codes(c)}
            bucket["expected"] += len(e)
            bucket["raised"] += len(r)
            bucket["correct"] += len(e & r)
        documents.append({
            "file": reference["file"], "corrections": len(wrong), "wrong": wrong, "extraction_error": errors[0] if errors else None,
            "issues_expected": sorted(expected), "issues_raised": sorted(raised),
        })  # fmt: skip

    right, total = (sum(v[i] for v in fields.values()) for i in (0, 1))
    totals = [a + b + c for a, b, c in zip(read_ms, extract_ms, check_ms, strict=True)]

    def spread(values):
        return {"median": round(statistics.median(values), 1), "max": round(max(values), 1)} if values else None

    corrections = [d["corrections"] for d in documents]
    return {
        "documents": len(documents),
        "field_accuracy": {"correct": right, "total": total, "accuracy": ratio(right, total)},
        "by_field": {f: {"correct": c, "total": t, "accuracy": ratio(c, t)} for f, (c, t) in fields.items()},
        "missing_fields": missing | {
            "precision": ratio(missing["correctly_missing"], missing["reported_missing"]),
            "recall": ratio(missing["correctly_missing"], missing["absent_in_document"]),
        },
        "validation_issues": checks | {"precision": ratio(checks["correct"], checks["raised"]), "recall": ratio(checks["correct"], checks["expected"])},  # noqa: E501
        "duplicates": dup | {"precision": ratio(dup["correct"], dup["raised"]), "recall": ratio(dup["correct"], dup["expected"])},
        "manual_corrections": {
            "total": sum(corrections), "mean_per_document": round(statistics.mean(corrections), 2),
            "documents_needing_none": corrections.count(0),
        },
        "latency_ms": {"total": spread(totals), "read_pdf": spread(read_ms), "extract": spread(extract_ms), "check": spread(check_ms)},
        "per_document": documents,
    }  # fmt: skip


def scanned_detection(settings: Settings) -> dict:
    results = {}
    for path in sorted((ROOT / "samples/unsupported").glob("*.pdf")):
        try:
            pdf.parse(path, settings)
            results[path.name] = "accepted"
        except pdf.DocumentError as error:
            results[path.name] = error.code
    return results


def percent(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.1%}"


def markdown(report: dict) -> str:
    sets = report["sets"]
    demo, held = sets["invoices"], sets["heldout"]

    def pair(section):
        def cell(s):
            v = s[section]
            return f"{percent(v['precision'])} / {percent(v['recall'])} ({v.get('correct', v.get('correctly_missing'))} correct)"

        return f"{cell(demo)} | {cell(held)}"

    def latency(s):
        value = s["latency_ms"]["total"]
        return f"{value['median']:.0f} ms / {value['max']:.0f} ms" if value else "n/a"

    lines = [
        f"# Evaluation: {report['engine']}",
        "",
        f"Generated by `evaluation/evaluate.py` on {report['date']} with Python {report['python']}. "
        f"{'No AI model was used.' if report['simulated'] else 'Live AI model.'}",
        "",
        "| Measure | Demo set | Held-out layouts |",
        "| --- | --- | --- |",
        f"| Documents (digital PDF) | {demo['documents']} | {held['documents']} |",
        "| Field-level accuracy | "
        + " | ".join(f"{percent(s['field_accuracy']['accuracy'])} ({s['field_accuracy']['correct']}/{s['field_accuracy']['total']})" for s in (demo, held))  # noqa: E501
        + " |",
        f"| Missing-field detection, precision / recall | {pair('missing_fields')} |",
        f"| Validation issues, precision / recall | {pair('validation_issues')} |",
        f"| Duplicates, precision / recall | {pair('duplicates')} |",
        "| Manual corrections, total (mean per document) | "
        + " | ".join(f"{s['manual_corrections']['total']} ({s['manual_corrections']['mean_per_document']})" for s in (demo, held))
        + " |",
        "| Documents needing no correction | "
        + " | ".join(f"{s['manual_corrections']['documents_needing_none']} of {s['documents']}" for s in (demo, held))
        + " |",
        f"| Latency per document, median / max | {latency(demo)} | {latency(held)} |",
        "",
        "OCR: not implemented, so there are no OCR results. Scanned files are refused: "
        + ", ".join(f"`{name}` → `{code}`" for name, code in report["scanned"].items()) + ".",
        "",
        "## Accuracy by field",
        "",
        "| Field | Demo set | Held-out layouts |",
        "| --- | --- | --- |",
    ]  # fmt: skip
    for field in demo["by_field"]:
        lines.append(
            f"| {field} | " + " | ".join(f"{s['by_field'][field]['correct']}/{s['by_field'][field]['total']}" for s in (demo, held)) + " |"
        )
    lines += ["", "## Every wrong field", ""]
    wrong = [(d["file"], w) for s in (demo, held) for d in s["per_document"] for w in d["wrong"]]
    if wrong:
        lines += ["| File | Field | Expected | Extracted |", "| --- | --- | --- | --- |"]
        lines += [
            f"| {f} | {w['field']} | {w['expected']} | {w['extracted'] if w['extracted'] is not None else '(null)'} |" for f, w in wrong
        ]
    else:
        lines.append("None.")
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--engine", choices=["demo", "live"], default="demo")
    parser.add_argument("--runs", type=int, help="timing runs per document (default: 5 for demo, 1 for live)")
    args = parser.parse_args()
    import os

    settings = Settings.from_env(dict(os.environ) | {"DOCEXTRACT_MODE": args.engine})
    engine = build_engine(settings)
    runs = args.runs or (5 if args.engine == "demo" else 1)
    report = {
        "engine": engine.name, "simulated": engine.simulated, "date": dt.date.today().isoformat(),
        "python": platform.python_version(), "timing_runs_per_document": runs,
        "scanned": scanned_detection(settings),
        "sets": {name: evaluate_set(name, settings, engine, runs) for name in ("invoices", "heldout")},
    }  # fmt: skip
    folder = ROOT / "evaluation" / "results"
    folder.mkdir(exist_ok=True)
    (folder / f"{args.engine}.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    text = markdown(report)
    (folder / f"{args.engine}.md").write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
